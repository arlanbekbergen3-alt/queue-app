import hashlib
import hmac

from core.exceptions import UnauthorizedError


def sign(secret: str, timestamp: int, body: bytes) -> str:
    message = str(timestamp).encode() + b"." + body
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def _rejected(detail: str, code: str) -> UnauthorizedError:
    return UnauthorizedError(detail, code=code, headers={})


def verify(
    secret: str,
    timestamp_header: str | None,
    signature_header: str | None,
    body: bytes,
    *,
    now: float,
    tolerance_seconds: int,
) -> None:
    if not timestamp_header or not signature_header:
        raise _rejected("Нет подписи вебхука", "signature_missing")
    try:
        timestamp = int(timestamp_header)
    except ValueError:
        raise _rejected("Неверная метка времени вебхука", "signature_invalid") from None
    expected = sign(secret, timestamp, body)
    if not hmac.compare_digest(expected, signature_header.strip().lower()):
        raise _rejected("Неверная подпись вебхука", "signature_invalid")
    if abs(now - timestamp) > tolerance_seconds:
        raise _rejected("Подпись вебхука устарела", "signature_expired")
