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
