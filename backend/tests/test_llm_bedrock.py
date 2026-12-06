import pytest
from botocore.exceptions import ClientError, ConnectTimeoutError, ReadTimeoutError

from app.llm.client import BedrockClient, LLMError, TransientLLMError


class StubBedrock:
    def __init__(self, response=None, error=None):
        self._response, self._error, self.kwargs = response, error, None

    def converse(self, **kwargs):
        self.kwargs = kwargs
        if self._error:
            raise self._error
        return self._response


def client_error(code):
    return ClientError({"Error": {"Code": code, "Message": "x"}}, "Converse")


def make(stub):
    return BedrockClient(model_id="model-1", region="us-east-1", client=stub)


def test_parses_text_and_usage_and_sends_converse_request():
    stub = StubBedrock(
        {
            "output": {"message": {"content": [{"text": "a"}, {"text": "b"}]}},
            "usage": {"inputTokens": 11, "outputTokens": 3},
        }
    )
    resp = make(stub).complete("S", "U")
    assert (resp.text, resp.input_tokens, resp.output_tokens) == ("ab", 11, 3)
    assert stub.kwargs["modelId"] == "model-1"
    assert stub.kwargs["system"] == [{"text": "S"}]
    assert stub.kwargs["messages"] == [{"role": "user", "content": [{"text": "U"}]}]
    assert stub.kwargs["inferenceConfig"]["temperature"] == 0


@pytest.mark.parametrize(
    "code", ["ThrottlingException", "ModelTimeoutException", "ServiceUnavailableException", "InternalServerException"]
)
def test_transient_aws_errors(code):
    with pytest.raises(TransientLLMError):
        make(StubBedrock(error=client_error(code))).complete("S", "U")


@pytest.mark.parametrize("code", ["ValidationException", "AccessDeniedException"])
def test_permanent_aws_errors(code):
    with pytest.raises(LLMError) as info:
        make(StubBedrock(error=client_error(code))).complete("S", "U")
    assert not isinstance(info.value, TransientLLMError)


def test_network_timeouts_are_transient():
    with pytest.raises(TransientLLMError):
        make(StubBedrock(error=ReadTimeoutError(endpoint_url="https://x"))).complete("S", "U")
    with pytest.raises(TransientLLMError):
        make(StubBedrock(error=ConnectTimeoutError(endpoint_url="https://x"))).complete("S", "U")


def test_malformed_response_is_permanent():
    with pytest.raises(LLMError):
        make(StubBedrock({"nope": 1})).complete("S", "U")


def test_temperature_reaches_inference_config():
    stub = StubBedrock({"output": {"message": {"content": [{"text": "x"}]}}, "usage": {}})
    BedrockClient(model_id="m", region="us-east-1", client=stub, temperature=0.7).complete("S", "U")
    assert stub.kwargs["inferenceConfig"]["temperature"] == 0.7


# --- tool-calling chat ---------------------------------------------------

from app.llm.client import ToolCall, ToolSpec  # noqa: E402

SPEC = ToolSpec(name="lookup", description="Look it up", parameters={"type": "object", "properties": {}})


def test_chat_sends_tool_config_and_merges_tool_results():
    stub = StubBedrock(
        {
            "output": {"message": {"content": [{"text": "ok"}]}},
            "usage": {"inputTokens": 4, "outputTokens": 1},
        }
    )
    messages = [
        {"role": "user", "content": "U"},
        {
            "role": "assistant",
            "content": "thinking",
            "tool_calls": [ToolCall("t1", "lookup", {"q": 1}), ToolCall("t2", "lookup", {"q": 2})],
        },
        {"role": "tool", "tool_call_id": "t1", "name": "lookup", "content": '{"a": 1}'},
        {"role": "tool", "tool_call_id": "t2", "name": "lookup", "content": '{"a": 2}'},
    ]
    resp = make(stub).chat("S", messages, [SPEC])
    assert (resp.text, resp.tool_calls, resp.input_tokens) == ("ok", (), 4)
    assert stub.kwargs["toolConfig"] == {
        "tools": [{"toolSpec": {"name": "lookup", "description": "Look it up", "inputSchema": {"json": SPEC.parameters}}}]
    }
    assert stub.kwargs["messages"] == [
        {"role": "user", "content": [{"text": "U"}]},
        {
            "role": "assistant",
            "content": [
                {"text": "thinking"},
                {"toolUse": {"toolUseId": "t1", "name": "lookup", "input": {"q": 1}}},
                {"toolUse": {"toolUseId": "t2", "name": "lookup", "input": {"q": 2}}},
            ],
        },
        {
            "role": "user",
            "content": [
                {"toolResult": {"toolUseId": "t1", "content": [{"text": '{"a": 1}'}]}},
                {"toolResult": {"toolUseId": "t2", "content": [{"text": '{"a": 2}'}]}},
            ],
        },
    ]


def test_chat_without_tools_omits_tool_config_and_parses_tool_use():
    stub = StubBedrock(
        {
            "output": {"message": {"content": [{"toolUse": {"toolUseId": "u1", "name": "lookup", "input": {"q": 3}}}]}},
            "usage": {"inputTokens": 1, "outputTokens": 1},
        }
    )
    resp = make(stub).chat("S", [{"role": "user", "content": "U"}], [])
    assert "toolConfig" not in stub.kwargs
    assert resp.tool_calls == (ToolCall("u1", "lookup", {"q": 3}),)


def test_chat_maps_throttling_to_transient():
    with pytest.raises(TransientLLMError):
        make(StubBedrock(error=client_error("ThrottlingException"))).chat("S", [{"role": "user", "content": "U"}], [])


def test_chat_never_sends_an_empty_or_blank_assistant_message():
    stub = StubBedrock({"output": {"message": {"content": [{"text": "ok"}]}}, "usage": {}})
    messages = [
        {"role": "user", "content": "U"},
        {"role": "assistant", "content": ""},
        {"role": "user", "content": "fix it"},
        {"role": "assistant", "content": "\n\n"},
        {"role": "user", "content": "again"},
    ]
    make(stub).chat("S", messages, [])
    for message in stub.kwargs["messages"]:
        assert message["content"], message
        for block in message["content"]:
            if "text" in block:
                assert block["text"].strip(), message
