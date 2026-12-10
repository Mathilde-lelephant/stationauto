import os

import pytest

from app.crypto import CryptoError, Sealed, seal, unseal


def test_auto_roundtrip():
    s = seal("refresh-abc", "user1")
    assert b"refresh-abc" not in s.ciphertext and not s.device_layer
    assert unseal(s, "user1") == "refresh-abc"


def test_max_needs_device_key():
    dk = os.urandom(32)
    s = seal("refresh-abc", "user1", dk)
    assert s.device_layer
    with pytest.raises(CryptoError):
        unseal(s, "user1")                       # serveur seul : impossible
    with pytest.raises(CryptoError):
        unseal(s, "user1", os.urandom(32))      # mauvaise clé
    assert unseal(s, "user1", dk) == "refresh-abc"


def test_bound_to_user():
    s = seal("refresh-abc", "user1")
    with pytest.raises(CryptoError):
        unseal(s, "user2")                       # copier le jeton d'un autre compte ne marche pas


def test_tamper_detected():
    s = seal("refresh-abc", "user1")
    bad = Sealed(s.ciphertext[:-1] + bytes([s.ciphertext[-1] ^ 1]), s.wrapped_dek, False)
    with pytest.raises(CryptoError):
        unseal(bad, "user1")
