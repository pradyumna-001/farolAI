# Conventions

For contributors and coding agents working in this repository.

- One package: everything lives under `app/`. Nothing loose at the root.
- Python >= 3.11, managed with uv. Commit `uv.lock` with dependency changes.
- Before pushing: `uv run ruff check app tests alembic`, `uv run mypy app`
  (strict), `uv run pytest tests/unit tests/integration -q`. All three green, or say why not.
- Small steps: one issue, an implementation plan broken into small steps,
  each step one commit + push, CI green before the next step.
- Fail visible: typed errors at service boundaries, no silent fallbacks,
  no invented data in agent replies.
- Every LLM call records its cost. Prompts are versioned in `app/prompts/`.
- Tenant data is isolated by row-level security (ADR-001). Never query
  tenant tables without a tenant context.
- WhatsApp access goes through the channel interface (ADR-002), never a
  provider SDK directly in agent code.
- Public-clean text: English, technical, no personal or client context in
  code, docs, issues or pull requests.
- Proof in the PR body: commands run, test counts, real output. Seeded
  numbers are not measurement.
