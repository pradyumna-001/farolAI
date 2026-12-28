# Current state

Foundation slice (F0). What exists today, verified by tests:

- `app/` package skeleton: `agents/`, `api/routes/`, `core/`, `db/`, `graph/`,
  `prompts/`, `schemas/`, `services/`, `workers/`, `main.py`.
- Environment-based settings in `app/core/config.py` (see `.env.example`);
  typed DSNs and a closed `APP_ENV` set, so invalid env fails startup.
- `GET /health` returns `{"status": "ok", "version": ..., "env": ...}`.
  It reports process liveness only; it does not claim database or Redis
  connectivity that is not checked yet.
- `docker-compose.yml`: API + PostgreSQL 16 + Redis 7 with healthchecks
  (PostgreSQL/Redis on loopback only). Not yet verified by a real
  `docker compose up` run; that proof is pending the CI docker job.
- Tooling: uv (`uv.lock`), ruff, mypy (strict, on `app`), pytest unit tests.

What does not exist yet (next slices, in order): tenancy schema with
row-level security and admin CRUD, WhatsApp webhook and orchestrator,
claims agent, onboarding, renewal outreach, commissioning, client memory.
No migrations, auth or webhook in this slice.
