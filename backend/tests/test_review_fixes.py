"""Fixes from the 2026-12-06 backend review (see the PR). Each test names the
failure it guards against."""

import logging
import time
import types
from datetime import datetime, timedelta, timezone

import pytest
import stripe
from bson import ObjectId

from app.ml import registry
from app.security import hash_reset_token
from tests.test_auth import signup


def _user(fake_db, email="rider@example.com"):
    return next(d for d in fake_db["users"].docs.values() if d["email"] == email)


def _headers(client, email="rider@example.com", password="correcthorse123"):
    return {"Authorization": f"Bearer {signup(client, email=email, password=password).json()['access_token']}"}


# --- auth -------------------------------------------------------------------------


def test_mongo_client_returns_timezone_aware_datetimes():
    from app.db import client

    assert client.codec_options.tz_aware is True


def test_reset_works_when_the_stored_expiry_is_a_naive_datetime(client, fake_db):
    # pymongo without tz_aware returns naive UTC datetimes; comparing one with
    # an aware "now" raised TypeError -> every real password reset was a 500.
    signup(client)
    user = _user(fake_db)
    user["reset_token_hash"] = hash_reset_token("raw-token")
    user["reset_token_expires"] = (datetime.now(timezone.utc) + timedelta(hours=1)).replace(tzinfo=None)
    response = client.post("/auth/reset-password", json={"token": "raw-token", "new_password": "brand-new-pass"})
    assert response.status_code == 204


def test_an_expired_naive_expiry_is_still_rejected(client, fake_db):
    signup(client)
    user = _user(fake_db)
    user["reset_token_hash"] = hash_reset_token("raw-token")
    user["reset_token_expires"] = (datetime.now(timezone.utc) - timedelta(minutes=1)).replace(tzinfo=None)
    response = client.post("/auth/reset-password", json={"token": "raw-token", "new_password": "brand-new-pass"})
    assert response.status_code == 400


def test_change_password_cancels_a_pending_reset_link(client, fake_db):
    headers = _headers(client)
    user = _user(fake_db)
    user["reset_token_hash"] = hash_reset_token("raw-token")
    user["reset_token_expires"] = datetime.now(timezone.utc) + timedelta(hours=1)
    changed = client.post(
        "/auth/change-password",
        json={"current_password": "correcthorse123", "new_password": "another-password"},
        headers=headers,
    )
    assert changed.status_code == 204
    response = client.post("/auth/reset-password", json={"token": "raw-token", "new_password": "brand-new-pass"})
    assert response.status_code == 400


def test_passwords_over_72_bytes_are_a_clear_validation_error(client):
    response = signup(client, password="é" * 40)  # 40 characters, 80 bytes
    assert response.status_code == 422
    assert "72 bytes" in response.text and "truncate manually" not in response.text


def test_a_password_that_fits_in_72_bytes_still_works(client):
    assert signup(client, password="é" * 36).status_code == 201


def test_login_with_an_over_long_password_is_401_not_400(client):
    signup(client)
    response = client.post("/auth/login", json={"email": "rider@example.com", "password": "é" * 40})
    assert response.status_code == 401


def test_change_password_with_a_huge_current_password_is_a_clean_400(client):
    headers = _headers(client)
    response = client.post(
        "/auth/change-password", json={"current_password": "x" * 100_000, "new_password": "another-password"}, headers=headers
    )
    assert response.status_code in (400, 422)
    assert "truncate" not in response.text


def test_login_checks_a_password_even_for_unknown_emails(client, monkeypatch):
    # Skipping bcrypt for unknown emails made "no such user" measurably faster.
    calls = []
    import app.routers.auth as auth_module

    real = auth_module.verify_password
    monkeypatch.setattr(auth_module, "verify_password", lambda p, h: calls.append(h) or real(p, h))
    response = client.post("/auth/login", json={"email": "nobody@example.com", "password": "whatever-123"})
    assert response.status_code == 401 and len(calls) == 1


def test_reset_links_are_not_logged_outside_local_development(client, fake_db, monkeypatch, caplog):
    monkeypatch.setattr("app.config.settings.frontend_url", "https://equi-metrics.vercel.app")
    signup(client)
    with caplog.at_level(logging.INFO, logger="app.email"):
        client.post("/auth/forgot-password", json={"email": "rider@example.com"})
    assert "token=" not in caplog.text


def test_reset_links_are_still_logged_for_local_development(client, fake_db, monkeypatch, caplog):
    monkeypatch.setattr("app.config.settings.frontend_url", "http://localhost:5173")
    signup(client)
    with caplog.at_level(logging.INFO, logger="app.email"):
        client.post("/auth/forgot-password", json={"email": "rider@example.com"})
    assert "token=" in caplog.text


# --- simulations ------------------------------------------------------------------


@pytest.mark.parametrize("term", ["(", "[", "*", "a)", "+"])
def test_horse_search_treats_input_as_text_not_a_regex(client, term):
    assert client.get("/simulations/horses", params={"search": term}).status_code == 200


def test_horse_search_matches_regex_characters_literally(client):
    names = [h["horse"] for h in client.get("/simulations/horses", params={"search": "(GB)", "limit": 5}).json()]
    assert names and all("(GB)" in n for n in names)


def test_a_catastrophic_regex_is_harmless(client):
    started = time.perf_counter()
    response = client.get("/simulations/horses", params={"search": "(.*.*.*)*!"})
    assert response.status_code == 200 and time.perf_counter() - started < 2


def test_history_skip_is_bounded(client):
    headers = _headers(client)
    assert client.get("/simulations/history", params={"skip": 2**64}, headers=headers).status_code == 422


def test_history_pages_are_stable_when_timestamps_tie(client, fake_db):
    headers = _headers(client)
    user = _user(fake_db)
    same = datetime(2026, 5, 1, tzinfo=timezone.utc)
    ids = [ObjectId() for _ in range(3)]
    for oid in ids:
        fake_db["simulations"].docs[oid] = {
            "_id": oid, "user_id": user["_id"], "created_at": same, "date": "2026-05-01",
            "course": "Ascot", "model": "XGBRanker", "results": [],
        }
    got = [h["id"] for h in client.get("/simulations/history", headers=headers).json()]
    assert got == [str(oid) for oid in sorted(ids, reverse=True)]


def _custom_payload(**overrides):
    options = registry.get_race_context_options()
    course = options["courses"][0]
    payload = {
        "course": course,
        "going": options["goings"][0],
        "race_class": options["classes"][0],
        "region": options["courseRegions"][course],
        "surface": options["surfaces"][0],
        "distance_category": options["distanceCategories"][0],
        "profile_ids": [h["profileId"] for h in registry.search_horses(limit=5)],
    }
    payload.update(overrides)
    return payload


@pytest.mark.parametrize(
    "field,value", [("course", "Nowhere"), ("going", "Lava"), ("race_class", "Class 99"), ("surface", "Ice"), ("distance_category", "Marathon")]
)
def test_unknown_race_conditions_are_rejected(client, field, value):
    response = client.post("/simulations/custom-run", json=_custom_payload(**{field: value}))
    assert response.status_code == 400 and field.split("_")[0] in response.json()["detail"].lower()


def test_a_region_that_does_not_match_the_course_is_rejected(client):
    options = registry.get_race_context_options()
    course = options["courses"][0]
    other = next(r for r in options["regions"] if r != options["courseRegions"][course])
    response = client.post("/simulations/custom-run", json=_custom_payload(region=other))
    assert response.status_code == 400


def test_the_same_horse_under_two_profile_ids_is_rejected(client):
    df = registry.races_frame()
    dup_name = df["runner_horse"].value_counts().index[0]
    two_ids = [int(i) for i in df.index[df["runner_horse"] == dup_name][:2]]
    others = [h["profileId"] for h in registry.search_horses(limit=10) if h["horse"] != dup_name][:3]
    response = client.post("/simulations/custom-run", json=_custom_payload(profile_ids=two_ids + others))
    assert response.status_code == 400 and "twice" in response.json()["detail"]


def test_valid_custom_runs_still_work(client):
    assert client.post("/simulations/custom-run", json=_custom_payload()).status_code == 200


# --- billing ----------------------------------------------------------------------


@pytest.fixture
def stripe_on(monkeypatch):
    monkeypatch.setattr("app.config.settings.stripe_secret_key", "sk_test_123")
    monkeypatch.setattr("app.config.settings.stripe_webhook_secret", "whsec_test_123")
    monkeypatch.setattr("app.config.settings.stripe_default_price_id", "price_default")
    monkeypatch.setattr("app.config.settings.frontend_url", "http://localhost:5173")


def _session(monkeypatch, url="https://checkout.stripe.com/s"):
    seen = {}

    async def create_async(**kwargs):
        seen.update(kwargs)
        return types.SimpleNamespace(url=url)

    monkeypatch.setattr(stripe.checkout.Session, "create_async", create_async)
    return seen


def test_concurrent_checkouts_end_up_on_one_stripe_customer(client, fake_db, stripe_on, monkeypatch):
    headers = _headers(client)
    deleted = []

    async def create_customer(**kwargs):
        # Another request wins the race and stores its customer first.
        _user(fake_db)["stripe_customer_id"] = "cus_winner"
        return types.SimpleNamespace(id="cus_loser")

    async def delete_customer(customer_id, **kwargs):
        deleted.append(customer_id)

    monkeypatch.setattr(stripe.Customer, "create_async", create_customer)
    monkeypatch.setattr(stripe.Customer, "delete_async", delete_customer)
    seen = _session(monkeypatch)
    assert client.post("/billing/checkout-session", json={}, headers=headers).status_code == 200
    assert seen["customer"] == "cus_winner"
    assert _user(fake_db)["stripe_customer_id"] == "cus_winner"
    assert deleted == ["cus_loser"]


@pytest.mark.parametrize("status_value", ["past_due", "unpaid"])
def test_checkout_is_refused_while_a_subscription_needs_payment(client, fake_db, stripe_on, monkeypatch, status_value):
    headers = _headers(client)
    user = _user(fake_db)
    user.update(stripe_customer_id="cus_1", stripe_subscription_id="sub_old", subscription_status=status_value, tier="free")
    _session(monkeypatch)
    response = client.post("/billing/checkout-session", json={}, headers=headers)
    assert response.status_code == 400 and "Manage" in response.json()["detail"]


def test_client_chosen_prices_must_be_allowed(client, fake_db, stripe_on, monkeypatch):
    headers = _headers(client)
    _user(fake_db)["stripe_customer_id"] = "cus_1"
    _session(monkeypatch)
    response = client.post("/billing/checkout-session", json={"price_id": "price_cheap_legacy"}, headers=headers)
    assert response.status_code == 400
    assert client.post("/billing/checkout-session", json={"price_id": "price_default"}, headers=headers).status_code == 200


def test_stripe_errors_are_502_not_500(client, fake_db, stripe_on, monkeypatch):
    headers = _headers(client)
    _user(fake_db)["stripe_customer_id"] = "cus_1"

    async def boom(**kwargs):
        raise stripe.APIConnectionError("network down")

    monkeypatch.setattr(stripe.checkout.Session, "create_async", boom)
    assert client.post("/billing/checkout-session", json={}, headers=headers).status_code == 502
    monkeypatch.setattr(stripe.billing_portal.Session, "create_async", boom)
    assert client.post("/billing/portal-session", headers=headers).status_code == 502


def test_webhooks_are_refused_when_no_secret_is_configured(client, fake_db, stripe_on, monkeypatch):
    monkeypatch.setattr("app.config.settings.stripe_webhook_secret", "")
    response = client.post("/billing/webhook", content=b"{}", headers={"stripe-signature": "t=1,v1=x"})
    assert response.status_code == 503


def _post_event(client, monkeypatch, event, current=None):
    monkeypatch.setattr(stripe.Webhook, "construct_event", lambda payload, sig, secret: event)

    async def retrieve(subscription_id, **kwargs):
        return current if current is not None else event["data"]["object"]

    monkeypatch.setattr(stripe.Subscription, "retrieve_async", retrieve)
    return client.post("/billing/webhook", content=b"{}", headers={"stripe-signature": "t=1,v1=x"})


def _sub(sub_id, status_value, customer="cus_1"):
    return {"id": sub_id, "customer": customer, "status": status_value, "items": {"data": [{"current_period_end": 1800000000}]}}


def test_a_late_stale_event_cannot_downgrade_a_paying_user(client, fake_db, stripe_on, monkeypatch):
    signup(client)
    user = _user(fake_db)
    user.update(stripe_customer_id="cus_1", stripe_subscription_id="sub_1", subscription_status="active", tier="paid")
    stale = {"type": "customer.subscription.created", "data": {"object": _sub("sub_1", "incomplete")}}
    response = _post_event(client, monkeypatch, stale, current=_sub("sub_1", "active"))
    assert response.status_code == 200
    assert _user(fake_db)["tier"] == "paid" and _user(fake_db)["subscription_status"] == "active"


def test_a_new_active_subscription_replaces_a_lapsed_one(client, fake_db, stripe_on, monkeypatch):
    signup(client)
    user = _user(fake_db)
    user.update(stripe_customer_id="cus_1", stripe_subscription_id="sub_old", subscription_status="canceled", tier="free")
    event = {"type": "customer.subscription.created", "data": {"object": _sub("sub_new", "active")}}
    assert _post_event(client, monkeypatch, event).status_code == 200
    assert _user(fake_db)["stripe_subscription_id"] == "sub_new" and _user(fake_db)["tier"] == "paid"


def test_an_active_subscription_is_not_replaced_by_another(client, fake_db, stripe_on, monkeypatch):
    signup(client)
    user = _user(fake_db)
    user.update(stripe_customer_id="cus_1", stripe_subscription_id="sub_1", subscription_status="active", tier="paid")
    event = {"type": "customer.subscription.updated", "data": {"object": _sub("sub_2", "incomplete")}}
    assert _post_event(client, monkeypatch, event).status_code == 200
    assert _user(fake_db)["stripe_subscription_id"] == "sub_1" and _user(fake_db)["tier"] == "paid"


def test_webhook_asks_stripe_to_retry_when_the_subscription_cannot_be_fetched(client, fake_db, stripe_on, monkeypatch):
    signup(client)
    _user(fake_db)["stripe_customer_id"] = "cus_1"
    event = {"type": "customer.subscription.updated", "data": {"object": _sub("sub_1", "active")}}
    monkeypatch.setattr(stripe.Webhook, "construct_event", lambda payload, sig, secret: event)

    async def boom(subscription_id, **kwargs):
        raise stripe.APIConnectionError("down")

    monkeypatch.setattr(stripe.Subscription, "retrieve_async", boom)
    response = client.post("/billing/webhook", content=b"{}", headers={"stripe-signature": "t=1,v1=x"})
    assert response.status_code == 503


def test_a_late_checkout_event_for_an_old_subscription_does_not_take_over(client, fake_db, stripe_on, monkeypatch):
    # Regression review: checkout.session.completed passed no status, so an
    # old subscription replaced a past_due tracked one and the user got stuck.
    signup(client)
    user = _user(fake_db)
    user.update(stripe_customer_id="cus_1", stripe_subscription_id="sub_B", subscription_status="past_due", tier="free")
    event = {"type": "checkout.session.completed", "data": {"object": {"customer": "cus_1", "subscription": "sub_A"}}}
    assert _post_event(client, monkeypatch, event, current=_sub("sub_A", "canceled")).status_code == 200
    assert _user(fake_db)["stripe_subscription_id"] == "sub_B"


def test_a_checkout_for_a_new_active_subscription_still_replaces_a_lapsed_one(client, fake_db, stripe_on, monkeypatch):
    signup(client)
    user = _user(fake_db)
    user.update(stripe_customer_id="cus_1", stripe_subscription_id="sub_old", subscription_status="canceled", tier="free")
    event = {"type": "checkout.session.completed", "data": {"object": {"customer": "cus_1", "subscription": "sub_new"}}}
    assert _post_event(client, monkeypatch, event, current=_sub("sub_new", "active")).status_code == 200
    assert _user(fake_db)["stripe_subscription_id"] == "sub_new"


def test_a_subscription_stripe_no_longer_has_is_acknowledged_not_retried(client, fake_db, stripe_on, monkeypatch):
    signup(client)
    _user(fake_db)["stripe_customer_id"] = "cus_1"
    event = {"type": "customer.subscription.updated", "data": {"object": _sub("sub_gone", "active")}}
    monkeypatch.setattr(stripe.Webhook, "construct_event", lambda payload, sig, secret: event)

    async def missing(subscription_id, **kwargs):
        raise stripe.InvalidRequestError("No such subscription", "id", code="resource_missing")

    monkeypatch.setattr(stripe.Subscription, "retrieve_async", missing)
    response = client.post("/billing/webhook", content=b"{}", headers={"stripe-signature": "t=1,v1=x"})
    assert response.status_code == 200 and _user(fake_db).get("tier", "free") == "free"


def test_checkout_is_allowed_for_an_incomplete_subscription(client, fake_db, stripe_on, monkeypatch):
    # The Customer Portal can't complete an incomplete subscription, so
    # sending the user there would leave them stuck for ~23 hours.
    headers = _headers(client)
    _user(fake_db).update(stripe_customer_id="cus_1", stripe_subscription_id="sub_x", subscription_status="incomplete")
    _session(monkeypatch)
    assert client.post("/billing/checkout-session", json={}, headers=headers).status_code == 200
