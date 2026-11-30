"""Time-based one-time passwords (RFC 6238) for two-step login.

Stdlib only: HMAC-SHA1, 6 digits, 30-second steps -- the parameters every
authenticator app (Google Authenticator, Microsoft Authenticator, 1Password,
Aegis, ...) assumes when it scans an ``otpauth://`` URI without overrides.

A code is accepted for the current step and one step either side, to absorb
clock drift between the phone and the server. Each secret remembers the last
step it accepted, so a code that already opened a session cannot open a second
one -- an observed or phished code is spent the moment its owner uses it.
"""

import base64
import hashlib
import hmac
import secrets
import struct
import threading
import time
from typing import Optional
from urllib.parse import quote, urlencode

TOTP_DIGITS = 6
TOTP_PERIOD_SECONDS = 30
TOTP_DRIFT_STEPS = 1
TOTP_ISSUER = 'Facet'
_SECRET_BYTES = 20
_MIN_SECRET_BYTES = 10

_replay_lock = threading.Lock()
_last_accepted_step: dict[str, int] = {}


def generate_secret() -> str:
    """A fresh 160-bit secret in unpadded base32, as authenticator apps expect."""
    return base64.b32encode(secrets.token_bytes(_SECRET_BYTES)).decode('ascii').rstrip('=')


def normalize_secret(secret: str) -> str:
    """Upper-case and strip the spaces and dashes apps add for readability."""
    return ''.join(ch for ch in (secret or '') if ch not in ' -').upper()


def _decode_secret(secret: str) -> Optional[bytes]:
    cleaned = normalize_secret(secret)
    if not cleaned:
        return None
    try:
        return base64.b32decode(cleaned + '=' * (-len(cleaned) % 8), casefold=True)
    except (ValueError, TypeError):
        return None


def is_valid_secret(secret: str) -> bool:
    """True when ``secret`` decodes as base32 to at least 80 bits."""
    key = _decode_secret(secret)
    return key is not None and len(key) >= _MIN_SECRET_BYTES


def code_at(secret: str, step: int) -> str:
    """The code for one 30-second step (RFC 4226 dynamic truncation)."""
    key = _decode_secret(secret)
    if key is None:
        raise ValueError('TOTP secret is not valid base32')
    digest = hmac.new(key, struct.pack('>Q', step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack('>I', digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(value % (10 ** TOTP_DIGITS)).zfill(TOTP_DIGITS)


def current_step(now: Optional[float] = None) -> int:
    return int((time.time() if now is None else now) // TOTP_PERIOD_SECONDS)


def _replay_key(secret: str) -> str:
    return hashlib.sha256(normalize_secret(secret).encode('ascii')).hexdigest()


def verify_code(secret: str, code: Optional[str], now: Optional[float] = None) -> bool:
    """Check ``code`` against ``secret`` and spend it on success.

    Spaces in the typed code are ignored. Anything that is not exactly six
    ASCII digits is refused before any HMAC runs (``str.isdigit`` alone admits
    full-width and other Unicode digits, which ``hmac.compare_digest`` rejects
    with a TypeError). A step at or before the last one this secret accepted
    is refused, which is the replay guard.
    """
    if not secret or not is_valid_secret(secret):
        return False
    typed = ''.join((code or '').split())
    if len(typed) != TOTP_DIGITS or not (typed.isascii() and typed.isdigit()):
        return False
    step_now = current_step(now)
    matched = None
    for step in range(step_now - TOTP_DRIFT_STEPS, step_now + TOTP_DRIFT_STEPS + 1):
        if hmac.compare_digest(code_at(secret, step), typed):
            matched = step
    if matched is None:
        return False
    key = _replay_key(secret)
    with _replay_lock:
        if matched <= _last_accepted_step.get(key, -1):
            return False
        _last_accepted_step[key] = matched
    return True


def provisioning_uri(secret: str, account: str, issuer: str = TOTP_ISSUER) -> str:
    """The ``otpauth://`` URI an authenticator app imports, by QR code or link."""
    label = quote(f'{issuer}:{account}', safe='')
    query = urlencode({
        'secret': normalize_secret(secret),
        'issuer': issuer,
        'algorithm': 'SHA1',
        'digits': TOTP_DIGITS,
        'period': TOTP_PERIOD_SECONDS,
    })
    return f'otpauth://totp/{label}?{query}'
