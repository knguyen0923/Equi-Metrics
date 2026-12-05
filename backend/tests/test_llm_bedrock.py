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
