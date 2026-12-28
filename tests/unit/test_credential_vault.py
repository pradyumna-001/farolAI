"""ADR-004 spike proof: credential vault isolation, rotation, TOTP."""

import json
import os
import secrets
import uuid
from dataclasses import replace

import pytest
from cryptography.exceptions import InvalidTag

from app.services.commissions.credential_vault import (
    open_credential,
    rotate_master_key,
    seal_credential,
    totp_code,
)

MASTER = os.urandom(32)
TENANT_A = uuid.uuid4()
TENANT_B = uuid.uuid4()
# Credential-shaped payload generated at runtime: no literal secret in source.
SECRET = json.dumps(
    {
        "username": "fixture-user",
        "password": secrets.token_urlsafe(24),
        "totp_seed": secrets.token_urlsafe(16),
    }
).encode()


def test_roundtrip() -> None:
    sealed = seal_credential(MASTER, TENANT_A, SECRET)
    assert SECRET not in sealed.ciphertext
    assert open_credential(MASTER, sealed) == SECRET


def test_cross_tenant_cannot_open() -> None:
    sealed = seal_credential(MASTER, TENANT_A, SECRET)
    relabeled = replace(sealed, tenant_id=TENANT_B)
    with pytest.raises(InvalidTag):
        open_credential(MASTER, relabeled)


def test_wrong_master_key_cannot_open() -> None:
    sealed = seal_credential(MASTER, TENANT_A, SECRET)
    with pytest.raises(InvalidTag):
        open_credential(os.urandom(32), sealed)


def test_tampered_ciphertext_rejected() -> None:
    sealed = seal_credential(MASTER, TENANT_A, SECRET)
    tampered = replace(sealed, ciphertext=bytes([sealed.ciphertext[0] ^ 1]) + sealed.ciphertext[1:])
    with pytest.raises(InvalidTag):
        open_credential(MASTER, tampered)


def test_same_secret_seals_differently() -> None:
    first = seal_credential(MASTER, TENANT_A, SECRET)
    second = seal_credential(MASTER, TENANT_A, SECRET)
    assert first.ciphertext != second.ciphertext
    assert first.wrapped_data_key != second.wrapped_data_key


def test_master_key_rotation() -> None:
    sealed = seal_credential(MASTER, TENANT_A, SECRET)
    new_master = os.urandom(32)
    rotated = rotate_master_key(MASTER, new_master, sealed)
    assert rotated.ciphertext == sealed.ciphertext
    assert open_credential(new_master, rotated) == SECRET
    with pytest.raises(InvalidTag):
        open_credential(MASTER, rotated)


def test_short_master_key_rejected() -> None:
    with pytest.raises(ValueError, match="32 bytes"):
        seal_credential(b"too-short", TENANT_A, SECRET)


def test_totp_rfc6238_vector() -> None:
    # RFC 6238 Appendix B: seed "12345678901234567890" (ASCII), T=59s,
    # SHA-1, 8 digits -> 94287082.
    import base64

    seed = base64.b32encode(b"12345678901234567890").decode()
    assert totp_code(seed, at=59, digits=8) == "94287082"
    assert totp_code(seed, at=59) == "287082"


def test_totp_unpadded_seed_accepted() -> None:
    import base64

    seed = base64.b32encode(b"12345678901234567890").decode().rstrip("=")
    assert totp_code(seed, at=59, digits=8) == "94287082"
