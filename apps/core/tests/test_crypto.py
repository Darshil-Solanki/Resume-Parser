import base64

import pytest

from apps.core import crypto


def test_file_roundtrip_and_aad_binding():
    sealed = crypto.encrypt_file(b"resume bytes", aad="doc-1")
    assert sealed.ciphertext != b"resume bytes"
    out = crypto.decrypt_file(
        sealed.ciphertext, wrapped_dek=sealed.wrapped_dek, key_id=sealed.key_id, aad="doc-1"
    )
    assert out == b"resume bytes"
    with pytest.raises(crypto.CryptoError):
        crypto.decrypt_file(
            sealed.ciphertext, wrapped_dek=sealed.wrapped_dek, key_id=sealed.key_id, aad="doc-2"
        )


def test_tampered_ciphertext_rejected():
    sealed = crypto.encrypt_file(b"abc", aad="d")
    bad = sealed.ciphertext[:-1] + bytes([sealed.ciphertext[-1] ^ 1])
    with pytest.raises(crypto.CryptoError):
        crypto.decrypt_file(bad, wrapped_dek=sealed.wrapped_dek, key_id=sealed.key_id, aad="d")


def test_crypto_shred():
    sealed = crypto.encrypt_file(b"abc", aad="d")
    with pytest.raises(crypto.CryptoError, match="destroyed"):
        crypto.decrypt_file(sealed.ciphertext, wrapped_dek="", key_id=sealed.key_id, aad="d")


def test_kek_rotation_rewrap(settings):
    sealed = crypto.encrypt_file(b"abc", aad="d")
    settings.DOCUMENT_KEKS = (
        f"{settings.DOCUMENT_KEKS},k2:" + base64.urlsafe_b64encode(b"\x02" * 32).decode()
    )
    settings.DOCUMENT_ACTIVE_KEK = "k2"
    crypto.reset_key_cache()
    try:
        wrapped, key_id = crypto.rewrap_dek(sealed.wrapped_dek, key_id=sealed.key_id, aad="d")
        assert key_id == "k2"
        assert (
            crypto.decrypt_file(sealed.ciphertext, wrapped_dek=wrapped, key_id=key_id, aad="d")
            == b"abc"
        )
    finally:
        crypto.reset_key_cache()


def test_field_encryption_and_blind_index():
    token = crypto.encrypt_field("jane@example.com")
    assert "jane" not in token
    assert crypto.decrypt_field(token) == "jane@example.com"
    assert crypto.blind_index(" Jane@Example.com ") == crypto.blind_index("jane@example.com")
