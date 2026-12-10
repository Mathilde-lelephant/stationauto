"""Empreintes, liens d'action signés, limitation des tentatives."""
import hashlib
import hmac
import time
from collections import defaultdict, deque

from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from .config import settings


def login_hash(login: str) -> str:
    """Empreinte HMAC de l'identifiant PayByPhone (normalisé). Ne permet pas de le retrouver."""
    norm = login.strip().lower().replace(" ", "")
    return hmac.new(settings.app_secret.encode(), norm.encode(), hashlib.sha256).hexdigest()


_actions = URLSafeTimedSerializer(settings.app_secret, salt="week-action")

ACTION_MAX_AGE = 3 * 24 * 3600   # un lien de notification reste valable 3 jours


def make_action_token(user_id: int, monday: str) -> str:
    return _actions.dumps({"u": user_id, "w": monday})


def read_action_token(token: str) -> tuple[int, str]:
    try:
        data = _actions.loads(token, max_age=ACTION_MAX_AGE)
    except SignatureExpired:
        raise ValueError("Lien expiré")
    except BadSignature:
        raise ValueError("Lien invalide")
    return int(data["u"]), data["w"]


class RateLimiter:
    """Limiteur en mémoire (une instance). En production multi-instances : Redis ou le pare-feu."""

    def __init__(self, max_hits: int, window_s: int):
        self.max_hits, self.window = max_hits, window_s
        self.hits = defaultdict(deque)

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        q = self.hits[key]
        while q and now - q[0] > self.window:
            q.popleft()
        if len(q) >= self.max_hits:
            return False
        q.append(now)
        return True


connect_limiter = RateLimiter(max_hits=8, window_s=15 * 60)
