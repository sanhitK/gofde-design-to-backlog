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
| **Planner** | no | `github.list_issues`, `github.list_sub_issue_numbers` | Compute stable IDs; mark create/skip |
| **Publisher** | no | `github.create_issue`, `github.add_sub_issue` | Write issues. Only with `--apply` |

Flow: `Scout → Guard → [Author ⇄ Validator loop] → Planner → Publisher → Report`.
Only Author uses an LLM, because only grouping and writing needs judgment. Validating with code (not a second LLM) is exact, free and testable.

### Scout rules
- R-21. A **screen** is a visible top-level FRAME on a page (frames directly inside a top-level SECTION count too). `--node` naming a FRAME yields that one screen; naming a page yields its screens; no `--node` scans every page.
- R-22. Per screen, `texts` = `characters` of visible TEXT nodes in document order, trimmed, de-duplicated (first occurrence kept, saves tokens), empties dropped, at most 40.
- R-23. At most 20 screens per run; extras are dropped and `truncated=True` is reported. Traversal is iterative with a depth cap of 40, so huge or hostile files cannot crash or exhaust the Scout.
- R-24. Unknown node id, an unsupported node type, or zero screens found raises `ScoutError` with an actionable message (never an empty backlog). Figma client errors propagate unchanged (retry policy is R-09).
- R-25. Malformed data (null/non-list children, non-string text, missing keys) is skipped, never a crash; input is never mutated; the file `version` is returned for cache keys (R-13); a scan of the whole file makes exactly one `get_file_info` and one `get_nodes` call, and a scan of a given node makes one `get_nodes` call only (R-42).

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

### GitHub client, Planner, rendering, Publisher
- R-27. **GitHub client:** validates owner, repo, label and issue numbers before building any URL; token only in the `Authorization` header; no redirects; response size cap; token scrubbed from every error and `repr`; statuses mapped to actionable `GitHubError`s (401/403 token or permission, 404 repo or access, 410 issues disabled, 422 rejected). A 403/429 that is a rate limit (`Retry-After`, `x-ratelimit-remaining: 0`) is retried using `Retry-After` or the reset time, failing fast beyond 60 s; a permission 403 is not retried. **Writes are not blindly retried:** only rate-limit rejections (not processed) are retried; a 5xx or network error on a write fails with "outcome unknown, rerun to resume" so a duplicate cannot be created. Reads retry normally.
- R-28. **Planner:** refuses anything but a `DONE` loop result (no GitHub call is made). Lists existing issues once by label `d2b` across open and closed (pull requests ignored). **The list endpoint is eventually consistent (observed live: an issue created seconds earlier was missing), so the Planner also consults a local ledger of issues this tool created (`stable id -> number`) and fetches any ledger issue missing from the list directly by number, trusting that read; a ledger entry is ignored if the issue is gone, lacks the `d2b` label, or its marker does not match.** It then decides per item: `create`, `skip`, or `link` (exists but is not yet a sub-issue of its epic). Epic node ids are the union of its stories' screen ids. Creates beyond `MAX_ISSUES` are dropped, with their dependent stories, and `truncated` is reported. The plan holds the final rendered text so a dry-run shows exactly what would be written.
- R-29. **Rendering:** all LLM and Figma text goes through `sanitize_output` with caps (title 120, body 8000); the only link in a body is the Scout's Figma frame URL; the stable-ID marker is added by the template after truncation and cannot be spoofed by content; issues get labels `d2b` and `type:epic` or `type:story`; output is deterministic.
- R-30. **Publisher:** `apply=False` is the default and performs zero writes. After each successful create it calls `on_created(item, number)` before linking, so the ledger is written even if the link or a later write fails. Refuses a plan whose status is not `DONE`. Order: labels, then each epic, then its stories, linking each story as a sub-issue (using the child's numeric id). Writes are throttled. On the first failure it stops, reports what was created, and a rerun resumes through the Planner without duplicates.

### Orchestrator, config, references, CLI
- R-31. **Orchestrator:** runs Scout, Guard, Author loop, Planner, Publisher in that fixed order and always returns one `RunReport`. A failure in a stage (Figma, Scout, GitHub, Plan errors) ends the run with `status=ERROR`, the failed stage and a redacted message; later stages do not run. If the loop status is not `DONE`, **no GitHub call of any kind is made, not even a read**. Unexpected exceptions (bugs) propagate. A cached draft is stored as soon as it is `DONE`, before publishing, so a rerun after a partial publish reuses the same titles and resumes.
- R-32. **Config:** reads `figma_pat`, `github_pat`, `repo_name` from `.env` (spaces around `=`, quotes, comments, CRLF tolerated); real environment variables (either case) override the file; missing keys are reported by name only, never value; `Settings` hides secrets in `repr`; `redact()` removes known secrets and token-shaped strings from any text; a group/world-readable `.env` produces a warning.
- R-33. **Figma references:** the CLI accepts a raw file key or an `https://(www.)figma.com/(design|file)/<key>/...` URL (branch URLs use the branch key) and normalizes `node-id=2-2` to `2:2`. Make, FigJam and Slides URLs, other hosts and look-alike hosts, userinfo tricks and non-https schemes are rejected with an actionable message.
- R-34. **CLI:** `d2b run <file-or-url> [--node ID] [--apply] [--max-issues N] [--token-budget N] [--model M] [--env-file P] [--runs-dir D] [--cache-dir D] [--no-cache] [--json]` and `d2b report <run_id>`. Dry-run is the default and says so. Exit codes: 0 success, 1 not `DONE` or stage error, 2 usage or config error, 3 partial publish, 4 internal error. `--max-issues` is bounded (1..100). Nothing printed ever contains a secret.

### Figma outage fallback
- R-35. **Stale-if-error:** when Figma is unavailable (`FigmaUnavailable`: rate limit, 5xx or network failure after retries; never auth, not-found, unsupported-type or validation errors, which always surface) the cache client serves the most recently cached copy of that file (info and nodes) and marks the run `figma_stale` with that copy's version; with no cached copy the original error is raised. `--offline` never contacts Figma and uses only the cached copy (error if none; requires the cache). The report and summary say plainly that the design may be out of date.
- R-36. **Stale apply guard:** if the design is stale because of an outage (not `--offline`, which is explicit consent), `--apply` does not write; the run ends with outcome `stale_blocked`, shows the plan, and says to re-run with `--allow-stale` or once Figma is back. Exit code 1.

- R-42. **Node-first scan:** when a node id is given, the Scout calls only `get_nodes` and reads the file `version` from that response (the real API returns it), so a rate limit on the separate file-info endpoint cannot block a run of one page or frame. If the response carries no version, it falls back to `get_file_info`. The cache client works without a prior file-info call: it fetches, then keys the entry by the response's version and records the latest copy, serves the latest copy if Figma is unavailable (stale, R-35) and, with `--offline`, serves only the latest cached copy (an error if none). A whole-file scan (no node) still needs `get_file_info` for the page list.
- R-43. **Errors name the endpoint:** Figma rate-limit and unavailability messages say whether the file-info or the nodes endpoint failed, because Figma limits them separately.

### Verify (post-publish audit)
- R-37. **Verify is read-only and free:** `d2b verify` never calls the LLM and never writes (no create, label or link calls). It reads the design through the same Scout and cache as `run` (so `--offline` and stale-if-error apply; a stale design is reported as such), then reads the `d2b` issues from GitHub (list plus a direct fetch of ledger issues the list lags on) and the sub-issues of each epic. An issue belongs to the audited file only if its body links to that file key; other files' issues are ignored. A GitHub or design read failure ends verification with an error, never a false pass.
- R-38. **Screen coverage:** every design screen must be linked from at least one story (error `uncovered_screen`). A story linking a node that is not in the design is a warning `unknown_node` (the design changed since publishing; skipped when `--node` limits the scan). No `d2b` backlog for the file at all is error `no_backlog`.
- R-39. **Structure:** every story has at least two acceptance criteria and each is Given/When/Then (error `bad_criteria`); every story is a sub-issue of a `d2b` epic of the same file (error `orphan_story`); every epic has at least one story (error `empty_epic`); two issues sharing one stable ID are a warning `duplicate_marker`.
- R-40. **Element coverage (heuristic):** a design text counts as covered when its normalized form (NFKC, case-folded, whitespace collapsed) appears in the title, story text or criteria of a story linked to its screen. Texts with no letters are ignored. Uncovered texts are warnings `text_not_mentioned`; the report states the ratio. `--min-text-coverage F` (0..1, default 0) turns a ratio below F into error `low_text_coverage`. Because the criteria are LLM paraphrases, this is a signal, not proof, and is documented as such.
- R-41. **CLI:** `d2b verify <file-or-url> [--node ID] [--min-text-coverage F] [--offline] [--env-file P] [--cache-dir D] [--no-cache] [--json]`. Exit codes: 0 no errors (warnings allowed), 1 gaps found or verification could not run, 2 usage or config error, 4 internal error. Design text shown in findings is cleaned and truncated, and nothing printed contains a secret.

## 6. State, idempotency, caching
- R-12. **Stable ID** = `sha256(file_key + kind + node_ids + normalized title)[:12]`, in each issue body as `<!-- d2b:id=... -->`. Planner skips an issue whose ID exists, or whose same-kind normalized title exists (guards against LLM re-wording); closed issues count as existing. GitHub is the source of truth; no memory between runs. Note: a re-drafted (non-cached) backlog can have different titles, so idempotency across LLM reruns relies on the draft cache (R-13) plus the title guard.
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
