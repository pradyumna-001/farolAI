# Integration tests

Real-dependency tests. The PostgreSQL suite spins an ephemeral
PostgreSQL via the `pgserver` dev dependency (no Docker needed), runs
the Alembic migrations from scratch as the owner role, and exercises
row-level security and the admin API as the `farolai_app` role.

```bash
uv run pytest tests/integration -q
```

Unit tests live in `tests/unit/` and need no services.
