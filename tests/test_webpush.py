import jwt
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from services.webpush import (
    b64url_decode,
    b64url_encode,
    encrypt,
    generate_keys,
    private_key_from,
    public_key_of,
    vapid_headers,
)

# RFC 8291, Appendix A.
PLAINTEXT = b"When I grow up, I want to be a watermelon"
AS_PRIVATE = "yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"
UA_PRIVATE = "q1dXpw3UpT5VOmu_cf_v6ih07Aems3njxI-JWgLcM94"
UA_PUBLIC = (
    "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4"
)
AUTH = "BTBZMqHH6r4Tts7J_aSIgg"
SALT = "DGv6ra1nlYgDCS1FRnbzlw"
EXPECTED = (
    "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAm"
    "S6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Q"
    "ulcy4a-fN"
)


def decrypt(body: bytes, ua_private: str, auth: str) -> bytes:
    """The browser's side, written from the RFC, to check messages with random keys."""
    salt, rs, idlen = body[:16], int.from_bytes(body[16:20], "big"), body[20]
    as_bytes = body[21 : 21 + idlen]
    assert rs == 4096
    ua = private_key_from(ua_private)
    ua_bytes = b64url_decode(public_key_of(ua))
    shared = ua.exchange(
        ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_bytes)
    )

    def hkdf(salt_, ikm, info, n):
        return HKDF(hashes.SHA256(), n, salt_, info).derive(ikm)

    ikm = hkdf(b64url_decode(auth), shared, b"WebPush: info\x00" + ua_bytes + as_bytes, 32)
    cek = hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
    padded = AESGCM(cek).decrypt(nonce, body[21 + idlen :], None)
    assert padded.endswith(b"\x02")
    return padded[:-1]


def test_encryption_matches_the_rfc_8291_example_byte_for_byte():
    body = encrypt(
        PLAINTEXT,
        UA_PUBLIC,
        AUTH,
        sender=private_key_from(AS_PRIVATE),
        salt=b64url_decode(SALT),
    )
    assert b64url_encode(body) == EXPECTED
    assert public_key_of(private_key_from(UA_PRIVATE)) == UA_PUBLIC


def test_a_message_with_random_keys_decrypts_on_the_browser_side():
    ua_private, ua_public = generate_keys()
    body = encrypt(b'{"title":"Bac"}', ua_public, AUTH)
    again = encrypt(b'{"title":"Bac"}', ua_public, AUTH)
    assert decrypt(body, ua_private, AUTH) == b'{"title":"Bac"}'
    assert body != again


@pytest.mark.parametrize("ua, auth", [("AAAA", AUTH), (UA_PUBLIC, "AAAA"), (UA_PUBLIC[:-4], AUTH)])
def test_bad_subscription_keys_are_refused(ua, auth):
    with pytest.raises(ValueError):
        encrypt(b"x", ua, auth)


def test_the_vapid_token_is_signed_for_the_push_service_origin():
    private_raw, public = generate_keys()
    private = private_key_from(private_raw)
    headers = vapid_headers(
        "https://fcm.googleapis.com/fcm/send/abc", private, "mailto:t@example.org", now=1000
    )
    token = headers["Authorization"].split("t=")[1].split(",")[0]
    claims = jwt.decode(
        token,
        private.public_key(),
        algorithms=["ES256"],
        audience="https://fcm.googleapis.com",
        options={"verify_exp": False},
    )
    assert claims == {
        "aud": "https://fcm.googleapis.com",
        "exp": 1000 + 12 * 3600,
        "sub": "mailto:t@example.org",
    }
    assert headers["Authorization"].endswith("k=" + public)
    assert len(b64url_decode(public)) == 65
