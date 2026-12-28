# ADR-002: WhatsApp channel behind an interface

Status: accepted (foundation slice; webhook lands in the channel slice)

## Context

WhatsApp is the primary channel: clients report claims there, brokers run
onboarding commands there, renewal outreach goes out there. WhatsApp access
requires a provider (official API or a gateway such as Evolution API), and
providers differ in webhooks, media handling, session management and
pricing. Provider churn is likely over the product's life; agent logic
(claims flow, onboarding, renewal) must not churn with it.

## Decision

All WhatsApp access goes through a channel interface in `app/services/`:

- Inbound: the webhook route normalizes provider payloads into internal
  message events (tenant, sender, text/media, provider message id) before
  any agent sees them.
- Outbound: agents and services send through the interface
  (text, media, template where supported); the provider adapter is the
  only code that knows provider APIs, credentials or session quirks.
- Delivery failures are typed results at the interface boundary
  (fail visible), never silent drops; retries and idempotency keys live in
  the adapter.
- A dedicated number per brokerage is an operational requirement tracked
  outside the code; the interface must not assume a single global sender.

## Consequences

- Swapping providers means writing one adapter and re-proving the channel
  slice (real conversation on a test number), not touching agents.
- The channel slice proves the interface with a real sandbox conversation
  and a routing log, no mock in the main path.
- Provider-specific features (e.g. interactive buttons) are exposed as
  optional capabilities on the interface, with a text fallback.
