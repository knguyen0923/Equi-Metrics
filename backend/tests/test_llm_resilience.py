import pytest

from app.llm.client import (
    CircuitBreaker,
    CircuitOpenError,
    LLMError,
    ResilientClient,
    TransientLLMError,
)
from tests.fakes import FakeLLMClient


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def make(script, retries=1, threshold=5, cooldown=30.0):
    clock = Clock()
    fake = FakeLLMClient(script)
    client = ResilientClient(
        fake,
        retries=retries,
        breaker=CircuitBreaker(failure_threshold=threshold, cooldown_s=cooldown, clock=clock),
        sleep=lambda s: None,
    )
    return client, fake, clock


def test_success_passthrough():
    client, fake, _ = make(["hello"])
    assert client.complete("sys", "usr").text == "hello"
    assert fake.calls == [("sys", "usr")]


def test_retries_once_on_transient_then_succeeds():
    client, fake, _ = make([TransientLLMError("boom"), "ok"])
    assert client.complete("s", "u").text == "ok"
    assert len(fake.calls) == 2


def test_gives_up_after_retries():
    client, fake, _ = make([TransientLLMError("a"), TransientLLMError("b")])
    with pytest.raises(TransientLLMError):
        client.complete("s", "u")
    assert len(fake.calls) == 2


def test_permanent_error_is_not_retried():
    client, fake, _ = make([LLMError("bad request")])
    with pytest.raises(LLMError):
        client.complete("s", "u")
    assert len(fake.calls) == 1


def test_permanent_error_does_not_trip_breaker():
    client, fake, _ = make([LLMError("x"), LLMError("y"), "ok"], threshold=2)
    for _ in range(2):
        with pytest.raises(LLMError):
            client.complete("s", "u")
    assert client.complete("s", "u").text == "ok"


def test_breaker_opens_after_threshold_and_fails_fast():
    client, fake, _ = make([TransientLLMError("1"), TransientLLMError("2")], retries=0, threshold=2)
    for _ in range(2):
        with pytest.raises(TransientLLMError):
            client.complete("s", "u")
    with pytest.raises(CircuitOpenError):
        client.complete("s", "u")
    assert len(fake.calls) == 2  # third call never reached the inner client


def test_breaker_half_open_success_closes():
    client, fake, clock = make([TransientLLMError("1"), "ok", "ok2"], retries=0, threshold=1, cooldown=30.0)
    with pytest.raises(TransientLLMError):
        client.complete("s", "u")
    with pytest.raises(CircuitOpenError):
        client.complete("s", "u")
    clock.t = 31.0
    assert client.complete("s", "u").text == "ok"
    assert client.complete("s", "u").text == "ok2"  # closed again


def test_breaker_half_open_failure_reopens_immediately():
    client, fake, clock = make(
        [TransientLLMError("1"), TransientLLMError("2")], retries=0, threshold=3, cooldown=30.0
    )
    breaker = client._breaker
    for _ in range(3):
        breaker.record_failure()  # open it
    clock.t = 31.0
    with pytest.raises(TransientLLMError):
        client.complete("s", "u")  # half-open trial fails
    with pytest.raises(CircuitOpenError):
        client.complete("s", "u")  # reopened without waiting for 3 more failures


def test_fake_client_exhausted_script_fails_loudly():
    fake = FakeLLMClient([])
    with pytest.raises(AssertionError):
        fake.complete("s", "u")


def test_chat_retries_one_transient_error_and_respects_the_breaker():
    client, fake, clock = make([TransientLLMError("x"), "ok"])
    assert client.chat("S", [{"role": "user", "content": "U"}], []).text == "ok"
    assert len(fake.chat_calls) == 2

    client, fake, clock = make([TransientLLMError("a"), TransientLLMError("b")], retries=1, threshold=1)
    with pytest.raises(TransientLLMError):
        client.chat("S", [{"role": "user", "content": "U"}], [])
    with pytest.raises(CircuitOpenError):
        client.chat("S", [{"role": "user", "content": "U"}], [])
