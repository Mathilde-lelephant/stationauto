"""
Site public. Il NE PEUT PAS déchiffrer les jetons (en production : kms:Encrypt seulement).
Quand l'utilisateur clique « Payer », il transmet la demande au worker sur le réseau privé.

Le mot de passe PayByPhone ne fait que traverser /api/connect : il sert à obtenir les jetons,
puis la variable est supprimée. Il n'est jamais écrit en base ni dans les logs.
"""
import hmac
import time
import logging
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from starlette.middleware.sessions import SessionMiddleware

from . import alert, billing, pbp, push
from .config import PARIS, settings
from .crypto import CryptoError, decode_device_key, seal, seal_for_worker
from .db import (AuditLog, PendingConfirm, PushSubscription, SessionLocal, User, Week, audit, beat, init_db,
                 last_beat, utcnow)
from .security import connect_limiter, login_hash, make_action_token, read_action_token

log = logging.getLogger("web")
BASE = Path(__file__).parent

@asynccontextmanager
async def lifespan(app):
    init_db()
    yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(SessionMiddleware, secret_key=settings.app_secret, session_cookie="sa_session",
                   max_age=30 * 24 * 3600, same_site="lax",
                   https_only=settings.public_url.startswith("https"))
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
templates = Jinja2Templates(directory=BASE / "templates")


def _paris(dt):
    """Affiche une date en heure de Paris (la base la stocke en UTC, parfois sans fuseau)."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(PARIS)


templates.env.filters["paris"] = _paris
templates.env.globals["op"] = settings


def page(request: Request, name: str, ctx: dict | None = None, page_id: str = ""):
    base = {"logged_in": bool(request.session.get("uid")), "page": page_id,
            "is_admin": request.session.get("admin_until", 0) > time.time()}
    return templates.TemplateResponse(request, name, {**base, **(ctx or {})})


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    # La réponse par défaut de FastAPI recopie les valeurs reçues (dont le mot de passe) : on la remplace
    fields = sorted({str(e["loc"][-1]) for e in exc.errors()})
    return JSONResponse({"detail": f"Champs invalides : {', '.join(fields)}"}, status_code=422)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    # Les requêtes JSON exigent un Content-Type JSON : un formulaire d'un autre site ne peut pas
    # en envoyer sans pré-vol CORS (refusé) → protection CSRF avec le cookie SameSite=Lax.
    if request.method == "POST" and request.url.path.startswith(("/api/", "/admin/api/")):
        if not request.headers.get("content-type", "").startswith("application/json"):
            return JSONResponse({"error": "Content-Type JSON requis"}, status_code=415)
    resp = await call_next(request)
    resp.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    if request.url.path.startswith("/admin"):
        resp.headers["X-Robots-Tag"] = "noindex, nofollow"
        resp.headers["Cache-Control"] = "no-store"
    if settings.public_url.startswith("https"):
        resp.headers["Strict-Transport-Security"] = "max-age=63072000; includeSubDomains"
    return resp


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def current_user(request: Request, db=Depends(get_db)) -> User:
    uid = request.session.get("uid")
    user = db.get(User, uid) if uid else None
    if not user:
        raise HTTPException(401, "Session expirée, reconnecte-toi")
    return user


def client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for", "")
    return fwd.split(",")[0].strip() or (request.client.host if request.client else "?")


# ---------------------------------------------------------------- pages
@app.get("/", response_class=HTMLResponse)
def home(request: Request, reconnect: int = 0):
    if request.session.get("uid") and not reconnect:
        return RedirectResponse("/dashboard")
    return page(request, "index.html", {"vapid": settings.vapid_public_key}, "home")


@app.get("/dashboard", response_class=HTMLResponse)
def dashboard(request: Request, db=Depends(get_db)):
    uid = request.session.get("uid")
    user = db.get(User, uid) if uid else None
    if not user:
        request.session.clear()
        return RedirectResponse("/")
    weeks = db.execute(select(Week).where(Week.user_id == user.id).order_by(Week.monday.desc()).limit(10)).scalars().all()
    today = datetime.now(PARIS).date()
    next_monday = today + timedelta(days=(7 - today.weekday()) % 7)   # lundi = aujourd'hui
    current = next((w for w in weeks if w.monday == next_monday), None)
    return page(request, "dashboard.html", {
        "u": user, "weeks": weeks, "vapid": settings.vapid_public_key,
        "devices": len(user.push_subscriptions), "current_week": current, "next_monday": next_monday,
        "ask_hour": settings.ask_hour, "pay_hour": settings.pay_hour,
        "week_count": db.scalar(select(func.count()).select_from(Week).where(Week.user_id == user.id)),
        "audit_count": db.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.user_id == user.id)),
        "billing_on": settings.billing_enabled, "serving": billing.is_serving(user),
        "trial_ok": settings.billing_enabled and billing.trial_available(db, user),
        "billing_msg": request.query_params.get("abonnement", ""),
        # Répondre depuis la page (indispensable sur iPhone, où les notifications n'ont pas de boutons)
        "week_token": make_action_token(user.id, next_monday.isoformat())
        if current and current.state in ("asked", "reminded") else "",
    }, "dashboard")


@app.get("/pause", response_class=HTMLResponse)
def pause_page(request: Request):
    # Le jeton d'action est dans le fragment (#...), jamais envoyé au serveur ni écrit dans les logs
    return page(request, "pause.html")


@app.get("/fonctionnement", response_class=HTMLResponse)
def how_it_works(request: Request):
    return page(request, "fonctionnement.html", {"ask_hour": settings.ask_hour, "pay_hour": settings.pay_hour},
                "fonctionnement")


@app.get("/cgu", response_class=HTMLResponse)
def terms(request: Request):
    return page(request, "cgu.html", {"pay_hour": settings.pay_hour, "ask_hour": settings.ask_hour}, "cgu")


@app.get("/confidentialite", response_class=HTMLResponse)
def privacy(request: Request):
    return page(request, "confidentialite.html", {}, "confidentialite")


@app.get("/mentions-legales", response_class=HTMLResponse)
def legal(request: Request):
    return page(request, "mentions.html", {}, "mentions")


@app.get("/sw.js")
def service_worker():
    return FileResponse(BASE / "static" / "sw.js", media_type="application/javascript",
                        headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"})


@app.get("/manifest.webmanifest")
def manifest():
    return FileResponse(BASE / "static" / "manifest.webmanifest", media_type="application/manifest+json")


# ---------------------------------------------------------------- connexion
class PushSub(BaseModel):
    endpoint: str
    keys: dict


class ConnectIn(BaseModel):
    login: str = Field(min_length=3, max_length=100)
    password: str = Field(min_length=1, max_length=200)
    plate: str = Field(min_length=2, max_length=20)
    mode: str = Field(pattern="^(auto|max)$")
    device_key: str | None = None
    push: PushSub | None = None
    terms: bool = False

    def __repr__(self):  # évite toute fuite du mot de passe dans un log d'erreur
        return f"ConnectIn(mode={self.mode})"

    __str__ = __repr__


def _save_push(db, user: User, sub: PushSub | None):
    if not sub:
        return
    existing = db.execute(select(PushSubscription).where(PushSubscription.endpoint == sub.endpoint)).scalar_one_or_none()
    if existing:
        existing.user_id, existing.keys = user.id, sub.keys
    else:
        db.add(PushSubscription(user_id=user.id, endpoint=sub.endpoint, keys=sub.keys))


@app.post("/api/connect")
def connect(body: ConnectIn, request: Request, db=Depends(get_db)):
    if not connect_limiter.allow(client_ip(request)):
        raise HTTPException(429, "Trop de tentatives, réessaie dans 15 minutes")
    if not body.terms:
        raise HTTPException(400, "Accepte les conditions d'utilisation pour continuer")

    device_key = None
    if body.mode == "max":
        if not body.device_key:
            raise HTTPException(400, "Mode sécurité maximale : clé d'appareil manquante")
        try:
            device_key = decode_device_key(body.device_key)
        except CryptoError as e:
            raise HTTPException(400, str(e))

    if settings.demo_password and body.login.strip().lower() == "demo":
        return _connect_demo(body, request, db, device_key)

    step = "connexion"
    try:
        lh = login_hash(body.login)
        try:
            tokens = pbp.login_with_password(body.login.strip(), body.password)
        except pbp.PbpError as e:
            raise HTTPException(400, str(e))
        finally:
            body.password = ""                         # le mot de passe n'est plus nécessaire

        step = "détection du véhicule, du tarif et de la carte"
        try:
            setup = pbp.discover(pbp.Client(tokens), body.plate)
        except pbp.PbpError as e:
            raise HTTPException(400, str(e))

        step = "enregistrement du compte"
        sealed = seal(tokens.refresh_token, lh, device_key)
        del tokens, device_key

        user = db.execute(select(User).where(User.login_hash == lh)).scalar_one_or_none()
        if user is None:
            user = User(login_hash=lh)
            db.add(user)
        user.mode, user.status, user.last_error = body.mode, "active", ""
        user.free_access = billing.is_free_login(body.login)      # bêta : liste FREE_ACCOUNTS
        user.terms_version, user.terms_accepted_at = settings.terms_version, utcnow()
        user.plate, user.location_id = setup.plate, setup.location_id
        user.rate_policy_id, user.rate_name = setup.rate_policy_id, setup.rate_name[:100]
        user.payment_account_id, user.card_label = setup.payment_account_id, setup.card_label[:40]
        user.other_locations = setup.other_locations
        user.token_ciphertext, user.wrapped_dek, user.device_layer = sealed.ciphertext, sealed.wrapped_dek, sealed.device_layer
        db.flush()
        if body.mode == "max":
            # La clé d'appareil a changé : les autres appareils ne pourraient plus confirmer
            for s in list(user.push_subscriptions):
                db.delete(s)
            db.flush()
        _save_push(db, user, body.push)
        audit(db, user.id, "connect", f"mode={body.mode}")
        db.commit()

    except HTTPException:
        raise
    except Exception as e:                    # erreur imprévue : jamais de 500 muet
        db.rollback()
        log.exception("connexion échouée à l'étape « %s »", step)
        audit(db, None, "connect_error", f"{step} : {type(e).__name__}")
        db.commit()
        alert.operator(db, "connect_error", "Connexion d'un utilisateur en échec",
                       f"Étape « {step} » : {type(e).__name__}. Détail dans les logs Render.",
                       every=timedelta(minutes=30))
        raise HTTPException(502, "La connexion à PayByPhone a échoué de façon inattendue. "
                                 "L'éditrice du service est prévenue ; réessaie un peu plus tard.")

    request.session.clear()
    request.session["uid"] = user.id
    return {"ok": True, "plate": setup.plate, "zone": setup.location_id, "rate": setup.rate_name,
            "card": setup.card_label}


def _connect_demo(body: ConnectIn, request: Request, db, device_key):
    """Compte fictif pour tester l'abonnement et les notifications sans compte PayByPhone."""
    if not hmac.compare_digest(body.password.encode(), settings.demo_password.encode()):
        body.password = ""
        raise HTTPException(400, "Mot de passe de démonstration incorrect")
    body.password = ""
    plate = pbp.normalize_plate(body.plate)
    lh = login_hash(f"demo:{plate}")              # une plaque différente = un nouveau compte démo
    sealed = seal("demo", lh, device_key)
    user = db.execute(select(User).where(User.login_hash == lh)).scalar_one_or_none()
    if user is None:
        user = User(login_hash=lh)
        db.add(user)
    user.is_demo, user.mode, user.status, user.last_error = True, body.mode, "active", ""
    user.terms_version, user.terms_accepted_at = settings.terms_version, utcnow()
    user.plate = plate
    for k, v in pbp.DEMO_SETUP.items():
        setattr(user, k, v)
    user.other_locations = [{"location_id": "75007", "rate_policy_id": 0, "rate_name": "Résident (démo)"}]
    user.token_ciphertext, user.wrapped_dek, user.device_layer = sealed.ciphertext, sealed.wrapped_dek, sealed.device_layer
    db.flush()
    _save_push(db, user, body.push)
    audit(db, user.id, "connect_demo", f"mode={body.mode}")
    db.commit()
    request.session.clear()
    request.session["uid"] = user.id
    return {"ok": True, "plate": plate, "zone": "75007", "rate": "Résident (démo)", "card": user.card_label}


@app.post("/api/logout")
def logout(request: Request):
    request.session.clear()
    return {"ok": True}


# ---------------------------------------------------------------- réglages (session)
@app.post("/api/push/subscribe")
def subscribe(sub: PushSub, user: User = Depends(current_user), db=Depends(get_db)):
    if user.mode == "max":
        raise HTTPException(400, "En mode sécurité maximale, seul l'appareil qui détient la clé reçoit "
                                 "les notifications. Reconnecte-toi depuis cet appareil pour le changer.")
    _save_push(db, user, sub)
    db.commit()
    return {"ok": True}


@app.post("/api/push/test")
def push_test(user: User = Depends(current_user), db=Depends(get_db)):
    total = len(user.push_subscriptions)
    n = push.send(db, user, {"kind": "info", "title": "Test", "body": "Les notifications fonctionnent ✅",
                             "url": "/dashboard"}, urgency="high")
    db.commit()
    return {"sent": n, "total": total}


class ZoneIn(BaseModel):
    location_id: str


@app.post("/api/settings/zone")
def set_zone(body: ZoneIn, user: User = Depends(current_user), db=Depends(get_db)):
    match = next((z for z in user.other_locations if z["location_id"] == body.location_id), None)
    if not match:
        raise HTTPException(400, "Zone inconnue pour ce véhicule")
    user.location_id, user.rate_policy_id, user.rate_name = match["location_id"], match["rate_policy_id"], match["rate_name"]
    audit(db, user.id, "zone_changed", body.location_id)
    db.commit()
    return {"ok": True}


class PauseIn(BaseModel):
    resume: date | None = None     # un lundi ; None = pause sans fin


@app.post("/api/pause")
def pause(body: PauseIn, user: User = Depends(current_user), db=Depends(get_db)):
    if body.resume is None:
        user.status = "paused"
    else:
        if body.resume.weekday() != 0 or body.resume <= date.today():
            raise HTTPException(400, "Choisis un lundi à venir")
        user.pause_until = body.resume
    audit(db, user.id, "pause", str(body.resume))
    db.commit()
    return {"ok": True}


@app.post("/api/resume")
def resume(user: User = Depends(current_user), db=Depends(get_db)):
    if user.status == "paused":
        user.status = "active"
    user.pause_until = None
    db.commit()
    return {"ok": True}


@app.post("/api/billing/checkout")
def billing_checkout(user: User = Depends(current_user), db=Depends(get_db)):
    if not settings.billing_enabled:
        raise HTTPException(404)
    if user.billing_status in billing.SERVING:
        raise HTTPException(409, "Ton abonnement est déjà actif")
    try:
        return {"url": billing.checkout_url(db, user)}
    except Exception:
        log.exception("checkout Stripe")
        raise HTTPException(502, "Le paiement en ligne est indisponible, réessaie dans quelques minutes")


@app.post("/api/billing/portal")
def billing_portal(user: User = Depends(current_user)):
    if not settings.billing_enabled or not user.stripe_customer_id:
        raise HTTPException(404, "Aucun abonnement")
    try:
        return {"url": billing.portal_url(user)}
    except Exception:
        log.exception("portail Stripe")
        raise HTTPException(502, "Le portail d'abonnement est indisponible, réessaie dans quelques minutes")


@app.post("/stripe/webhook")
async def stripe_webhook(request: Request, db=Depends(get_db)):
    import stripe
    payload = await request.body()
    try:
        event = stripe.Webhook.construct_event(payload, request.headers.get("stripe-signature", ""),
                                               settings.stripe_webhook_secret)
    except Exception:
        raise HTTPException(400, "Signature invalide")
    billing.handle_event(db, event.to_dict() if hasattr(event, "to_dict") else event)
    return {"ok": True}


@app.get("/api/account/export")
def export_data(user: User = Depends(current_user), db=Depends(get_db)):
    """Droit d'accès et de portabilité : tout ce qui est conservé sur l'utilisateur, en JSON."""
    iso = lambda d: d.isoformat() if d else None  # noqa: E731
    weeks = db.execute(select(Week).where(Week.user_id == user.id).order_by(Week.monday)).scalars().all()
    events = db.execute(select(AuditLog).where(AuditLog.user_id == user.id).order_by(AuditLog.at)).scalars().all()
    data = {
        "exporte_le": utcnow().isoformat(),
        "compte": {
            "empreinte_identifiant": user.login_hash, "mode": user.mode, "statut": user.status,
            "plaque": user.plate, "zone": user.location_id, "tarif": user.rate_name,
            "identifiant_tarif": user.rate_policy_id, "carte": user.card_label,
            "identifiant_moyen_paiement": user.payment_account_id, "zones_disponibles": user.other_locations,
            "pause_jusqu_au": iso(user.pause_until), "derniere_erreur": user.last_error,
            "cgu_version": user.terms_version, "cgu_acceptees_le": iso(user.terms_accepted_at),
            "inscrit_le": iso(user.created_at),
            "abonnement": {"statut": user.billing_status, "client_stripe": user.stripe_customer_id or None,
                           "abonnement_stripe": user.stripe_subscription_id or None,
                           "fin_essai": iso(user.trial_end), "fin_periode": iso(user.period_end),
                           "resiliation_en_fin_de_periode": user.cancel_at_period_end},
            "jeton_de_connexion": f"chiffré, {len(user.token_ciphertext)} octets, non exportable en clair",
        },
        "appareils": [{"service": s.endpoint.split("/")[2], "ajoute_le": iso(s.created_at)} for s in user.push_subscriptions],
        "semaines": [{"lundi": iso(w.monday), "etat": w.state, "paiement": w.how or None, "paye_le": iso(w.paid_at),
                      "ticket_debut": iso(w.ticket_start), "ticket_fin": iso(w.ticket_end)} for w in weeks],
        "journal": [{"le": iso(e.at), "evenement": e.event, "detail": e.detail} for e in events],
    }
    return JSONResponse(data, headers={"Content-Disposition": 'attachment; filename="mes-donnees-stationnement.json"'})


@app.post("/api/account/delete")
def delete_account(request: Request, user: User = Depends(current_user), db=Depends(get_db)):
    uid = user.id
    try:
        billing.cancel_now(user)               # aucun prélèvement après la suppression
    except Exception:
        raise HTTPException(502, "Impossible de résilier l'abonnement pour l'instant : réessaie dans quelques minutes")
    db.delete(user)                       # jetons chiffrés, abonnements push et historique supprimés
    audit(db, uid, "account_deleted")
    db.commit()
    request.session.clear()
    return {"ok": True}


# ---------------------------------------------------------------- actions des notifications (sans session)
class ConfirmIn(BaseModel):
    token: str
    device_key: str | None = None


@app.post("/api/weeks/confirm")
def confirm(body: ConfirmIn, db=Depends(get_db)):
    try:
        uid, monday = read_action_token(body.token)
    except ValueError as e:
        raise HTTPException(400, str(e))
    user = db.get(User, uid)
    if not user:
        raise HTTPException(404)
    if user.mode == "max" and not body.device_key:
        raise HTTPException(400, "Clé d'appareil absente : confirme depuis l'appareil enregistré")
    if settings.confirm_mode == "github":
        return _queue_confirm(db, user, monday, body.device_key)
    try:
        r = httpx.post(f"{settings.worker_url}/internal/pay-now",
                       json={"user_id": uid, "monday": monday, "device_key": body.device_key},
                       headers={"X-Internal-Token": settings.internal_token}, timeout=90)
    except httpx.HTTPError:
        raise HTTPException(503, "Service de paiement indisponible, paie dans l'app PayByPhone")
    if r.status_code != 200:
        raise HTTPException(502, "Le paiement n'a pas pu être lancé, paie dans l'app PayByPhone")
    return r.json()


def _queue_confirm(db, user: User, monday: str, device_key_b64: str | None):
    """Hébergement gratuit : le worker n'est pas joignable en direct. On met la demande en file
    (clé d'appareil scellée pour le worker) et on réveille le workflow GitHub Actions."""
    sealed = None
    if device_key_b64:
        try:
            raw = decode_device_key(device_key_b64)
        except CryptoError as e:
            raise HTTPException(400, str(e))
        sealed = seal_for_worker(raw, f"pending:{user.id}:{monday}")
        del raw
    db.add(PendingConfirm(user_id=user.id, monday=date.fromisoformat(monday), sealed_device_key=sealed))
    audit(db, user.id, "confirm_queued", monday)
    db.commit()
    _dispatch_worker()                   # en cas d'échec, le passage planifié suivant traitera la file
    return {"state": "queued"}


def _dispatch_worker() -> bool:
    """Lance le workflow GitHub Actions du worker."""
    try:
        r = httpx.post(
            f"https://api.github.com/repos/{settings.github_repo}/actions/workflows/{settings.github_workflow}/dispatches",
            headers={"Authorization": f"Bearer {settings.github_token}", "Accept": "application/vnd.github+json",
                     "X-GitHub-Api-Version": "2022-11-28"},
            json={"ref": settings.github_ref}, timeout=15)
        if r.status_code != 204:
            log.warning("déclenchement GitHub refusé : %s", r.status_code)
        return r.status_code == 204
    except httpx.HTTPError:
        log.warning("déclenchement GitHub impossible")
        return False


def _cron_interval(now: datetime) -> timedelta | None:
    """Écart minimal entre deux lancements selon le moment (heure de Paris), None = rien à faire."""
    h = now.hour
    if now.weekday() == 6 and settings.ask_hour <= h < 21:
        return timedelta(minutes=25)                     # dimanche : question
    if now.weekday() == 0 and settings.pay_hour <= h < 18:
        return timedelta(minutes=8)                      # lundi : paiement par défaut / rappels (rattrapage toute la journée)
    if h == 4:
        return timedelta(minutes=50)                     # chaque nuit : rotation des jetons
    return None


@app.api_route("/internal/cron", methods=["GET", "POST", "HEAD"])
def cron(cle: str = "", db=Depends(get_db)):
    """Second déclencheur du worker, appelé toutes les 10 min par un service externe
    (cron-job.org), car les horaires de GitHub Actions ne sont pas garantis.
    Le worker vérifie lui-même l'heure : un lancement en trop ne paie jamais deux fois."""
    if not settings.cron_token or not hmac.compare_digest(cle.encode(), settings.cron_token.encode()):
        return Response(status_code=404)
    now = datetime.now(PARIS)
    _watchdog(db, now)
    interval = _cron_interval(now)
    if db.execute(select(PendingConfirm.id).limit(1)).first():
        interval = timedelta(0)                          # des clics « Payer » attendent
    if interval is None:
        return _cron_reply("rien à faire maintenant")
    last = last_beat(db, "dispatch")
    if last and now - last < interval:
        return _cron_reply("lancé récemment")
    ok = _dispatch_worker()
    if ok:
        beat(db, "dispatch", now.astimezone(timezone.utc))
    else:
        alert.operator(db, "dispatch_failed", "Le site ne peut pas lancer le worker",
                       "GitHub refuse le lancement : vérifie GITHUB_DISPATCH_TOKEN (expiré ?) sur Render.")
    return _cron_reply("lancé" if ok else "échec du lancement")


def _cron_reply(state: str) -> Response:
    """Réponse sans corps : cron-job.org refuse les réponses trop longues. L'état est dans un en-tête."""
    return Response(status_code=204, headers={"X-Cron": state.replace("é", "e").replace("à", "a")})


WORKER_LATE = timedelta(minutes=15)


def _watchdog(db, now: datetime):
    """Alerte l'éditrice si le worker n'a pas tourné après un lancement, ou plus d'un jour."""
    worker, dispatch = last_beat(db, "worker"), last_beat(db, "dispatch")
    if dispatch and now - dispatch > WORKER_LATE and (worker is None or worker < dispatch):
        alert.operator(db, "worker_late", "Le worker n'a pas tourné",
                       f"Lancé le {dispatch.astimezone(PARIS):%d/%m à %H:%M}, aucun passage depuis. "
                       "Regarde l'onglet Actions sur GitHub.")
    elif worker and now - worker > timedelta(hours=26):
        alert.operator(db, "worker_stale", "Le worker ne tourne plus",
                       f"Dernier passage le {worker.astimezone(PARIS):%d/%m à %H:%M}. "
                       "Vérifie cron-job.org et l'onglet Actions sur GitHub.", every=timedelta(hours=12))


class SkipIn(BaseModel):
    token: str
    resume: date


@app.post("/api/weeks/skip")
def skip(body: SkipIn, db=Depends(get_db)):
    try:
        uid, monday_s = read_action_token(body.token)
    except ValueError as e:
        raise HTTPException(400, str(e))
    monday = date.fromisoformat(monday_s)
    if body.resume.weekday() != 0 or body.resume <= monday:
        raise HTTPException(400, "Choisis un lundi après la semaine sautée")
    user = db.get(User, uid)
    if not user:
        raise HTTPException(404)
    week = db.execute(select(Week).where(Week.user_id == uid, Week.monday == monday)).scalar_one_or_none()
    if week and week.state in ("done", "paying"):
        raise HTTPException(409, "Cette semaine est déjà payée")
    if week is None:
        db.add(Week(user_id=uid, monday=monday, state="skipped"))
    else:
        week.state = "skipped"
    user.pause_until = body.resume
    audit(db, uid, "week_skipped", f"{monday} -> {body.resume}")
    db.commit()
    return {"ok": True, "resume": body.resume.isoformat()}


class TokenIn(BaseModel):
    token: str


@app.post("/api/weeks/info")
def week_info(body: TokenIn, db=Depends(get_db)):
    try:
        uid, monday = read_action_token(body.token)
    except ValueError as e:
        raise HTTPException(400, str(e))
    user = db.get(User, uid)
    if not user:
        raise HTTPException(404)
    m = date.fromisoformat(monday)
    return {"monday": monday, "plate": user.plate,
            "options": [(m + timedelta(weeks=i)).isoformat() for i in range(1, 13)]}


# ---------------------------------------------------------------- espace d'administration (après tout le reste)
from .admin import router as admin_router  # noqa: E402

app.include_router(admin_router)
