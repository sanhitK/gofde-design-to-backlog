# Decision Log

Architecture and significant design/code choices only.

## D1. Spec-driven development
`specs/001-design-to-backlog.md` comes before code; tests map to its sections.

## D2. LLM only where judgment is needed
Fetch, clean, dedupe and publish are deterministic. The LLM drafts epics/stories and critiques them. Why: exactness, cost, testability.

## D3. GitHub Issues with sub-issues as the "backlog"
GitHub has no native epics. Epic = parent issue, story = sub-issue, labels for type. Projects board is a later stretch.

## D4. Claude through `claude-agent-sdk` on the company login, behind an `LLMClient` interface
Verified 2026-12-18: works with no API key and reports token usage. Cost: the CLI wrapper adds a large default prompt (~17k tokens on a one-word reply), so we strip it down. Production would swap in an API-key client.

## D5. Token minimization is a requirement
Custom short prompt, no tools/settings, compact input, small model for critique, bounded loop, hard budget.

## D6. Prompt-injection defense in layers
Clean and flag Figma text before the prompt; LLM has no write tools; schema validation; issue caps.

## D7. Idempotency through stable IDs in issue bodies
No local database. GitHub is the source of truth, so reruns and partial failures are safe.

## D8. Dry-run by default
Writing to an external system needs an explicit `--apply`.

## D9. Figma Make files are unsupported
The first link was a Make file; the REST API returned 400. Using a Design file instead (`zfkISUpUXWJ0c0BGwW6owZ`, node `2:2`).

## D10. Environment
Python 3.12 in `.venv` (SDK needs ≥ 3.10). Repo owner is resolved from the GitHub token since `repo_name` has no owner.

## D11. Multi-agent roles with least-privilege tools
Scout, Guard, Author, Validator, Planner, Publisher; an Orchestrator in plain code owns state, budget and retries. Only Author uses an LLM and it has no tools. Why: separation of duties makes each piece testable and limits what a fooled model can do.

## D12. Validator is code, not an LLM
Considered an LLM critic. Chose a deterministic Validator: exact, free, and it gives the loop an objective DONE. Trade-off: it checks structure and coverage, not prose quality. A live eval covers quality.

## D13. Loop with explicit DONE and terminal statuses
DONE = Validator reports zero errors. Statuses: DONE, MAX_CYCLES, BUDGET, ERROR. Only DONE publishes. Revisions send only the error list to save tokens.

## D14. Three-level cache
Figma by file version, draft by content hash (zero tokens on a hit), and provider prompt cache via a stable system-prompt prefix.

## D15. Rule IDs and traceability in TDD
Spec rules are numbered `R-xx`; tests are named after them; a meta-test fails if a rule has no test. Makes "what do your tests prove" answerable.

## D16. Output filtering for GitHub-specific risks
LLM text is rendered via templates with `@mentions`, links and HTML stripped, since an issue body can notify real people or carry links.

## D17. SDK spike: lean configuration for the Author (measured)
Config: `tools=[]`, `setting_sources=[]`, `mcp_servers={}`, `strict_mcp_config=True`, short `system_prompt`, neutral `cwd`, `output_format={"type":"json_schema",...}`, result read from `ResultMessage.structured_output`.

| Setup | Prompt tokens (cache-create) | Cost |
|---|---|---|
| Default SDK call | ~16,900 | $0.068 |
| Lean, free text | ~690 | $0.006 |
| Lean + schema, Sonnet | ~1,220 | $0.0075 |
| Lean + schema, Haiku | ~1,250 to 1,780 | $0.0007 to $0.001 |

Findings: about 93% fewer input tokens than default; structured output costs one extra turn (2 turns total); the real `BacklogDraft` schema (with `$ref`) is accepted and Haiku's output passed the Validator first try; Haiku is ~10x cheaper than Sonnet.
Decision: Author defaults to Haiku-class with the lean config; model is a config value. Sonnet produced richer stories (it added loading/empty/error states unprompted), so it is the fallback if Haiku fails validation repeatedly.
Caveat: one sample per setup; quality comparison needs the live eval (spec §10).

## D18. GitHub sub-issue spike (measured)
With the project PAT: `POST /repos/{o}/{r}/issues` (201) twice, then `POST /repos/{o}/{r}/issues/{parent_number}/sub_issues` with `{"sub_issue_id": <child id>}` (201). `GET .../sub_issues` lists the child and the parent shows `sub_issues_summary` (total/completed/percent), which gives epic progress for free.
Gotcha for the Publisher: linking needs the child's numeric **id**, not its issue **number**. Spike issues #1 and #2 were closed as not planned.

## D19. Scout design: screens, dedupe, injected client
Screen = visible top-level frame on a page (Figma convention), plus frames directly inside sections. Texts are de-duplicated so repeated UI (4 cards labelled "Title") costs tokens once; trade-off: the Author loses the repeat count (acceptable for v1, could add `×N` later). The Figma API sits behind a two-method `FigmaClient` protocol (`get_file_info`, `get_nodes`), so tests use a fake and a recorded real response (`tests/fixtures/figma_file_zfk.json`, trimmed to the fields the Scout reads). The Scout only extracts; cleaning stays in the Guard so each agent has one job. Limitation: a `--node` that names a frame has no page name, since the nodes API does not return the parent.

## D20. One shared retry engine, thin per-API clients
`d2b/http.py` owns retry policy (429/5xx and network errors; `Retry-After` honored, else exponential backoff with half-to-full jitter; max 4 attempts; a `Retry-After` over 60 s fails fast instead of stalling the run). Transport, sleep and rng are injected, so tests need no network and no waiting. The Figma client (and later GitHub) only builds requests and maps statuses to actionable errors. Trade-off: the engine returns 4xx responses instead of raising, so each client decides what a 4xx means.

## D21. Figma client security choices
Validate file key and node ids against allow-list patterns before building a URL; token only in the `X-Figma-Token` header; redirects are not followed so the token cannot be forwarded to another host; response size capped; token hidden from `repr` and all error messages. These are tested with a hostile-input set, not just asserted.

## D22. LLM boundary: `LLMClient` interface, lean `SdkLLMClient`
Everything above the boundary (Author, loop) is tested with a scripted fake. The SDK client is configured by one function (`build_options`) with tests pinning the lean settings: no tools, no settings, no MCP, neutral working dir, schema output, short system prompt. SDK/CLI failures become `LLMError` carrying only the exception type name, so internal paths or tokens cannot leak into logs.

## D23. Author prompts are small by construction
Design data is flattened to one line per item, stripped of delimiter lookalikes, capped per text (120 chars) and in total (24k chars), with every screen always listed. Frame URLs are left out (templates add links later). Revisions resend only the latest draft plus the validator's errors, and skip the draft entirely if it is too large (an attack-sized draft is never echoed back). Trade-off: very large designs lose some text detail, which the report should surface.

## D24. Loop semantics
One retry per cycle on an LLM failure that does not consume a cycle; the budget is checked before every call including retries; invalid or missing structured output is a validation error, not a crash; programming errors still propagate. Only `DONE` carries a draft, so `publishable` cannot be true for any other status.

## D25. First live measurement (real Figma file, Haiku)
DONE in 1 cycle, 3,521 tokens (2 in, 1,367 out, 2,152 cache-create), $0.0013, 4 stories with 2 criteria each. About 5x fewer tokens than a single default-config call (~17k). Caveat: one sample, one screen; story quality (e.g. "Replace placeholder content" is a design-hygiene item, not a feature) still needs a human read.

## D26. Dedupe by label listing, not GitHub search
The search API is eventually consistent and tightly rate limited, so a rerun right after a create could miss issues and duplicate them. The Planner lists issues by label `d2b` (all states) in one paginated read, which is consistent, and parses the stable-ID marker from bodies. Trade-off: the label is the contract; issues someone un-labels are no longer found (the same-kind title guard is a second net).

## D27. Writes are not blindly retried
A retried `POST` after a 502 or a dropped connection can create a second issue if the first one actually went through. The write policy retries only rate-limit rejections (not processed by GitHub); a 5xx or network error fails with "outcome unknown, rerun to resume", and the rerun's dedupe finds whatever was created. Reads retry normally. `RetryPolicy` gained `retry_statuses` and `retry_network` for this.

## D28. Idempotency has two layers, and one limit
Layer 1: stable ID in the body (hash of file key, kind, screens, normalized title). Layer 2: same-kind normalized-title match, which catches an LLM re-wording the screens but keeping a title. Limit: if the LLM is re-run and re-titles everything, new issues are created. The draft cache (R-13, not built yet) is what makes an unchanged file reuse the same draft; this is documented in R-12 instead of hidden.

## D29. Resume is a first-class plan action
Planner emits `create`, `skip` or `link` per item. `link` covers a story that was created but never attached as a sub-issue (crash between the two writes). Tested by failing every write in turn (create 1-3, link 1-2, labels) and rerunning to a complete, duplicate-free backlog.

## D30. Plan keys are stable IDs, not LLM keys
The LLM's `E1`/`S1` keys are not guaranteed unique (the Validator checks titles, not keys), so the Planner and Publisher key everything by stable ID. Two epics both called `E1` can no longer collide and link stories to the wrong parent.

## D31. Render is the only text path to GitHub
All LLM and Figma text is sanitized, the only link allowed is a Scout-built Figma frame URL, and the marker is appended after truncation, so content can neither spoof nor cut it. Tested with a fake marker, mentions, links, HTML and control characters in every field.

## D32. First live dry-run of the whole pipeline
Real Figma file, Haiku, real GitHub read: DONE in 1 cycle, 3,566 tokens, $0.0010; plan = 1 epic + 3 stories, all `create`, zero writes. Story body renders with a Figma deep link and the stable-ID marker. Observation: the Figma frame is literally named "44", so the link text is "44"; a naming check or using the first heading text would read better (future work).

## D33. Orchestrator contract
Fixed order Scout, Guard, Author loop, Planner, Publisher; one `RunReport` returned always; an expected stage failure becomes `ERROR` plus the failed stage, never an exception; bugs still propagate (the CLI turns them into exit code 4 and prints only the exception type). Non-DONE runs make no GitHub call at all, which is stricter than "no writes" and is tested by asserting zero reads.

## D34. Draft cache is keyed by design content, not file version
Key = hash of prompt version, system prompt, model, issue cap and the cleaned screens (ids, names, text). Saving a Figma file without changing content bumps the version (Figma cache misses) but still reuses the draft, so reruns cost 0 tokens and produce identical titles, which is what makes the stable-ID dedupe hold across runs. Changing the prompt text or model invalidates it. The draft is cached the moment it is DONE, before publishing, so a partial publish resumes with the same titles.

## D35. CLI hygiene
`python -m d2b run <url-or-key>`. Dry-run by default and it says so; `--apply` is the only way to write. Figma URLs are parsed strictly (https, exact host, no userinfo, Make/FigJam rejected with advice) and normalize `node-id=2-2`. Every printed line goes through the secret redactor; internal errors print only the exception type. `.env` readable by other users triggers a warning (this fired on the real `.env`). Exit codes: 0 ok, 1 not DONE or stage error, 2 usage/config, 3 partial publish, 4 internal.

## D36. Found by running it for real
The first live CLI run hit an expired Figma token (HTTP 401/403 with `"Token expired"` in the body). The generic "check scopes" message was misleading, so expiry now gets its own message naming `figma_pat`. Lesson for the interview: mocks proved the error path worked, but only a live run showed the message was unhelpful.

## D37. Correction to D26: GitHub's list endpoint is eventually consistent (found live)
D26 assumed listing issues by label was consistent. It is not. In the first real `--apply`, a second run started seconds after the first listed 4 of the 5 issues; the newest (the last story) was missing, so the Planner created it again (#7 duplicates #6, same stable ID). Unit tests could not catch this because the fake was always consistent.
Fix (test first, 550 tests): a local **ledger** (`stable id -> issue number`, in the cache dir, keyed by repo and Figma file) is written by the Publisher right after each create and before linking. The Planner fetches any ledger issue that the list did not show **directly by number** (`GET /issues/{n}`, read-after-write consistent) and trusts that read, but only if the issue still exists, has the `d2b` label and carries the matching marker. The fake now has `hide_latest()` to simulate the lag, with regression tests at Planner, Publisher and orchestrator level, including a test that documents the failure without a ledger.
Limits, stated honestly: the ledger is per machine, so a different machine inside the lag window could still duplicate; the draft cache and the title guard narrow but do not close that. A stronger option for production is a server-side lock or idempotency key per run. The duplicate #7 from the live test was created before this fix and is left for the user to close.

## D38. Rate limiting and duplicate-safety: what is handled, in one place
**Rate limiting (handled at four levels)**
1. Shared retry engine (D20): 429, 5xx and network errors are retried with `Retry-After` or exponential backoff plus jitter, max 4 tries. A `Retry-After` longer than 60 s fails fast instead of stalling the run. This mattered for real: after a day of testing, Figma asked us to wait **48,233 s (about 13 hours)**.
2. GitHub specifics (D27): primary and secondary rate limits are told apart from permission 403s; writes are throttled between calls and are **not** blindly retried (only rate-limit rejections, which GitHub did not process), so a retry cannot create a duplicate.
3. **Figma outage fallback (R-35):** a throttled or unreachable Figma (`FigmaUnavailable`) no longer ends the run. The cache serves the last known design (info and nodes), the run is marked STALE with the cached version, and it still plans from the cached draft at zero token cost. Auth, not-found, unsupported-type and bad-input errors are never masked. `--offline` skips Figma entirely.
4. **Stale apply guard (R-36):** an outage fallback is not consent to write from a possibly outdated design. `--apply` is blocked (outcome `stale_blocked`, exit 1) unless `--allow-stale` is given; `--offline` counts as explicit consent.

**Duplicate-safety (layers, cheapest first)**
1. Stable ID in every issue body, plus a same-kind normalized-title guard (D28).
2. **Ledger (D37):** a local record of `stable id -> issue number`, written right after each create and before linking. The Planner fetches ledger issues directly by number when GitHub's eventually consistent list has not caught up. This is the fix for the duplicate (#7) found in the first live run.
3. Draft cache keyed by design content, so reruns reuse identical titles (D34).
4. Resume as a plan action (`link`), tested by failing every write step (D29).
5. When two issues share an ID, the **oldest** wins, regardless of list order, so a later duplicate can never displace the original.
Known limit: the ledger is per machine; a second machine inside GitHub's lag window could still duplicate. Production would add a per-run lock or idempotency key.

## D39. Design choices behind the outage fallback
- A dedicated exception type (`FigmaUnavailable`, a subclass of `FigmaError`) separates "try the cache" from "tell the user", so the cache layer cannot accidentally hide a bad token or a wrong file key.
- The cache stores a "latest" pointer for file info and for each set of node ids, in addition to the per-version entries, so an outage can be served even when the version number cannot be fetched.
- Verified live during the real rate limit: dry run served the cached design with 0 tokens and a STALE banner; `--apply` was blocked with exit code 1 and nothing written. The pointer was rebuilt by hand once for this check because the earlier cache predated the feature; fresh runs write it automatically.
- Duplicate #7 from the first live run was closed as "not planned" after the fix.

## D40. Verify: a read-only audit that closes the loop after publishing
**Problem:** the Validator checks coverage on the *draft*, before publishing. Nothing checked the backlog that actually exists on GitHub, or noticed that the design had changed since.
**Decision:** `d2b verify` (R-37..R-41), no LLM, no writes, zero tokens. It re-reads the design (same Scout and cache, so `--offline` and stale-if-error work) and the `d2b` issues, and attributes issues to a file by the Figma links the Publisher already puts in each body, so no new storage or state was needed.
**Exact checks (errors):** every screen is linked from a story; each story has at least two Given/When/Then criteria; each story is a sub-issue of an epic; each epic has stories. **Warnings:** a story links a node that left the design; duplicate stable IDs (it found our closed duplicate #7 on the first live run); design text not mentioned.
**Heuristic, said plainly:** element coverage is lexical (does the design text appear in the stories for that screen), because the criteria are LLM paraphrases. It warns by default; `--min-text-coverage` makes it a gate. It measures traceability, not correctness. Whether the criteria are *right* still needs a human or a stronger evaluation.
**Reuse of earlier fixes:** it uses the ledger plus a direct fetch (D37) so GitHub's lagging list cannot look like a coverage gap, and a read failure is an error, never a pass.
**Why not an LLM judge:** it would add cost and an injection surface to a check that must be trustworthy. A judge could be a later, optional layer on top.

## D41. Node-first scan (and a correction to my own diagnosis)
**Problem:** a run for one page or frame called `get_file_info` (`/v1/files/<key>?depth=1`) first, only to learn the file version, then `get_nodes`. Figma rate-limits endpoints separately, and a 429 with a Retry-After of about 4 days on the file-info endpoint blocked runs that did not need it.
**Decision (R-42, R-43):** when a node id is given, call only `get_nodes` and read the version from its response (the real API returns it). The cache client now works without a prior file-info call: it keys entries by the response's version, keeps a "latest" copy for stale-if-error, and `--offline` serves that copy. A whole-file scan still needs the page list, so it still needs file info. Errors now say which endpoint failed.
**Result:** one Figma call per node run instead of two, and no dependence on the file-info bucket. Covered by 17 new tests, including a node run and a node verify while file info is blocked.
**Correction, found by checking live:** I first told the user the nodes endpoint "works" because one probe succeeded. A later probe showed it rate-limited too (about 4.1 days left). The quota is low and my own probes spend it. The fix reduces calls and removes one failure mode, but it cannot bypass a full lockout. What actually saved the run is the cache: a successful run earlier the same day had cached the design and draft for that node, which `--offline` can use without contacting Figma. Lesson: do not probe a rate-limited API to diagnose it; read the cache and the saved reports first.

## D42. Offline strategy to get past a Figma rate limit and still create GitHub issues
**Situation:** Figma's rate limit (a Retry-After of about 4 days) blocked live calls for the new page, so the design could not be fetched again.
**Decision:** work from the cache. The design and draft for the node had been cached by an earlier successful run, so `--offline` reads that copy and never contacts Figma, and the draft cache means the Author is not called again (0 tokens). `--offline --apply` then creates the epic and stories on GitHub as normal, and `verify --offline` audits them. `--offline` counts as explicit consent to use the cached design, so the stale-design apply guard (R-36) does not block it, but the report still says the design may be out of date.
**Result:** the user ran `--offline --apply` and `verify --offline` for the new page and the GitHub issues were created, with no Figma call and no LLM tokens.
**Why this is safe:** idempotency does not depend on Figma. Stable IDs, the ledger and the draft cache (keyed by design content) behave the same offline, so a rerun cannot duplicate issues. The cost is that the design may be stale, which is why the choice is explicit rather than automatic.
**Limit:** it only works for a design that was fetched successfully at least once. With nothing cached, `--offline` fails with a message that says to run once online first.

