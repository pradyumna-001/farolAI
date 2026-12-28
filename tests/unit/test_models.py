from app.db.base import Base
from app.db.models import AdminUser, Client, Policy, Tenant  # noqa: F401


def test_tenant_owned_tables_carry_tenant_id() -> None:
    for table_name in ("admin_users", "clients", "policies"):
        table = Base.metadata.tables[table_name]
        assert "tenant_id" in table.columns, table_name
        assert not table.columns["tenant_id"].nullable


def test_policy_client_fk_is_composite_same_tenant() -> None:
    fks = {
        tuple(sorted(c.name for c in fk.columns))
        for fk in Base.metadata.tables["policies"].foreign_key_constraints
    }
    assert ("client_id", "tenant_id") in fks
