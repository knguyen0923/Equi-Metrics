"""POST /simulations/preview: the paid-tier race preview behind LLM_ENABLED.

The LLM is always the scripted FakeLLMClient (CI never calls a real model)
and the database is the in-memory fake from conftest.py."""

import json
import logging

import pytest

from app.llm.client import ChatResponse, ToolCall, TransientLLMError
from app.llm.tools import execute
from app.ml import registry
from tests.fakes import FakeLLMClient
from tests.test_auth import signup


def race_payload(n=5):
    options = registry.get_race_context_options()
    course = options["courses"][0]
    return {
        "course": course,
        "going": options["goings"][0],
        "race_class": options["classes"][0],
        "region": options["courseRegions"][course],
        "surface": options["surfaces"][0],
        "distance_category": options["distanceCategories"][0],
        "profile_ids": [h["profileId"] for h in registry.search_horses(limit=n)],
    }


def context_of(payload):
    return {k: v for k, v in payload.items() if k != "profile_ids"}


def ranking_of(payload):
    return execute("predict_field", {"context": context_of(payload), "profile_ids": payload["profile_ids"]})["ranking"]


def predict_call(payload):
    return ToolCall("c0", "predict_field", {"context": context_of(payload), "profile_ids": payload["profile_ids"]})


def answer(wrong_value=False, all_wrong=False):
    """Fake LLM turn answering from the real predict_field output in the conversation."""

    def turn(messages):
        ranking = next(json.loads(m["content"])["ranking"] for m in reversed(messages) if m["role"] == "tool")
        picks = []
        for row in ranking[:3]:
            reasons = [
                {"claim": "Its chance according to the model.", "field": "win_probability", "value": row["win_probability"]}
            ]
            if row["model_rank"] == 1:
                reasons.append(
                    {
                        "claim": "Highest win chance in the field.",
                        "field": "win_probability",
                        "value": row["win_probability"],
                        "comparison": {"kind": "highest", "scope": "field"},
                    }
                )
            if wrong_value and row["model_rank"] == 2:
                reasons.append({"claim": "Elo rating.", "field": "horse_elo_before", "value": 99999})
            if all_wrong:
                for r in reasons:
                    r["value"] = 99999
            picks.append({"horse": row["horse"], "model_rank": row["model_rank"], "reasons": reasons})
        return json.dumps({"picks": picks, "summary": "The LLM's own summary, which must never be shown."})

    return turn


@pytest.fixture
def llm_on(monkeypatch):
    monkeypatch.setattr("app.config.settings.llm_enabled", True)


@pytest.fixture
def fake_llm():
    from app.main import app
    from app.routers.simulations import get_llm_client

    holder = {}

    def use(script):
        holder["client"] = FakeLLMClient(script)
        app.dependency_overrides[get_llm_client] = lambda: holder["client"]
        return holder["client"]

    yield use
    app.dependency_overrides.pop(get_llm_client, None)


def user_headers(client, fake_db, tier="free", email="rider@example.com"):
    token = signup(client, email=email).json()["access_token"]
    doc = next(d for d in fake_db["users"].docs.values() if d["email"] == email)
    doc["tier"] = tier
    return {"Authorization": f"Bearer {token}"}


# --- availability and gating -------------------------------------------------------


def test_availability_reflects_the_flag(client, monkeypatch):
    assert client.get("/simulations/preview/available").json() == {"enabled": False}
    monkeypatch.setattr("app.config.settings.llm_enabled", True)
    assert client.get("/simulations/preview/available").json() == {"enabled": True}


def test_flag_off_is_404_even_without_login(client, fake_db):
    assert client.post("/simulations/preview", json=race_payload()).status_code == 404
    headers = user_headers(client, fake_db, tier="paid")
    assert client.post("/simulations/preview", json=race_payload(), headers=headers).status_code == 404


def test_anonymous_users_get_401(client, llm_on):
    assert client.post("/simulations/preview", json=race_payload()).status_code == 401


def test_free_users_get_403(client, fake_db, llm_on):
    headers = user_headers(client, fake_db, tier="free")
    response = client.post("/simulations/preview", json=race_payload(), headers=headers)
    assert response.status_code == 403


# --- paid users ----------------------------------------------------------------------


def test_paid_user_gets_a_verified_preview_with_evidence(client, fake_db, llm_on, fake_llm):
    payload = race_payload()
    fake = fake_llm([predict_call(payload), answer()])
    response = client.post("/simulations/preview", json=payload, headers=user_headers(client, fake_db, tier="paid"))
    assert response.status_code == 200
    body = response.json()
    ranking = ranking_of(payload)
    assert body["status"] == "verified" and body["message"] is None
    assert [p["horse"] for p in body["picks"]] == [r["horse"] for r in ranking[:3]]
    assert [p["modelRank"] for p in body["picks"]] == [1, 2, 3]
    top = body["picks"][0]["reasons"]
    assert top[0]["evidence"] == f"Model win chance {ranking[0]['win_probability']}%"
    assert top[1]["evidence"].endswith("· highest in field")
    assert body["summary"].startswith("The model ranks ") and "never be shown" not in json.dumps(body)
    assert len(fake.chat_calls) == 2


def test_claims_failing_validation_twice_are_dropped(client, fake_db, llm_on, fake_llm):
    payload = race_payload()
    fake_llm([predict_call(payload), answer(wrong_value=True), answer(wrong_value=True)])
    body = client.post("/simulations/preview", json=payload, headers=user_headers(client, fake_db, tier="paid")).json()
    assert body["status"] == "partial"
    fields = [r["field"] for p in body["picks"] for r in p["reasons"]]
    assert "horse_elo_before" not in fields and fields.count("win_probability") == 4


def test_nothing_verified_is_unavailable_with_a_message(client, fake_db, llm_on, fake_llm):
    payload = race_payload()
    fake_llm([predict_call(payload), answer(all_wrong=True), answer(all_wrong=True)])
    body = client.post("/simulations/preview", json=payload, headers=user_headers(client, fake_db, tier="paid")).json()
    assert body["status"] == "unavailable" and body["picks"] == [] and body["message"]
    assert body["summary"].startswith("The model ranks ")


def test_llm_errors_are_unavailable_not_500(client, fake_db, llm_on, fake_llm):
    payload = race_payload()
    fake_llm([TransientLLMError("Ollama unreachable")])
    response = client.post("/simulations/preview", json=payload, headers=user_headers(client, fake_db, tier="paid"))
    assert response.status_code == 200 and response.json()["status"] == "unavailable"


def test_an_invalid_field_is_a_400(client, fake_db, llm_on, fake_llm):
    fake = fake_llm([])
    payload = race_payload(n=2)
    response = client.post("/simulations/preview", json=payload, headers=user_headers(client, fake_db, tier="paid"))
    assert response.status_code == 400 and fake.chat_calls == []


def test_previews_are_rate_limited(client, fake_db, llm_on, fake_llm):
    fake_llm([])
    headers = user_headers(client, fake_db, tier="paid")
    codes = [client.post("/simulations/preview", json=race_payload(n=2), headers=headers).status_code for _ in range(6)]
    assert codes == [400] * 5 + [429]


def test_each_preview_logs_tokens_latency_and_cost(client, fake_db, llm_on, fake_llm, monkeypatch, caplog):
    monkeypatch.setattr("app.config.settings.llm_price_input_per_mtok", 1.0)
    monkeypatch.setattr("app.config.settings.llm_price_output_per_mtok", 5.0)
    payload = race_payload()
    tool_turn = ChatResponse(text="", tool_calls=(predict_call(payload),), input_tokens=1000, output_tokens=100, latency_s=0.1)

    def final(messages):
        text = answer()(messages)
        return ChatResponse(text=text, tool_calls=(), input_tokens=2000, output_tokens=200, latency_s=0.1)

    fake_llm([tool_turn, final])
    with caplog.at_level(logging.INFO, logger="app.routers.simulations"):
        client.post("/simulations/preview", json=payload, headers=user_headers(client, fake_db, tier="paid"))
    line = next(r.getMessage() for r in caplog.records if "race_preview" in r.getMessage())
    assert "status=verified" in line and "input_tokens=3000" in line and "output_tokens=300" in line
    assert "cost_usd=0.004500" in line  # 3000 * $1/M + 300 * $5/M


# --- review fixes ----------------------------------------------------------------------


def test_chips_show_the_data_value_even_when_the_llm_cites_a_percentage(client, fake_db, llm_on, fake_llm):
    payload = race_payload()
    ranking = ranking_of(payload)
    top = ranking[0]
    stats = execute("jockey_trainer_stats", {"name": top["runner_jockey"]})["jockey"]

    def turn(messages):
        reasons = [{"claim": "Its jockey's win rate.", "field": "jockey_win_rate", "value": round(stats["jockey_win_rate"] * 100, 1)}]
        return json.dumps({"picks": [{"horse": top["horse"], "model_rank": 1, "reasons": reasons}], "summary": "s"})

    fake_llm([predict_call(payload), turn])
    body = client.post("/simulations/preview", json=payload, headers=user_headers(client, fake_db, tier="paid")).json()
    assert body["status"] == "verified", body
    chip = body["picks"][0]["reasons"][0]["evidence"]
    assert chip.startswith("Jockey win rate ") and chip.endswith("%")
    assert float(chip.split()[-1].rstrip("%")) == pytest.approx(stats["jockey_win_rate"] * 100, abs=0.05)


def test_previews_are_refused_while_all_slots_are_busy(client, fake_db, llm_on, fake_llm, monkeypatch):
    import asyncio

    monkeypatch.setattr("app.routers.simulations._PREVIEW_SLOTS", asyncio.Semaphore(0))
    fake = fake_llm([])
    response = client.post("/simulations/preview", json=race_payload(), headers=user_headers(client, fake_db, tier="paid"))
    assert response.status_code == 503 and "busy" in response.json()["detail"]
    assert fake.chat_calls == []


def test_a_misconfigured_backend_is_a_503_not_a_400(client, fake_db, llm_on, monkeypatch):
    from app.routers.simulations import get_llm_client

    monkeypatch.setattr("app.config.settings.llm_backend", "nope")
    get_llm_client.cache_clear()
    try:
        response = client.post("/simulations/preview", json=race_payload(), headers=user_headers(client, fake_db, tier="paid"))
    finally:
        get_llm_client.cache_clear()
    assert response.status_code == 503 and "nope" not in response.json()["detail"]
