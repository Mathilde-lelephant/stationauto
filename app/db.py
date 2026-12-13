"""Modèle de données. Aucune colonne ne contient de mot de passe ni de jeton en clair."""
from datetime import datetime, timezone

from sqlalchemy import (JSON, Boolean, Date, DateTime, ForeignKey, Integer, LargeBinary, String, Text,
                        UniqueConstraint, create_engine)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker

from .config import settings


def utcnow():
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # Empreinte HMAC de l'identifiant PayByPhone : permet de retrouver le compte sans stocker l'identifiant
    login_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    mode: Mapped[str] = mapped_column(String(10))          # "auto" | "max"
    status: Mapped[str] = mapped_column(String(20), default="active")  # active | paused | reconnect | stopped

    # Configuration détectée automatiquement
    plate: Mapped[str] = mapped_column(String(20))
    location_id: Mapped[str] = mapped_column(String(10))
    rate_policy_id: Mapped[int] = mapped_column(Integer)
    rate_name: Mapped[str] = mapped_column(String(100), default="")
    payment_account_id: Mapped[str] = mapped_column(String(64))
    card_label: Mapped[str] = mapped_column(String(40), default="")   # ex. "Visa •••• 4417"
    other_locations: Mapped[list] = mapped_column(JSON, default=list)  # autres zones où le tarif résident existe

    # Jeton de reconnexion chiffré (enveloppe) — voir crypto.py
    token_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)
    wrapped_dek: Mapped[bytes] = mapped_column(LargeBinary)
    device_layer: Mapped[bool] = mapped_column(Boolean, default=False)  # True en mode "max"
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False)       # compte de démonstration
    free_access: Mapped[bool] = mapped_column(Boolean, default=False)   # bêta : service offert

    token_refreshed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    pause_until: Mapped[datetime | None] = mapped_column(Date, nullable=True)  # un lundi
    terms_version: Mapped[str] = mapped_column(String(20), default="")
    # Abonnement (Stripe)
    stripe_customer_id: Mapped[str] = mapped_column(String(64), default="")
    stripe_subscription_id: Mapped[str] = mapped_column(String(64), default="")
    billing_status: Mapped[str] = mapped_column(String(20), default="none")   # none|trialing|active|past_due|canceled|unpaid|incomplete
    trial_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    period_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancel_at_period_end: Mapped[bool] = mapped_column(Boolean, default=False)
    terms_accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    push_subscriptions: Mapped[list["PushSubscription"]] = relationship(
        back_populates="user", cascade="all, delete-orphan")
    weeks: Mapped[list["Week"]] = relationship(back_populates="user", cascade="all, delete-orphan")


class PushSubscription(Base):
    __tablename__ = "push_subscriptions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    endpoint: Mapped[str] = mapped_column(Text, unique=True)
    keys: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    user: Mapped[User] = relationship(back_populates="push_subscriptions")


class Week(Base):
    """Une semaine de stationnement (clé = son lundi) et l'état de son paiement."""
    __tablename__ = "weeks"
    __table_args__ = (UniqueConstraint("user_id", "monday"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    monday: Mapped[datetime] = mapped_column(Date)
    # asked | paying | done | failed | skipped | covered | reminded
    state: Mapped[str] = mapped_column(String(20), default="asked")
    asked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    how: Mapped[str] = mapped_column(String(20), default="")   # confirmed | default
    ticket_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ticket_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    user: Mapped[User] = relationship(back_populates="weeks")


class PendingConfirm(Base):
    """Clic « Payer » en attente de traitement par le worker (mode hébergement gratuit).
    La clé d'appareil éventuelle est scellée pour le worker : le site ne peut pas la relire."""
    __tablename__ = "pending_confirms"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    monday: Mapped[datetime] = mapped_column(Date)
    sealed_device_key: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class TrialUse(Base):
    """Empreintes (HMAC) des identifiants et plaques ayant déjà profité du mois offert.
    Conservées après suppression du compte, pour n'offrir l'essai qu'une fois."""
    __tablename__ = "trial_uses"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AuditLog(Base):
    """Journal des événements sensibles (déchiffrement, paiement…). Jamais de secret dedans."""
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    event: Mapped[str] = mapped_column(String(40))
    detail: Mapped[str] = mapped_column(Text, default="")
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


engine = create_engine(settings.database_url, future=True,
                       connect_args={"check_same_thread": False} if settings.database_url.startswith("sqlite") else {})
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


# Colonnes ajoutées après la première mise en ligne : create_all ne modifie pas une table existante
_ADDED_COLUMNS = {
    "users": {
        "token_refreshed_at": "TIMESTAMP WITH TIME ZONE",
        "terms_version": "VARCHAR(20) DEFAULT ''",
        "terms_accepted_at": "TIMESTAMP WITH TIME ZONE",
        "stripe_customer_id": "VARCHAR(64) DEFAULT ''",
        "stripe_subscription_id": "VARCHAR(64) DEFAULT ''",
        "billing_status": "VARCHAR(20) DEFAULT 'none'",
        "trial_end": "TIMESTAMP WITH TIME ZONE",
        "period_end": "TIMESTAMP WITH TIME ZONE",
        "cancel_at_period_end": "BOOLEAN DEFAULT FALSE",
        "is_demo": "BOOLEAN DEFAULT FALSE",
        "free_access": "BOOLEAN DEFAULT FALSE",
    },
}


class Heartbeat(Base):
    """Repères techniques : dernier passage du worker, dernier lancement, dernières alertes envoyées."""
    __tablename__ = "heartbeats"
    name: Mapped[str] = mapped_column(String(40), primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


def beat(db, name: str, at: datetime | None = None):
    hb = db.get(Heartbeat, name)
    if hb is None:
        db.add(Heartbeat(name=name, at=at or utcnow()))
    else:
        hb.at = at or utcnow()
    db.commit()


def last_beat(db, name: str) -> datetime | None:
    hb = db.get(Heartbeat, name)
    if hb is None:
        return None
    return hb.at if hb.at.tzinfo else hb.at.replace(tzinfo=timezone.utc)


def init_db():
    from sqlalchemy import inspect, text
    Base.metadata.create_all(engine)
    insp = inspect(engine)
    with engine.begin() as conn:
        for table, cols in _ADDED_COLUMNS.items():
            existing = {c["name"] for c in insp.get_columns(table)}
            for name, ddl in cols.items():
                if name not in existing:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))


RETENTION_DAYS = 365   # historique des semaines et journal de sécurité : 12 mois
TRIAL_RETENTION_DAYS = 3 * 365   # empreintes « essai déjà utilisé » : 3 ans


def purge_old(db):
    """Supprime ce qui a dépassé la durée de conservation annoncée dans la politique de confidentialité."""
    from datetime import timedelta
    from sqlalchemy import delete
    limit = utcnow() - timedelta(days=RETENTION_DAYS)
    db.execute(delete(AuditLog).where(AuditLog.at < limit))
    db.execute(delete(Week).where(Week.monday < limit.date()))
    db.execute(delete(TrialUse).where(TrialUse.created_at < utcnow() - timedelta(days=TRIAL_RETENTION_DAYS)))
    db.commit()


def audit(db, user_id, event, detail=""):
    db.add(AuditLog(user_id=user_id, event=event, detail=detail[:500]))
