"""Row-level security per tenant + login/bootstrap definer functions.

Every tenant table gets ``ENABLE`` + ``FORCE ROW LEVEL SECURITY`` with a
single ``tenant_isolation`` policy keyed on the per-transaction setting
``app.current_tenant_id`` (set by ``app.db.session.tenant_session``).
With no setting, ``nullif(..., '')`` yields NULL and the policy matches
no rows: forgetting the tenant context fails closed, never open.

Login and first-tenant bootstrap happen before any tenant context
exists, so they go through ``SECURITY DEFINER`` functions owned by a
dedicated ``farolai_auth`` role (NOLOGIN, BYPASSRLS, SELECT/INSERT on
tenants/admin_users only):

- ``farolai_login_lookup(email)`` — EXECUTE granted to the app role
  only. The app role has no direct grant on admin_users, so it cannot
  enumerate password hashes; it can only look up the one email being
  authenticated.
- ``farolai_bootstrap_tenant(...)`` — EXECUTE granted to the migration
  user only, never to the app role. Used by the operator CLI
  (``python -m app.cli create-tenant``) over the owner DSN.

Creating a BYPASSRLS role and re-owning functions requires a superuser
migration role (the Docker Compose default). On managed PostgreSQL,
pre-create both roles with these attributes and run migrations as a
superuser-equivalent, or this migration fails loudly instead of
installing a weaker isolation model.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-28
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "farolai_app"
AUTH_ROLE = "farolai_auth"
TENANT_EXPR = "nullif(current_setting('app.current_tenant_id', true), '')::uuid"

# table -> column compared against the tenant setting
POLICIES = {
    "tenants": "id",
    "admin_users": "tenant_id",
    "clients": "tenant_id",
    "policies": "tenant_id",
}


def upgrade() -> None:
    for table, column in POLICIES.items():
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} "
            f"USING ({column} = {TENANT_EXPR}) "
            f"WITH CHECK ({column} = {TENANT_EXPR})"
        )

    op.execute(
        f"""
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{AUTH_ROLE}') THEN
                CREATE ROLE {AUTH_ROLE} NOLOGIN NOSUPERUSER BYPASSRLS
                    NOCREATEDB NOCREATEROLE;
            END IF;
        END
        $$
        """
    )
    op.execute(f"ALTER ROLE {AUTH_ROLE} NOLOGIN NOSUPERUSER BYPASSRLS NOCREATEDB NOCREATEROLE")
    op.execute(f"GRANT USAGE ON SCHEMA public TO {AUTH_ROLE}")
    op.execute(f"GRANT SELECT, INSERT ON tenants, admin_users TO {AUTH_ROLE}")

    op.execute(
        """
        CREATE FUNCTION farolai_login_lookup(p_email text)
        RETURNS TABLE (
            admin_id uuid,
            tenant_id uuid,
            password_hash text,
            is_active boolean
        )
        LANGUAGE sql
        SECURITY DEFINER
        SET search_path = ''
        AS $$
            SELECT id, tenant_id, password_hash, is_active
            FROM public.admin_users
            WHERE email = pg_catalog.lower(p_email)
        $$
        """
    )
    op.execute(f"ALTER FUNCTION farolai_login_lookup(text) OWNER TO {AUTH_ROLE}")
    op.execute("REVOKE ALL ON FUNCTION farolai_login_lookup(text) FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION farolai_login_lookup(text) TO {APP_ROLE}")

    op.execute(
        """
        CREATE FUNCTION farolai_bootstrap_tenant(
            p_name text,
            p_slug text,
            p_email text,
            p_password_hash text
        )
        RETURNS TABLE (tenant_id uuid, admin_id uuid)
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = ''
        AS $$
        DECLARE
            new_tenant_id uuid := pg_catalog.gen_random_uuid();
            new_admin_id uuid := pg_catalog.gen_random_uuid();
        BEGIN
            INSERT INTO public.tenants (id, name, slug)
            VALUES (new_tenant_id, p_name, p_slug);
            INSERT INTO public.admin_users (id, tenant_id, email, password_hash)
            VALUES (new_admin_id, new_tenant_id, pg_catalog.lower(p_email), p_password_hash);
            RETURN QUERY SELECT new_tenant_id, new_admin_id;
        END
        $$
        """
    )
    op.execute(
        f"ALTER FUNCTION farolai_bootstrap_tenant(text, text, text, text) OWNER TO {AUTH_ROLE}"
    )
    op.execute(
        "REVOKE ALL ON FUNCTION farolai_bootstrap_tenant(text, text, text, text) FROM PUBLIC"
    )
    # The operator CLI runs as the migration user; grant it EXECUTE.
    # Deliberately no grant to the app role.
    op.execute(
        """
        DO $$
        BEGIN
            EXECUTE format(
                'GRANT EXECUTE ON FUNCTION '
                'farolai_bootstrap_tenant(text, text, text, text) TO %I',
                current_user
            );
        END
        $$
        """
    )


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS farolai_bootstrap_tenant(text, text, text, text)")
    op.execute("DROP FUNCTION IF EXISTS farolai_login_lookup(text)")
    op.execute(f"REVOKE SELECT, INSERT ON tenants, admin_users FROM {AUTH_ROLE}")
    for table in POLICIES:
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {table}")
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
    # farolai_auth is cluster-level; intentionally not dropped (see 0001).
