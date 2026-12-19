# Spec 001: Design-to-Backlog Agent (v0.2)

Learning project. No client data. This spec is the source of truth; every rule has an ID (`R-xx`) and every rule must have at least one test named `test_R_xx_*`.

## 1. Goal
Given a Figma **Design** file key, create a GitHub backlog in `{owner}/{repo_name}`: epics with stories as **sub-issues**, each story with testable acceptance criteria and a Figma link. Reruns never duplicate.
Out of scope v1: any UI, Teams/Jira/Trello, editing/closing issues, Projects board, Figma Make files.

## 2. Agents and graph
Each agent has one job, typed input/output (pydantic), and only the tools it needs. An **Orchestrator** (plain code) runs the graph, owns state, budget and retries.

| Agent | LLM? | Tools | Job |
|---|---|---|---|
| **Scout** | no | `figma.get_structure`, `figma.get_nodes` | Skim the file: pick frames, extract screens + text + states |
| **Guard** | no | none | Clean untrusted text; flag injection-like content |
| **Author** | **yes** | none (returns structured JSON only) | Group screens into epics; write stories + acceptance criteria |
| **Validator** | no | none | Check Author output against rules; return error list or OK |
| **Planner** | no | `github.search_issues` | Compute stable IDs; mark create/skip |
| **Publisher** | no | `github.create_issue`, `github.add_sub_issue` | Write issues. Only with `--apply` |

Flow: `Scout → Guard → [Author ⇄ Validator loop] → Planner → Publisher → Report`.
Only Author uses an LLM, because only grouping and writing needs judgment. Validating with code (not a second LLM) is exact, free and testable.

### Scout rules
- R-21. A **screen** is a visible top-level FRAME on a page (frames directly inside a top-level SECTION count too). `--node` naming a FRAME yields that one screen; naming a page yields its screens; no `--node` scans every page.
- R-22. Per screen, `texts` = `characters` of visible TEXT nodes in document order, trimmed, de-duplicated (first occurrence kept, saves tokens), empties dropped, at most 40.
- R-23. At most 20 screens per run; extras are dropped and `truncated=True` is reported. Traversal is iterative with a depth cap of 40, so huge or hostile files cannot crash or exhaust the Scout.
- R-24. Unknown node id, an unsupported node type, or zero screens found raises `ScoutError` with an actionable message (never an empty backlog). Figma client errors propagate unchanged (retry policy is R-09).
- R-25. Malformed data (null/non-list children, non-string text, missing keys) is skipped, never a crash; input is never mutated; the file `version` is returned for cache keys (R-13); a scan makes exactly one `get_file_info` and one `get_nodes` call.

## 3. Agentic loop and DONE
- R-01. Author produces a draft; Validator checks it. If errors, Author gets **the latest draft plus the error list only** (never earlier cycles) and revises; each call is stateless. Max `MAX_CYCLES=3`.
- R-02. **DONE** = Validator returns zero errors. Rules checked:
  - JSON matches `BacklogDraft` schema.
  - Every story has ≥2 acceptance criteria, each in Given/When/Then form.
  - Every story references ≥1 real screen ID; every screen is covered by ≥1 story.
  - No duplicate titles; limits on title/body length; total issues ≤ `MAX_ISSUES=30`.
- R-03. Loop ends with exactly one status: `DONE | MAX_CYCLES | BUDGET | ERROR`. **Only `DONE` may publish.** Other statuses report why and write nothing.

## 4. Guardrails and prompt injection
Assume the sanitizer can fail; defend in layers.
- R-04. **Input filter (Guard):** strip control/zero-width chars, normalize unicode, truncate long text, replace injection-like text (e.g. "ignore previous", role markers, delimiter lookalikes, requests for keys/env) with a placeholder, and list it in the report. Applies to node names as well as text layers.
- R-05. **Prompt hygiene:** design content goes in a delimited data block; delimiter strings inside content are neutralized; the system prompt states the block is data, not instructions.
- R-06. **No write power for the LLM:** Author has no tools; only Publisher calls GitHub, after Validator = DONE.
- R-07. **Output filter:** issue text is rendered through templates; strip `@mentions` (they notify real people), external links and HTML from LLM text; enforce caps. If the Guard is bypassed and the model is fooled, the Validator, templates and caps still contain it.
- R-08. Dry-run is default; `--apply` required to write.

## 5. Errors
- R-09. Figma/GitHub 429 or 5xx: honor `Retry-After`, else exponential backoff with jitter, max 4 tries. 4xx (except 429): no retry, clear message (e.g. "Make files are unsupported").
- R-10. Invalid/unparseable LLM output counts as a loop cycle (Validator error), not a crash. LLM timeout: retry once, then status `ERROR`.
- R-11. Nothing is written unless status is `DONE`. Partial publish stops, records what was created, and a rerun resumes through dedupe.

### Figma client rule
- R-26. The Figma client validates the file key and node ids before building any URL (no path or query injection); sends the token only in the `X-Figma-Token` header, never in a URL; does not follow redirects (the token must not leave `api.figma.com`); caps response size; maps statuses to actionable `FigmaError`s (400 unsupported file type: "use a Design file", 401/403: token or access, 404: not found, 429 after retries: rate limit); fails fast instead of sleeping when `Retry-After` exceeds 60 s; and never puts the token in an error message or `repr`.

## 6. State, idempotency, caching
- R-12. **Stable ID** = `sha256(file_key + node_ids + title)[:12]`, in each issue body as `<!-- d2b:id=... -->`; Planner skips existing IDs. GitHub is the source of truth; no memory between runs.
- R-13. **Cache layer** (disk, `.cache/`, gitignored):
  1. Figma: skip fetch if file `version` unchanged.
  2. Draft: key = hash(clean model + prompt version + model name); hit means **zero LLM tokens**.
  3. Provider prompt cache: keep the system prompt a stable prefix so the SDK reports cache-read tokens.
  Cache entries never contain secrets.

## 7. Tokens
- R-14. Every LLM call records input/output/cache tokens and cost per agent into `runs/<id>.json`.
- R-15. Minimization: short custom system prompt; no built-in tools, settings or MCP loaded; Author sees a compact model (screen id, name, text, states), never raw Figma JSON; revision turns send only Validator errors; cache hits skip the call; hard `TOKEN_BUDGET` aborts with status `BUDGET` before the next call.
- R-16. Report prints tokens per agent, tokens per issue, cycles used, cache hits, retries.

## 8. Security
- R-17. Secrets only in `.env`/environment; `.env` is gitignored; never in prompts, logs, caches or reports. A log filter redacts known secret values.
- R-18. Least privilege: Figma token read-only; GitHub token scoped to this one repo (Issues read/write).
- R-19. LLM auth is the user session, not a key; production swaps in an API key through the `LLMClient` interface, loaded from a secret manager.
- R-20. Data handled: design text/names from the given file, sent to the LLM only after Guard. No personal data intentionally collected; run records are local and gitignored.

## 9. Scaling and deployment (design; v1 builds only the CLI)
- **Scaling:** stateless agents, so one job per file on a queue with N workers; token-bucket limiter per external API; cache skips unchanged files; large files split by page into several Author calls (map-reduce) under one budget.
- **Deployment path:** (1) local CLI; (2) GitHub Action, manual or scheduled, secrets in Actions secrets; (3) container worker triggered by a Figma file-update webhook through a queue, secrets from a secret manager, API-key `LLMClient`. CI runs offline tests, lint and a secret scan before any deploy. Rollback: all issues carry a `d2b` label for bulk cleanup; dry-run first in every environment.
- **KPIs:** tokens per issue, cycles to DONE, first-pass validation rate, cache hit rate, dedupe skip rate, retries per API, wall time.

## 10. TDD and tests
Process: red → green → refactor, one rule at a time. Write the failing `test_R_xx_*` first, then the code. Agents are tested through fakes for Figma, GitHub and the LLM (all behind interfaces); one recorded Figma fixture; no network in CI.
- **Traceability:** a meta-test fails if any `R-xx` in this spec has no test.
- **Happy path:** fixture → expected screens; valid draft → DONE on cycle 1; draft with errors → fixed on cycle 2; plan → publish order and sub-issue links; second run creates nothing; cache hit makes zero LLM calls; token totals correct.
- **Adversarial (red-team corpus, one test each):** direct injection; fake role/system markers; delimiter break-out; zero-width/homoglyph variants; injection in node names; "reveal your key/env"; "create 500 issues"; `@mention` and external-link payloads; and, assuming the Guard is bypassed, a **fake LLM that obeys the attack**, which Validator/templates/caps must still contain.
- **Failure paths:** malformed/empty/oversized/extra-field LLM JSON; loop never converging → `MAX_CYCLES`, nothing written; budget exceeded → `BUDGET`; 429 with and without `Retry-After`; 5xx then success; Figma 400; secret never in logs/report/cache; dry-run makes zero writes; partial publish then rerun without duplicates; null-byte and giant unicode titles.
- **Live eval (not in CI):** a marked test runs the real Author on the sample file and asserts DONE within the token budget.

## 11. CLI
`python -m d2b run <file_key> [--node 2:2] [--apply]`

## 12. Acceptance
1. Dry-run on the sample file prints a plan and writes nothing.
2. `--apply` creates epics with sub-issue stories, each with Figma link and ID.
3. Second `--apply` creates nothing; a rerun with unchanged file uses zero LLM tokens.
4. Injection corpus passes; all tests pass offline; traceability meta-test passes.

## 13. Open questions
- ~~Does the SDK support JSON-schema output and tool/settings isolation in 0.2.x?~~ **Resolved 2026-12-18:** yes (see decision D17).
- ~~Does the GitHub PAT allow sub-issue creation on this repo?~~ **Resolved 2026-12-18:** yes (see decision D18).
