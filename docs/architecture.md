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
    CACHE[("Disk cache<br/>file version, draft hash")] <--> SCOUT
    CACHE <--> AUTHOR
    ORCH --> REPORT["RunReport: status, tokens per agent, KPIs"]

    VALID -. "MAX_CYCLES / BUDGET / ERROR: write nothing" .-> REPORT
```

## Which steps use an LLM, and why
| Step | LLM | Why |
|---|---|---|
| Scout, Guard, Planner, Publisher, Validator | No | Must be exact, cheap, repeatable and unit-testable |
| Author | Yes | Grouping screens into epics and writing acceptance criteria is judgment and language work |

## Trust boundaries
Figma text is untrusted → Guard (input filter) → Author prompt (data-delimited) → LLM output is untrusted → Validator → templates with `sanitize_output` → GitHub. The LLM never holds a write tool.
