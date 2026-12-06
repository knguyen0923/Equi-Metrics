"""LLM client interface plus a retry/circuit-breaker wrapper.

Sync on purpose: the eval scripts are sync, and a FastAPI route can call
this from a threadpool later. Backends map their own failures onto two
error types so ResilientClient never needs to know about httpx or boto3:
TransientLLMError (timeouts, 5xx, throttling — worth retrying) and
LLMError (bad request, auth — retrying won't help and says nothing about
whether the service is up).
"""

import json
import threading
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


# --- Tool calling ----------------------------------------------------------
#
# Provider-neutral shapes for chat with tools. Messages are plain dicts:
#   {"role": "user", "content": str}
#   {"role": "assistant", "content": str, "tool_calls": [ToolCall, ...]}
#   {"role": "tool", "tool_call_id": str, "name": str, "content": str}
# Each backend translates them to its own wire format.


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict  # JSON schema, no $ref (not every backend resolves them)


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict


@dataclass(frozen=True)
class ChatResponse:
    text: str
    tool_calls: tuple[ToolCall, ...]
    input_tokens: int
    output_tokens: int
    latency_s: float


class ChatClient(Protocol):
    def chat(self, system: str, messages: list[dict], tools: list[ToolSpec]) -> ChatResponse: ...


class CircuitBreaker:
    """Closed -> open after `failure_threshold` consecutive failures; after
    `cooldown_s` it goes half-open and lets calls through: one success
    closes it, one failure reopens it immediately. State changes are locked,
    since one client is shared by concurrent race-preview requests; it does
    not limit concurrent half-open trials (the preview endpoint caps
    concurrency itself)."""

    def __init__(self, failure_threshold: int = 5, cooldown_s: float = 30.0, clock=time.monotonic):
        self._threshold = failure_threshold
        self._cooldown = cooldown_s
        self._clock = clock
        self._failures = 0
        self._opened_at: float | None = None
        self._lock = threading.Lock()

    def allow(self) -> bool:
        with self._lock:
            if self._opened_at is None:
                return True
            return self._clock() - self._opened_at >= self._cooldown  # half-open

    def record_success(self) -> None:
        with self._lock:
            self._failures = 0
            self._opened_at = None

    def record_failure(self) -> None:
        with self._lock:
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
        return self._call_with_retries(lambda: self.inner.complete(system, user))

    def chat(self, system: str, messages: list[dict], tools: list[ToolSpec]) -> ChatResponse:
        return self._call_with_retries(lambda: self.inner.chat(system, messages, tools))

    def _call_with_retries(self, call):
        if not self._breaker.allow():
            raise CircuitOpenError("LLM circuit breaker is open")
        attempt = 0
        while True:
            try:
                response = call()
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
        data = self._post(
            [{"role": "system", "content": system}, {"role": "user", "content": user}], tools=None
        )
        try:
            text = data["message"]["content"]
        except (KeyError, TypeError) as exc:
            raise LLMError("Unexpected Ollama response shape") from exc
        return LLMResponse(
            text=text,
            input_tokens=int(data.get("prompt_eval_count", 0)),
            output_tokens=int(data.get("eval_count", 0)),
            latency_s=time.perf_counter() - started,
        )

    def chat(self, system: str, messages: list[dict], tools: list[ToolSpec]) -> ChatResponse:
        started = time.perf_counter()
        wire = [{"role": "system", "content": system}] + [self._to_wire(m) for m in messages]
        tool_defs = [
            {"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.parameters}}
            for t in tools
        ]
        data = self._post(wire, tools=tool_defs or None)
        try:
            message = data["message"]
            text = message.get("content") or ""
            calls = tuple(
                ToolCall(
                    id=call.get("id") or f"call_{i}",
                    name=call["function"]["name"],
                    arguments=_parse_arguments(call["function"].get("arguments")),
                )
                for i, call in enumerate(message.get("tool_calls") or [])
            )
        except (KeyError, TypeError, AttributeError) as exc:
            raise LLMError("Unexpected Ollama response shape") from exc
        return ChatResponse(
            text=text,
            tool_calls=calls,
            input_tokens=int(data.get("prompt_eval_count", 0)),
            output_tokens=int(data.get("eval_count", 0)),
            latency_s=time.perf_counter() - started,
        )

    @staticmethod
    def _to_wire(message: dict) -> dict:
        role = message["role"]
        if role == "assistant":
            out = {"role": "assistant", "content": message.get("content") or ""}
            if message.get("tool_calls"):
                out["tool_calls"] = [
                    {"function": {"name": c.name, "arguments": c.arguments}} for c in message["tool_calls"]
                ]
            return out
        if role == "tool":
            return {"role": "tool", "content": message["content"], "tool_name": message["name"]}
        return {"role": role, "content": message["content"]}

    def _post(self, messages: list[dict], tools: list[dict] | None) -> dict:
        options = {"temperature": self._temperature}
        if self._seed is not None:
            options["seed"] = self._seed
        if self._num_ctx is not None:
            options["num_ctx"] = self._num_ctx
        if self._num_predict is not None:
            options["num_predict"] = self._num_predict
        body = {
            "model": self._model,
            "messages": messages,
            "stream": False,
            "think": False,
            "options": options,
        }
        if tools:
            body["tools"] = tools
        try:
            response = self._http.post("/api/chat", json=body)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise TransientLLMError(f"Ollama unreachable or timed out: {exc}") from exc

        if response.status_code >= 500:
            raise TransientLLMError(f"Ollama server error {response.status_code}")
        if response.status_code >= 400:
            raise LLMError(f"Ollama rejected the request ({response.status_code}): {response.text[:200]}")
        try:
            return response.json()
        except ValueError as exc:
            raise LLMError("Unexpected Ollama response shape") from exc


def _parse_arguments(raw) -> dict:
    """Tool arguments arrive as a dict or a JSON string depending on the
    model. Anything unparseable is kept under "_unparsed" so the tool's
    argument validation rejects it as a bad argument the LLM can fix."""
    if isinstance(raw, dict):
        return raw
    if raw is None or raw == "":
        return {}
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return {"_unparsed": raw}
    return parsed if isinstance(parsed, dict) else {"_unparsed": raw}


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
        started = time.perf_counter()
        response = self._converse(system, [{"role": "user", "content": [{"text": user}]}])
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

    def chat(self, system: str, messages: list[dict], tools: list[ToolSpec]) -> ChatResponse:
        started = time.perf_counter()
        tool_config = None
        if tools:
            tool_config = {
                "tools": [
                    {"toolSpec": {"name": t.name, "description": t.description, "inputSchema": {"json": t.parameters}}}
                    for t in tools
                ]
            }
        response = self._converse(system, self._to_wire(messages), tool_config)
        try:
            blocks = response["output"]["message"]["content"]
            text = "".join(block["text"] for block in blocks if "text" in block)
            calls = tuple(
                ToolCall(id=b["toolUse"]["toolUseId"], name=b["toolUse"]["name"], arguments=b["toolUse"].get("input") or {})
                for b in blocks
                if "toolUse" in b
            )
            usage = response["usage"]
        except (KeyError, TypeError) as exc:
            raise LLMError("Unexpected Bedrock response shape") from exc
        return ChatResponse(
            text=text,
            tool_calls=calls,
            input_tokens=int(usage.get("inputTokens", 0)),
            output_tokens=int(usage.get("outputTokens", 0)),
            latency_s=time.perf_counter() - started,
        )

    @staticmethod
    def _to_wire(messages: list[dict]) -> list[dict]:
        """Converse wants tool results as toolResult blocks inside a user
        message, with all results for one assistant turn in the same message."""
        wire: list[dict] = []
        for m in messages:
            if m["role"] == "tool":
                block = {"toolResult": {"toolUseId": m["tool_call_id"], "content": [{"text": m["content"]}]}}
                if wire and wire[-1]["role"] == "user" and all("toolResult" in b for b in wire[-1]["content"]):
                    wire[-1]["content"].append(block)
                else:
                    wire.append({"role": "user", "content": [block]})
            elif m["role"] == "assistant":
                # Converse rejects empty content and blank text blocks; an
                # empty reply still has to stay in the history so the next
                # user turn (e.g. a repair request) alternates correctly.
                text = (m.get("content") or "").strip()
                content = [{"text": text}] if text else []
                if not content and not m.get("tool_calls"):
                    content = [{"text": "(empty reply)"}]
                content += [
                    {"toolUse": {"toolUseId": c.id, "name": c.name, "input": c.arguments}} for c in m.get("tool_calls") or []
                ]
                wire.append({"role": "assistant", "content": content})
            else:
                wire.append({"role": m["role"], "content": [{"text": m["content"]}]})
        return wire

    def _converse(self, system: str, messages: list[dict], tool_config: dict | None = None) -> dict:
        from botocore.exceptions import BotoCoreError, ClientError

        kwargs = {
            "modelId": self._model_id,
            "system": [{"text": system}],
            "messages": messages,
            "inferenceConfig": {"maxTokens": 2048, "temperature": self._temperature},
        }
        if tool_config:
            kwargs["toolConfig"] = tool_config
        try:
            return self._client.converse(**kwargs)
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code in _TRANSIENT_AWS_CODES:
                raise TransientLLMError(f"Bedrock {code}") from exc
            raise LLMError(f"Bedrock error {code}: {exc}") from exc
        except BotoCoreError as exc:  # timeouts, connection failures
            raise TransientLLMError(f"Bedrock transport error: {exc}") from exc


def build_client(settings) -> ResilientClient:
    if settings.llm_backend == "ollama":
        inner: LLMClient = OllamaClient(
            model=settings.ollama_model,
            base_url=settings.ollama_base_url,
            timeout=settings.llm_timeout_seconds,
            num_ctx=settings.ollama_num_ctx,
            num_predict=settings.ollama_num_predict,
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
