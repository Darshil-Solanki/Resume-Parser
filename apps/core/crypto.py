"""Envelope encryption, field encryption and blind indexes (ADR-0005).

* Files: a random 256-bit DEK per file encrypts the bytes with AES-256-GCM; the DEK is wrapped
  by a KEK identified by ``key_id``. Destroying the wrapped DEK crypto-shreds the file.
* Fields: small PII values (emails, phones) are AES-GCM encrypted with the active KEK.
* Blind index: HMAC-SHA256 of a normalized value for exact-match lookups without decryption.

KEKs come from ``DOCUMENT_KEKS`` ("id1:base64key,id2:base64key"); ``DOCUMENT_ACTIVE_KEK`` picks
the one used for new data. Old ids stay configured until ``rotate_kek`` re-wraps every DEK.
"""

import base64
import hashlib
import hmac
import os
from dataclasses import dataclass
from functools import lru_cache

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from django.conf import settings

NONCE_BYTES = 12


class CryptoError(Exception):
    pass


@lru_cache(maxsize=1)
def _keks() -> dict[str, bytes]:
    keys: dict[str, bytes] = {}
    for item in filter(None, (p.strip() for p in settings.DOCUMENT_KEKS.split(","))):
        key_id, _, b64 = item.partition(":")
        raw = base64.urlsafe_b64decode(b64 + "=" * (-len(b64) % 4))
        if len(raw) != 32:
            raise CryptoError(f"KEK {key_id!r} must be 32 bytes")
        keys[key_id] = raw
    if settings.DOCUMENT_ACTIVE_KEK not in keys:
        raise CryptoError("DOCUMENT_ACTIVE_KEK is not present in DOCUMENT_KEKS")
    return keys


def reset_key_cache() -> None:
    _keks.cache_clear()


def active_key_id() -> str:
    return str(settings.DOCUMENT_ACTIVE_KEK)


def _kek(key_id: str) -> AESGCM:
    try:
        return AESGCM(_keks()[key_id])
    except KeyError as exc:
        raise CryptoError(f"Unknown key id {key_id!r}") from exc


def _seal(aead: AESGCM, data: bytes, aad: bytes) -> bytes:
    nonce = os.urandom(NONCE_BYTES)
    return nonce + aead.encrypt(nonce, data, aad)


def _open(aead: AESGCM, blob: bytes, aad: bytes) -> bytes:
    try:
        return aead.decrypt(blob[:NONCE_BYTES], blob[NONCE_BYTES:], aad)
    except Exception as exc:  # InvalidTag
        raise CryptoError("Decryption failed (wrong key, AAD or tampered data)") from exc


@dataclass(frozen=True)
class SealedFile:
    ciphertext: bytes
    wrapped_dek: str  # base64
    key_id: str


def encrypt_file(data: bytes, *, aad: str) -> SealedFile:
    """``aad`` binds the ciphertext to its owner (e.g. the document id)."""
    dek = AESGCM.generate_key(bit_length=256)
    ciphertext = _seal(AESGCM(dek), data, aad.encode())
    key_id = active_key_id()
    wrapped = _seal(_kek(key_id), dek, f"dek:{aad}".encode())
    return SealedFile(ciphertext, base64.b64encode(wrapped).decode(), key_id)


def _unwrap(wrapped_dek: str, key_id: str, aad: str) -> bytes:
    if not wrapped_dek:
        raise CryptoError("Data key destroyed (crypto-shredded)")
    return _open(_kek(key_id), base64.b64decode(wrapped_dek), f"dek:{aad}".encode())


def decrypt_file(ciphertext: bytes, *, wrapped_dek: str, key_id: str, aad: str) -> bytes:
    return _open(AESGCM(_unwrap(wrapped_dek, key_id, aad)), ciphertext, aad.encode())


def rewrap_dek(wrapped_dek: str, *, key_id: str, aad: str) -> tuple[str, str]:
    """Re-wrap a DEK under the active KEK. Returns (wrapped_dek, key_id)."""
    dek = _unwrap(wrapped_dek, key_id, aad)
    new_id = active_key_id()
    return base64.b64encode(_seal(_kek(new_id), dek, f"dek:{aad}".encode())).decode(), new_id


def encrypt_field(value: str) -> str:
    key_id = active_key_id()
    blob = _seal(_kek(key_id), value.encode(), b"field")
    return f"{key_id}${base64.b64encode(blob).decode()}"


def decrypt_field(token: str) -> str:
    key_id, _, b64 = token.partition("$")
    return _open(_kek(key_id), base64.b64decode(b64), b"field").decode()


def blind_index(value: str) -> str:
    key = settings.BLIND_INDEX_KEY.encode()
    return hmac.new(key, value.strip().lower().encode(), hashlib.sha256).hexdigest()
