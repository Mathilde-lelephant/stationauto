"""Mode démo : tester l'abonnement et les notifications sans compte PayByPhone."""
from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import pbp
from app.config import PARIS, settings
from app.db import SessionLocal, User, Week
from app.web import app as web_app
from app.worker import run_tick_once
from tests.fakes import FakePush

SUN_9 = datetime(2026, 12, 13, 9, 2, tzinfo=PARIS)
MON_7 = datetime(2026, 12, 14, 7, 2, tzinfo=PARIS)


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setattr(settings, "demo_password", "demo-secret-123")
    def forbidden(*a, **k):
        raise AssertionError("PayByPhone ne doit jamais être appelé en mode démo")
    monkeypatch.setattr(pbp, "login_with_password", forbidden)
    monkeypatch.setattr(pbp, "refresh", forbidden)
    monkeypatch.setattr("app.service.time.sleep", lambda s: None)
    push = FakePush(monkeypatch)
    return push, TestClient(web_app)


def connect(web, password="demo-secret-123", plate="DE-123-MO"):
    return web.post("/api/connect", json={"login": "demo", "password": password, "plate": plate, "mode": "auto",
                                          "terms": True, "push": {"endpoint": "https://push.example/d",
                                                                  "keys": {"p256dh": "x", "auth": "y"}}})


def at(monkeypatch, when):
    utc = when.astimezone(__import__("datetime").timezone.utc).replace(tzinfo=None)
    monkeypatch.setattr(pbp.DemoClient, "clock", staticmethod(lambda: utc))


def test_demo_full_week(env, monkeypatch):
    push, web = env
    r = connect(web)
    assert r.status_code == 200 and r.json()["plate"] == "DE123MO"
    assert "Compte de démonstration" in web.get("/dashboard").text
    run_tick_once(SUN_9)
    assert push.sent[-1]["kind"] == "ask"
    at(monkeypatch, MON_7)
    run_tick_once(MON_7)
    with SessionLocal() as db:
        w = db.execute(select(Week)).scalar_one()
        assert w.state == "done" and w.ticket_end
    assert "Démo" in push.sent[-1]["body"]
    run_tick_once(MON_7.replace(hour=9))
    with SessionLocal() as db:
        assert db.execute(select(Week)).scalar_one().state == "done"     # pas de second paiement


def test_demo_confirm_button(env, monkeypatch):
    push, web = env
    connect(web)
    run_tick_once(SUN_9)
    from fastapi.testclient import TestClient as TC
    import httpx
    from app.worker import app as worker_app
    wk = TC(worker_app)
    monkeypatch.setattr("app.web.httpx.post", lambda url, json=None, headers=None, timeout=None:
                        httpx.Response(200, json=wk.post(url.replace(settings.worker_url, ""), json=json, headers=headers).json()))
    at(monkeypatch, SUN_9)
    r = web.post("/api/weeks/confirm", json={"token": push.sent[-1]["token"]})
    assert r.json() == {"state": "done"}


def test_demo_wrong_password_and_disabled(env, monkeypatch):
    _, web = env
    assert connect(web, password="faux").status_code == 400
    monkeypatch.setattr(settings, "demo_password", "")
    called = []
    def real_login(login, password):
        called.append(login)
        raise pbp.AuthError("Identifiant ou mot de passe PayByPhone incorrect, ou session expirée")
    monkeypatch.setattr(pbp, "login_with_password", real_login)
    r = connect(web)        # désactivé : « demo » est traité comme un identifiant PayByPhone normal
    assert r.status_code == 400 and called == ["demo"]
