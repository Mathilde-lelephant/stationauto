"""
Logique métier, exécutée UNIQUEMENT par le worker (seul processus autorisé à déchiffrer).

Rythme hebdomadaire (heure de Paris) :
  - Dimanche à partir de ASK_HOUR : question « Payer la semaine ? » (Payer / Non, pause).
      · mode auto : on vérifie d'abord qu'aucun ticket ne couvre déjà la semaine.
  - « Payer » : paiement immédiat (un paiement du dimanche vaut pour le lundi à Paris).
  - Lundi à partir de PAY_HOUR :
      · mode auto : sans réponse → paiement par défaut ;
      · mode max  : sans réponse → rien n'est payé (le serveur ne le peut pas) → alerte URGENT.
  - Une semaine est couverte si un ticket va au moins jusqu'au samedi 20h.
"""
import logging
import time
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select

from . import alert, billing, pbp, push
from .config import PARIS, settings
from .crypto import CryptoError, Sealed, seal, unseal
from .db import User, Week, audit, utcnow
from .security import make_action_token

log = logging.getLogger("service")

COVERED_UNTIL = timedelta(days=5, hours=20)   # lundi 00h + 5 j 20 h = samedi 20h
JOURS = ["lun.", "mar.", "mer.", "jeu.", "ven.", "sam.", "dim."]


def aware(dt: datetime | None) -> datetime | None:
    """Certaines bases (SQLite) renvoient des dates sans fuseau : on les considère en UTC."""
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def fr(dt: datetime) -> str:
    return f"{JOURS[dt.weekday()]} {dt:%d/%m} à {dt:%H}h{dt:%M}"


def monday_dt(d: date) -> datetime:
    return datetime(d.year, d.month, d.day, tzinfo=PARIS)


def target_monday(now: datetime) -> date | None:
    if now.weekday() == 6:
        return now.date() + timedelta(days=1)
    if now.weekday() == 0:
        return now.date()
    return None


# ---------------------------------------------------------------- notifications
def notify_question(db, user: User, monday: date):
    m = monday_dt(monday)
    default = (f"Sans réponse, je paie lundi à {settings.pay_hour}h00." if user.mode == "auto"
               else "Mode sécurité maximale : rien ne sera payé sans ta confirmation.")
    push.send(db, user, {
        "kind": "ask",
        "title": "Stationnement résident",
        "body": f"Payer la semaine du lundi {m:%d/%m} ({user.plate}) ?\n{default}",
        "token": make_action_token(user.id, monday.isoformat()),
        "mode": user.mode,
    }, urgency="high")


def notify_urgent(db, user: User, detail: str):
    push.send(db, user, {
        "kind": "urgent",
        "title": "URGENT : PAIE LE STATIONNEMENT À LA MAIN",
        "body": f"{detail}\nOuvre PayByPhone et paie maintenant pour éviter l'amende.",
        "url": "https://m.paybyphone.com/",
    }, urgency="high")


def notify_info(db, user: User, title: str, body: str):
    push.send(db, user, {"kind": "info", "title": title, "body": body, "url": "/dashboard"})


# ---------------------------------------------------------------- jetons
def open_session(db, user: User, device_key: bytes | None = None) -> pbp.Client:
    """Déchiffre le refresh token, l'échange contre un nouveau (rotation), re-chiffre et sauvegarde.
    Le jeton en clair n'existe qu'en mémoire, le temps de cet appel."""
    if user.is_demo:
        user.token_refreshed_at = utcnow()
        db.commit()
        return pbp.DemoClient(user)
    sealed = Sealed(user.token_ciphertext, user.wrapped_dek, user.device_layer)
    refresh_token = unseal(sealed, user.login_hash, device_key)
    audit(db, user.id, "token_decrypt", "device" if device_key else "server")
    try:
        tokens = pbp.refresh(refresh_token)
    except pbp.AuthError:
        user.status = "reconnect"
        user.last_error = "Connexion PayByPhone expirée : reconnecte-toi sur le site."
        db.commit()
        notify_urgent(db, user, "Ta connexion PayByPhone a expiré, le paiement automatique est suspendu. "
                                "Reconnecte-toi sur le site.")
        db.commit()
        raise
    finally:
        del refresh_token
    new = seal(tokens.refresh_token, user.login_hash, device_key if user.device_layer else None)
    user.token_ciphertext, user.wrapped_dek = new.ciphertext, new.wrapped_dek
    user.token_refreshed_at = utcnow()
    db.commit()
    return pbp.Client(tokens)


def covers_week(end: datetime | None, monday: date) -> bool:
    return end is not None and end >= monday_dt(monday) + COVERED_UNTIL


# ---------------------------------------------------------------- paiement
def _lock_week(db, user: User, monday: date) -> Week:
    stmt = select(Week).where(Week.user_id == user.id, Week.monday == monday).with_for_update()
    week = db.execute(stmt).scalar_one_or_none()
    if week is None:
        week = Week(user_id=user.id, monday=monday, state="asked")
        db.add(week)
        db.flush()
    return week


def _alert_pay(db, user: User, what: str):
    """Prévient aussi l'éditrice (sans donnée personnelle), pour qu'elle puisse aider l'utilisateur."""
    alert.operator(db, f"pay:{user.id}", "Paiement d'un ticket en échec",
                   f"Compte n° {user.id}{' (démo)' if user.is_demo else ''} : {what}.", every=timedelta(hours=12))


def pay_week(db, user: User, monday: date, how: str, device_key: bytes | None = None) -> str:
    """Paie la semaine si elle ne l'est pas déjà. Retourne l'état final de la semaine."""
    week = _lock_week(db, user, monday)
    if week.state in ("done", "covered", "paying", "failed"):
        db.commit()
        return week.state
    if not billing.is_serving(user):
        db.commit()
        return "no_subscription"
    if user.device_layer and not user.is_demo:
        if device_key is None:
            db.commit()
            return "needs_device"
        try:                                   # mauvaise clé : on refuse sans bloquer la semaine
            unseal(Sealed(user.token_ciphertext, user.wrapped_dek, True), user.login_hash, device_key)
        except CryptoError:
            db.commit()
            return "bad_key"
    week.state = "paying"                      # verrou anti double paiement
    week.paid_at = utcnow()                    # début de la tentative (surveillé par tick)
    db.commit()

    try:
        client = open_session(db, user, device_key)
        if covers_week(pbp.current_expiry(client, user.plate), monday):
            week.state = "covered"
            db.commit()
            notify_info(db, user, "Stationnement déjà payé", "Un ticket couvre déjà cette semaine, rien n'a été payé.")
            db.commit()
            return week.state
        result = client.pay(durationQuantity=settings.resident_duration,
                            durationTimeUnit=settings.resident_unit,
                            licensePlate=user.plate, locationId=user.location_id,
                            ratePolicyId=user.rate_policy_id, paymentAccountId=user.payment_account_id)
        audit(db, user.id, "pay_submitted", f"week={monday} session={result.get('parkingSessionId')}")
        time.sleep(5)
        s = pbp.latest_session(client, user.plate)
    except Exception as e:                     # toute erreur, même imprévue, doit alerter
        # Après un échec on ne retente JAMAIS automatiquement : risque de double débit.
        db.rollback()
        week.state = "failed"
        user.last_error = (str(e) if isinstance(e, (pbp.PbpError, CryptoError)) else "Erreur inattendue")[:300]
        audit(db, user.id, "pay_failed", type(e).__name__)
        db.commit()
        _alert_pay(db, user, f"échec ({type(e).__name__})")
        if not isinstance(e, pbp.AuthError):   # l'expiration a déjà été notifiée par open_session
            notify_urgent(db, user, "Le paiement automatique a échoué. "
                                    "Vérifie d'abord dans l'app si tu as été débité(e).")
            db.commit()
        return week.state

    if not s or not covers_week(s["end"], monday):
        week.state = "failed"
        audit(db, user.id, "pay_unconfirmed", f"week={monday}")
        db.commit()
        _alert_pay(db, user, "ticket introuvable après paiement")
        notify_urgent(db, user, "Le paiement n'a pas pu être confirmé. Vérifie dans l'app si un ticket a été pris.")
        db.commit()
        return week.state

    week.state, week.how, week.paid_at = "done", how, utcnow()
    week.ticket_start, week.ticket_end = s["start"], s["end"]
    user.last_error = ""
    audit(db, user.id, "pay_done", f"week={monday} how={how}")
    db.commit()
    why = "confirmé" if how == "confirmed" else "sans réponse, paiement par défaut"
    demo = " Démo : aucun ticket réel n'a été acheté." if user.is_demo else ""
    notify_info(db, user, "Stationnement payé", f"Ticket valable jusqu'au {fr(s['end'])} ({why}).{demo}")
    db.commit()
    return week.state


# ---------------------------------------------------------------- passage périodique
PAYING_TIMEOUT = timedelta(minutes=20)


def tick(db, user: User, now: datetime):
    """Appelée toutes les 5 minutes pour chaque utilisateur actif."""
    if user.status != "active":
        return
    monday = target_monday(now)

    # Maintien de la connexion (mode auto) : une rotation par jour évite l'expiration du refresh token
    if user.mode == "auto" and (user.token_refreshed_at is None or
                                now - aware(user.token_refreshed_at) > timedelta(hours=20)):
        try:
            open_session(db, user)
        except pbp.AuthError:
            return
        except (pbp.PbpError, CryptoError) as e:
            log.warning("rafraîchissement échoué pour %s : %s", user.id, type(e).__name__)

    if monday is None:
        return
    if user.pause_until and monday < user.pause_until:
        return

    week = db.execute(select(Week).where(Week.user_id == user.id, Week.monday == monday)).scalar_one_or_none()
    if week and week.state == "paying" and (week.paid_at is None or
                                            now - aware(week.paid_at) > PAYING_TIMEOUT):
        # Paiement interrompu (worker arrêté en plein milieu…) : on ne sait pas s'il a abouti
        week.state = "failed"
        audit(db, user.id, "pay_interrupted", f"week={monday}")
        db.commit()
        _alert_pay(db, user, "paiement interrompu")
        notify_urgent(db, user, "Le paiement a été interrompu. Vérifie dans l'app PayByPhone si un ticket "
                                "a été pris, sinon paie manuellement.")
        db.commit()
        return
    if week and week.state in ("done", "covered", "skipped", "paying", "failed", "no_sub"):
        return

    # Abonnement inactif : aucune question, aucun paiement, et l'utilisateur est prévenu une fois
    if not billing.is_serving(user):
        if now.weekday() == 6 and now.hour >= settings.ask_hour and week is None:
            db.add(Week(user_id=user.id, monday=monday, state="no_sub", asked_at=utcnow()))
            db.commit()
            notify_urgent(db, user, "Ton abonnement n'est pas actif : aucun ticket ne sera payé cette semaine. "
                                    "Active-le depuis ton espace ou paie dans l'app PayByPhone.")
            db.commit()
        return

    if now.weekday() == 6:                              # ---- dimanche : question
        if now.hour < settings.ask_hour or week is not None:
            return
        if user.mode == "auto":
            try:
                client = open_session(db, user)
                if covers_week(pbp.current_expiry(client, user.plate), monday):
                    db.add(Week(user_id=user.id, monday=monday, state="covered"))
                    db.commit()
                    return
            except pbp.AuthError:
                return
            except (pbp.PbpError, CryptoError):
                pass                                    # on pose quand même la question
        db.add(Week(user_id=user.id, monday=monday, state="asked", asked_at=utcnow()))
        db.commit()
        notify_question(db, user, monday)
        db.commit()
        return

    # ---- lundi
    if now.hour < settings.pay_hour:
        return
    if user.mode == "auto":
        pay_week(db, user, monday, how="default")
        return
    # mode max : le serveur ne peut pas payer seul
    if week is None:
        db.add(Week(user_id=user.id, monday=monday, state="reminded", asked_at=utcnow()))
        db.commit()
        notify_question(db, user, monday)
        notify_urgent(db, user, "Aucun ticket n'a été payé pour cette semaine (mode sécurité maximale). "
                                "Appuie sur « Payer » dans la notification ou paie dans l'app.")
        db.commit()
    elif week.state == "asked":
        week.state = "reminded"
        db.commit()
        notify_urgent(db, user, "Tu n'as pas confirmé : aucun ticket n'a été payé pour cette semaine. "
                                "Appuie sur « Payer » dans la notification précédente ou paie dans l'app.")
        db.commit()
