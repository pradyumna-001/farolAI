# Current state

Foundation (F0) + tenancy (F1) + channel/orchestrator (F2) + claims (F3) + onboarding/renewal (F4/F5) + commissions (F6) + memory/docs (F7) + dashboard read API + approvals queue (F9) slices. What exists today, verified by
tests:

- `app/` package: `agents/`, `api/routes/`, `core/`, `db/`, `graph/`,
  `prompts/`, `schemas/`, `services/`, `workers/`, `main.py`, `cli.py`.
- Environment-based settings in `app/core/config.py` (see `.env.example`);
  typed DSNs and a closed `APP_ENV` set, so invalid env fails startup.
  Two database roles: the app connects as `farolai_app` (no `BYPASSRLS`,
  owns no tenant tables) via `DATABASE_URL`; migrations run as the owner
  via `MIGRATION_DATABASE_URL`.
- `GET /health` returns `{"status": "ok", "version": ..., "env": ...}`.
  It reports process liveness only; it does not claim database or Redis
  connectivity that is not checked yet.
- Tenancy schema (`tenants`, `admin_users`, `clients`, `policies`) with
  `tenant_id` on every tenant-owned table and composite foreign keys
  that make cross-tenant references impossible. Alembic migrations in
  `alembic/versions/` run from scratch on real PostgreSQL; the initial
  migration creates the `farolai_app` role (password from
  `FAROLAI_APP_PASSWORD`, never stored in the repo).
- Row-level security: `ENABLE` + `FORCE` on all tenant tables, one
  `tenant_isolation` policy keyed on the per-transaction
  `app.current_tenant_id` setting. No setting matches no rows.
  Integration tests against real PostgreSQL prove brokerage A cannot
  read, update, delete or plant brokerage B's rows — including with a
  query that omits the tenant filter.
- Admin auth: scrypt password hashes, JWT (HS256) login at
  `POST /auth/login`. The app role cannot read `admin_users` directly;
  login goes through the `farolai_login_lookup` SECURITY DEFINER
  function. First brokerage + admin are created by the operator CLI
  (`python -m app.cli create-tenant`) over the owner DSN.
- Admin CRUD: `/admin/clients` and `/admin/policies`
  (create/list/get/patch/delete), tenant taken from the signed token,
  cross-tenant rows answer 404. Deleting a client deletes its policies
  (foreign-key cascade).
- `docker-compose.yml`: API + one-shot migrate service + PostgreSQL 16 +
  Redis 7 with healthchecks (PostgreSQL/Redis on loopback only). Not yet
  verified by a real `docker compose up` run; that proof is pending the
  CI docker job. Migrations require a superuser migration role (the
  Compose default) because they create roles and re-own definer
  functions; on managed PostgreSQL pre-create the roles accordingly.
- Tooling: uv (`uv.lock`), ruff, mypy (strict, on `app`), pytest unit
  tests plus real-PostgreSQL integration tests (`pgserver` dev
  dependency, no Docker needed).

- WhatsApp channel behind an interface (ADR-002): Evolution API adapter
  is the only provider-aware code; `POST /webhooks/whatsapp/evolution`
  requires a shared secret outside local/test, resolves the brokerage
  from the instance name through a definer function, persists
  conversation + message idempotently (provider message id dedupe),
  and replies through the channel. Send failures are recorded as
  outbound messages with `status='failed'`. Not yet proven against a
  real WhatsApp number: no test chip is available yet, so the main
  path is proven with the fake channel on real PostgreSQL and the
  Evolution adapter against a mocked HTTP transport.
- Minimal orchestrator: deterministic Portuguese intent rules
  (claim/onboarding/renewal/human/greeting) run before any model call;
  unknown intent falls through to the LLM when configured, else a
  menu. Routing decisions persist as `conversations.intent` plus a
  `route:<intent>` system message. Human handoff
  (`POST /admin/conversations/{id}/handoff`) silences the bot while
  inbound keeps persisting; `return-to-bot` resumes it.
- LLM access (`app/services/llm.py`): one OpenAI-compatible endpoint
  from env config; every completed call records model, tokens and
  cost in cents (`llm_calls`, RLS-protected), summable per
  conversation at `GET /admin/conversations/{id}/llm-cost`. No real
  provider call has been made yet (no key configured in this slice's
  proof; fake LLM fixture numbers are asserted as recorded sums).

- Claims agent: LangGraph graph (`collect_info` multi-turn FNOL ->
  `classify` simple/severe -> `open_claim` with protocol, or
  `escalate` to a human with a structured summary; `relay`/`close`
  admin actions) with typed state persisted in the `claims` table
  (RLS-protected) and versioned prompts in `app/prompts/claims.py`.
  Classification is deterministic keyword rules ported from the
  previous prototype's design; the LLM classify prompt is versioned
  but not wired yet. E2E proven on real PostgreSQL with the fake
  channel: simple claim FNOL to closure, severe claim escalation with
  bot silence afterwards. Real-WhatsApp proof still owed (no chip).

- Onboarding: `/register` (or `/cadastrar`) starts a durable flow
  session collecting client + policy one field per turn (document and
  date validated, invalid answers re-asked); completion creates/links
  the client and policy under the tenant and links the conversation.
  `/cancel` (or `/cancelar`) aborts and creates nothing.
- Renewal: `python -m app.workers.renewal --once` (or daily loop)
  sends the 60/30-day cadence to clients whose active policies end in
  the window, idempotent per policy/cadence/end date, failures
  recorded (no phone/instance) instead of skipped. Candidates come
  from a definer function; sends run inside each tenant's context.
  Replies are qualified deterministically (interested -> qualified,
  declined -> declined). Simulated-clock integration proof included;
  real-WhatsApp delivery still owed (no chip).

- Commissions (ADR-003): CSV statement import first (tolerant parser:
  PT/EN headers, semicolon/comma, decimal commas; per-row errors;
  idempotent re-import), consolidation per insurer/competence in exact
  cents, NFS-e issuance through a provider interface (Focus NFe
  adapter, sandbox default, token from env; failures recorded, never
  faked). No insurer credentials are stored. Real portal CSV and real
  Focus sandbox issuance are still owed (no test portal access).

- Client memory V1: structured per-client facts (`client_facts`,
  RLS-protected, pgvector `vector(384)` embedding column) extracted
  deterministically from conversation turns or added by the broker,
  retrieved by cosine distance into agent replies (LLM prompt block,
  or a direct recorded-fact answer without an LLM). V1 embedding is a
  local hashed bag-of-words — lexical, not semantic; a provider
  embedding can replace the generator without schema change. Labeled
  retrieval eval in the integration suite: precision@1 = 5/5 on the
  synthetic fixture set.
- Domain knowledge ported clean into `docs/domain.md` (thesis, use
  cases, conversation guides, holds-vs-discarded review); no personal
  or client data anywhere in the repository.

- Insurer portal spike (ADR-004, proposed): credential vault with
  envelope encryption, per-tenant wrapping keys, master-key rotation
  and TOTP generation, plus a per-insurer access-route decision
  (API / RPA / manual CSV) and statement-page extraction into the
  ADR-003 parser — all proven by unit tests against a labeled
  synthetic fixture. No real portal login yet: no test/sandbox
  account exists, and no real credential is stored.

- Dashboard read API (`/dashboard/*`, issue #29): home KPIs, commissions
  by insurer with divergence rows (unmatched policy / nonpositive
  commission / premium mismatch), active/escalated claims, clients list
  with counts, client file (policies, claims, conversations, memory
  facts), agent status with recent logs derived from persisted events.
  Tenant-scoped via JWT + RLS; integration tests on real PostgreSQL prove
  brokerage B sees none of A's rows and A's client file answers 404 to B.
  Contract for the frontend repository: `docs/dashboard-api.md`.

- Approvals queue (issue #30): `approval_requests` + append-only
  `approval_audit` (RLS-protected), state machine
  pending/approved/rejected/expired with execution tracked separately
  (failed executions stay visible). Producers wired: NFS-e issuance is
  gated (`POST /admin/invoices` answers 202 with a pending approval; the
  provider runs only on approve), claim escalation via
  `POST /admin/claims/{id}/escalate`, and a daily report built from the
  tenant's KPIs (`POST /dashboard/approvals/daily-report`) sent over
  WhatsApp to the configured broker number on approve. Approvals waiting
  beyond the threshold notify the broker on WhatsApp once
  (`POST /dashboard/approvals/notify-stale` sweep). E2E proof per kind on
  real PostgreSQL with fake provider/channel, including expired approvals
  never executing and cross-tenant approve/reject answering 404. Caveats:
  no scheduler yet (expiry/notification sweeps are lazy/endpoint-driven),
  the automatic severe-claim safety escalation stays immediate and
  ungated, and real Focus/WhatsApp delivery is still owed.

- Settings + audit trail (dashboard screens): `GET /dashboard/settings`
  (tenant profile, integration configured-state for WhatsApp / Focus
  NFe / LLM / insurer portals, team, retention policy),
  `PATCH /dashboard/settings/profile` (rename, slug immutable, audited)
  and `GET /dashboard/audit` + `GET /dashboard/audit/export` (unified
  append-only trail: `approval_audit` union `audit_events`, filters,
  CSV export with per-row sha256 and formula-injection guard, the
  export itself audited). Secret values are never serialized, only
  configured state; insurer portals honestly report unconfigured
  (ADR-004 spike, no persisted credential store). `audit_events` is
  SELECT+INSERT only for the app role; `tenants` rename and
  `admin_users` team reads are column-level grants (`password_hash`
  unreachable). Retention (`AUDIT_RETENTION_YEARS`, default 5) is a
  declared policy note only — no deletion/legal-hold job enforces it
  yet (issue #40). Contract: `docs/dashboard-api.md`.

What does not exist yet: real-channel proof on a WhatsApp test
number, one real insurer portal CSV consolidated, one real Focus
sandbox NFS-e, CI workflows (GitHub App permission), frontend.
