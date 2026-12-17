"""
Authenticated at-rest encryption helpers for sensitive DB fields (e.g. SMTP credentials).

Uses `cryptography.fernet.Fernet` when installed (recommended for production) and falls
back to an authenticated HMAC-SHA256 + SHA-256 CTR stream cipher using only Python stdlib
so encryption at rest works in every environment without silently storing plaintext.
"""

import base64
import hashlib
import hmac
import os
from django.conf import settings
from django.db import models

ENC_FERNET_PREFIX = 'enc:f1:'
ENC_STDLIB_PREFIX = 'enc:s1:'


def _raw_key_material() -> bytes:
    env_key = (os.getenv('FIELD_ENCRYPTION_KEY') or getattr(settings, 'FIELD_ENCRYPTION_KEY', '') or '').strip()
    if env_key:
        return hashlib.sha256(env_key.encode('utf-8')).digest()
    secret = (getattr(settings, 'SECRET_KEY', '') or '').encode('utf-8')
    return hashlib.sha256(b'siet-field-enc-v1:' + secret).digest()


def _keystream(key: bytes, nonce: bytes, length: int) -> bytes:
    out = bytearray()
    counter = 0
    while len(out) < length:
        block = hmac.new(key, nonce + counter.to_bytes(4, 'big'), hashlib.sha256).digest()
        out.extend(block)
        counter += 1
    return bytes(out[:length])


def encrypt_secret(plaintext: str) -> str:
    if not plaintext:
        return ''
    if plaintext.startswith((ENC_FERNET_PREFIX, ENC_STDLIB_PREFIX)):
        return plaintext

    key_bytes = _raw_key_material()
    try:
        from cryptography.fernet import Fernet

        fernet_key = base64.urlsafe_b64encode(key_bytes)
        token = Fernet(fernet_key).encrypt(plaintext.encode('utf-8')).decode('ascii')
        return f'{ENC_FERNET_PREFIX}{token}'
    except ImportError:
        enc_key = hashlib.sha256(b'enc:' + key_bytes).digest()
        mac_key = hashlib.sha256(b'mac:' + key_bytes).digest()
        nonce = os.urandom(16)
        raw = plaintext.encode('utf-8')
        stream = _keystream(enc_key, nonce, len(raw))
        ciphertext = bytes(a ^ b for a, b in zip(raw, stream))
        tag = hmac.new(mac_key, nonce + ciphertext, hashlib.sha256).digest()
        blob = base64.urlsafe_b64encode(nonce + tag + ciphertext).decode('ascii')
        return f'{ENC_STDLIB_PREFIX}{blob}'


def decrypt_secret(value: str) -> str:
    if not value:
        return ''
    key_bytes = _raw_key_material()

    if value.startswith(ENC_FERNET_PREFIX):
        token = value[len(ENC_FERNET_PREFIX):].encode('ascii')
        try:
            from cryptography.fernet import Fernet

            fernet_key = base64.urlsafe_b64encode(key_bytes)
            return Fernet(fernet_key).decrypt(token).decode('utf-8')
        except Exception:
            return ''

    if value.startswith(ENC_STDLIB_PREFIX):
        try:
            blob = base64.urlsafe_b64decode(value[len(ENC_STDLIB_PREFIX):].encode('ascii'))
            if len(blob) < 48:
                return ''
            nonce = blob[:16]
            tag = blob[16:48]
            ciphertext = blob[48:]
            enc_key = hashlib.sha256(b'enc:' + key_bytes).digest()
            mac_key = hashlib.sha256(b'mac:' + key_bytes).digest()
            expected_tag = hmac.new(mac_key, nonce + ciphertext, hashlib.sha256).digest()
            if not hmac.compare_digest(tag, expected_tag):
                return ''
            stream = _keystream(enc_key, nonce, len(ciphertext))
            return bytes(a ^ b for a, b in zip(ciphertext, stream)).decode('utf-8')
        except Exception:
            return ''

    # Backward compatibility for legacy unencrypted rows prior to re-save
    return value


class EncryptedCharField(models.CharField):
    """CharField transparently encrypted at rest in the database."""

    def get_prep_value(self, value):
        val = super().get_prep_value(value)
        if not val:
            return val
        return encrypt_secret(str(val))

    def from_db_value(self, value, expression, connection):
        if value is None:
            return value
        return decrypt_secret(value)

    def to_python(self, value):
        val = super().to_python(value)
        if not val:
            return val
        if isinstance(val, str) and val.startswith((ENC_FERNET_PREFIX, ENC_STDLIB_PREFIX)):
            return decrypt_secret(val)
        return val
