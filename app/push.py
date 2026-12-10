"""Notifications Web Push (PWA). Fonctionne sur Android, ordinateur, et iOS ≥ 16.4 si l'app est
ajoutée à l'écran d'accueil."""
import json
import logging

from pywebpush import WebPushException, webpush

from .config import settings
from .db import PushSubscription

log = logging.getLogger("push")


def send(db, user, payload: dict, urgency: str = "normal") -> int:
    """Envoie à tous les appareils de l'utilisateur. Retourne le nombre d'envois réussis."""
    sent = 0
    for sub in list(user.push_subscriptions):
        try:
            webpush(
                subscription_info={"endpoint": sub.endpoint, "keys": sub.keys},
                data=json.dumps(payload),
                vapid_private_key=settings.vapid_private_key,
                vapid_claims={"sub": settings.vapid_subject},
                ttl=24 * 3600,
                headers={"Urgency": urgency},
            )
            sent += 1
        except WebPushException as e:
            status = getattr(e.response, "status_code", None)
            if status in (404, 410):          # abonnement expiré : on le supprime
                db.delete(sub)
            else:
                log.warning("push échoué pour l'utilisateur %s : %s", user.id, status)
    return sent
