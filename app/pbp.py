"""
Client PayByPhone.

Les requêtes GraphQL viennent de paybybot3 (licence MIT, © 2019 Louis Abraham) :
on réutilise sa classe Bot, mais on se connecte nous-mêmes pour récupérer aussi le
refresh token, ce que paybybot3 ne fait pas.

⚠️ API non officielle : elle peut changer sans préavis.
"""
from dataclasses import dataclass, field
from datetime import timezone

import requests
from paybybot3.bot import Bot

from .config import PARIS, settings


class PbpError(Exception):
    """Erreur PayByPhone. Le message est montré à l'utilisateur : jamais de secret dedans."""


class AuthError(PbpError):
    pass


@dataclass
class Tokens:
    access_token: str
    refresh_token: str
    token_type: str = "Bearer"


def _token_request(data: dict) -> Tokens:
    try:
        r = requests.post(
            Bot.TOKEN_URL,
            headers={**Bot.base_headers, "Content-Type": "application/x-www-form-urlencoded"},
            data={**data, "client_id": "paybyphone_web"},
            timeout=20,
        )
    except requests.RequestException:
        raise PbpError("PayByPhone ne répond pas, réessaie dans quelques minutes")
    # Ne jamais remonter r.text : il peut contenir l'identifiant
    if r.status_code in (400, 401, 403):
        raise AuthError("Identifiant ou mot de passe PayByPhone incorrect, ou session expirée")
    if not r.ok:
        raise PbpError(f"PayByPhone a répondu {r.status_code}")
    j = r.json()
    if not j.get("refresh_token"):
        raise PbpError("PayByPhone n'a pas fourni de jeton de reconnexion")
    return Tokens(j["access_token"], j["refresh_token"], j.get("token_type", "Bearer"))


def login_with_password(login: str, password: str) -> Tokens:
    """Le mot de passe n'est utilisé qu'ici, le temps d'une requête, puis oublié."""
    return _token_request({"grant_type": "password", "username": login, "password": password})


def refresh(refresh_token: str) -> Tokens:
    """Échange le refresh token contre un nouveau couple de jetons (rotation)."""
    t = _token_request({"grant_type": "refresh_token", "refresh_token": refresh_token})
    return t


class Client(Bot):
    """Bot paybybot3 construit à partir d'un access token (sans mot de passe)."""

    def __init__(self, tokens: Tokens):  # noqa: D401 — on ne rappelle pas Bot.__init__
        self.authorization = f"{tokens.token_type} {tokens.access_token}"

    def _graphql(self, query, variables=None):
        try:
            return super()._graphql(query, variables)
        except requests.HTTPError as e:
            if e.response is not None and e.response.status_code in (401, 403):
                raise AuthError("Session PayByPhone expirée")
            raise PbpError("Erreur PayByPhone")
        except requests.RequestException:
            raise PbpError("PayByPhone ne répond pas")


# ---------------------------------------------------------------- détection de la configuration
def normalize_plate(plate: str) -> str:
    return "".join(c for c in plate.upper() if c.isalnum())


@dataclass
class Setup:
    plate: str
    location_id: str
    rate_policy_id: int
    rate_name: str
    payment_account_id: str
    card_label: str
    other_locations: list = field(default_factory=list)


def _is_resident(option: dict) -> bool:
    name = (option.get("name") or "").lower()
    return "sident" in name and not option.get("parkingNotAllowedReason")


def discover(client: Client, plate_input: str) -> Setup:
    """À partir de la seule plaque : véhicule, zone et tarif résident, carte bancaire."""
    wanted = normalize_plate(plate_input)

    vehicles = [v for v in client.get_vehicles() if not v.get("archived")]
    match = next((v for v in vehicles if normalize_plate(v["licensePlate"]) == wanted), None)
    if not match:
        known = ", ".join(v["licensePlate"] for v in vehicles) or "aucun"
        raise PbpError(f"Plaque introuvable dans ton compte PayByPhone (véhicules : {known})")
    plate = match["licensePlate"]   # format exact attendu par PayByPhone

    found = []
    for loc in settings.paris_locations:
        try:
            options = client.get_rate_options(loc, plate)
        except PbpError:
            continue
        for o in options or []:
            if _is_resident(o):
                found.append({"location_id": loc, "rate_policy_id": int(o["ratePolicyId"]),
                              "rate_name": o.get("name", "")})
                break
    if not found:
        raise PbpError("Aucun tarif résident trouvé pour ce véhicule à Paris. "
                       "Vérifie ton droit résident sur paris.fr et son association à PayByPhone")

    accounts = client.get_payment_accounts()
    cards = [c for c in (accounts.get("paymentCards") or []) if c.get("paymentAccountId")]
    if not cards:
        raise PbpError("Aucune carte bancaire enregistrée dans PayByPhone")
    card = cards[0]
    last4 = (card.get("maskedCardNumber") or "")[-4:]
    label = f"{card.get('cardType') or 'Carte'} •••• {last4}".strip()

    first = found[0]
    return Setup(plate=plate, location_id=first["location_id"], rate_policy_id=first["rate_policy_id"],
                 rate_name=first["rate_name"], payment_account_id=card["paymentAccountId"],
                 card_label=label, other_locations=found)


def current_expiry(client: Client, plate: str):
    """Fin du ticket le plus long en cours pour cette plaque (toutes zones), en heure de Paris."""
    sessions = client.get_parking_sessions(licensePlate=plate)
    ends = [s["expireTime"] for s in sessions if s.get("expireTime")]
    if not ends:
        return None
    return max(ends).replace(tzinfo=timezone.utc).astimezone(PARIS)


def latest_session(client: Client, plate: str):
    sessions = [s for s in client.get_parking_sessions(licensePlate=plate) if s.get("expireTime")]
    if not sessions:
        return None
    s = max(sessions, key=lambda s: s["expireTime"])
    to_paris = lambda d: d.replace(tzinfo=timezone.utc).astimezone(PARIS) if d else None  # noqa: E731
    return {"start": to_paris(s.get("startTime")), "end": to_paris(s["expireTime"])}


# ---------------------------------------------------------------- mode démo
class DemoClient:
    """Imite PayByPhone pour un compte de démonstration : aucun appel réseau, aucun ticket réel.
    Les « tickets en cours » sont ceux que le service a déjà simulés (semaines payées)."""

    @staticmethod
    def clock():                       # heure UTC sans fuseau ; remplaçable dans les tests
        from datetime import datetime
        return datetime.utcnow()

    def __init__(self, user):
        self.user = user
        self._new = []

    def get_parking_sessions(self, licensePlate=None, locationId=None):
        now = self.clock()
        out = []
        for w in self.user.weeks:
            if w.state == "done" and w.ticket_end:
                end = w.ticket_end.replace(tzinfo=None) if w.ticket_end.tzinfo is None else \
                    w.ticket_end.astimezone(timezone.utc).replace(tzinfo=None)
                start = w.ticket_start.astimezone(timezone.utc).replace(tzinfo=None) \
                    if w.ticket_start and w.ticket_start.tzinfo else w.ticket_start
                if end > now:
                    out.append({"startTime": start, "expireTime": end})
        return out + self._new

    def pay(self, **kw):
        from datetime import timedelta
        start = self.clock()
        self._new.append({"startTime": start, "expireTime": start + timedelta(days=7)})
        return {"parkingSessionId": "demo", "jobStatus": "demo"}


DEMO_SETUP = dict(location_id="75007", rate_policy_id=0, rate_name="Résident (démo)",
                  payment_account_id="demo", card_label="Visa •••• 4242 (démo)")
