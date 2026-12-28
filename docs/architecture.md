# Architecture

Farol AI is a multi-tenant agent platform for insurance brokerages. Each
brokerage is a tenant; its clients, policies, claims and conversations are
isolated from every other tenant (ADR-001). Agents talk to clients and
brokers over WhatsApp through a channel interface, so the messaging
provider can change without touching agent logic (ADR-002).

## Layout

```
app/
  agents/     claims, onboarding, renewal, commissioning, orchestrator
  api/routes/ HTTP routes (health today; webhook/admin later)
  core/       config, context, logging, security
  db/         models and session (tenant-scoped)
  graph/      typed agent graph state and builders
  prompts/    versioned prompts
  schemas/    request/response and domain schemas
  services/   business services (claims, commissions, notifications, LLM)
  workers/    scheduler and background pollers
  main.py     FastAPI entrypoint
tests/unit/         fast tests, no external services
tests/integration/  real-dependency tests (PostgreSQL, Redis)
docs/adrs/          architecture decision records
```

## Principles

- **Fail visible.** Errors surface at service boundaries as typed results;
  an agent never invents a number, a status or a confirmation.
- **Cost is tracked.** Every LLM call path records its cost; no feature
  ships blind to what one run costs.
- **Proof per slice.** Each slice lands with tests or a real run whose
  numbers are recorded in the pull request. Seeded numbers are not
  measurement.
- **Tenant isolation from day one.** Retrofitting multi-tenancy after
  single-tenant code exists means rewriting data access; see ADR-001.
