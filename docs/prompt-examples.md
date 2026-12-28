# Prompt examples: thought process and rationale

Not every prompt is logged here, only the turning points: where a prompt changed the design, where the assistant pushed back or clarified, and where real use corrected an earlier claim. Each entry gives the situation, the prompt, what happened, and the decision. Architecture choices are in [decision-log.md](decision-log.md).

---

## 1. Framing the work with the rubric
**Prompt:** The user pasted the required artifacts and interview rubric, then: *"essentially architecture and design choice matters a lot here. Can you suggest me ideas of small - middle sized projects... more backend and useful of third party UI that python can connect to - not trying to spin up a UI of my own."*

**What happened:** The rubric became the acceptance criteria. Ideas were scored against it (tool calling, loop with DONE, 429s, structured output, injection), not against novelty. The "no UI of our own" constraint pointed at Figma plus GitHub.

**Decision:** Design-to-Backlog. See README, "Interview rubric map".

## 2. Pushback: "we will not need an LLM"
**Prompt:** *"We will not need LLM I think, I can only use tokens not an API key from Anthropic."*

**What the assistant did:** It disagreed. Without an LLM there is no structured output, no agentic loop, no token stats and no injection surface, which are most of the rubric. It also pointed out that the constraint was "no API key", not "no LLM", and proposed testing the Agent SDK on the company login.

**Decision:** Keep one LLM step (D2, D4). The user then said *"I think you can try running pip install claude agent sdk"*, which led to a spike.

## 3. De-risk with a spike before building
**Prompt:** *"yes, start with the SDK spike"* (after the Python 3.9 vs 3.12 blocker and an approved `brew install python@3.12`).

**What happened:** A throwaway script measured token cost. The default SDK setup sent about 16.9k prompt tokens for a trivial call, because it loaded tools, settings and MCP servers. Turning those off gave about 1.2k (about 93% less).

**Decision:** Lean configuration is a requirement, not an optimization (D5, D17). The user had asked for *"least token usage"*, so this was measured rather than assumed.

## 4. User challenge: "there's no native backlog on GitHub"
**Prompt:** *"How can we create a backlog on GitHub though? Using Issues? There's no native way of creating epics and stories... whats your plan?"*

**What the assistant did:** Proposed epic = parent issue, story = sub-issue, labels for type, and a Projects board as a stretch. It then asked for approval to run a spike that created a real parent and child. The spike found a gotcha: the sub-issue API wants the child's numeric **id**, not its issue **number**.

**Decision:** D3, D18. Spike results are recorded, and the user approved each write (*"yes, run the sub-issue test, lets create one"*).

## 5. Scope control
**Prompt:** *"Lets keep it simple for now"*, after a long spec write was rejected.

**What happened:** The spec was cut to one page. When the user later asked for more (multi-agent, tests, security, caching, deployment, tokens, injection), it was expanded deliberately, with each addition tied to a rule ID.

**Lesson:** Start small, and expand only when asked. Final spec: 36 rules, each with a test.

## 6. Requirements expansion: turning questions into design
**Prompt:** *"we should use a multi agent approach... ensure TDD/tests are conclusive... Any security concerns with API keys, if input is being filtered. How can we scale this, is an agentic loop included? How do we define DONE? Any caching... deployment strategy... track token usage... How can we do prompt injection?"*

**What the assistant decided and why:**
- *Multi-agent:* six roles with least privilege. Only the Author uses an LLM and it has no tools (D11).
- *"A one for validating LLM API responses":* the Validator is **code, not an LLM**. It is free, deterministic and testable, and an LLM judge would add cost and its own injection surface (D12).
- *"How do we define DONE?":* DONE means the Validator returns zero errors. There are also three non-publishable terminal statuses so the loop always ends (D13).
- *"How can we do prompt injection?":* read as "defend against it", and it led to layered defense plus red-team tests, not a single filter (D6).

## 7. Honesty about state
**Prompt:** *"I dont see any new sub issues on GitHub"*

**What happened:** The assistant did not assume. The run had been a dry run, so nothing was written. It said so plainly and offered the explicit `--apply` step. Dry-run-by-default (D8) behaved as designed, and this showed that the summary output needed to say clearly that nothing was created.

## 8. A real run disproved an earlier claim
**Prompt:** *"I have saved the new Figma token, can we test that the GitHub issues are created now? Using the same Figma page?"*

**What happened:** The first `--apply` created a duplicate story (#7 of #6) on a later run. The assistant investigated read-only first, found that GitHub's issue **list** endpoint lags behind creates, and corrected its own earlier decision (D26, "dedupe by label listing") instead of defending it. The fix was test-first: a failing regression test, then a local Ledger plus a direct fetch by issue number (D37). The user approved closing #7 as "not planned".

**Lesson:** Mocks agree with your assumptions. Running against the real service was what found the bug, and the decision log records both the mistake and the correction.

## 9. Operational realism: outages
**Prompt:** *"Lets close #7, fix the Figma outage problem. Make a note of this in the logging decision that we took care of rate limiting, and also created a ledger... so that there are no duplicates."*

**What happened:** Figma returned a rate limit with `Retry-After` of about 13 hours. The CLI failed fast as designed. The fix was stale-if-error: serve the last cached design and mark the run STALE, plus `--offline`.

**Assistant-added decision, flagged to the user:** `--apply` is **blocked** on an outage-stale design unless `--allow-stale`, because writing a backlog from an out-of-date design is worse than waiting. D38 consolidates rate-limit and duplicate safety, and D39 covers the fallback.

## 10. Working agreements set by the user
- *"please dont document every single prompt"* → decision log is for architecture and significant choices only.
- *"in the commit message add a short summary of what all has been added"* → descriptive commits.
- Commit identity = GitHub noreply email; the PAT from `.env` is passed once through a temporary header and never stored or printed.
- Approval is needed before installs, and before any write to an external system.
- Company data stays out of it: the user stated this is for learning only, and tokens never go in chat.

## 11. Challenging completeness: "is it finished end to end?"
**Prompt:** *"Are all aspects to the project end to end, from taking a Figma design link, to testing whether all GitHub issues cover all acceptance criterias of the design, finished?"*

**What the assistant did:** It answered no, and said exactly where. Coverage was checked only on the draft, before publishing, and only per screen. Nothing re-read GitHub afterwards. It also pointed out that the design has no acceptance criteria of its own (the LLM writes them), so "covers the criteria" can only mean traceability. It proposed a read-only `verify` command and asked before building it.

**Decision:** D40, rules R-37..R-41, built test-first. The first live run found the closed duplicate #7 and four texts no story mentions. A follow-up question ("why is text not mentioned... what about images or colors?") got an equally plain answer: the Scout reads only text, so `verify` cannot check images, colors or layout. That limit is documented, not hidden.

**Lesson:** Ask "what is not covered?" and write the honest answer into the README's known limitations.

---

## Reusable patterns
1. **Argue from the rubric or requirement**, not from preference.
2. **Spike before committing** to anything uncertain, and record measurements.
3. **Put LLMs only where judgment is needed**; keep checks as code.
4. **Dry-run by default**, explicit opt-in for writes, and approval before touching external systems.
5. **Test first**, name tests after spec rules, and enforce traceability.
6. **Run it for real.** When reality disagrees with the log, fix the code and correct the log.
7. **Ask what is not covered**, and state the limits of every check plainly.
