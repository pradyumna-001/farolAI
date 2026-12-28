"""Operator CLI. Run as the migration/owner role, never from the API.

Usage:
    FAROLAI_ADMIN_PASSWORD=... MIGRATION_DATABASE_URL=... \\
        python -m app.cli create-tenant \\
            --name "Example Brokerage" --slug example \\
            --admin-email admin@example.com

The admin password comes from the environment so it never appears in
shell history or process arguments. Tenant + first admin are created
atomically by the ``farolai_bootstrap_tenant`` definer function, which
the app role cannot execute.
"""

import argparse
import asyncio
import os
import re
import sys

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.core.security import hash_password

_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,79}$")


async def _create_tenant(name: str, slug: str, email: str, password: str) -> None:
    engine = create_async_engine(get_settings().effective_migration_url)
    try:
        async with engine.begin() as connection:
            row = (
                await connection.execute(
                    text(
                        "SELECT * FROM farolai_bootstrap_tenant"
                        "(:name, :slug, :email, :password_hash)"
                    ),
                    {
                        "name": name,
                        "slug": slug,
                        "email": email.strip().lower(),
                        "password_hash": hash_password(password),
                    },
                )
            ).one()
    finally:
        await engine.dispose()
    print(f"tenant_id={row.tenant_id} admin_id={row.admin_id}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="farolai")
    subparsers = parser.add_subparsers(dest="command", required=True)
    create = subparsers.add_parser("create-tenant", help="create a brokerage and its first admin")
    create.add_argument("--name", required=True)
    create.add_argument("--slug", required=True)
    create.add_argument("--admin-email", required=True)
    args = parser.parse_args(argv)

    if args.command == "create-tenant":
        email = args.admin_email.strip().lower()
        local, separator, domain = email.partition("@")
        if not separator or not local or "." not in domain:
            parser.error("--admin-email must be a valid email address")
        if not _SLUG.match(args.slug):
            parser.error("--slug must be lowercase letters, digits, hyphens")
        password = os.environ.get("FAROLAI_ADMIN_PASSWORD", "")
        if len(password) < 12:
            print(
                "FAROLAI_ADMIN_PASSWORD must be set (at least 12 characters)",
                file=sys.stderr,
            )
            return 2
        try:
            asyncio.run(_create_tenant(args.name, args.slug, args.admin_email, password))
        except IntegrityError as exc:
            print(f"create-tenant failed: {exc.orig}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
