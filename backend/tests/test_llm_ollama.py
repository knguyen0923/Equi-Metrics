import json

import httpx
import pytest

from app.llm.client import LLMError, OllamaClient, TransientLLMError


def make(handler):
    return OllamaClient(model="m", base_url="http://ollama.test", transport=httpx.MockTransport(handler))


def test_parses_response_and_sends_expected_body():
    seen = {}

    def handler(request):
        seen["path"] = request.url.path
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200, json={"message": {"content": "hi"}, "prompt_eval_count": 5, "eval_count": 2}
        )

    resp = make(handler).complete("S", "U")
    assert (resp.text, resp.input_tokens, resp.output_tokens) == ("hi", 5, 2)
    assert resp.latency_s >= 0
    assert seen["path"] == "/api/chat"
    body = seen["body"]
    assert body["model"] == "m" and body["stream"] is False and body["think"] is False
    assert body["messages"] == [
        {"role": "system", "content": "S"},
        {"role": "user", "content": "U"},
    ]


def test_timeout_is_transient():
    def handler(request):
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(TransientLLMError):
        make(handler).complete("S", "U")


def test_connection_error_is_transient():
    def handler(request):
        raise httpx.ConnectError("down", request=request)

    with pytest.raises(TransientLLMError):
        make(handler).complete("S", "U")


def test_5xx_is_transient():
    with pytest.raises(TransientLLMError):
        make(lambda r: httpx.Response(503, text="busy")).complete("S", "U")


def test_4xx_is_permanent():
    with pytest.raises(LLMError) as info:
        make(lambda r: httpx.Response(400, text="bad model")).complete("S", "U")
    assert not isinstance(info.value, TransientLLMError)


def test_malformed_body_is_permanent():
    with pytest.raises(LLMError):
        make(lambda r: httpx.Response(200, json={"oops": 1})).complete("S", "U")


def test_temperature_and_seed_reach_the_request():
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"message": {"content": "x"}})

    OllamaClient(
        model="m", base_url="http://ollama.test", transport=httpx.MockTransport(handler), temperature=0.7, seed=3
    ).complete("S", "U")
    assert seen["body"]["options"] == {"temperature": 0.7, "seed": 3}


def test_defaults_are_deterministic_with_no_seed():
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"message": {"content": "x"}})

    make(handler).complete("S", "U")
    assert seen["body"]["options"] == {"temperature": 0}


def test_num_ctx_and_num_predict_reach_the_request_only_when_set():
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"message": {"content": "x"}})

    OllamaClient(
        model="m",
        base_url="http://ollama.test",
        transport=httpx.MockTransport(handler),
        num_ctx=16384,
        num_predict=512,
    ).complete("S", "U")
    assert seen["body"]["options"] == {"temperature": 0.0, "num_ctx": 16384, "num_predict": 512}
    make(handler).complete("S", "U")
    assert "num_ctx" not in seen["body"]["options"] and "num_predict" not in seen["body"]["options"]


# --- tool-calling chat ---------------------------------------------------

from app.llm.client import ToolCall, ToolSpec  # noqa: E402

SPEC = ToolSpec(name="lookup", description="Look it up", parameters={"type": "object", "properties": {}})


def test_chat_sends_tools_and_serializes_tool_history():
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"message": {"content": "done"}, "prompt_eval_count": 7, "eval_count": 1})

    messages = [
        {"role": "user", "content": "U"},
        {"role": "assistant", "content": "", "tool_calls": [ToolCall(id="call_0", name="lookup", arguments={"q": 1})]},
        {"role": "tool", "tool_call_id": "call_0", "name": "lookup", "content": '{"ok": true}'},
    ]
    resp = make(handler).chat("S", messages, [SPEC])
    assert (resp.text, resp.tool_calls, resp.input_tokens) == ("done", (), 7)
    body = seen["body"]
    assert body["think"] is False and body["stream"] is False
    assert body["tools"] == [
        {"type": "function", "function": {"name": "lookup", "description": "Look it up", "parameters": SPEC.parameters}}
    ]
    assert body["messages"] == [
        {"role": "system", "content": "S"},
        {"role": "user", "content": "U"},
        {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "lookup", "arguments": {"q": 1}}}]},
        {"role": "tool", "content": '{"ok": true}', "tool_name": "lookup"},
    ]


def test_chat_without_tools_omits_the_tools_key():
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"message": {"content": "x"}})

    make(handler).chat("S", [{"role": "user", "content": "U"}], [])
    assert "tools" not in seen["body"]


def test_chat_parses_tool_calls_with_dict_string_and_bad_arguments():
    def handler(request):
        return httpx.Response(
            200,
            json={
                "message": {
                    "content": "",
                    "tool_calls": [
                        {"function": {"name": "a", "arguments": {"x": 1}}},
                        {"id": "given", "function": {"name": "b", "arguments": '{"y": 2}'}},
                        {"function": {"name": "c", "arguments": "{not json"}},
                    ],
                }
            },
        )

    resp = make(handler).chat("S", [{"role": "user", "content": "U"}], [SPEC])
    assert resp.tool_calls == (
        ToolCall(id="call_0", name="a", arguments={"x": 1}),
        ToolCall(id="given", name="b", arguments={"y": 2}),
        ToolCall(id="call_2", name="c", arguments={"_unparsed": "{not json"}),
    )


def test_chat_maps_server_errors_like_complete():
    with pytest.raises(TransientLLMError):
        make(lambda r: httpx.Response(503)).chat("S", [{"role": "user", "content": "U"}], [])
    with pytest.raises(LLMError):
        make(lambda r: httpx.Response(400, text="bad")).chat("S", [{"role": "user", "content": "U"}], [])
