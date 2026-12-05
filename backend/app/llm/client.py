"""LLM client interface plus a retry/circuit-breaker wrapper.

Sync on purpose: the eval scripts are sync, and a FastAPI route can call
this from a threadpool later. Backends map their own failures onto two
error types so ResilientClient never needs to know about httpx or boto3:
TransientLLMError (timeouts, 5xx, throttling — worth retrying) and
LLMError (bad request, auth — retrying won't help and says nothing about
whether the service is up).
"""

import time
from dataclasses import dataclass
from typing import Protocol

import httpx


class LLMError(Exception):
    """Permanent failure: do not retry, do not count toward the breaker."""


class TransientLLMError(LLMError):
    """Temporary failure: retry, and count toward the breaker."""


class CircuitOpenError(LLMError):
    """Raised without calling the backend while the breaker is open."""


@dataclass(frozen=True)
class LLMResponse:
    text: str
    input_tokens: int
    output_tokens: int
    latency_s: float


class LLMClient(Protocol):
    def complete(self, system: str, user: str) -> LLMResponse: ...


class CircuitBreaker:
    """Closed -> open after `failure_threshold` consecutive failures; after
    `cooldown_s` it goes half-open and lets calls through: one success
    closes it, one failure reopens it immediately. Not thread-safe and does
    not limit concurrent half-open trials (fine for scripts; revisit in
    Phase 4 when requests are concurrent)."""

    def __init__(self, failure_threshold: int = 5, cooldown_s: float = 30.0, clock=time.monotonic):
        self._threshold = failure_threshold
        self._cooldown = cooldown_s
        self._clock = clock
        self._failures = 0
        self._opened_at: float | None = None

    def allow(self) -> bool:
        if self._opened_at is None:
            return True
        return self._clock() - self._opened_at >= self._cooldown  # half-open

    def record_success(self) -> None:
        self._failures = 0
        self._opened_at = None

    def record_failure(self) -> None:
        self._failures += 1
        if self._opened_at is not None or self._failures >= self._threshold:
            self._opened_at = self._clock()  # (re)open


class ResilientClient:
    def __init__(
        self,
        inner: LLMClient,
        retries: int = 1,
        breaker: CircuitBreaker | None = None,
        backoff_s: float = 0.5,
        sleep=time.sleep,
    ):
        self.inner = inner
        self._retries = retries
        self._breaker = breaker or CircuitBreaker()
        self._backoff_s = backoff_s
        self._sleep = sleep

    def complete(self, system: str, user: str) -> LLMResponse:
        if not self._breaker.allow():
            raise CircuitOpenError("LLM circuit breaker is open")
        attempt = 0
        while True:
            try:
                response = self.inner.complete(system, user)
            except TransientLLMError:
                attempt += 1
                if attempt > self._retries:
                    self._breaker.record_failure()
                    raise
                self._sleep(self._backoff_s)
                continue
            self._breaker.record_success()
            return response


class OllamaClient:
    """Local Ollama via its HTTP chat API. think=False turns off the
    reasoning preamble on thinking models (e.g. Qwen3.x) so responses are
    just the answer; temperature 0 keeps eval runs as repeatable as the
    model allows. Repeated eval runs pass temperature > 0 plus a per-run
    seed so runs differ but stay reproducible."""

    def __init__(
        self,
        model: str,
        base_url: str = "http://localhost:11434",
        timeout: float = 60.0,
        transport: httpx.BaseTransport | None = None,
        temperature: float = 0.0,
        seed: int | None = None,
        num_ctx: int | None = None,
        num_predict: int | None = None,
    ):
        self._model = model
        self._temperature = temperature
        self._seed = seed
        # Ollama's default context is 4096 tokens and it silently truncates
        # longer prompts (few-shot prompts are ~5k+), so eval callers set
        # num_ctx explicitly; num_predict caps runaway generations.
        self._num_ctx = num_ctx
        self._num_predict = num_predict
        self._http = httpx.Client(base_url=base_url, timeout=timeout, transport=transport)

    def complete(self, system: str, user: str) -> LLMResponse:
        started = time.perf_counter()
        options = {"temperature": self._temperature}
        if self._seed is not None:
            options["seed"] = self._seed
        if self._num_ctx is not None:
            options["num_ctx"] = self._num_ctx
        if self._num_predict is not None:
            options["num_predict"] = self._num_predict
        try:
            response = self._http.post(
                "/api/chat",
                json={
                    "model": self._model,
                    "messages": [
                        {"role": "system", "content": system},
                        {"role": "user", "content": user},
                    ],
                    "stream": False,
                    "think": False,
                    "options": options,
                },
            )
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise TransientLLMError(f"Ollama unreachable or timed out: {exc}") from exc

        if response.status_code >= 500:
            raise TransientLLMError(f"Ollama server error {response.status_code}")
        if response.status_code >= 400:
            raise LLMError(f"Ollama rejected the request ({response.status_code}): {response.text[:200]}")

        try:
            data = response.json()
            text = data["message"]["content"]
        except (ValueError, KeyError, TypeError) as exc:
            raise LLMError("Unexpected Ollama response shape") from exc

        return LLMResponse(
            text=text,
            input_tokens=int(data.get("prompt_eval_count", 0)),
            output_tokens=int(data.get("eval_count", 0)),
            latency_s=time.perf_counter() - started,
        )


_TRANSIENT_AWS_CODES = {
    "ThrottlingException",
    "ModelTimeoutException",
    "ServiceUnavailableException",
    "InternalServerException",
}


class BedrockClient:
    """Amazon Bedrock via the model-agnostic Converse API. boto3 is imported
    lazily so the app (and tests, which inject a stub) never need AWS
    config. Retries are left to ResilientClient (max_attempts=0 here)."""

    def __init__(
        self, model_id: str, region: str, timeout: float = 60.0, client=None, temperature: float = 0.0
    ):
        self._model_id = model_id
        self._temperature = temperature
        if client is None:
            import boto3
            from botocore.config import Config

            client = boto3.client(
                "bedrock-runtime",
                region_name=region,
                config=Config(read_timeout=timeout, connect_timeout=10, retries={"max_attempts": 0}),
            )
        self._client = client

    def complete(self, system: str, user: str) -> LLMResponse:
        from botocore.exceptions import BotoCoreError, ClientError

        started = time.perf_counter()
        try:
            response = self._client.converse(
                modelId=self._model_id,
                system=[{"text": system}],
                messages=[{"role": "user", "content": [{"text": user}]}],
                inferenceConfig={"maxTokens": 2048, "temperature": self._temperature},
            )
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code in _TRANSIENT_AWS_CODES:
                raise TransientLLMError(f"Bedrock {code}") from exc
            raise LLMError(f"Bedrock error {code}: {exc}") from exc
        except BotoCoreError as exc:  # timeouts, connection failures
            raise TransientLLMError(f"Bedrock transport error: {exc}") from exc

        try:
            text = "".join(block["text"] for block in response["output"]["message"]["content"] if "text" in block)
            usage = response["usage"]
        except (KeyError, TypeError) as exc:
            raise LLMError("Unexpected Bedrock response shape") from exc

        return LLMResponse(
            text=text,
            input_tokens=int(usage.get("inputTokens", 0)),
            output_tokens=int(usage.get("outputTokens", 0)),
            latency_s=time.perf_counter() - started,
        )


def build_client(settings) -> ResilientClient:
    if settings.llm_backend == "ollama":
        inner: LLMClient = OllamaClient(
            model=settings.ollama_model,
            base_url=settings.ollama_base_url,
            timeout=settings.llm_timeout_seconds,
        )
    elif settings.llm_backend == "bedrock":
        if not settings.bedrock_model_id:
            raise ValueError("BEDROCK_MODEL_ID must be set when LLM_BACKEND=bedrock")
        inner = BedrockClient(
            model_id=settings.bedrock_model_id,
            region=settings.bedrock_region,
            timeout=settings.llm_timeout_seconds,
        )
    else:
        raise ValueError(f"Unknown LLM_BACKEND: {settings.llm_backend!r}")
    return ResilientClient(inner)
