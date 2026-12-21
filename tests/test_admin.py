"""Espace d'administration : accès réservé, vue d'ensemble, actions sur un compte."""
from fastapi.testclient import TestClient

from app import admin
from app.config import settings
from app.db import AuditLog, SessionLocal, User
from app.web import app as web_app
from sqlalchemy import select
from tests.test_flow import connect, env, user  # noqa: F401  (fixture env)

PWD = "un-mot-de-passe-admin-tres-long"


def admin_client(monkeypatch, login=True):
    monkeypatch.setattr(settings, "admin_password", PWD)
    admin.admin_limiter.hits.clear()
    c = TestClient(web_app)
    if login:
        assert c.post("/admin/api/login", json={"password": PWD}).status_code == 200
    return c


def test_admin_disabled_without_long_password(monkeypatch):
    monkeypatch.setattr(settings, "admin_password", "court")
    c = TestClient(web_app)
    assert c.get("/admin").status_code == 404
    assert c.post("/admin/api/login", json={"password": "court"}).status_code == 404


def test_admin_login_rules(monkeypatch):
    c = admin_client(monkeypatch, login=False)
    page = c.get("/admin")
    assert page.status_code == 200 and "Mot de passe administrateur" in page.text
    assert page.headers["X-Robots-Tag"].startswith("noindex")
    assert c.post("/admin/api/login", json={"password": "faux"}).status_code == 401
    assert c.post("/admin/api/login", data={"password": PWD}).status_code == 415     # JSON obligatoire
    assert c.post("/admin/api/utilisateur/1", json={"action": "pause"}).status_code == 401
    for _ in range(4):
        c.post("/admin/api/login", json={"password": "faux"})
    assert c.post("/admin/api/login", json={"password": PWD}).status_code == 429     # 5 essais / 15 min
    with SessionLocal() as db:
        assert db.execute(select(AuditLog).where(AuditLog.event == "admin_login_failed")).first()


def test_admin_sees_and_manages_users(env, monkeypatch):  # noqa: F811
    fake, push, web = env
    connect(web)
    uid = user().id
    c = admin_client(monkeypatch)
    home = c.get("/admin")
    assert user().plate in home.text and "Journal" in home.text
    assert 'href="/admin"' in c.get("/fonctionnement").text            # lien « Admin » une fois connectée
    assert 'href="/admin"' not in web.get("/fonctionnement").text       # invisible pour les autres
    detail = c.get(f"/admin/utilisateur/{uid}")
    assert detail.status_code == 200 and "Offrir l'accès bêta" in detail.text

    act = lambda **b: c.post(f"/admin/api/utilisateur/{uid}", json=b)  # noqa: E731
    assert act(action="beta_on").json()["message"] == "Accès bêta offert" and user().free_access
    assert act(action="pause").status_code == 200 and user().status == "paused"
    assert act(action="pause", until="2020-01-06").status_code == 400            # lundi passé refusé
    assert act(action="resume").status_code == 200 and user().status == "active"
    assert "appareil" in act(action="push_test").json()["message"]
    assert act(action="cancel_now").status_code == 409                           # pas d'abonnement
    assert act(action="nimporte").status_code == 400
    assert act(action="delete").json()["deleted"] is True
    with SessionLocal() as db:
        assert db.execute(select(User)).first() is None
        events = {e for (e,) in db.execute(select(AuditLog.event)).all()}
    assert {"admin_login", "admin_beta_on", "admin_pause", "admin_delete"} <= events


def test_user_session_is_not_admin(env, monkeypatch):  # noqa: F811
    fake, push, web = env
    monkeypatch.setattr(settings, "admin_password", PWD)
    connect(web)
    assert "Mot de passe administrateur" in web.get("/admin").text
    assert web.post("/admin/api/utilisateur/1", json={"action": "delete"}).status_code == 401
