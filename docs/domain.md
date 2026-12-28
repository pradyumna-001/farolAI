# Domain knowledge

Distilled from the previous prototype's research and design work,
reviewed for what still holds. No personal or client data: examples
are generic.

## Thesis

Small Brazilian insurance brokerages run on WhatsApp and manual
reconciliation. The repetitive work is predictable:

- claims intake is copy-paste between the client, the broker and the
  insurer;
- onboarding a client and their policy is form-filling over chat;
- renewal outreach depends on someone remembering dates;
- commission reconciliation is portal-by-portal spreadsheet work,
  followed by issuing an NFS-e per insurer;
- the broker knows a fraction of the book personally, so service
  quality depends on memory instead of records.

Farol AI automates that work over WhatsApp, per brokerage, with a
human always one message away. The unit of value is broker time
returned and renewals not lost, not "AI" as a feature.

## Actors

- **Brokerage (tenant)** — owns clients, policies, conversations,
  claims, commissions. Data isolation between brokerages is absolute
  (ADR-001).
- **Broker / admin** — operates the admin API, takes over
  conversations (handoff), relays claim updates, imports commission
  statements, issues invoices.
- **Client (insured)** — talks on WhatsApp: reports claims, registers,
  answers renewal outreach.
- **Insurer** — issues policies, pays commissions, receives NFS-e.
  Reached through portals/statements, not assumed to have an API
  (ADR-003).

## Use cases, in slice order

1. **Claims (sinistro)** — FNOL collection one question at a time
   (what, when, where, plate), severity classification, simple claims
   opened with a protocol, severe claims (third-party collision,
   total theft, fire, victim/injury, structural damage) escalated to
   a human immediately with a structured summary and emergency
   guidance. Broker relays updates; closure is explicit.
2. **Onboarding** — broker-driven registration over conversation
   (`/register`, `/cancel`): client identity (CPF/CNPJ validated) and
   policy facts land structured in the database under the right
   tenant, linked to the conversation.
3. **Renewal** — proactive 60/30-day cadence before policy end,
   idempotent per policy/window, reply qualification
   (interested/declined recorded, never guessed).
4. **Commissions** — statement import (CSV first, ADR-003),
   consolidation per insurer/competence in exact cents, NFS-e
   issuance through a provider interface.
5. **Client memory** — structured facts per client (preferences,
   profile, policy/claim context) retrieved into agent replies, so
   service does not depend on the broker remembering.

## Conversation guides (what the prototype validated)

- **One question at a time.** Multi-field asks in one message get
  partial answers; sequential collection completes.
- **Severity before paperwork.** A severe claim escalates first and
  collects details with the human; never make an injured client fill
  a form.
- **Human request always wins.** Any "atendente/humano" phrasing
  stops the bot immediately, in every flow.
- **Protocol numbers build trust.** Every opened claim and issued
  invoice gives the client a reference they can quote.
- **Fail visible, never invent.** Unknown intent gets a menu or a
  human, prices/coverage are never hallucinated, failed sends and
  failed invoices are recorded as failed.
- **Portuguese end-user text, English code/docs.** Clients read
  Portuguese; the repository stays English and public-clean.

## What still holds vs what was discarded

Still holds, and is implemented: multi-tenant isolation from day one,
WhatsApp behind a channel interface, deterministic routing before
model calls, LLM cost recorded per call, structured memory before any
temporal graph, commissions last because portal access is the most
fragile dependency.

Discarded from the prototype: single-tenant assumptions, loose
packages at the repository root, direct provider/LLM calls inside
agents, RPA-first commission collection, and any personal or client
material from field research (kept out of this repository entirely).
