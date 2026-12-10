"""Faux PayByPhone et faux push pour les tests."""
from datetime import datetime, timedelta

from app import pbp


class FakePBP:
    def __init__(self):
        self.refresh_tokens = {"rt-0"}       # refresh tokens valides
        self.counter = 0
        self.sessions = []                  # [{"startTime","expireTime","vehicle":{...}}] en UTC naïf
        self.payments = []
        self.fail_pay = False
        self.pay_without_session = False
        self.pay_start = datetime(2026, 12, 14, 6, 0)    # ticket payé : lun 14/12 7h → lun 21/12 7h (Paris)

    # --- jetons
    def login(self, login, password):
        if password != "bon-mdp":
            raise pbp.AuthError("Identifiant ou mot de passe PayByPhone incorrect, ou session expirée")
        return pbp.Tokens("at-0", "rt-0")

    def refresh(self, rt):
        if rt not in self.refresh_tokens:
            raise pbp.AuthError("Session PayByPhone expirée")
        self.refresh_tokens.discard(rt)     # rotation : l'ancien ne marche plus
        self.counter += 1
        new = f"rt-{self.counter}"
        self.refresh_tokens.add(new)
        return pbp.Tokens(f"at-{self.counter}", new)

    # --- client
    def install(self, monkeypatch):
        fake = self
        monkeypatch.setattr(pbp, "login_with_password", self.login)
        monkeypatch.setattr(pbp, "refresh", self.refresh)
        monkeypatch.setattr("app.service.time.sleep", lambda s: None)

        def get_vehicles(c):
            return [{"licensePlate": "AB123CD", "archived": False}]

        def get_rate_options(c, loc, plate):
            if loc in ("75007", "75015"):
                return [{"name": "Visiteur", "ratePolicyId": 1}, {"name": "Résident", "ratePolicyId": 77}]
            return [{"name": "Visiteur", "ratePolicyId": 1}]

        def get_payment_accounts(c):
            return {"paymentCards": [{"paymentAccountId": "card-1", "cardType": "Visa",
                                      "maskedCardNumber": "************4417"}]}

        def get_parking_sessions(c, licensePlate=None, locationId=None):
            return [s for s in fake.sessions if s["vehicle"]["licensePlate"] == licensePlate]

        def pay(c, **kw):
            if fake.fail_pay:
                raise RuntimeError("Payment job failed")
            fake.payments.append(kw)
            if not fake.pay_without_session:
                start = fake.pay_start
                fake.sessions.append({"startTime": start, "expireTime": start + timedelta(days=7),
                                      "vehicle": {"licensePlate": kw["licensePlate"]}})
            return {"parkingSessionId": "ps-1"}

        for name, fn in dict(get_vehicles=get_vehicles, get_rate_options=get_rate_options,
                             get_payment_accounts=get_payment_accounts,
                             get_parking_sessions=get_parking_sessions, pay=pay).items():
            monkeypatch.setattr(pbp.Client, name, fn)
        return self


class FakePush:
    def __init__(self, monkeypatch):
        self.sent = []
        monkeypatch.setattr("app.push.send", self.send)

    def send(self, db, user, payload, urgency="normal"):
        self.sent.append(payload)
        return 1

    def kinds(self):
        return [p["kind"] for p in self.sent]
