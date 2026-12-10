"""
Chiffrement des jetons de reconnexion PayByPhone.

Chiffrement « enveloppe » :
  - chaque utilisateur a sa propre clé de données (DEK, AES-256 aléatoire) ;
  - la DEK chiffre le jeton (AES-256-GCM, contexte = id utilisateur) ;
  - la DEK est elle-même chiffrée par une clé maîtresse qui reste dans un KMS.
  Une copie de la base seule ne permet donc rien.

Mode « sécurité maximale » : une couche de plus, avec une clé qui n'existe que sur
l'appareil de l'utilisateur (IndexedDB de la PWA). Le serveur ne peut déchiffrer le
jeton que lorsque l'appareil lui envoie cette clé, au moment du clic sur « Payer ».

Séparation des rôles en production (AWS KMS) :
  - le site public ne peut que chiffrer (kms:Encrypt) ;
  - seul le worker, sans exposition publique, peut déchiffrer (kms:Decrypt).
"""
import base64
import os
from dataclasses import dataclass

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .config import settings


class CryptoError(Exception):
    pass


# ---------------------------------------------------------------- fournisseurs de clé maîtresse
class KeyProvider:
    def wrap(self, dek: bytes, context: str) -> bytes:
        raise NotImplementedError

    def unwrap(self, blob: bytes, context: str) -> bytes:
        raise NotImplementedError


class LocalKeyProvider(KeyProvider):
    """Clé maîtresse dans une variable d'environnement. Pour le développement uniquement."""

    def __init__(self, master_key_b64: str):
        key = base64.b64decode(master_key_b64 or "")
        if len(key) != 32:
            raise CryptoError("LOCAL_MASTER_KEY doit contenir 32 octets encodés en base64")
        self._aead = AESGCM(key)

    def wrap(self, dek, context):
        nonce = os.urandom(12)
        return nonce + self._aead.encrypt(nonce, dek, context.encode())

    def unwrap(self, blob, context):
        try:
            return self._aead.decrypt(blob[:12], blob[12:], context.encode())
        except Exception as e:
            raise CryptoError("Impossible de déchiffrer la clé de données") from e


class AwsKmsKeyProvider(KeyProvider):
    """Clé maîtresse dans AWS KMS : elle ne quitte jamais le KMS.
    Le contexte de chiffrement lie chaque DEK à son utilisateur."""

    def __init__(self, key_id: str, region: str):
        import boto3  # dépendance optionnelle
        self._kms = boto3.client("kms", region_name=region)
        self._key_id = key_id

    def wrap(self, dek, context):
        r = self._kms.encrypt(KeyId=self._key_id, Plaintext=dek,
                              EncryptionContext={"user": context})
        return r["CiphertextBlob"]

    def unwrap(self, blob, context):
        try:
            r = self._kms.decrypt(CiphertextBlob=blob, EncryptionContext={"user": context})
        except Exception as e:
            raise CryptoError("KMS a refusé le déchiffrement") from e
        return r["Plaintext"]


class SealedBoxKeyProvider(KeyProvider):
    """Gratuit, sans KMS : chiffrement à clé publique (X25519 + HKDF-SHA256 + AES-256-GCM).

    - Le site ne connaît que la CLÉ PUBLIQUE du worker : il peut chiffrer, jamais déchiffrer.
    - La CLÉ PRIVÉE n'existe que dans les secrets du worker (GitHub Actions).
    """

    def __init__(self, public_key_b64: str, private_key_b64: str = ""):
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
        try:
            self._pub = X25519PublicKey.from_public_bytes(_b64d(public_key_b64))
            self._priv = X25519PrivateKey.from_private_bytes(_b64d(private_key_b64)) if private_key_b64 else None
        except Exception as e:
            raise CryptoError("WORKER_PUBLIC_KEY / WORKER_PRIVATE_KEY invalides") from e

    @staticmethod
    def _kdf(shared: bytes, eph_pub: bytes, context: str) -> bytes:
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF
        return HKDF(algorithm=hashes.SHA256(), length=32, salt=eph_pub,
                    info=b"stationauto/" + context.encode()).derive(shared)

    def wrap(self, dek, context):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
        eph = X25519PrivateKey.generate()
        eph_pub = eph.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        key = self._kdf(eph.exchange(self._pub), eph_pub, context)
        return eph_pub + _aead_encrypt(key, dek, context.encode())

    def unwrap(self, blob, context):
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PublicKey
        if self._priv is None:
            raise CryptoError("Ce processus n'a pas la clé privée : seul le worker peut déchiffrer")
        eph_pub = blob[:32]
        key = self._kdf(self._priv.exchange(X25519PublicKey.from_public_bytes(eph_pub)), eph_pub, context)
        try:
            return _aead_decrypt(key, blob[32:], context.encode())
        except Exception as e:
            raise CryptoError("Impossible de déchiffrer la clé de données") from e


def _b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def generate_worker_keys() -> tuple[str, str]:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
    k = X25519PrivateKey.generate()
    raw = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()  # noqa: E731
    priv = k.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    pub = k.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return raw(pub), raw(priv)


_provider = None


def get_provider() -> KeyProvider:
    global _provider
    if _provider is None:
        if settings.key_provider == "aws":
            _provider = AwsKmsKeyProvider(settings.aws_kms_key_id, settings.aws_region)
        elif settings.key_provider == "sealedbox":
            _provider = SealedBoxKeyProvider(settings.worker_public_key, settings.worker_private_key)
        else:
            _provider = LocalKeyProvider(settings.local_master_key)
    return _provider


def set_provider(p: KeyProvider):  # tests
    global _provider
    _provider = p


# ---------------------------------------------------------------- scellement des jetons
@dataclass
class Sealed:
    ciphertext: bytes
    wrapped_dek: bytes
    device_layer: bool


def _aead_encrypt(key: bytes, data: bytes, aad: bytes) -> bytes:
    nonce = os.urandom(12)
    return nonce + AESGCM(key).encrypt(nonce, data, aad)


def _aead_decrypt(key: bytes, blob: bytes, aad: bytes) -> bytes:
    return AESGCM(key).decrypt(blob[:12], blob[12:], aad)


def decode_device_key(device_key_b64: str) -> bytes:
    try:
        key = base64.urlsafe_b64decode(device_key_b64 + "=" * (-len(device_key_b64) % 4))
    except Exception as e:
        raise CryptoError("Clé d'appareil illisible") from e
    if len(key) != 32:
        raise CryptoError("Clé d'appareil invalide")
    return key


def seal(token: str, user_ref: str, device_key: bytes | None = None,
         provider: KeyProvider | None = None) -> Sealed:
    """Chiffre un jeton. user_ref = identifiant stable de l'utilisateur (sert de contexte)."""
    provider = provider or get_provider()
    aad = f"user:{user_ref}".encode()
    data = token.encode()
    if device_key is not None:
        data = _aead_encrypt(device_key, data, aad + b":device")   # couche appareil
    dek = os.urandom(32)
    ciphertext = _aead_encrypt(dek, data, aad)                    # couche serveur
    wrapped = provider.wrap(dek, user_ref)
    return Sealed(ciphertext, wrapped, device_key is not None)


def unseal(sealed: Sealed, user_ref: str, device_key: bytes | None = None,
           provider: KeyProvider | None = None) -> str:
    provider = provider or get_provider()
    aad = f"user:{user_ref}".encode()
    dek = provider.unwrap(sealed.wrapped_dek, user_ref)
    try:
        data = _aead_decrypt(dek, sealed.ciphertext, aad)
    except Exception as e:
        raise CryptoError("Jeton altéré ou mauvais contexte") from e
    if sealed.device_layer:
        if device_key is None:
            raise CryptoError("Ce jeton exige la clé de l'appareil (mode sécurité maximale)")
        try:
            data = _aead_decrypt(device_key, data, aad + b":device")
        except Exception as e:
            raise CryptoError("Clé d'appareil incorrecte") from e
    return data.decode()


def seal_for_worker(secret: bytes, context: str, provider: KeyProvider | None = None) -> bytes:
    """Scelle un petit secret (ex. clé d'appareil en attente) pour que seul le worker puisse le lire."""
    return (provider or get_provider()).wrap(secret, context)


def open_for_worker(blob: bytes, context: str, provider: KeyProvider | None = None) -> bytes:
    return (provider or get_provider()).unwrap(blob, context)
