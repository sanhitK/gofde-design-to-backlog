# Architecture

```mermaid
flowchart TD
    CLI["CLI: d2b run &lt;file_key&gt; [--apply]"] --> ORCH

    subgraph ORCH["Orchestrator (plain code): state, token budget, retries, terminal status"]
        direction TB
        SCOUT["Scout<br/>tools: Figma API<br/>no LLM"] --> GUARD["Guard<br/>clean + flag untrusted text<br/>no LLM"]
        GUARD --> AUTHOR["Author<br/>LLM, structured JSON, no tools"]
        AUTHOR --> VALID{"Validator<br/>code, no LLM"}
        VALID -- "errors (max 3 cycles)" --> AUTHOR
        VALID -- "zero errors = DONE" --> PLAN["Planner<br/>tool: GitHub search<br/>stable-ID dedupe"]
        PLAN --> PUB["Publisher<br/>tools: GitHub create<br/>only if --apply"]
    end

    FIGMA[("Figma REST API")] <--> SCOUT
    GITHUB[("GitHub Issues + sub-issues")] <--> PLAN
    PUB --> GITHUB
    CACHE[("Disk cache<br/>design by version, draft by content hash,<br/>latest-design pointer for outages")] <--> SCOUT
    CACHE <--> AUTHOR
    LEDGER[("Ledger<br/>stable id to issue number")] <--> PLAN
    PUB -. "records each create" .-> LEDGER
    FIGMA -. "429 / 5xx: serve last cached design, mark STALE;<br/>--apply blocked unless --allow-stale" .-> CACHE
    ORCH --> REPORT["RunReport: status, tokens per agent, KPIs"]

    VALID -. "MAX_CYCLES / BUDGET / ERROR: write nothing" .-> REPORT

    VERIFY["d2b verify (separate command)<br/>read-only, no LLM:<br/>screen coverage, structure, text coverage"]
    GITHUB -. "read issues + sub-issues" .-> VERIFY
    CACHE -. "cached design" .-> VERIFY
    VERIFY --> VREPORT["PASS / FAIL + findings"]
```

## Verify (post-publish audit)
`d2b verify` is a separate read-only path: Scout (cached design) + GitHub reads (issues, ledger, sub-issues) → `verify_backlog` → PASS or FAIL with findings. No LLM, no writes. It checks screen coverage, issue structure and (heuristically) design-text coverage. See D40.

## Which steps use an LLM, and why
| Step | LLM | Why |
|---|---|---|
| Scout, Guard, Planner, Publisher, Validator, Verify | No | Must be exact, cheap, repeatable and unit-testable |
| Author | Yes | Grouping screens into epics and writing acceptance criteria is judgment and language work |

## Resilience
| Failure | Behavior |
|---|---|
| Figma or GitHub 429 / 5xx / network (reads) | Retry with `Retry-After` or backoff and jitter; a wait over 60 s fails fast |
| Figma unavailable | Serve the last cached design, flag the run STALE, block `--apply` unless `--allow-stale`; `--offline` skips Figma |
| GitHub write fails or outcome unknown | Not retried (no duplicates); stop, report, and the rerun resumes through the Planner |
| GitHub list lags behind a create | Ledger plus direct fetch by issue number |

## Trust boundaries
Figma text is untrusted → Guard (input filter) → Author prompt (data-delimited) → LLM output is untrusted → Validator → templates with `sanitize_output` → GitHub. The LLM never holds a write tool.
