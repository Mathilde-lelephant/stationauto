"""Parcours complets : inscription sur le site, questions du dimanche, paiements du lundi."""
import base64
import os
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import worker as worker_mod
from app.config import PARIS
from app.db import AuditLog, SessionLocal, User, Week
from app.web import app as web_app
from app.worker import app as worker_app, run_tick_once
from tests.fakes import FakePBP, FakePush

SUB = {"endpoint": "https://push.example/abc", "keys": {"p256dh": "x", "auth": "y"}}
SUN_9 = datetime(2026, 12, 13, 9, 2, tzinfo=PARIS)     # dimanche
SUN_8 = datetime(2026, 12, 13, 8, 2, tzinfo=PARIS)
MON_6 = datetime(2026, 12, 14, 6, 57, tzinfo=PARIS)
MON_7 = datetime(2026, 12, 14, 7, 2, tzinfo=PARIS)
WED = datetime(2026, 12, 16, 10, 0, tzinfo=PARIS)


@pytest.fixture
def env(monkeypatch):
    fake = FakePBP().install(monkeypatch)
    push = FakePush(monkeypatch)
    web = TestClient(web_app)
    wk = TestClient(worker_app)

    def fake_post(url, json=None, headers=None, timeout=None):   # site -> worker en mémoire
        r = wk.post(url.replace("http://worker.test", ""), json=json, headers=headers)
        return httpx.Response(r.status_code, json=r.json())
    monkeypatch.setattr("app.web.httpx.post", fake_post)
    return fake, push, web


def connect(web, mode="auto", password="bon-mdp", device_key=None):
    body = {"login": "+33612345678", "password": password, "plate": "ab-123-cd", "mode": mode, "push": SUB, "terms": True}
    if device_key:
        body["device_key"] = device_key
    return web.post("/api/connect", json=body)


def user():
    with SessionLocal() as db:
        return db.execute(select(User)).scalar_one()


def week_state():
    with SessionLocal() as db:
        w = db.execute(select(Week)).scalar_one_or_none()
        return w.state if w else None


# ---------------------------------------------------------------- inscription
def test_connect_auto_detects_everything_and_stores_no_secret(env):
    fake, push, web = env
    r = connect(web)
    assert r.status_code == 200, r.text
    assert r.json() == {"ok": True, "plate": "AB123CD", "zone": "75007", "rate": "Résident", "card": "Visa •••• 4417"}
    u = user()
    assert u.rate_policy_id == 77 and u.payment_account_id == "card-1"
    assert [z["location_id"] for z in u.other_locations] == ["75007", "75015"]
    # Rien de sensible en clair en base
    raw = open(os.environ["DATABASE_URL"].replace("sqlite:///", ""), "rb").read()
    for secret in (b"bon-mdp", b"rt-0", b"+33612345678"):
        assert secret not in raw
    assert web.get("/dashboard").status_code == 200


def test_wrong_password(env):
    _, _, web = env
    r = connect(web, password="faux")
    assert r.status_code == 400 and "incorrect" in r.json()["detail"]


def test_validation_error_does_not_echo_password(env):
    _, _, web = env
    r = web.post("/api/connect", json={"login": "x", "password": "SECRET-PW", "plate": "AB", "mode": "auto"})
    assert r.status_code == 422 and "SECRET-PW" not in r.text


def test_csrf_and_headers(env):
    _, _, web = env
    r = web.post("/api/connect", data={"login": "a"})            # formulaire d'un autre site
    assert r.status_code == 415
    h = web.get("/").headers
    assert "frame-ancestors 'none'" in h["content-security-policy"] and h["x-frame-options"] == "DENY"



def test_skip_link_to_main_content(env):
    _, _, web = env
    for path in ("/", "/fonctionnement"):
        html = web.get(path).text
        assert '<a class="skip-link" href="#contenu">' in html and '<main id="contenu"' in html

# ---------------------------------------------------------------- mode automatique
def test_auto_week_default_payment(env):
    fake, push, web = env
    connect(web)
    run_tick_once(SUN_8)
    assert "ask" not in push.kinds()                             # trop tôt
    run_tick_once(SUN_9)
    assert push.kinds().count("ask") == 1 and week_state() == "asked"
    run_tick_once(SUN_9 + timedelta(hours=3))
    assert push.kinds().count("ask") == 1                       # une seule question
    run_tick_once(MON_6)
    assert fake.payments == []                                   # pas avant 7h
    run_tick_once(MON_7)
    assert len(fake.payments) == 1 and week_state() == "done"
    assert fake.payments[0]["locationId"] == "75007" and fake.payments[0]["ratePolicyId"] == 77
    assert push.sent[-1]["title"] == "Stationnement payé" and "par défaut" in push.sent[-1]["body"]
    run_tick_once(MON_7 + timedelta(hours=1))
    assert len(fake.payments) == 1                               # jamais deux fois
    run_tick_once(WED)
    assert len(fake.payments) == 1


def test_auto_confirm_pays_now(env):
    fake, push, web = env
    connect(web)
    run_tick_once(SUN_9)
    token = push.sent[-1]["token"]
    r = web.post("/api/weeks/confirm", json={"token": token})
    assert r.json() == {"state": "done"} and len(fake.payments) == 1
    assert "confirmé" in push.sent[-1]["body"]
    run_tick_once(MON_7)
    assert len(fake.payments) == 1


def test_auto_already_covered(env):
    fake, push, web = env
    connect(web)
    fake.sessions.append({"startTime": datetime(2026, 12, 12, 8), "expireTime": datetime(2026, 12, 19, 20),
                          "vehicle": {"licensePlate": "AB123CD"}})   # jusqu'au samedi 21h Paris
    run_tick_once(SUN_9)
    run_tick_once(MON_7)
    assert "ask" not in push.kinds() and fake.payments == [] and week_state() == "covered"


def test_skip_then_resume(env):
    fake, push, web = env
    connect(web)
    run_tick_once(SUN_9)
    token = push.sent[-1]["token"]
    info = web.post("/api/weeks/info", json={"token": token}).json()
    assert info["options"][0] == "2026-12-21"
    r = web.post("/api/weeks/skip", json={"token": token, "resume": "2026-12-28"})
    assert r.status_code == 200
    run_tick_once(MON_7)
    run_tick_once(datetime(2026, 12, 20, 9, 2, tzinfo=PARIS))       # dimanche 20 : semaine du 21 sautée
    assert fake.payments == [] and push.kinds().count("ask") == 1
    run_tick_once(datetime(2026, 12, 27, 9, 2, tzinfo=PARIS))       # dimanche 27 : on redemande
    assert push.kinds().count("ask") == 2


def test_failure_alerts_and_never_retries(env):
    fake, push, web = env
    connect(web)
    fake.fail_pay = True
    run_tick_once(MON_7)
    assert week_state() == "failed" and push.sent[-1]["kind"] == "urgent"
    assert push.sent[-1]["title"] == "URGENT : PAIE LE STATIONNEMENT À LA MAIN"
    fake.fail_pay = False
    run_tick_once(MON_7 + timedelta(hours=1))
    assert fake.payments == []


def test_unconfirmed_payment_is_failure(env):
    fake, push, web = env
    connect(web)
    fake.pay_without_session = True
    run_tick_once(MON_7)
    assert len(fake.payments) == 1 and week_state() == "failed" and push.sent[-1]["kind"] == "urgent"


def test_token_rotation_and_expiry(env, monkeypatch):
    from app import service
    fake, push, web = env
    clock = {"now": WED - timedelta(days=1)}
    monkeypatch.setattr(service, "utcnow", lambda: clock["now"])   # date de rotation = date simulée
    connect(web)
    clock["now"] = WED
    run_tick_once(WED)                       # rotation quotidienne
    assert fake.counter == 1
    fake.refresh_tokens.clear()              # PayByPhone révoque la session
    clock["now"] = WED + timedelta(days=1)
    run_tick_once(WED + timedelta(days=1))
    assert user().status == "reconnect" and push.sent[-1]["kind"] == "urgent"
    run_tick_once(MON_7 + timedelta(days=7))
    assert fake.payments == []
    # Reconnexion : tout repart
    fake.refresh_tokens.add("rt-0")
    assert connect(web).status_code == 200 and user().status == "active"


# ---------------------------------------------------------------- mode sécurité maximale
def dkey():
    return base64.urlsafe_b64encode(os.urandom(32)).rstrip(b"=").decode()


def test_max_server_cannot_pay_alone(env):
    fake, push, web = env
    connect(web, mode="max", device_key=dkey())
    assert user().device_layer
    run_tick_once(SUN_9)
    assert push.sent[-1]["kind"] == "ask" and push.sent[-1]["mode"] == "max"
    assert fake.counter == 0                 # pas de déchiffrement possible côté serveur
    run_tick_once(MON_7)
    assert fake.payments == [] and week_state() == "reminded" and push.sent[-1]["kind"] == "urgent"
    run_tick_once(MON_7 + timedelta(hours=2))
    assert push.kinds().count("urgent") == 1


def test_max_confirm_with_device_key(env):
    fake, push, web = env
    k = dkey()
    connect(web, mode="max", device_key=k)
    run_tick_once(SUN_9)
    token = push.sent[-1]["token"]
    assert web.post("/api/weeks/confirm", json={"token": token}).status_code == 400            # sans clé
    assert web.post("/api/weeks/confirm", json={"token": token, "device_key": dkey()}).json()["state"] == "bad_key"
    assert fake.payments == [] and week_state() == "asked"          # mauvaise clé : semaine pas bloquée
    assert web.post("/api/weeks/confirm", json={"token": token, "device_key": k}).json() == {"state": "done"}
    assert len(fake.payments) == 1
    # Le jeton a tourné et est toujours protégé par la clé d'appareil
    from app.crypto import CryptoError, Sealed, unseal
    u = user()
    with pytest.raises(CryptoError):
        unseal(Sealed(u.token_ciphertext, u.wrapped_dek, u.device_layer), u.login_hash)


def test_action_token_forgery(env):
    _, _, web = env
    connect(web)
    r = web.post("/api/weeks/confirm", json={"token": "eyJ1IjoxLCJ3IjoiMjAyNi0xMi0xNCJ9.fake.sig"})
    assert r.status_code == 400


def test_internal_api_requires_token(env):
    wk = TestClient(worker_app)
    assert wk.post("/internal/pay-now", json={"user_id": 1, "monday": "2026-12-14"}).status_code == 403


def test_delete_account(env):
    _, _, web = env
    connect(web)
    assert web.post("/api/account/delete", json={}).status_code == 200
    with SessionLocal() as db:
        assert db.execute(select(User)).first() is None


def test_rate_limit(env):
    _, _, web = env
    codes = [connect(web, password="faux").status_code for _ in range(10)]
    assert codes[:8] == [400] * 8 and codes[8:] == [429, 429]


def test_terms_required(env):
    _, _, web = env
    body = {"login": "+33612345678", "password": "bon-mdp", "plate": "AB123CD", "mode": "auto"}
    r = web.post("/api/connect", json=body)
    assert r.status_code == 400 and "conditions" in r.json()["detail"]
    assert connect(web).status_code == 200 and user().terms_version


def test_pages_and_export(env):
    _, _, web = env
    for path in ("/", "/fonctionnement", "/cgu", "/confidentialite", "/mentions-legales", "/pause"):
        r = web.get(path)
        assert r.status_code == 200, path
        assert "style=" not in r.text, path                      # CSP : pas de style en ligne
    connect(web)
    run_tick_once(SUN_9)
    d = web.get("/dashboard")
    assert d.status_code == 200 and "AB-123-CD" in d.text and "Mes données" in d.text
    e = web.get("/api/account/export")
    j = e.json()
    assert "attachment" in e.headers["content-disposition"]
    assert j["compte"]["plaque"] == "AB123CD" and j["semaines"][0]["etat"] == "asked"
    assert "bon-mdp" not in e.text and "rt-" not in e.text


def test_purge_old(env):
    from datetime import date, timedelta
    from app.db import AuditLog, purge_old, utcnow
    _, _, web = env
    connect(web)
    with SessionLocal() as db:
        uid = db.execute(select(User.id)).scalar_one()
        db.add(AuditLog(user_id=uid, event="old", at=utcnow() - timedelta(days=400)))
        db.add(Week(user_id=uid, monday=date.today() - timedelta(days=400), state="done"))
        db.commit()
        purge_old(db)
        assert db.execute(select(AuditLog).where(AuditLog.event == "old")).first() is None
        assert db.execute(select(Week)).first() is None


def test_unexpected_error_during_payment_still_alerts(env, monkeypatch):
    fake, push, web = env
    connect(web)
    def boom(c, **kw):
        raise KeyError("réponse inattendue")
    monkeypatch.setattr("app.pbp.Client.pay", boom)
    run_tick_once(MON_7)
    assert week_state() == "failed" and push.sent[-1]["kind"] == "urgent"
    assert "inattendue" in user().last_error.lower()


def test_interrupted_payment_is_reported(env):
    fake, push, web = env
    connect(web)
    with SessionLocal() as db:
        db.add(Week(user_id=user().id, monday=MON_7.date(), state="paying",
                    paid_at=MON_7.astimezone(timezone.utc)))
        db.commit()
    run_tick_once(MON_7 + timedelta(minutes=10))
    assert week_state() == "paying" and not fake.payments          # encore en cours : on attend
    run_tick_once(MON_7 + timedelta(minutes=30))
    assert week_state() == "failed" and push.sent[-1]["kind"] == "urgent" and not fake.payments


def test_dashboard_lets_user_answer_without_notification_buttons(env, monkeypatch):
    """Sur iPhone, les notifications n'ont pas de boutons : la page doit permettre de répondre."""
    import re
    from app import web as web_mod

    class FakeDT(datetime):
        @classmethod
        def now(cls, tz=None):
            return SUN_9
    monkeypatch.setattr(web_mod, "datetime", FakeDT)
    fake, push, web = env
    connect(web)
    run_tick_once(SUN_9)
    page = web.get("/dashboard").text
    token = re.search(r'id="pay-week" type="button" data-token="([^"]+)"', page).group(1)
    assert f'href="/pause#{token}"' in page
    r = web.post("/api/weeks/confirm", json={"token": token})
    assert r.status_code == 200 and r.json()["state"] == "done" and len(fake.payments) == 1
    assert 'id="pay-week"' not in web.get("/dashboard").text


def test_unexpected_error_at_connect_is_reported_not_500(env, monkeypatch):
    from app.db import AuditLog
    fake, push, web = env
    def boom(client, plate):
        raise KeyError("ratePolicyId")               # réponse PayByPhone d'une forme inattendue
    monkeypatch.setattr("app.web.pbp.discover", boom)
    r = connect(web)
    assert r.status_code == 502 and "prévenue" in r.json()["detail"]
    with SessionLocal() as db:
        e = db.execute(select(AuditLog).where(AuditLog.event == "connect_error")).scalar_one()
        assert "KeyError" in e.detail and "détection" in e.detail
        assert db.execute(select(User)).first() is None
