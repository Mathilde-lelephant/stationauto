"""Hébergement gratuit : chiffrement à clé publique + confirmations via GitHub Actions."""
import base64
import os
from datetime import datetime

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import crypto
from app.config import PARIS, settings
from app.crypto import CryptoError, SealedBoxKeyProvider, generate_worker_keys, seal, unseal
from app.db import PendingConfirm, SessionLocal, User, Week
from app.web import app as web_app
from app.worker import process_pending, run_tick_once
from tests.fakes import FakePBP, FakePush

SUN_9 = datetime(2026, 12, 13, 9, 2, tzinfo=PARIS)
MON_7 = datetime(2026, 12, 14, 7, 2, tzinfo=PARIS)


def test_site_with_public_key_cannot_decrypt():
    pub, priv = generate_worker_keys()
    site = SealedBoxKeyProvider(pub)                 # ce que voit Render
    worker = SealedBoxKeyProvider(pub, priv)         # ce que voit GitHub Actions
    s = seal("rt-secret", "user1", provider=site)
    with pytest.raises(CryptoError):
        unseal(s, "user1", provider=site)
    assert unseal(s, "user1", provider=worker) == "rt-secret"
    with pytest.raises(CryptoError):
        unseal(s, "user2", provider=worker)          # lié à l'utilisateur


@pytest.fixture
def github_env(monkeypatch):
    pub, priv = generate_worker_keys()
    site, worker = SealedBoxKeyProvider(pub), SealedBoxKeyProvider(pub, priv)
    crypto.set_provider(site)
    monkeypatch.setattr(settings, "confirm_mode", "github")
    monkeypatch.setattr(settings, "github_repo", "mathilde/stationauto")
    dispatches = []

    def fake_post(url, json=None, headers=None, timeout=None):
        dispatches.append((url, json))
        return httpx.Response(204)
    monkeypatch.setattr("app.web.httpx.post", fake_post)
    fake = FakePBP().install(monkeypatch)
    push = FakePush(monkeypatch)
    yield fake, push, TestClient(web_app), dispatches, (site, worker)
    crypto.set_provider(None)


def connect(web, mode, device_key=None):
    body = {"login": "+33612345678", "password": "bon-mdp", "plate": "AB123CD", "mode": mode,
            "push": {"endpoint": "https://push.example/1", "keys": {"p256dh": "x", "auth": "y"}}, "terms": True}
    if device_key:
        body["device_key"] = device_key
    assert web.post("/api/connect", json=body).status_code == 200


def as_worker(providers):
    crypto.set_provider(providers[1])


@pytest.mark.parametrize("mode", ["auto", "max"])
def test_confirm_goes_through_github_queue(github_env, mode):
    fake, push, web, dispatches, providers = github_env
    k = base64.urlsafe_b64encode(os.urandom(32)).rstrip(b"=").decode() if mode == "max" else None
    connect(web, mode, k)                            # inscription côté site (clé publique seulement)

    as_worker(providers)
    run_tick_once(SUN_9)
    token = push.sent[-1]["token"]

    crypto.set_provider(providers[0])                # retour côté site
    r = web.post("/api/weeks/confirm", json={"token": token, "device_key": k})
    assert r.json() == {"state": "queued"} and fake.payments == []
    assert dispatches[-1][0].endswith("/repos/mathilde/stationauto/actions/workflows/worker.yml/dispatches")
    with SessionLocal() as db:
        p = db.execute(select(PendingConfirm)).scalar_one()
        if mode == "max":
            assert p.sealed_device_key and k.encode() not in p.sealed_device_key
            with pytest.raises(CryptoError):        # le site ne peut pas relire la clé d'appareil
                crypto.open_for_worker(p.sealed_device_key, f"pending:{p.user_id}:2026-12-14")

    as_worker(providers)
    process_pending()                                # GitHub Actions réveillé par le dispatch
    assert len(fake.payments) == 1
    with SessionLocal() as db:
        assert db.execute(select(PendingConfirm)).first() is None
        assert db.execute(select(Week)).scalar_one().state == "done"
    run_tick_once(MON_7)
    assert len(fake.payments) == 1                   # pas de second paiement lundi
