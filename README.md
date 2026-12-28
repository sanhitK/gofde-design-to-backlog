# Design-to-Backlog (`d2b`)

Turns a **Figma Design file** into a **GitHub backlog**: epics as parent issues, stories as **sub-issues**, each with Given/When/Then acceptance criteria. A small multi-agent pipeline with one LLM step, a code-based Validator that defines DONE, and strong guardrails.

> Learning and certification project (Forward Deployed Engineering). It uses no client or company data.

## Why it is built this way

- **Backend only.** Figma and GitHub are the UIs. There is no UI of our own.
- **One LLM step.** Only the Author writes stories. Reading Figma, filtering input, validating, planning and publishing are deterministic code: exact, cheap and unit-testable.
- **No API key.** The LLM runs through the Claude Agent SDK on an existing Claude Code login, in a lean configuration (no tools, no MCP, no settings): about 93% fewer prompt tokens than the default (~16.9k to ~1.2k).
- **Safe by default.** Runs are dry runs. Nothing is written to GitHub without `--apply`, and only after status `DONE`.

## Pipeline

```mermaid
flowchart LR
    S["Scout<br/>Figma API"] --> G["Guard<br/>filter input"] --> A["Author<br/>LLM"] --> V{"Validator<br/>code"}
    V -- "errors, max 3 cycles" --> A
    V -- "zero errors = DONE" --> P["Planner<br/>dedupe"] --> U["Publisher<br/>--apply only"] --> R["Report<br/>tokens, KPIs"]
```

| Step | LLM | Job |
|---|---|---|
| Scout | no | Fetch the design, extract screens and text (bounded, iterative) |
| Guard | no | Normalize and strip untrusted text, flag injection patterns |
| Author | **yes** | Group screens into epics and write stories (structured JSON, no tools) |
| Validator | no | Check schema, Given/When/Then, screen coverage, duplicates, caps |
| Planner | no | Decide create / skip / link per item using stable IDs |
| Publisher | no | Create issues and sub-issues, only with `--apply` |
| Verify (separate command) | no | Audit the published backlog against the design |

Terminal statuses: `DONE`, `MAX_CYCLES`, `BUDGET`, `ERROR`. Only `DONE` is publishable. Full diagram and trust boundaries: [docs/architecture.md](docs/architecture.md).

## Prerequisites

- Python 3.10 or newer (developed on 3.12)
- The `claude` CLI logged in (Claude Code login; no API key needed)
- A Figma personal access token that can read files
- A GitHub personal access token that can create issues and labels in the target repo
- A **Figma Design** file. Make, FigJam and Slides files are not supported by the REST API.

## Install

```bash
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

Create `.env` in the repo root (it is gitignored; `chmod 600 .env`):

```
figma_pat = ...
github_pat = ...
repo_name = owner/repo
```

Real environment variables override the file. Never paste tokens into chat, prompts or commits.

## Usage

```bash
# Dry run (default): shows the plan, writes nothing
python -m d2b run "https://www.figma.com/design/<key>/Name?node-id=2-2"

# Create the issues
python -m d2b run <file_key> --apply

# Audit the published backlog against the design (read-only, no LLM, no tokens)
python -m d2b verify <file_key> [--min-text-coverage 0.5] [--offline] [--json]

# Re-render a past run
python -m d2b report <run_id>
```

| Flag | Meaning |
|---|---|
| `--node ID` | Limit to one page or frame, such as `2:2` |
| `--apply` | Actually create issues (default is a dry run) |
| `--max-issues N` | Cap on issues, 1 to 100 (default 30) |
| `--token-budget N` | Stop the loop past this many tokens |
| `--model NAME` | Author model (default `claude-haiku-5-5`) |
| `--offline` | Never contact Figma; use the cached design |
| `--allow-stale` | Let `--apply` use a cached design served during a Figma outage |
| `--no-cache`, `--cache-dir`, `--runs-dir`, `--env-file`, `--json` | Housekeeping |

**Exit codes (`run`):** 0 ok · 1 not DONE, a stage error, or apply blocked on a stale design · 2 usage or config · 3 partial publish (rerun to resume) · 4 internal error.

**`verify`** re-reads the design and the GitHub issues and reports PASS or FAIL. Errors: a screen no story covers, a story with fewer than two Given/When/Then criteria, a story that is not a sub-issue of an epic, an epic with no stories, or no backlog at all. Warnings: a story linking a node that left the design, duplicate stable IDs, and design text not mentioned in its stories. The text check is a lexical heuristic, because criteria are LLM paraphrases, so it warns unless you set `--min-text-coverage`. Exit codes: 0 pass · 1 gaps found or could not verify · 2 usage or config · 4 internal error.

Sample dry-run result on a one-screen design: status `DONE`, 3,468 tokens (about $0.0013), plan of 1 epic and 3 stories.

## Safety and resilience

- **Prompt injection, in layers:** input filter (Unicode normalization, zero-width and homoglyph folding, patterns) → data-delimited prompt → LLM with no tools → schema and rule validation → output sanitizer and templates (no mentions, links or HTML) → issue caps. The LLM never holds a write tool.
- **Secrets:** read from `.env` or the environment; hidden in `repr`; redacted from logs, caches and reports; tokens are sent only in headers and never follow redirects.
- **Rate limits and outages:** shared retry engine honors `Retry-After`, otherwise backs off with jitter (max 4 tries) and fails fast on very long waits. Writes are not blindly retried, so they cannot duplicate.
- **No duplicates:** each issue carries a stable ID marker (hash of file, kind, nodes and title). The Planner skips existing issues (including closed ones). A local ledger covers GitHub's eventually consistent list endpoint, found during live testing.
- **Figma limits:** a run for one page or frame (`--node` or a `node-id` URL) makes a single Figma call (D41); a whole-file scan needs two. Figma's quota can be very low on some plans, so avoid needless probing.
- **Figma outage:** the last cached design is served and the run is flagged STALE. `--apply` is blocked unless `--allow-stale` or `--offline`.
- **Cost:** designs cached by file version, drafts by content hash, so a rerun costs 0 tokens.

## Testing

```bash
python -m pytest            # 643 offline tests, no network
python -m pytest -m live    # 4 live tests against real services
```

Development was spec-driven and test-first. The spec ([specs/001-design-to-backlog.md](specs/001-design-to-backlog.md)) has 43 rules (`R-01` to `R-43`). Tests are named `test_R_xx_*`, and `tests/test_traceability.py` fails if a rule has no test, apart from two documentation-only rules. Tests cover happy paths and adversarial cases (injection strings, homoglyphs, malformed model output, 429s, partial failures, token leakage). Fakes stand in for Figma, GitHub and the LLM.

## Layout

```
d2b/           models, guard, validator, scout, figma, author, llm, loop,
               render, planner, publisher, github, http, cache, ledger,
               config, refs, report, verifier, orchestrator, cli
tests/         offline unit tests, fakes, fixture; live tests are marked `live`
specs/         spec-driven development: rules R-01..R-43
docs/          architecture.md, decision-log.md (D1..D42), prompt-examples.md
CLAUDE.md      working rules for Claude Code in this repo
```

## Interview rubric map

| Topic | Where |
|---|---|
| Spec-driven development | `specs/`, `test_R_xx_*`, traceability test |
| Architecture diagram | `docs/architecture.md` |
| Tool calling and agent graph | Fixed pipeline: five code agents plus one LLM agent (D11) |
| Structured output | Author returns schema-validated `BacklogDraft` JSON |
| Agentic loop ending on DONE | `d2b/loop.py`, `d2b/validator.py` |
| Error handling (429 etc.) | `d2b/http.py`, decision log D20, D27, D38, D39 |
| Caching and scaling | `d2b/cache.py`, `d2b/ledger.py` (D14, D34, D37) |
| Guardrails and injection | `d2b/guard.py`, `render.py`, decision log D6, D16, D31 |
| Security (keys) | `d2b/config.py`, `figma.py`, `github.py` |
| Token usage and KPIs | `d2b/report.py` |
| Does the backlog cover the design? | `d2b verify`, `d2b/verifier.py` (D40) |
| Design choices and rationale | `docs/decision-log.md`, `docs/prompt-examples.md` |

## Scaling and deployment path

1. **Today:** local CLI, per-machine cache and ledger.
2. **Next:** a GitHub Action on a schedule or a manual dispatch, with secrets in Actions secrets and the cache in the Actions cache.
3. **Production:** a container worker behind a queue, triggered by a Figma webhook, with a direct API-key `LLMClient` (the interface already exists), a secret manager, and the ledger moved to shared storage. Work is per-file and idempotent, so workers scale horizontally.

## Known limitations

- The ledger is per machine; a second machine relies on the stable-ID check and list endpoint.
- LLM quality has been sampled only once live, on a one-screen file. Output can read as design hygiene rather than product features when frames are poorly named.
- The Guard is pattern-based and can be bypassed; that is why later layers do not trust it.
- `verify` proves traceability (every screen and, heuristically, every text maps to a story), not that the criteria are correct.
- Repeated text is deduplicated, so repeat counts are lost.
- No GitHub Projects board yet (labels and sub-issues only).
- Two spec rules (R-18, R-20) are documentation rules without tests.
