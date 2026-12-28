import uuid

import pytest

from app.core.security import (
    AdminContext,
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)


def test_password_hash_roundtrip() -> None:
    stored = hash_password("correct horse battery staple")
    assert stored.startswith("scrypt$")
    assert verify_password("correct horse battery staple", stored)
    assert not verify_password("wrong password", stored)


def test_password_hashes_are_salted() -> None:
    assert hash_password("same-password") != hash_password("same-password")


def test_verify_password_rejects_malformed_hash() -> None:
    assert not verify_password("anything", "not-a-hash")
    assert not verify_password("anything", "bcrypt$1$2$3$4$5")


def test_access_token_roundtrip_carries_tenant() -> None:
    admin = AdminContext(admin_id=uuid.uuid4(), tenant_id=uuid.uuid4())
    assert decode_access_token(create_access_token(admin)) == admin


def test_access_token_rejects_tampering() -> None:
    admin = AdminContext(admin_id=uuid.uuid4(), tenant_id=uuid.uuid4())
    token = create_access_token(admin)
    head, payload, signature = token.split(".")
    tampered = f"{head}.{payload}.{signature[:-2]}xx"
    with pytest.raises(ValueError, match="invalid access token"):
        decode_access_token(tampered)
