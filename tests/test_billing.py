"""Abonnement Stripe : souscription, webhook signé, essai unique, blocage sans abonnement."""
import hashlib
import hmac
import json
import time
from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config import PARIS, settings
from app.db import SessionLocal, TrialUse, User
from app.web import app as web_app
from app.worker import run_tick_once
from tests.fakes import FakePBP, FakePush

SUN_9 = datetime(2026, 12, 13, 9, 2, tzinfo=PARIS)
MON_7 = datetime(2026, 12, 14, 7, 2, tzinfo=PARIS)
WHSEC = "whsec_test"


class FakeStripe:
    def __init__(self):
        self.checkouts, self.cancelled = [], []
        fake = self

        class _Session:
            @staticmethod
            def create(**kw):
                fake.checkouts.append(kw)
                return SimpleNamespace(url="https://checkout.stripe.com/c/pay/cs_test")

        class _Portal:
            @staticmethod
            def create(**kw):
                return SimpleNamespace(url="https://billing.stripe.com/p/session/test")

        class _Sub:
            @staticmethod
            def cancel(sid):
                fake.cancelled.append(sid)

        self.checkout = SimpleNamespace(Session=_Session)
        self.billing_portal = SimpleNamespace(Session=_Portal)
        self.Subscription = _Sub
        self.api_key = None


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setattr(settings, "stripe_secret_key", "sk_test_x")
    monkeypatch.setattr(settings, "stripe_price_id", "price_4eur")
    monkeypatch.setattr(settings, "stripe_webhook_secret", WHSEC)
    fake_stripe = FakeStripe()
    monkeypatch.setattr("app.billing._stripe", lambda: fake_stripe)
    fake = FakePBP().install(monkeypatch)
    push = FakePush(monkeypatch)
    web = TestClient(web_app)
    return fake, push, web, fake_stripe


def connect(web, plate="AB123CD"):
    body = {"login": "+33612345678", "password": "bon-mdp", "plate": plate, "mode": "auto", "terms": True,
            "push": {"endpoint": "https://push.example/1", "keys": {"p256dh": "x", "auth": "y"}}}
    r = web.post("/api/connect", json=body)
    assert r.status_code == 200, r.text


def signed_post(web, event):
    payload = json.dumps(event)
    ts = int(time.time())
    sig = hmac.new(WHSEC.encode(), f"{ts}.{payload}".encode(), hashlib.sha256).hexdigest()
    return web.post("/stripe/webhook", content=payload,
                    headers={"Content-Type": "application/json", "Stripe-Signature": f"t={ts},v1={sig}"})


def sub_event(kind, status, uid=1, trial_end=None):
    return {"id": "evt_1", "object": "event", "type": kind, "data": {"object": {
        "id": "sub_1", "object": "subscription", "customer": "cus_1", "status": status,
        "metadata": {"user_id": str(uid)}, "trial_end": trial_end, "cancel_at_period_end": False,
        "items": {"data": [{"current_period_end": int(time.time()) + 30 * 86400}]}}}}


def user():
    with SessionLocal() as db:
        return db.execute(select(User)).scalar_one()


def test_no_subscription_no_question_no_payment(env):
    fake, push, web, _ = env
    connect(web)
    run_tick_once(SUN_9)
    assert [p["kind"] for p in push.sent] == ["urgent"] and "abonnement" in push.sent[0]["body"]
    run_tick_once(SUN_9.replace(hour=15))
    run_tick_once(MON_7)
    assert fake.payments == [] and len(push.sent) == 1               # prévenu une seule fois
    assert "Commencer le mois offert" in web.get("/dashboard").text


def test_checkout_with_trial_then_webhook_activates(env):
    fake, push, web, st = env
    connect(web)
    url = web.post("/api/billing/checkout", json={}).json()["url"]
    assert url.startswith("https://checkout.stripe.com/")
    kw = st.checkouts[0]
    assert kw["line_items"] == [{"price": "price_4eur", "quantity": 1}]
    assert kw["subscription_data"]["trial_period_days"] == 30 and kw["client_reference_id"] == "1"
    assert kw["consent_collection"] == {"terms_of_service": "required"}

    assert signed_post(web, {"id": "evt_0", "object": "event", "type": "checkout.session.completed",
                             "data": {"object": {"mode": "subscription", "client_reference_id": "1",
                                                 "customer": "cus_1", "subscription": "sub_1"}}}).status_code == 200
    assert signed_post(web, sub_event("customer.subscription.created", "trialing",
                                      trial_end=int(time.time()) + 30 * 86400)).status_code == 200
    u = user()
    assert u.billing_status == "trialing" and u.stripe_customer_id == "cus_1" and u.trial_end
    run_tick_once(SUN_9)
    assert push.sent[-1]["kind"] == "ask"
    run_tick_once(MON_7)
    assert len(fake.payments) == 1                                   # le service fonctionne pendant l'essai
    assert "Mois offert" in web.get("/dashboard").text
    assert web.post("/api/billing/portal", json={}).json()["url"].startswith("https://billing.stripe.com/")


def test_trial_only_once(env):
    _, _, web, st = env
    connect(web)
    web.post("/api/billing/checkout", json={})
    signed_post(web, sub_event("customer.subscription.created", "trialing"))
    signed_post(web, sub_event("customer.subscription.deleted", "canceled"))
    with SessionLocal() as db:
        assert db.execute(select(TrialUse)).scalars().all()
    web.post("/api/billing/checkout", json={})
    assert "trial_period_days" not in st.checkouts[-1]["subscription_data"]


def test_bad_signature_rejected(env):
    _, _, web, _ = env
    connect(web)
    r = web.post("/stripe/webhook", content=json.dumps(sub_event("customer.subscription.created", "active")),
                 headers={"Content-Type": "application/json", "Stripe-Signature": "t=1,v1=deadbeef"})
    assert r.status_code == 400 and user().billing_status == "none"


def test_cancellation_stops_service_and_alerts(env):
    fake, push, web, _ = env
    connect(web)
    signed_post(web, sub_event("customer.subscription.created", "active"))
    signed_post(web, sub_event("customer.subscription.deleted", "canceled"))
    assert push.sent[-1]["kind"] == "urgent" and "ABONNEMENT" in push.sent[-1]["title"]
    run_tick_once(MON_7)
    assert fake.payments == []


def test_payment_failed_alert_and_grace(env):
    fake, push, web, _ = env
    connect(web)
    signed_post(web, sub_event("customer.subscription.created", "active"))
    signed_post(web, {"id": "evt_9", "object": "event", "type": "invoice.payment_failed",
                      "data": {"object": {"customer": "cus_1"}}})
    assert push.sent[-1]["title"] == "Paiement de l'abonnement refusé"
    signed_post(web, sub_event("customer.subscription.updated", "past_due"))
    run_tick_once(MON_7)
    assert len(fake.payments) == 1                                   # délai de grâce pendant les relances


def test_delete_account_cancels_subscription(env):
    _, _, web, st = env
    connect(web)
    signed_post(web, sub_event("customer.subscription.created", "active"))
    assert web.post("/api/account/delete", json={}).status_code == 200
    assert st.cancelled == ["sub_1"]


def test_pages_show_price(env):
    _, _, web, _ = env
    home = web.get("/").text
    assert "4 €" in home and "mois offert" in home and "Essayer un mois gratuitement" in home
    cgu = web.get("/cgu").text
    assert "Droit de rétractation" in cgu and "formulaire" in cgu and "L224-25-12" in cgu
    assert "Stripe Payments Europe" in web.get("/confidentialite").text


def test_worker_with_flag_only_blocks_without_subscription(env, monkeypatch):
    """Le worker n'a pas les clés Stripe : BILLING_ENABLED suffit à exiger l'abonnement."""
    fake, push, web, _ = env
    connect(web)
    monkeypatch.setattr(settings, "stripe_secret_key", "")
    monkeypatch.setattr(settings, "stripe_price_id", "")
    monkeypatch.setattr(settings, "billing_flag", True)
    run_tick_once(MON_7)
    assert fake.payments == []


def test_beta_account_is_served_without_subscription(env, monkeypatch):
    fake, push, web, _ = env
    monkeypatch.setattr(settings, "free_accounts", "06 12 34 56 78")
    connect(web)
    assert user().free_access is True
    run_tick_once(SUN_9)
    assert [p["kind"] for p in push.sent] == ["ask"]                  # question normale, pas d'alerte
    run_tick_once(MON_7)
    assert len(fake.payments) == 1
    page = web.get("/dashboard").text
    assert "Accès bêta offert" in page and "Commencer le mois offert" not in page
