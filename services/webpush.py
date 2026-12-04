"""Web Push without a third-party push library (DECISIONS.md, item 56).

Two standards, both small:
- RFC 8291 (message encryption, "aes128gcm"): ECDH with the browser's key, HKDF, AES-GCM;
- RFC 8292 (VAPID): the server signs a short JWT (ES256) for the push service.

Keys for a deployment: python -m services.webpush
"""

import base64
import os
import struct
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

import jwt
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

RECORD_SIZE = 4096
VAPID_LIFETIME_SECONDS = 12 * 3600


def b64url_decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def b64url_encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode()


def _public_bytes(key: ec.EllipticCurvePublicKey) -> bytes:
    return key.public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )


def _hkdf(salt: bytes, ikm: bytes, info: bytes, length: int) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=salt, info=info).derive(ikm)


def private_key_from(raw: str) -> ec.EllipticCurvePrivateKey:
    """A P-256 private key from its 32 raw bytes in base64url (the usual VAPID format)."""
    data = b64url_decode(raw)
    if len(data) != 32:
        raise ValueError("a VAPID private key is 32 bytes in base64url")
    return ec.derive_private_key(int.from_bytes(data, "big"), ec.SECP256R1())


def public_key_of(private: ec.EllipticCurvePrivateKey) -> str:
    return b64url_encode(_public_bytes(private.public_key()))


def encrypt(
    plaintext: bytes,
    ua_public: str,
    auth_secret: str,
    *,
    sender: ec.EllipticCurvePrivateKey | None = None,
    salt: bytes | None = None,
) -> bytes:
    """The body of a push message for one subscription (RFC 8291, a single record).

    sender and salt are random in normal use; tests pass the RFC's values.
    """
    ua_bytes = b64url_decode(ua_public)
    auth = b64url_decode(auth_secret)
    if len(ua_bytes) != 65 or len(auth) != 16:
        raise ValueError("bad subscription keys")
    ua_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_bytes)
    sender = sender or ec.generate_private_key(ec.SECP256R1())
    salt = salt or os.urandom(16)
    as_bytes = _public_bytes(sender.public_key())

    shared = sender.exchange(ec.ECDH(), ua_key)
    ikm = _hkdf(auth, shared, b"WebPush: info\x00" + ua_bytes + as_bytes, 32)
    cek = _hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
    if len(plaintext) + 1 + 16 > RECORD_SIZE:
        raise ValueError("push payload too long for one record")
    # 0x02 marks the last (and only) record; no padding.
    cipher = AESGCM(cek).encrypt(nonce, plaintext + b"\x02", None)
    header = salt + struct.pack("!IB", RECORD_SIZE, len(as_bytes)) + as_bytes
    return header + cipher


def vapid_headers(
    endpoint: str, private: ec.EllipticCurvePrivateKey, subject: str, now: float | None = None
) -> dict[str, str]:
    parts = urlsplit(endpoint)
    claims = {
        "aud": f"{parts.scheme}://{parts.netloc}",
        "exp": int((now or time.time()) + VAPID_LIFETIME_SECONDS),
        "sub": subject,
    }
    token = jwt.encode(claims, private, algorithm="ES256")
    return {"Authorization": f"vapid t={token}, k={public_key_of(private)}"}


@dataclass(frozen=True)
class Message:
    endpoint: str
    body: bytes
    headers: dict[str, str]


def build_message(
    endpoint: str,
    p256dh: str,
    auth: str,
    payload: bytes,
    private: ec.EllipticCurvePrivateKey,
    subject: str,
    ttl: int,
) -> Message:
    headers = {
        **vapid_headers(endpoint, private, subject),
        "Content-Encoding": "aes128gcm",
        "Content-Type": "application/octet-stream",
        "TTL": str(ttl),
        "Urgency": "high",
    }
    return Message(endpoint, encrypt(payload, p256dh, auth), headers)


def generate_keys() -> tuple[str, str]:
    private = ec.generate_private_key(ec.SECP256R1())
    raw = private.private_numbers().private_value.to_bytes(32, "big")
    return b64url_encode(raw), public_key_of(private)


if __name__ == "__main__":
    private_key, public_key = generate_keys()
    print(f"VAPID_PRIVATE_KEY={private_key}")
    print(f"VAPID_PUBLIC_KEY={public_key}")
