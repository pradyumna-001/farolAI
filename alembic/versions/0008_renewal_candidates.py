"""Renewal candidates definer function.

The renewal worker scans every brokerage's policies, which row-level
security rightly forbids the app role from doing directly. This
SECURITY DEFINER function (owned by ``farolai_auth``) returns only
due renewal candidates: active policies ending within 60 days with no
outreach yet for that cadence window. EXECUTE is granted to the app
role only.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-28
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "farolai_app"
AUTH_ROLE = "farolai_auth"


def upgrade() -> None:
    op.execute(f"GRANT SELECT ON policies, clients, renewal_outreach TO {AUTH_ROLE}")
    op.execute(
        """
        CREATE FUNCTION farolai_renewal_candidates(p_today date)
        RETURNS TABLE (
            tenant_id uuid,
            policy_id uuid,
            client_id uuid,
            client_name text,
            phone text,
            insurer text,
            policy_number text,
            ends_on date,
            cadence_days integer
        )
        LANGUAGE sql
        SECURITY DEFINER
        SET search_path = ''
        AS $$
            SELECT
                p.tenant_id,
                p.id,
                c.id,
                c.name,
                c.phone,
                p.insurer,
                p.policy_number,
                p.ends_on,
                CASE WHEN p.ends_on <= p_today + 30 THEN 30 ELSE 60 END
            FROM public.policies p
            JOIN public.clients c
              ON c.tenant_id = p.tenant_id AND c.id = p.client_id
            WHERE p.status = 'active'
              AND p.ends_on IS NOT NULL
              AND p.ends_on >= p_today
              AND p.ends_on <= p_today + 60
              AND NOT EXISTS (
                  SELECT 1 FROM public.renewal_outreach r
                  WHERE r.tenant_id = p.tenant_id
                    AND r.policy_id = p.id
                    AND r.policy_ends_on = p.ends_on
                    AND r.cadence_days =
                        CASE WHEN p.ends_on <= p_today + 30 THEN 30 ELSE 60 END
              )
        $$
        """
    )
    op.execute(f"ALTER FUNCTION farolai_renewal_candidates(date) OWNER TO {AUTH_ROLE}")
    op.execute("REVOKE ALL ON FUNCTION farolai_renewal_candidates(date) FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION farolai_renewal_candidates(date) TO {APP_ROLE}")


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS farolai_renewal_candidates(date)")
    op.execute(f"REVOKE SELECT ON policies, clients, renewal_outreach FROM {AUTH_ROLE}")
