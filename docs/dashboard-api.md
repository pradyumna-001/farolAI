# Dashboard API contract (broker panel backend)

For the dashboard frontend repository. Base URL is the API origin; every
endpoint requires `Authorization: Bearer <JWT>` from `POST /auth/login`.
The tenant is taken from the signed token only — there is no tenant
parameter. A row from another tenant answers 404 (detail) or is absent
(lists). Money is always integer cents (`*_cents`); LLM cost is a decimal
string in cents. Timestamps are timezone-aware ISO 8601. List endpoints
return `{items, total, limit, offset}` (`limit` 1–200, default 50).

Example payloads below come from the seeded fixture tenant in
`tests/integration/test_dashboard.py` (synthetic fixture data, competence
`2099-01`; ids abbreviated). They are contract examples, not measurements.

## Read endpoints (issue #29)

### `GET /dashboard/overview?competence=YYYY-MM`

Home KPIs. `competence` defaults to the current month (UTC).

```json
{
  "competence": "2099-01",
  "clients_total": 1,
  "policies_by_status": {"active": 1},
  "claims_by_stage": {"escalated": 1},
  "claims_active": 1,
  "claims_escalated": 1,
  "conversations_by_status": {"bot": 1},
  "commission_rows": 3,
  "premium_cents": 349900,
  "commission_cents": 53000,
  "divergences": 2,
  "invoices_by_status": {},
  "pending_approvals": 0,
  "llm_calls_30d": 1,
  "llm_cost_cents_30d": "1.2500"
}
```

### `GET /dashboard/commissions?competence=&insurer=&limit=&offset=`

Per-insurer consolidation for the competence plus paginated divergence
rows. A commission row diverges when it is not matched to a policy
(`unmatched_policy`), its commission is not positive
(`nonpositive_commission`), or its premium differs from the linked
policy's premium (`premium_mismatch`). There is no expected-commission
model yet, so no expected values are invented.

```json
{
  "competence": "2099-01",
  "insurers": [
    {"insurer": "Fixture Seguros", "rows": 3, "premium_cents": 349900,
     "commission_cents": 53000, "divergences": 2}
  ],
  "total_premium_cents": 349900,
  "total_commission_cents": 53000,
  "divergences": {
    "items": [
      {"commission_id": "<uuid>", "insurer": "Fixture Seguros",
       "competence": "2099-01", "policy_id": null,
       "policy_number": "DASH-A-UNKNOWN", "client_name": null,
       "premium_cents": 10000, "commission_cents": 0,
       "reasons": ["unmatched_policy", "nonpositive_commission"]}
    ],
    "total": 2, "limit": 50, "offset": 0
  }
}
```

### `GET /dashboard/claims?stage=active|collecting|classified|open|escalated|closed&limit=&offset=`

Default `stage=active` means every stage except `closed`. Items are the
admin claim shape (`id`, `tenant_id`, `conversation_id`, `client_id`,
`policy_id`, `claim_type`, `severity`, `stage`, `description`,
`location`, `collected_info`, `protocol`, `summary`, timestamps).
Internal `collected_info` keys (prefixed `_`) are stripped.

### `GET /dashboard/clients?search=&limit=&offset=`

Client rows (`id`, `tenant_id`, `name`, `document`, `email`, `phone`,
timestamps) plus `policies_active`, `claims_active` and
`last_conversation_at`. `search` matches name/document/email
(case-insensitive substring).

### `GET /dashboard/clients/{client_id}?sublimit=50`

Client file: `{client, policies, claims, conversations, facts}`, each
list newest first and capped at `sublimit` (1–200). 404 when the client
does not exist in the caller's tenant.

### `GET /dashboard/agent?limit=50`

Agent status: WhatsApp `channels` (`id`, `provider`, `instance_name`,
`phone_number`, `is_active`), `conversations_by_status`,
`pending_approvals`, LLM calls/cost for 24h and 30d, `last_message_at`,
`last_llm_call_at`, and `recent_logs`. There is no separate log table;
log entries are derived from persisted events and label their `source`:
`system_message`, `failed_message` or `failed_invoice`, each with `at`,
`kind` and `detail`.

## Approvals queue (issue #30)

Pending broker decisions. Kinds: `invoice_issue` (NFS-e issuance),
`claim_escalation`, `daily_report`. States: `pending`, `approved`,
`rejected`, `expired`; execution is tracked separately
(`not_executed`, `executed`, `failed`, `discarded`).

- `GET /dashboard/approvals?status=&kind=&limit=&offset=` — envelope of
  approval rows: `id`, `tenant_id`, `kind`, `payload`, `status`,
  `requested_by`, `decided_by`, `decided_at`, `decision_note`,
  `expires_at`, `execution_status`, `executed_at`, `execution_result`,
  `execution_error`, `notified_at`, timestamps.
- `GET /dashboard/approvals/{id}` — one approval plus `audit`: the full
  trail (`action`, `actor_id`, `detail`, `created_at`), oldest first.
  404 cross-tenant.
- `POST /dashboard/approvals/{id}/approve` — body `{"note": "..."}` is
  optional. Executes the action after recording the decision; the
  response is the approval with `execution_status` `executed` or
  `failed` (with `execution_error`). 409 when already decided or
  expired; expired approvals never execute. 404 cross-tenant.
- `POST /dashboard/approvals/{id}/reject` — discards the action
  (`execution_status: "discarded"`). Same 404/409 rules.
- `POST /dashboard/approvals/daily-report` — enqueues today's daily
  report (built from the tenant's KPIs) for approval; 201 with the
  approval. On approve it is sent over WhatsApp to the configured broker
  number.
- `POST /dashboard/approvals/notify-stale` — sweep: WhatsApp-notifies the
  broker about approvals pending beyond the configured threshold
  (once each). Returns `{"notified": <count>}`.

Producers: `POST /admin/invoices` now answers **202** with the pending
approval instead of issuing immediately — the NFS-e provider is called
only after approval (duplicate insurer/competence still 409, no
commissions still 422). `POST /admin/claims/{id}/escalate` enqueues a
claim-escalation approval (202); approval sets the claim `escalated` and
hands the conversation to a human. The automatic severe-claim safety
escalation in the claims graph remains immediate and is not gated.

## Settings and integrations

### `GET /dashboard/settings`

Brokerage profile, integration state, team and audit-retention policy.
Integration entries report configured state only — secret values are
never serialized, only whether credentials are present.

- `whatsapp`: `configured` when an active channel instance exists and
  the Evolution API key is set; `credentials_configured` mirrors the key
  alone. `detail` is the most recent active instance (or the most
  recent instance at all, or `null`): `provider`, `instance_name`,
  `phone_number`, `is_active`.
- `invoice_provider`: `configured`/`credentials_configured` when the
  Focus NFe token is set. `detail`: `provider: "focus_nfe"`,
  `environment` (`sandbox` when the base URL is the homologation host,
  else `production`), `taker_document_configured`.
- `llm`: `configured` when API key and model are set;
  `credentials_configured` mirrors the key alone. `detail.model` is the
  configured model name or `null`.
- `insurer_portals`: always `configured: false`,
  `credentials_configured: false`, `detail: {"stored_credentials": 0}`.
  ADR-004 is a spike and there is no persisted credential store yet; the
  screen must not imply stored portal credentials exist.

`team` lists the tenant's admins (`id`, `email`, `is_active`,
`created_at`) — password hashes are never exposed. `retention` is
`{years, note}`: the declared audit-retention policy
(`AUDIT_RETENTION_YEARS`, default 5) with an end-user note in pt-BR. It
is a policy statement only: no deletion or legal-hold job enforces it
yet (issue #40).

Fixture example (seeded tenant in
`tests/integration/test_settings_audit.py`, sentinel credentials in env,
ids/timestamps abbreviated):

```json
{
  "tenant": {"id": "<uuid>", "name": "Brokerage A", "slug": "brokerage-a",
             "created_at": "<iso8601>", "updated_at": "<iso8601>"},
  "integrations": [
    {"key": "whatsapp", "configured": true, "credentials_configured": true,
     "detail": {"provider": "evolution", "instance_name": "settings-a",
                "phone_number": "5511999991111", "is_active": true}},
    {"key": "invoice_provider", "configured": true,
     "credentials_configured": true,
     "detail": {"provider": "focus_nfe", "environment": "sandbox",
                "taker_document_configured": true}},
    {"key": "llm", "configured": true, "credentials_configured": true,
     "detail": {"model": "fixture-model-x"}},
    {"key": "insurer_portals", "configured": false,
     "credentials_configured": false, "detail": {"stored_credentials": 0}}
  ],
  "team": [{"id": "<uuid>", "email": "admin@brokerage-a.example",
            "is_active": true, "created_at": "<iso8601>"}],
  "retention": {"years": 5, "note": "Registros de auditoria mantidos por 5 anos; trilha append-only (somente inclusão, sem edição ou exclusão pela aplicação)."}
}
```

### `PATCH /dashboard/settings/profile`

Body `{"name": "..."}` renames the brokerage: the name is trimmed and
must have 1–200 characters after trimming (422 otherwise). The slug is
immutable. Answers the tenant object and writes a
`tenant_profile_updated` audit event (`entity_type: "tenant"`, detail
with `name` and `previous_name`).

## Audit trail and regulatory export

### `GET /dashboard/audit?action=&entity_type=&actor_type=&date_from=&date_to=&limit=&offset=`

Unified, append-only audit trail, newest first: approval decisions
(normalized from `approval_audit` with `entity_type: "approval"`,
`entity_id` the approval id, `entity_label` the approval kind,
`actor_type` `human` when an admin acted, else `system`) unioned with
`audit_events` (settings changes, exports, future dashboard actions).
Response is `{items, total, limit, offset, retention}`; each item is
`{id, at, actor_type, actor_id, actor_email, action, entity_type,
entity_id, entity_label, detail}`. `actor_type` filter accepts `human`
or `system`; unfiltered, `agent` rows from `audit_events` also appear.
`date_from`/`date_to` are inclusive ISO 8601 bounds; naive values are
read as UTC. `limit` 1–200, default 50.

Fixture example (seeded 2020 rows in
`tests/integration/test_settings_audit.py`, ids abbreviated):

```json
{
  "items": [
    {"id": "<uuid>", "at": "2020-01-02T10:00:00Z", "actor_type": "human",
     "actor_id": "<uuid>", "actor_email": "admin@brokerage-a.example",
     "action": "approved", "entity_type": "approval",
     "entity_id": "<uuid>", "entity_label": "daily_report",
     "detail": {"fixture": "approved"}}
  ],
  "total": 5, "limit": 50, "offset": 0,
  "retention": {"years": 5, "note": "Registros de auditoria mantidos por 5 anos; trilha append-only (somente inclusão, sem edição ou exclusão pela aplicação)."}
}
```

### `GET /dashboard/audit/export` (same filters, no limit/offset)

`text/csv` attachment (`audit-export.csv`), newest first, capped at
the 10,000 most recent matching rows; the
`X-Audit-Export-Truncated` header is `true` when the cap cut rows. Columns: `at, actor_type,
actor_email, action, entity_type, entity_id, entity_label, detail,
row_hash`. `detail` is compact JSON with sorted keys. `row_hash` is
the sha256 hex of the canonical fields — `at` (ISO 8601), `actor_type`,
`actor_email`, `action`, `entity_type`, `entity_id`, `entity_label`,
`detail` (compact JSON), empty string for nulls — joined by the unit
separator U+001F and UTF-8 encoded, computed over raw values. Cells
starting with `=`, `+`, `-` or `@` are prefixed with `'` against
spreadsheet formula injection. The export itself is audited first
(`action: "audit_exported"`, `entity_type: "audit_export"`, detail with
the filters used), so the event is included in the file whenever the
filters match it.
