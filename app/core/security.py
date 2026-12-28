"""Password hashing (scrypt, stdlib) and admin JWTs (HS256).

The tenant an admin acts for comes from the signed token, never from
client input: ``tenant_id`` is a claim minted at login from the
database row, and every admin route scopes its session to it.
"""

import base64
import hashlib
import hmac
import os
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache

import jwt

from app.core.config import get_settings

# scrypt work factors (OWASP interactive-login baseline).
_SCRYPT_N = 16384
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 64
_SALT_BYTES = 16

JWT_ISSUER = "farolai"
JWT_TYPE = "access"


def hash_password(password: str) -> str:
    salt = os.urandom(_SALT_BYTES)
    digest = hashlib.scrypt(
        password.encode(),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_SCRYPT_DKLEN,
    )
    salt_b64 = base64.b64encode(salt).decode()
    digest_b64 = base64.b64encode(digest).decode()
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt_b64}${digest_b64}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt_b64, digest_b64 = stored.split("$")
        if scheme != "scrypt":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(digest_b64)
        digest = hashlib.scrypt(
            password.encode(),
            salt=salt,
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=len(expected),
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(digest, expected)


@lru_cache
def dummy_password_hash() -> str:
    """Hash of a random password, for timing-equalized failed logins."""
    return hash_password(base64.b64encode(os.urandom(32)).decode())


@dataclass(frozen=True)
class AdminContext:
    admin_id: uuid.UUID
    tenant_id: uuid.UUID


def create_access_token(admin: AdminContext) -> str:
    settings = get_settings()
    now = datetime.now(UTC)
    claims = {
        "sub": str(admin.admin_id),
        "tenant_id": str(admin.tenant_id),
        "iss": JWT_ISSUER,
        "type": JWT_TYPE,
        "iat": now,
        "exp": now + timedelta(minutes=settings.jwt_expires_minutes),
    }
    return jwt.encode(claims, settings.jwt_secret, algorithm="HS256")


def decode_access_token(token: str) -> AdminContext:
    """Verify signature/issuer/expiry; raise ValueError on any failure."""
    settings = get_settings()
    try:
        claims = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=["HS256"],
            issuer=JWT_ISSUER,
            options={"require": ["sub", "tenant_id", "iss", "exp", "iat"]},
        )
        if claims.get("type") != JWT_TYPE:
            raise ValueError("unexpected token type")
        return AdminContext(
            admin_id=uuid.UUID(str(claims["sub"])),
            tenant_id=uuid.UUID(str(claims["tenant_id"])),
        )
    except (jwt.PyJWTError, ValueError, KeyError) as exc:
        raise ValueError("invalid access token") from exc
