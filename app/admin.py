"""Espace d'administration, réservé à l'éditrice.

Accès : /admin, avec le mot de passe ADMIN_PASSWORD (au moins 20 caractères, sinon l'espace n'existe pas).
La session admin dure 8 heures et est distincte de la session utilisateur.
Chaque connexion et chaque action est inscrite dans le journal (événements « admin_… »).
Aucun secret n'est affiché : ni identifiant PayByPhone (jamais stocké en clair), ni jeton, ni carte.
"""
import hmac
import time
from collections import Counter
from datetime import date, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel
from sqlalchemy import func, select

from . import billing, push
from .config import settings
from .db import AuditLog, PushSubscription, SessionLocal, User, Week, audit, last_beat
from .security import RateLimiter

router = APIRouter()
admin_limiter = RateLimiter(max_hits=5, window_s=15 * 60)
SESSION_HOURS = 8
ACTIONS = ("pause", "resume", "beta_on", "beta_off", "cancel_end", "cancel_now", "push_test", "delete")


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def page(request, name, ctx, page_id):
    from .web import page as render          # import tardif : web importe ce module
    return render(request, name, ctx, page_id)


def client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for", "")
    return fwd.split(",")[0].strip() or (request.client.host if request.client else "?")


def enabled() -> bool:
    return len(settings.admin_password or "") >= 20


def is_admin(request: Request) -> bool:
    return enabled() and request.session.get("admin_until", 0) > time.time()


def require_admin(request: Request):
    if not enabled():
        raise HTTPException(404)
    if not is_admin(request):
        raise HTTPException(401, "Session admin expirée")


def _stripe_link(kind: str, ident: str | None) -> str:
    if not ident:
        return ""
    test = "/test" if settings.stripe_secret_key.startswith(("sk_test", "rk_test")) else ""
    return f"https://dashboard.stripe.com{test}/{kind}/{ident}"


# ---------------------------------------------------------------- pages
@router.get("/admin", response_class=HTMLResponse)
def admin_home(request: Request, evenement: str = "", db=Depends(get_db)):
    if not enabled():
        raise HTTPException(404)
    if not is_admin(request):
        return page(request, "admin_login.html", {}, "admin")
    users = db.execute(select(User).order_by(User.created_at.desc())).scalars().all()
    devices = dict(db.execute(select(PushSubscription.user_id, func.count()).group_by(PushSubscription.user_id)).all())
    monday = date.today() - timedelta(days=date.today().weekday())
    weeks = dict(db.execute(select(Week.user_id, Week.state).where(Week.monday == monday)).all())
    q = select(AuditLog).order_by(AuditLog.at.desc()).limit(200)
    if evenement:
        q = q.where(AuditLog.event.like(f"{evenement}%"))
    logs = db.execute(q).scalars().all()
    real = [u for u in users if not u.is_demo]
    stats = {
        "total": len(real), "demo": len(users) - len(real),
        "statut": Counter(u.status for u in real),
        "abonnement": Counter(("bêta offerte" if u.free_access else (u.billing_status or "aucun")) for u in real),
        "semaine": Counter(weeks.get(u.id, "pas encore") for u in real),
    }
    events = [e for (e,) in db.execute(select(AuditLog.event).distinct().order_by(AuditLog.event)).all()]
    return page(request, "admin.html", {
        "users": users, "devices": devices, "weeks": weeks, "logs": logs, "stats": stats,
        "events": events, "evenement": evenement, "monday": monday,
        "worker": last_beat(db, "worker"), "dispatch": last_beat(db, "dispatch"),
        "billing_on": settings.billing_enabled,
    }, "admin")


@router.get("/admin/utilisateur/{uid}", response_class=HTMLResponse)
def admin_user(uid: int, request: Request, db=Depends(get_db)):
    if not enabled():
        raise HTTPException(404)
    if not is_admin(request):
        return page(request, "admin_login.html", {}, "admin")
    user = db.get(User, uid)
    if user is None:
        raise HTTPException(404)
    weeks = db.execute(select(Week).where(Week.user_id == uid).order_by(Week.monday.desc()).limit(30)).scalars().all()
    logs = db.execute(select(AuditLog).where(AuditLog.user_id == uid)
                      .order_by(AuditLog.at.desc()).limit(200)).scalars().all()
    return page(request, "admin_user.html", {
        "u": user, "weeks": weeks, "logs": logs, "billing_on": settings.billing_enabled,
        "stripe_customer": _stripe_link("customers", user.stripe_customer_id),
        "stripe_sub": _stripe_link("subscriptions", user.stripe_subscription_id),
        "devices": [s.endpoint.split("/")[2] for s in user.push_subscriptions],
    }, "admin")


# ---------------------------------------------------------------- API (JSON uniquement : protection CSRF)
class LoginIn(BaseModel):
    password: str


@router.post("/admin/api/login")
def admin_login(body: LoginIn, request: Request, db=Depends(get_db)):
    if not enabled():
        raise HTTPException(404)
    if not admin_limiter.allow(client_ip(request)):
        raise HTTPException(429, "Trop d'essais, réessaie dans 15 minutes")
    if not hmac.compare_digest(body.password.encode(), settings.admin_password.encode()):
        audit(db, None, "admin_login_failed")
        db.commit()
        raise HTTPException(401, "Mot de passe incorrect")
    request.session["admin_until"] = int(time.time()) + SESSION_HOURS * 3600
    audit(db, None, "admin_login")
    db.commit()
    return {"ok": True}


@router.post("/admin/api/logout")
def admin_logout(request: Request):
    request.session.pop("admin_until", None)
    return {"ok": True}


class ActionIn(BaseModel):
    action: str
    until: date | None = None          # pour « pause » : lundi de reprise (facultatif)


@router.post("/admin/api/utilisateur/{uid}")
def admin_action(uid: int, body: ActionIn, request: Request, db=Depends(get_db)):
    require_admin(request)
    user = db.get(User, uid)
    if user is None:
        raise HTTPException(404, "Compte introuvable")
    a = body.action
    if a not in ACTIONS:
        raise HTTPException(400, "Action inconnue")

    if a == "pause":
        if body.until:                         # même règle que la pause côté utilisateur
            if body.until.weekday() != 0 or body.until <= date.today():
                raise HTTPException(400, "Choisis un lundi à venir")
            user.pause_until = body.until
            msg = f"Aucun paiement avant le lundi {body.until:%d/%m/%Y}"
        else:
            user.status = "paused"
            msg = "Compte en pause sans date de fin"
    elif a == "resume":
        user.status, user.pause_until = "active", None
        msg = "Compte réactivé"
    elif a in ("beta_on", "beta_off"):
        user.free_access = a == "beta_on"
        msg = "Accès bêta offert" if user.free_access else "Accès bêta retiré"
    elif a in ("cancel_end", "cancel_now"):
        if not (settings.billing_enabled and user.stripe_subscription_id):
            raise HTTPException(409, "Ce compte n'a pas d'abonnement Stripe")
        try:
            if a == "cancel_end":
                billing._stripe().Subscription.modify(user.stripe_subscription_id, cancel_at_period_end=True)
                user.cancel_at_period_end = True
                msg = "Résiliation programmée en fin de période"
            else:
                billing._stripe().Subscription.cancel(user.stripe_subscription_id)
                user.billing_status = "canceled"
                msg = "Abonnement résilié immédiatement"
        except Exception:
            raise HTTPException(502, "Stripe ne répond pas, réessaie dans quelques minutes")
    elif a == "push_test":
        total = len(user.push_subscriptions)
        n = push.send(db, user, {"kind": "info", "title": "Test", "body": "Message de test du service.",
                                 "url": "/dashboard"}, urgency="high")
        msg = f"Notification envoyée à {n} appareil(s) sur {total}"
    else:  # delete
        try:
            billing.cancel_now(user)
        except Exception:
            raise HTTPException(502, "Impossible de résilier l'abonnement Stripe, rien n'a été supprimé")
        db.delete(user)
        audit(db, uid, "admin_delete")
        db.commit()
        return {"ok": True, "message": "Compte supprimé", "deleted": True}

    audit(db, uid, f"admin_{a}", str(body.until or ""))
    db.commit()
    return {"ok": True, "message": msg}
