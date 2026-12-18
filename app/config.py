"""Configuration lue dans l'environnement."""
import os
from zoneinfo import ZoneInfo

PARIS = ZoneInfo("Europe/Paris")


def _get(name, default=None, required=False):
    v = os.environ.get(name, default)
    if required and not v:
        raise RuntimeError(f"Variable d'environnement manquante : {name}")
    return v


def _db_url(url: str) -> str:
    # Neon / Render donnent "postgres://" ou "postgresql://" : SQLAlchemy veut le pilote psycopg
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix):]
    return url


class Settings:
    database_url = _db_url(_get("DATABASE_URL", "sqlite:///./stationauto.db"))
    app_secret = _get("APP_SECRET", "dev-secret-change-me")
    public_url = _get("PUBLIC_URL", "http://localhost:8000").rstrip("/")

    key_provider = _get("KEY_PROVIDER", "local")
    local_master_key = _get("LOCAL_MASTER_KEY", "")
    aws_kms_key_id = _get("AWS_KMS_KEY_ID", "")
    aws_region = _get("AWS_REGION", "eu-west-3")
    worker_public_key = _get("WORKER_PUBLIC_KEY", "")
    worker_private_key = _get("WORKER_PRIVATE_KEY", "")     # UNIQUEMENT dans les secrets du worker

    # Comment le site transmet un clic « Payer » au worker :
    #   http   : appel direct à WORKER_URL (worker toujours allumé, ex. docker compose)
    #   github : file d'attente en base + déclenchement du workflow GitHub Actions (hébergement gratuit)
    confirm_mode = _get("CONFIRM_MODE", "http")
    github_repo = _get("GITHUB_DISPATCH_REPO", "")          # ex. mathilde/stationauto
    github_token = _get("GITHUB_DISPATCH_TOKEN", "")        # token fine-grained : Actions = Read and write
    github_workflow = _get("GITHUB_DISPATCH_WORKFLOW", "worker.yml")
    github_ref = _get("GITHUB_DISPATCH_REF", "main")

    vapid_public_key = _get("VAPID_PUBLIC_KEY", "")
    vapid_private_key = _get("VAPID_PRIVATE_KEY", "")
    vapid_subject = _get("VAPID_SUBJECT", "mailto:contact@example.fr")

    worker_url = _get("WORKER_URL", "http://localhost:8001").rstrip("/")
    internal_token = _get("INTERNAL_TOKEN", "dev-internal-token")
    cron_token = _get("CRON_TOKEN", "")            # clé de l'adresse /internal/cron (cron-job.org)
    # Alertes pour l'éditrice (ntfy.sh) : worker arrêté, erreurs. Aucune donnée personnelle n'y est envoyée.
    alert_ntfy_topic = _get("ALERT_NTFY_TOPIC", "")
    # Bêta : identifiants PayByPhone (téléphone ou e-mail) qui ont le service offert, séparés par des virgules
    free_accounts = _get("FREE_ACCOUNTS", "")
    # Espace d'administration /admin (vide ou moins de 20 caractères = désactivé)
    admin_password = _get("ADMIN_PASSWORD", "")

    ask_hour = int(_get("ASK_HOUR", "9"))
    pay_hour = int(_get("PAY_HOUR", "7"))
    resident_duration = _get("RESIDENT_DURATION", "7")
    resident_unit = _get("RESIDENT_UNIT", "Days")

    # Identité de l'éditeur (mentions légales, CGU, confidentialité)
    service_name = _get("SERVICE_NAME", "Stationnement auto")
    operator_name = _get("OPERATOR_NAME", "")          # ex. « Mathilde d'Hébrail » ou « Syroccode (EI) »
    operator_status = _get("OPERATOR_STATUS", "")      # ex. « Entrepreneur individuel », « particulier »
    operator_address = _get("OPERATOR_ADDRESS", "")
    operator_email = _get("OPERATOR_EMAIL", "")
    operator_siren = _get("OPERATOR_SIREN", "")
    source_url = _get("SOURCE_URL", "")
    mediator = _get("MEDIATOR", "")                     # médiateur de la consommation (si activité pro)                 # lien vers le code source, si public
    terms_version = "2026-12-10"                        # à changer à chaque modification des CGU

    # Abonnement (Stripe). Sans STRIPE_SECRET_KEY, le service reste gratuit (usage personnel).
    stripe_secret_key = _get("STRIPE_SECRET_KEY", "")
    stripe_webhook_secret = _get("STRIPE_WEBHOOK_SECRET", "")
    stripe_price_id = _get("STRIPE_PRICE_ID", "")            # prix récurrent : 4 € / mois / véhicule
    price_label = _get("PRICE_LABEL", "4 € par mois et par voiture")
    price_amount = _get("PRICE_AMOUNT", "4,00 €")
    trial_days = int(_get("TRIAL_DAYS", "30"))   # premier mois offert
    vat_mention = _get("VAT_MENTION", "TVA non applicable, art. 293 B du CGI")
    operator_rcs = _get("OPERATOR_RCS", "")                 # ex. « Entreprise immatriculée au RNE »
    insurer = _get("INSURER", "")                            # assurance RC pro (facultatif)

    # Le worker (GitHub Actions) n'a pas besoin des clés Stripe, mais doit savoir que l'abonnement
    # est obligatoire : BILLING_ENABLED=true. Sur le site, la présence des clés suffit.
    billing_flag = _get("BILLING_ENABLED", "").lower() in ("1", "true", "oui", "yes")

    @property
    def billing_enabled(self) -> bool:
        return self.billing_flag or bool(self.stripe_secret_key and self.stripe_price_id)

    # Mode démo : identifiant « demo » + ce mot de passe = compte fictif, sans PayByPhone.
    # Pour tester l'abonnement et les notifications sans compte PayByPhone. Vide = désactivé.
    demo_password = _get("DEMO_PASSWORD", "")

    # Arrondissements testés pour trouver le tarif résident (75116 = 16e nord)
    paris_locations = [f"750{i:02d}" for i in range(1, 21)] + ["75116"]


settings = Settings()
