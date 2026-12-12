"""Notifications Web Push (PWA). Fonctionne sur Android, ordinateur, et iOS ≥ 16.4 si l'app est
ajoutée à l'écran d'accueil."""
import json
import logging

from pywebpush import WebPushException, webpush

from .config import settings
from .db import PushSubscription

log = logging.getLogger("push")


def _subject() -> str:
    """Le « sub » VAPID doit commencer par mailto: ou https:// (sinon refus de signature)."""
    s = (settings.vapid_subject or "").strip()
    if s.startswith(("mailto:", "https://")):
        return s
    if "@" in s:
        return "mailto:" + s
    return "mailto:" + (settings.operator_email or "contact@example.fr")


def send(db, user, payload: dict, urgency: str = "normal") -> int:
    """Envoie à tous les appareils de l'utilisateur. Retourne le nombre d'envois réussis.
    Une erreur sur un appareil n'empêche jamais l'envoi aux autres."""
    sent = 0
    for sub in list(user.push_subscriptions):
        try:
            webpush(
                subscription_info={"endpoint": sub.endpoint, "keys": sub.keys},
                data=json.dumps(payload),
                vapid_private_key=settings.vapid_private_key,
                vapid_claims={"sub": _subject()},
                ttl=24 * 3600,
                headers={"Urgency": urgency},
            )
            sent += 1
        except WebPushException as e:
            status = getattr(e.response, "status_code", None)
            if status in (404, 410):          # abonnement expiré : on le supprime
                db.delete(sub)
            else:
                log.warning("push échoué pour l'utilisateur %s (%s) : %s %s", user.id,
                            sub.endpoint.split("/")[2], status, getattr(e.response, "text", "")[:200])
        except Exception:                         # clé VAPID invalide, réseau…
            log.exception("push impossible pour l'utilisateur %s (%s)", user.id, sub.endpoint.split("/")[2])
    return sent
