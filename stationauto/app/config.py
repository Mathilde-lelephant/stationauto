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

    ask_hour = int(_get("ASK_HOUR", "9"))
    pay_hour = int(_get("PAY_HOUR", "7"))
    resident_duration = _get("RESIDENT_DURATION", "7")
    resident_unit = _get("RESIDENT_UNIT", "Days")

    # Arrondissements testés pour trouver le tarif résident (75116 = 16e nord)
    paris_locations = [f"750{i:02d}" for i in range(1, 21)] + ["75116"]


settings = Settings()
