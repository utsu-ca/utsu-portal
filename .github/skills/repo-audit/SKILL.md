---
name: repo-audit
description: Run scoped, read-only code reviews, dead-code audits, hardening checks, and documentation accuracy audits with concise file:line findings.
---

# Repo Audit

Use this skill for recurring audits in `utsu-portal` (code review, duplication/simplification, dead-code elimination, hardening, or documentation accuracy). For exploitability-focused vulnerability reviews, prefer `/security-review`.

## Scope & Guardrails

- **Read-only:** Do not edit files, rebuild assets, or run mutating commands unless the user explicitly switches from audit to implementation.
- **Exclude generated artifacts by default:** Skip `web/.dist/`, `web/.core-dist/`, `web/.subset-dist/`, `htmlcov/`, and `coverage.xml` unless the user specifically asks to inspect compiled bundles or coverage output.
- **Verify paths on disk:** When auditing documentation or `.github/copilot-instructions.md`, confirm every referenced directory, script, and test path actually exists.
- **Anchor on exact files and lines:** Only report findings directly verified in the current checkout.
- **Cap output:** Default to the highest-impact findings (top 5–10) unless the user asks for an exhaustive inventory.

## Mode Checklist

Pick the checklist matching the request:

- **Code review / hardening / simplification:** Check for duplicated logic across sibling packages (`src/{agm,senate,sabp,clubs,chat,voting}/`), non-atomic `create` calls that should use `replace` CAS, direct access to shared form stores instead of `ctx.forms.for_owner(owner)`, and missing `configure(ctx)` ordering assumptions.
- **Dead-code elimination:** Trace entry points from `src/core/app.py`, `src/core/bootstrap.py`, `src/core/plugin_manifests/*.json`, and `tests/` before calling a path unused. Flag dynamic imports and plugin entry points explicitly.
- **Documentation accuracy:** Compare commands, env vars, and directory names in `README.md`, `docs/`, and `.github/copilot-instructions.md` against disk and `pyproject.toml`. Flag stale paths immediately.
- **Third-party / unknown code check:** Inspect `git log -p` alongside source for unexpected network access, persistence, obfuscation, or dangerous build/Makefile steps.

## Delegating Subtasks (`ask_openrouter`)

Use `ask_openrouter` (from the `openrouter-bridge` MCP server) to delegate self-contained audit subtasks—such as scoped code reviews, cross-file summaries, or documentation-drift checks—to OpenRouter models to balance token spending.

- **Match model to task:** Pass an explicit `model` ID suited to the subtask (e.g., faster/lower-cost models for routine checks and summarization, stronger models for nuanced hardening or reasoning).
- **Keep prompts self-contained:** Include only the relevant code snippets, file excerpts, or focused question in `prompt` (and optional role guidance in `system_prompt`). Enable `web_search` only when external verification is needed.
- **Verify locally:** Treat delegated output as unverified until you confirm exact `path:line` references against the current checkout.
- **Protect sensitive data:** Never send secrets, credentials, or sensitive personal data to third-party models.

## Output Format

Group findings by priority (`High`, `Medium`, `Low`). For each item, include:

1. **Location:** `path:line`
2. **Issue:** One-sentence summary of the defect, duplication, dead path, or mismatch
3. **Impact:** Why it matters in practice
4. **Recommendation:** Concrete, minimal next step
