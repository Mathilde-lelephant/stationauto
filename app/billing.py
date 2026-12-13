"""
Abonnement payant via Stripe : 4 € par mois et par véhicule, premier mois offert (une fois).

- Le site crée une session Stripe Checkout (Stripe collecte e-mail et carte ; le service ne voit jamais la carte).
- Stripe informe le service par webhook : création, renouvellement, échec de paiement, résiliation.
- Le portail client Stripe permet de changer de carte, télécharger les factures, résilier.
- Le worker ne pose de question et ne paie de ticket que si l'abonnement est en essai ou actif.

Sans STRIPE_SECRET_KEY, la facturation est désactivée et le service reste gratuit (usage personnel).
"""
import hashlib
import hmac
import logging
from datetime import datetime, timezone

from sqlalchemy import select

from .config import settings
from .db import TrialUse, User, audit

log = logging.getLogger("billing")

# Abonnement qui permet au service de fonctionner. « past_due » : Stripe retente le prélèvement
# pendant quelques jours ; on continue de servir l'utilisateur, qui est prévenu par notification.
SERVING = {"trialing", "active", "past_due"}


def _stripe():
    import stripe
    stripe.api_key = settings.stripe_secret_key
    return stripe


def is_serving(user: User) -> bool:
    return not settings.billing_enabled or bool(user.free_access) or user.billing_status in SERVING


def normalize_login(login: str) -> str:
    """Identifiant comparable : e-mail en minuscules, ou numéro au format 33XXXXXXXXX."""
    s = "".join(login.split()).lower()
    if "@" in s:
        return s
    digits = "".join(c for c in s if c.isdigit())
    if digits.startswith("0") and len(digits) == 10:
        digits = "33" + digits[1:]
    return digits


def is_free_login(login: str) -> bool:
    wanted = {normalize_login(x) for x in settings.free_accounts.split(",") if x.strip()}
    return normalize_login(login) in wanted


def _fingerprint(kind: str, value: str) -> str:
    norm = "".join(value.lower().split()).replace("-", "")
    return hmac.new(settings.app_secret.encode(), f"trial:{kind}:{norm}".encode(), hashlib.sha256).hexdigest()


def trial_available(db, user: User) -> bool:
    """L'essai n'est offert qu'une fois par identifiant PayByPhone ET par plaque."""
    prints = [user.login_hash, _fingerprint("plate", user.plate)]
    return db.execute(select(TrialUse).where(TrialUse.fingerprint.in_(prints))).first() is None


def mark_trial_used(db, user: User):
    for fp in (user.login_hash, _fingerprint("plate", user.plate)):
        if not db.execute(select(TrialUse).where(TrialUse.fingerprint == fp)).first():
            db.add(TrialUse(fingerprint=fp))


def checkout_url(db, user: User) -> str:
    stripe = _stripe()
    sub_data = {"metadata": {"user_id": str(user.id), "plate": user.plate}}
    with_trial = trial_available(db, user)
    if with_trial and settings.trial_days > 0:
        sub_data["trial_period_days"] = settings.trial_days
    params = dict(
        mode="subscription",
        line_items=[{"price": settings.stripe_price_id, "quantity": 1}],   # 1 véhicule par compte
        subscription_data=sub_data,
        client_reference_id=str(user.id),
        success_url=f"{settings.public_url}/dashboard?abonnement=ok",
        cancel_url=f"{settings.public_url}/dashboard?abonnement=annule",
        locale="fr",
        payment_method_collection="always",
        consent_collection={"terms_of_service": "required"},   # case « J'accepte les CGV » (URL dans Stripe)
        custom_text={"terms_of_service_acceptance": {"message":
            f"J'accepte les [conditions générales]({settings.public_url}/cgu) et demande que le service commence "
            f"immédiatement. Je peux me rétracter sous 14 jours ; le service déjà fourni reste dû au prorata."}},
    )
    if user.stripe_customer_id:
        params["customer"] = user.stripe_customer_id
    session = stripe.checkout.Session.create(**params)
    audit(db, user.id, "checkout_created", "trial" if "trial_period_days" in sub_data else "no_trial")
    db.commit()
    return session.url


def portal_url(user: User) -> str:
    stripe = _stripe()
    s = stripe.billing_portal.Session.create(customer=user.stripe_customer_id,
                                             return_url=f"{settings.public_url}/dashboard", locale="fr")
    return s.url


def cancel_now(user: User):
    """À la suppression du compte : résiliation immédiate, sans prélèvement suivant."""
    if settings.billing_enabled and user.stripe_subscription_id and user.billing_status in SERVING | {"incomplete"}:
        try:
            _stripe().Subscription.cancel(user.stripe_subscription_id)
        except Exception:
            log.exception("résiliation Stripe impossible pour %s", user.id)
            raise


def _ts(v):
    return datetime.fromtimestamp(v, tz=timezone.utc) if v else None


def apply_subscription(db, sub: dict):
    """Recopie l'état d'un abonnement Stripe sur l'utilisateur correspondant."""
    user = db.execute(select(User).where(User.stripe_subscription_id == sub["id"])).scalar_one_or_none()
    if user is None:
        uid = (sub.get("metadata") or {}).get("user_id")
        user = db.get(User, int(uid)) if uid and uid.isdigit() else None
    if user is None:
        user = db.execute(select(User).where(User.stripe_customer_id == sub.get("customer"))).scalar_one_or_none()
    if user is None:
        log.warning("abonnement %s sans utilisateur", sub.get("id"))
        return None
    previous = user.billing_status
    user.stripe_subscription_id = sub["id"]
    user.stripe_customer_id = sub.get("customer") or user.stripe_customer_id
    user.billing_status = sub.get("status", "none")
    user.trial_end = _ts(sub.get("trial_end"))
    items = (sub.get("items") or {}).get("data") or []
    period_end = sub.get("current_period_end") or (items[0].get("current_period_end") if items else None)
    user.period_end = _ts(period_end)
    user.cancel_at_period_end = bool(sub.get("cancel_at_period_end"))
    if user.billing_status == "trialing":
        mark_trial_used(db, user)
    audit(db, user.id, "billing_status", f"{previous} -> {user.billing_status}")
    return user


def handle_event(db, event: dict):
    """Traite un événement webhook Stripe déjà authentifié. Retourne l'utilisateur concerné (ou None)."""
    from . import push
    kind, obj = event["type"], event["data"]["object"]
    user = None
    if kind == "checkout.session.completed" and obj.get("mode") == "subscription":
        uid = obj.get("client_reference_id")
        user = db.get(User, int(uid)) if uid and uid.isdigit() else None
        if user:
            user.stripe_customer_id = obj.get("customer") or user.stripe_customer_id
            user.stripe_subscription_id = obj.get("subscription") or user.stripe_subscription_id
            audit(db, user.id, "checkout_completed")
    elif kind in ("customer.subscription.created", "customer.subscription.updated",
                  "customer.subscription.deleted", "customer.subscription.trial_will_end"):
        user = apply_subscription(db, obj)
        if user and kind == "customer.subscription.trial_will_end":
            push.send(db, user, {"kind": "info", "title": "Fin du mois offert",
                                 "body": f"Ton abonnement ({settings.price_label}) commence dans 3 jours. "
                                         "Tu peux résilier depuis ton espace.", "url": "/dashboard"})
        if user and kind == "customer.subscription.deleted":
            push.send(db, user, {"kind": "urgent", "title": "URGENT : ABONNEMENT TERMINÉ",
                                 "body": "Ton abonnement est terminé : plus aucun ticket ne sera payé "
                                         "automatiquement. Paie dans l'app PayByPhone.",
                                 "url": "/dashboard"}, urgency="high")
    elif kind == "invoice.payment_failed":
        user = db.execute(select(User).where(User.stripe_customer_id == obj.get("customer"))).scalar_one_or_none()
        if user:
            audit(db, user.id, "invoice_failed")
            push.send(db, user, {"kind": "urgent", "title": "Paiement de l'abonnement refusé",
                                 "body": "Ta banque a refusé le paiement de l'abonnement. Mets ta carte à jour "
                                         "depuis ton espace, sinon le service s'arrêtera.",
                                 "url": "/dashboard"}, urgency="high")
    db.commit()
    return user
