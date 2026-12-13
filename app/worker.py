"""
Worker : SEUL processus autorisé à déchiffrer les jetons.

Deux façons de le faire tourner :
  - serveur toujours allumé : uvicorn app.worker:app (boucle toutes les 5 min + API /internal/pay-now) ;
  - hébergement gratuit     : python -m app.worker tick, lancé par GitHub Actions (voir .github/workflows).
"""
import base64
import hmac
import logging
import threading
import time
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel
from sqlalchemy import select

from . import alert, service
from .config import PARIS, settings
from .crypto import CryptoError, decode_device_key, open_for_worker
from .db import PendingConfirm, SessionLocal, User, beat, init_db, purge_old

log = logging.getLogger("worker")
TICK_SECONDS = 300


def run_tick_once(now: datetime | None = None):
    now = now or datetime.now(PARIS)
    with SessionLocal() as db:
        purge_old(db)
    with SessionLocal() as db:
        ids = db.execute(select(User.id).where(User.status == "active")).scalars().all()
    failed = []
    for uid in ids:
        with SessionLocal() as db:              # une transaction par utilisateur
            user = db.get(User, uid)
            try:
                service.tick(db, user, now)
            except Exception:
                db.rollback()
                failed.append(uid)
                log.exception("tick échoué pour l'utilisateur %s", uid)
    with SessionLocal() as db:
        beat(db, "worker")                      # surveillé par le site (/internal/cron)
        if failed:
            alert.operator(db, "tick_errors", "Erreurs du worker",
                           f"{len(failed)} compte(s) en erreur sur {len(ids)} (n° {', '.join(map(str, failed[:10]))}). "
                           "Détail dans les logs GitHub Actions.")


PENDING_MAX_AGE = timedelta(hours=2)


def process_pending():
    """Traite les clics « Payer » mis en file par le site (mode CONFIRM_MODE=github)."""
    with SessionLocal() as db:
        items = db.execute(select(PendingConfirm).order_by(PendingConfirm.id)).scalars().all()
        ids = [(p.id, p.user_id, p.monday, p.sealed_device_key, service.aware(p.created_at)) for p in items]
    for pid, uid, monday, sealed, created in ids:
        with SessionLocal() as db:
            pending = db.get(PendingConfirm, pid)
            if pending is None:
                continue
            db.delete(pending)                 # retiré de la file avant tout, même en cas d'échec
            db.commit()
            if datetime.now(timezone.utc) - created > PENDING_MAX_AGE:
                continue
            user = db.get(User, uid)
            if not user or user.status == "stopped":
                continue
            key = None
            try:
                if sealed:
                    key = open_for_worker(sealed, f"pending:{uid}:{monday.isoformat()}")
                service.pay_week(db, user, monday, how="confirmed", device_key=key)
            except Exception:
                db.rollback()
                log.exception("confirmation échouée pour l'utilisateur %s", uid)
                alert.operator(db, "confirm_errors", "Erreur sur un clic « Payer »",
                               f"Compte n° {uid}. Détail dans les logs GitHub Actions.")
            finally:
                del key


def _loop(stop: threading.Event):
    while not stop.is_set():
        try:
            process_pending()
            run_tick_once()
        except Exception:
            log.exception("boucle worker")
        stop.wait(TICK_SECONDS)


@asynccontextmanager
async def lifespan(app):
    init_db()
    stop = threading.Event()
    t = threading.Thread(target=_loop, args=(stop,), daemon=True)
    t.start()
    yield
    stop.set()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


class PayNow(BaseModel):
    user_id: int
    monday: date
    device_key: str | None = None


@app.post("/internal/pay-now")
def pay_now(body: PayNow, x_internal_token: str = Header(default="")):
    if not hmac.compare_digest(x_internal_token, settings.internal_token):
        raise HTTPException(403)
    key = None
    if body.device_key:
        try:
            key = decode_device_key(body.device_key)
        except CryptoError as e:
            raise HTTPException(400, str(e))
    with SessionLocal() as db:
        user = db.get(User, body.user_id)
        if not user or user.status == "stopped":
            raise HTTPException(404)
        state = service.pay_week(db, user, body.monday, how="confirmed", device_key=key)
    del key
    return {"state": state}


@app.get("/internal/health")
def health():
    return {"ok": True}


if __name__ == "__main__":
    import sys
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    if sys.argv[1:] == ["tick"]:
        init_db()
        process_pending()
        run_tick_once()
        print("tick terminé")
    else:
        print("usage : python -m app.worker tick")
