"""Admin login.

The lookup runs through the ``farolai_login_lookup`` SECURITY DEFINER
function: the app role cannot read admin_users directly, so password
hashes are never enumerable from the application connection. Unknown
email, inactive admin and wrong password all return the same 401, and
the unknown-email path still pays the scrypt cost (dummy hash) so the
response time does not reveal which emails exist.
"""

from fastapi import APIRouter, HTTPException, status
from sqlalchemy import text

from app.core.security import (
    AdminContext,
    create_access_token,
    dummy_password_hash,
    verify_password,
)
from app.db.session import plain_session
from app.schemas.auth import LoginRequest, TokenResponse

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/login", response_model=TokenResponse)
async def login(payload: LoginRequest) -> TokenResponse:
    async with plain_session() as session:
        row = (
            await session.execute(
                text("SELECT * FROM farolai_login_lookup(:email)"),
                {"email": payload.email},
            )
        ).first()

    if row is None or not row.is_active:
        verify_password(payload.password, dummy_password_hash())
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid credentials",
        )
    if not verify_password(payload.password, row.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid credentials",
        )

    admin = AdminContext(admin_id=row.admin_id, tenant_id=row.tenant_id)
    return TokenResponse(access_token=create_access_token(admin))
