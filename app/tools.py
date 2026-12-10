"""Outils : python -m app.tools gen-vapid | gen-worker-keys | gen-master-key | gen-secret"""
import base64
import os
import secrets
import sys


def gen_vapid():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    key = ec.generate_private_key(ec.SECP256R1())
    priv = key.private_numbers().private_value.to_bytes(32, "big")
    pub = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()  # noqa: E731
    print(f"VAPID_PUBLIC_KEY={b64(pub)}\nVAPID_PRIVATE_KEY={b64(priv)}")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "gen-vapid":
        gen_vapid()
    elif cmd == "gen-worker-keys":
        from app.crypto import generate_worker_keys
        pub, priv = generate_worker_keys()
        print(f"WORKER_PUBLIC_KEY={pub}\nWORKER_PRIVATE_KEY={priv}   # <- secret du worker UNIQUEMENT")
    elif cmd == "gen-master-key":
        print("LOCAL_MASTER_KEY=" + base64.b64encode(os.urandom(32)).decode())
    elif cmd == "gen-secret":
        print(secrets.token_hex(32))
    else:
        print(__doc__)
