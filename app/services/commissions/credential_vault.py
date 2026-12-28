"""Credential custody for insurer portal access (ADR-004 spike).

Design proven by this module:

- Envelope encryption: a random 256-bit data key per credential encrypts
  the secret with AES-256-GCM; the data key is wrapped with a per-tenant
  key derived (HKDF-SHA256) from a master key that lives outside the
  database (environment / KMS in production).
- Tenant isolation is cryptographic, not just row-level: a ciphertext
  sealed for tenant A cannot be opened with tenant B's derived key, and
  the tenant id is bound as GCM additional authenticated data.
- Rotation: re-wrap the data key under a new master key without
  re-encrypting the secret.
- TOTP (RFC 6238) generation for portals that use authenticator-app 2FA;
  the TOTP seed is stored as part of the sealed secret, never in clear.

Nothing in this module persists anything; storage (table + RLS) is the
follow-up slice once ADR-004 is accepted. No real credential may be
stored before that.
"""

import base64
import hashlib
import hmac
import os
import struct
import time
import uuid
from dataclasses import dataclass

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

_MASTER_KEY_BYTES = 32
_DATA_KEY_BYTES = 32
_NONCE_BYTES = 12


@dataclass(frozen=True)
class SealedCredential:
    """Ciphertext bundle safe to persist; contains no plaintext."""

    tenant_id: uuid.UUID
    wrapped_data_key: bytes
    wrap_nonce: bytes
    secret_nonce: bytes
    ciphertext: bytes


def _tenant_key(master_key: bytes, tenant_id: uuid.UUID) -> bytes:
    if len(master_key) != _MASTER_KEY_BYTES:
        raise ValueError("master key must be 32 bytes")
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=b"farolai-portal-credential:" + tenant_id.bytes,
    )
    return hkdf.derive(master_key)


def seal_credential(master_key: bytes, tenant_id: uuid.UUID, secret: bytes) -> SealedCredential:
    """Encrypt ``secret`` for one tenant under the master key."""
    data_key = os.urandom(_DATA_KEY_BYTES)
    secret_nonce = os.urandom(_NONCE_BYTES)
    ciphertext = AESGCM(data_key).encrypt(secret_nonce, secret, tenant_id.bytes)
    wrap_nonce = os.urandom(_NONCE_BYTES)
    wrapped = AESGCM(_tenant_key(master_key, tenant_id)).encrypt(
        wrap_nonce, data_key, tenant_id.bytes
    )
    return SealedCredential(
        tenant_id=tenant_id,
        wrapped_data_key=wrapped,
        wrap_nonce=wrap_nonce,
        secret_nonce=secret_nonce,
        ciphertext=ciphertext,
    )


def open_credential(master_key: bytes, sealed: SealedCredential) -> bytes:
    """Decrypt a sealed credential. Raises on wrong key/tenant/tampering."""
    data_key = AESGCM(_tenant_key(master_key, sealed.tenant_id)).decrypt(
        sealed.wrap_nonce, sealed.wrapped_data_key, sealed.tenant_id.bytes
    )
    return AESGCM(data_key).decrypt(sealed.secret_nonce, sealed.ciphertext, sealed.tenant_id.bytes)


def rotate_master_key(
    old_master_key: bytes, new_master_key: bytes, sealed: SealedCredential
) -> SealedCredential:
    """Re-wrap the data key under a new master key; secret untouched."""
    data_key = AESGCM(_tenant_key(old_master_key, sealed.tenant_id)).decrypt(
        sealed.wrap_nonce, sealed.wrapped_data_key, sealed.tenant_id.bytes
    )
    wrap_nonce = os.urandom(_NONCE_BYTES)
    wrapped = AESGCM(_tenant_key(new_master_key, sealed.tenant_id)).encrypt(
        wrap_nonce, data_key, sealed.tenant_id.bytes
    )
    return SealedCredential(
        tenant_id=sealed.tenant_id,
        wrapped_data_key=wrapped,
        wrap_nonce=wrap_nonce,
        secret_nonce=sealed.secret_nonce,
        ciphertext=sealed.ciphertext,
    )


def totp_code(seed_base32: str, *, at: float | None = None, digits: int = 6) -> str:
    """RFC 6238 TOTP code from a base32 seed (authenticator-app 2FA)."""
    normalized = seed_base32.strip().upper().replace(" ", "").replace("-", "")
    normalized += "=" * (-len(normalized) % 8)  # portals often omit padding
    key = base64.b32decode(normalized)
    counter = int((time.time() if at is None else at) // 30)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(value % (10**digits)).zfill(digits)
