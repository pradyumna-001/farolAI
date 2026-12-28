# ADR-004: Insurer portal access — API first, RPA conditional, credential custody

Status: proposed (spike #23; no real portal login yet — see blocker)

## Context

ADR-003 made manual CSV import the first commission source and deferred
portal automation until credential custody was decided. This spike had to
decide, with evidence, how to access insurer portals for commission
statements: official API vs browser automation (RPA), and how brokerage
credentials would be held.

**Documented blocker:** no test/sandbox insurer portal account exists, and
no real brokerage credential may be used for a spike. A real login +
statement extraction therefore could not be measured. Per the spike's
acceptance criteria, this ADR records the blocker explicitly and proves
everything that can be proven without one: the custody design in code,
the route decision as a function, and extraction into the existing
pipeline against a labeled synthetic fixture.

## Evidence

### Public API availability (checked 2026-12-28, public sources)

- Insurer APIs that exist publicly in Brazil target **distribution**
  (quotation, issuance) for contracted partners, not commission
  statements for small brokerages. Example: Banco do Brasil's insurance
  API is partner-only, requires a partnership contract and a BB account,
  and covers selling specific products.
  (https://www.bb.com.br/site/developers/api-de-seguros/)
- Multi-insurer quotation platforms advertise API integration with
  dozens of insurers — again for quotation/issuance, behind their own
  commercial contract, not a brokerage's commission back office.
  (https://biblue.com.br/solucoes/multicalculo-seguros)
- Open Insurance Brasil (OPIN) standardizes consent-based sharing of
  **policyholder** data between SUSEP-authorized societies; brokerages
  are not direct participants, and commission statements owed to the
  brokerage are not part of the shared data.
  (https://tecnologiaunica.com.br/blog/open-insurance/)
- Market practice confirms the gap: vendors sell portal/extranet
  automation precisely because statements live behind logins, and
  competing products still ask the brokerage to import the statement
  spreadsheet. (https://iagentic.com.br/solucoes/seguros-corretoras,
  https://openethos.com.br/agents/seguros)

Conclusion: there is no public, self-serve API route to commission
statements for a small brokerage today. API access is a per-insurer
commercial negotiation, valuable where it exists, unavailable as a
default.

### Local technical proof (this spike, real test runs)

- Credential vault (`app/services/commissions/credential_vault.py`):
  envelope encryption (AES-256-GCM data key per credential, wrapped by
  a per-tenant HKDF-derived key from a master key held outside the
  database), tenant id bound as authenticated data, master-key rotation
  by re-wrapping, RFC 6238 TOTP generation. 8 unit tests prove
  roundtrip, cross-tenant rejection, wrong-key rejection, tamper
  rejection, rotation, and the RFC 6238 test vector.
- Route decision (`app/services/commissions/portal_source.py`):
  `recommend_route` maps three per-insurer facts (API offered, 2FA type,
  terms-of-use stance) to API / RPA / manual CSV. 7 unit tests cover
  the matrix, fixture login with TOTP, and failure modes.
- Extraction: a labeled synthetic statement page (3 rows, Portuguese
  headers, decimal commas) extracted to CSV and parsed by the existing
  ADR-003 parser with 0 errors, commission total 69,550 cents
  (200.00 + 375.50 + 120.00 BRL, fixture numbers, declared as such).
  Vault-to-portal end to end (seal → open → login → extract → parse)
  proven in one test.
- Failure behavior: wrong password, missing TOTP seed, wrong TOTP, and
  missing statement table each raise a typed error after exactly 1
  attempt — unattended automation must surface, never retry blind
  (account lockout risk).

## Decision

Go / no-go per route:

- **Official API: GO where offered.** First choice per insurer when a
  brokerage's insurer offers statement access under contract. Adapter
  slots into the existing source interface.
- **RPA (Playwright): CONDITIONAL GO.** Only per insurer, only when all
  of: no API route; terms of use do not forbid automation (checked and
  recorded per portal before enabling); 2FA is none or TOTP (SMS/e-mail
  codes and push approvals stay manual — unattended runs would stall or
  cause lockouts); explicit brokerage consent to credential custody.
- **Manual CSV: STAYS** as the default and the fallback for every
  insurer that fails the RPA conditions. ADR-003 stands.

Credential custody model (when RPA is enabled for an insurer):

- Envelope encryption as proven in the vault module; master key in a
  KMS/secret manager outside the database, never in the repo or `.env`
  of a shared host.
- Per-tenant derived wrapping keys + tenant-bound authenticated data,
  on top of the existing RLS table isolation (defense in depth: a
  leaked ciphertext row is useless to another tenant and without the
  master key).
- TOTP seed sealed with the credential; SMS/e-mail 2FA never automated.
- Rotation: master-key rotation by re-wrap (proven); credential
  rotation on brokerage request, staff change, or suspected exposure;
  immediate delete on consent withdrawal.
- Audit: every credential open (decrypt) logged with tenant, insurer,
  purpose, and run id; plaintext never logged, never returned by any
  API, decrypted only in the worker that performs the login.
- Least privilege: where the portal supports it, a dedicated read-only
  portal user per brokerage; one login attempt per run, failures stop
  the run and notify instead of retrying.

## Consequences

- The rest of F8 (portal access service, daily sync, audit) can be
  built against the vault + route decision, but **no real credential is
  stored and no real portal is automated until**: (1) a test/pilot
  brokerage account exists to measure a real login + extraction, and
  (2) terms of use are checked per portal. That measurement closes
  this spike's remaining proof.
- Playwright becomes a worker dependency only when the first RPA
  insurer is enabled; the spike deliberately adds no browser stack yet.
- `cryptography` is now a runtime dependency (vault).
