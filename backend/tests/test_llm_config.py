from types import SimpleNamespace

import pytest

from app.config import Settings
from app.llm.client import BedrockClient, OllamaClient, ResilientClient, build_client


def settings(**overrides):
    base = dict(
        llm_backend="ollama",
        ollama_model="qwen3.5:9b",
        ollama_base_url="http://localhost:11434",
        bedrock_model_id="",
        bedrock_region="us-east-1",
        llm_timeout_seconds=60.0,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def test_llm_settings_default_to_disabled_local():
    s = Settings(mongodb_uri="mongodb://x", jwt_secret="a" * 32, _env_file=None)
    assert s.llm_enabled is False
    assert s.llm_backend == "ollama"
    assert s.ollama_model == "qwen3.5:9b"
    assert s.bedrock_model_id == ""


def test_build_client_ollama():
    client = build_client(settings())
    assert isinstance(client, ResilientClient) and isinstance(client.inner, OllamaClient)


def test_build_client_bedrock_requires_model_id():
    with pytest.raises(ValueError):
        build_client(settings(llm_backend="bedrock"))


def test_build_client_bedrock():
    client = build_client(settings(llm_backend="bedrock", bedrock_model_id="some.model-v1:0"))
    assert isinstance(client.inner, BedrockClient)


def test_build_client_unknown_backend():
    with pytest.raises(ValueError):
        build_client(settings(llm_backend="nope"))
