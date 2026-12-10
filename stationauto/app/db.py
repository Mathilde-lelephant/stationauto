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

    token_refreshed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    pause_until: Mapped[datetime | None] = mapped_column(Date, nullable=True)  # un lundi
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


def init_db():
    Base.metadata.create_all(engine)


def audit(db, user_id, event, detail=""):
    db.add(AuditLog(user_id=user_id, event=event, detail=detail[:500]))
