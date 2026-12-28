# Farol AI

AI agent platform for insurance brokerages. It automates the repetitive work
around a brokerage's book of clients — claims intake and follow-up, client
onboarding, renewal outreach and commission reconciliation — over WhatsApp,
with every brokerage's data isolated from every other brokerage.

## Status

Foundation + tenancy + channel slices: package skeleton, local runtime
(Docker Compose with PostgreSQL and Redis), health endpoint,
multi-tenant schema with row-level security, JWT admin auth,
clients/policies CRUD, WhatsApp webhook behind a channel interface
(Evolution API adapter), intent orchestrator with human handoff and
per-call LLM cost tracking, proven by integration tests against real
PostgreSQL.
See [docs/CURRENT_STATE.md](docs/CURRENT_STATE.md) for what exists today,
[docs/domain.md](docs/domain.md) for the domain knowledge and
[docs/architecture.md](docs/architecture.md) for the design.

Architecture decisions:
- [ADR-001: Multi-tenant with row-level security](docs/adrs/ADR-001-multi-tenant-rls.md)
- [ADR-002: WhatsApp channel behind an interface](docs/adrs/ADR-002-whatsapp-channel-interface.md)
- [ADR-003: Commission source — CSV import first](docs/adrs/ADR-003-commission-source.md)

## Run locally

```bash
uv sync
uv run uvicorn app.main:app --reload   # API on http://localhost:8000
curl http://localhost:8000/health
```

Or the full local stack (API + PostgreSQL + Redis):

```bash
export POSTGRES_PASSWORD="$(openssl rand -hex 16)"  # no passwords in the repo
export APP_DB_PASSWORD="$(openssl rand -hex 16)"
docker compose up --build
curl http://localhost:8000/health
```

Configuration is environment-based; see `.env.example`. The app's `.env`
holds only application keys: settings load with `extra="forbid"`, so an
unknown key (a typo, or a Compose-only variable such as
`POSTGRES_PASSWORD`) fails startup instead of being silently ignored.
Keep Compose variables in your shell environment or a separate file
passed explicitly (`docker compose --env-file .env.compose up`) — never
in the app's `.env`, even though Compose also reads a file named `.env`
for interpolation.

## Develop

```bash
uv run ruff check app tests
uv run mypy app
uv run pytest tests/unit tests/integration -q
```

Conventions for contributors and coding agents: [CLAUDE.md](CLAUDE.md).
