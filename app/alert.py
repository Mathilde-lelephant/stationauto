"""Alertes pour l'éditrice du service, via ntfy.sh (sujet secret dans ALERT_NTFY_TOPIC).

Elles ne contiennent jamais de donnée personnelle : seulement des faits techniques et des numéros internes.
Chaque type d'alerte est limité à une par période, pour ne pas inonder le téléphone."""
import logging
from datetime import timedelta

import httpx

from .config import settings
from .db import beat, last_beat, utcnow

log = logging.getLogger("alert")


def operator(db, kind: str, title: str, body: str, urgent: bool = True,
             every: timedelta = timedelta(hours=3)) -> bool:
    if not settings.alert_ntfy_topic:
        return False
    last = last_beat(db, f"alert:{kind}")
    if last and utcnow() - last < every:
        return False
    try:
        r = httpx.post("https://ntfy.sh/", json={
            "topic": settings.alert_ntfy_topic, "title": title, "message": body,
            "priority": 5 if urgent else 3, "tags": ["rotating_light" if urgent else "warning"]}, timeout=10)
        ok = r.status_code < 300
    except httpx.HTTPError:
        ok = False
    if ok:
        beat(db, f"alert:{kind}")
    else:
        log.warning("alerte ntfy impossible (%s)", kind)
    return ok
