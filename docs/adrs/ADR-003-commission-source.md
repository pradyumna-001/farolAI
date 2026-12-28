# ADR-003: Commission source — CSV import first, adapters behind an interface

Status: accepted (spike slice; real portal proof still owed — no test
portal access was available when this spike ran)

## Context

Brokerages reconcile commissions manually: each insurer portal shows
what was paid per policy, and the brokerage must consolidate it and
issue an NFS-e (service invoice) per insurer/period. The previous
prototype designed three source adapters — insurer API, Playwright
RPA, and email/IMAP — and never reached production. Portals are the
most fragile dependency in the product: login flows change, 2FA is
common, and automating them means custody of the brokerage's insurer
credentials.

## Options compared

| Source | Pros | Cons |
| --- | --- | --- |
| Broker CSV export (portal download) | Works with every insurer today; no credential custody; no 2FA automation; broker already has portal access; deterministic, testable | One manual export per insurer/period; column layouts vary per insurer |
| Insurer API | Fully automatic; structured data | Few insurers offer one to small brokerages; per-insurer contracts/credentials; long lead time |
| Email/IMAP (statements by email) | Semi-automatic where statements exist | Coverage inconsistent; parsing PDFs/attachments is brittle; mailbox credential custody |
| RPA (Playwright portal automation) | Automatic where no API exists | Breaks on every portal change; 2FA blocks unattended runs; credential custody; highest maintenance and account-lock risk |

## Decision

Commission ingestion goes through a source interface
(`app/services/commissions/`), and the first source is **CSV import**:
the broker exports the commission statement from the insurer portal
and imports it (admin API upload). Parsing tolerates the layout
variance seen in Brazilian portals (semicolon or comma delimiters,
Portuguese or English headers, decimal commas, `DD/MM/YYYY` dates)
and reports per-row errors instead of failing the whole file.
Imports are idempotent per external row id, so re-importing the same
statement never double-counts.

Insurer API adapters slot into the same interface when a brokerage's
insurer offers one. RPA is the last resort, per insurer, only with
explicit broker consent and a credential-custody decision recorded
separately — it is not the default path. NFS-e issuance goes through
a provider interface (Focus NFe adapter first, sandbox by default).

## Consequences

- Consolidation and invoicing can be proven now with statement files;
  the remaining proof owed is one real portal CSV consolidated end to
  end and one real (sandbox) NFS-e issued.
- No insurer credentials are stored by this slice.
- A new insurer layout is a header-alias addition, not a new code path.
