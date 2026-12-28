# Architecture

Farol AI is a multi-tenant agent platform for insurance brokerages. Each
brokerage is a tenant; its clients, policies, claims and conversations are
isolated from every other tenant (ADR-001). Agents talk to clients and
brokers over WhatsApp through a channel interface, so the messaging
provider can change without touching agent logic (ADR-002).

## Layout

Modules marked *(planned)* are empty packages today; the description is the
intended responsibility, not existing code.

```
app/
  agents/     (planned) claims, onboarding, renewal, commissioning, orchestrator
  api/routes/ HTTP routes (health today; webhook/admin planned)
  core/       config today; context, logging, security (planned)
  db/         (planned) models and session (tenant-scoped)
  graph/      (planned) typed agent graph state and builders
  prompts/    (planned) versioned prompts
  schemas/    (planned) request/response and domain schemas
  services/   (planned) business services (claims, commissions, notifications, LLM)
  workers/    (planned) scheduler and background pollers
  main.py     FastAPI entrypoint
tests/unit/         fast tests, no external services
tests/integration/  (planned) real-dependency tests (PostgreSQL, Redis)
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
