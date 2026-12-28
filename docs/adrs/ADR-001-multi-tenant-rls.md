# ADR-001: Multi-tenant with row-level security per brokerage

Status: accepted (foundation slice; schema lands in the tenancy slice)

## Context

Farol AI serves many insurance brokerages from one deployment. Each
brokerage's clients, policies, claims and conversations are confidential
business data. A query bug that leaks one brokerage's book to another is
an existential trust failure, not a cosmetic bug.

The predecessor system was implicitly single-tenant. Rebuilding it
single-tenant and retrofitting isolation later would mean rewriting every
data-access path under production pressure.

## Decision

Multi-tenant from day one, enforced in PostgreSQL:

- Every tenant-owned table carries `tenant_id` (the brokerage).
- Row-level security (RLS) policies filter on `tenant_id`; the application
  sets the tenant context per transaction (`SET LOCAL`), never globally.
- The application database role has no `BYPASSRLS`; migrations run under a
  separate role.
- Tenant tables use `FORCE ROW LEVEL SECURITY` and the application role must
  not own them, so table ownership can never bypass the policies.
- Application code also scopes queries by tenant (defense in depth), but
  RLS is the guarantee that holds when application code forgets.

## Consequences

- The tenancy slice must prove isolation with an integration test against
  real PostgreSQL: brokerage A cannot read brokerage B's client, even with
  a query that omits the tenant filter.
- Background workers and schedulers must carry an explicit tenant context
  per job; there is no ambient "current tenant".
- Cross-tenant analytics, if ever needed, get their own read path and ADR
  instead of weakening these policies.
