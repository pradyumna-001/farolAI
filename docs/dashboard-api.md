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
