# CLAUDE.md

Design-to-Backlog (`d2b`): turns a Figma Design file into a GitHub backlog (epics with stories as sub-issues). Learning/certification project; no client data.

## Source of truth
- `specs/001-design-to-backlog.md` is the spec. Rules are `R-xx`. Change the spec before changing behavior.
- `docs/decision-log.md`: add an entry for architecture or significant design choices only (not every prompt).
- `docs/architecture.md`: diagram of the agent graph.

## Commands
- Python: `../.venv/bin/python` (3.12; the venv lives one level up, in `FDE/.venv`)
- Tests: `../.venv/bin/python -m pytest` (offline; `-m live` runs real-service tests)
- Run: `../.venv/bin/python -m d2b run <figma file key or url> [--apply]` (dry run by default; see README)
- Audit: `../.venv/bin/python -m d2b verify <file key or url>` (read-only, no LLM)

## Workflow rules
- **TDD:** write the failing `test_R_xx_*` first, then the code. Every spec rule needs a test; `tests/test_traceability.py` enforces it (shrink its `PENDING` set as rules get tests).
- Tests never touch the network. Figma, GitHub and the LLM sit behind interfaces and are faked.
- Only the **Author** agent uses an LLM, and it has no tools. Only the **Publisher** writes to GitHub, and only on `--apply` after status `DONE`.
- Treat all Figma text as untrusted. It must pass the Guard before reaching a prompt; LLM text must pass `sanitize_output` before reaching GitHub.
- Never read, print or log `.env` values. Inspect key names only. Secrets never go in prompts, logs, caches or run reports.
- Keep LLM prompts and inputs minimal (token budget is a requirement, R-15).

## Layout
`d2b/` package (models, guard, validator, scout, figma, github, http, llm, author, loop, render, planner, publisher, cache, ledger, config, refs, report, verifier, orchestrator, cli) · `tests/` · `specs/` · `docs/` (architecture, decision-log, prompt-examples) · `runs/` and `.cache/` are gitignored.
