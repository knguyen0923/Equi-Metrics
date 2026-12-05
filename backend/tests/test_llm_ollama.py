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
