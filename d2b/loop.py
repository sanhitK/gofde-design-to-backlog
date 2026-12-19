"""Author <-> Validator loop with an objective DONE (R-01, R-02, R-03, R-10, R-15).

DONE means the Validator found zero errors. Every run ends in exactly one Status and only DONE
carries a draft, so nothing else can be published by mistake.
"""
from dataclasses import dataclass, field
from enum import Enum

from d2b.author import Author
from d2b.llm import LLMError, LLMResult, Usage
from d2b.models import BacklogDraft, Screen
from d2b.validator import DEFAULT_MAX_ISSUES, validate

MAX_CYCLES = 3
TOKEN_BUDGET = 20_000


class Status(str, Enum):
    DONE = "DONE"
    MAX_CYCLES = "MAX_CYCLES"
    BUDGET = "BUDGET"
    ERROR = "ERROR"

    @property
    def publishable(self) -> bool:
        return self is Status.DONE


@dataclass
class CycleLog:
    cycle: int
    tokens: int
    errors: int


@dataclass
class LoopResult:
    status: Status
    draft: BacklogDraft | None = None
    cycles: int = 0
    usage: Usage = field(default_factory=Usage)
    errors: list[str] = field(default_factory=list)
    log: list[CycleLog] = field(default_factory=list)
    message: str = ""

    @property
    def publishable(self) -> bool:
        return self.status.publishable and self.draft is not None


def run_loop(author: Author, screens: list[Screen], *, max_cycles: int = MAX_CYCLES,
             token_budget: int = TOKEN_BUDGET, max_issues: int = DEFAULT_MAX_ISSUES) -> LoopResult:
    screen_ids = {s.id for s in screens}
    usage, log = Usage(), []
    previous, errors = None, []

    def finish(status: Status, message: str = "", draft: BacklogDraft | None = None) -> LoopResult:
        return LoopResult(status, draft, len(log), usage, errors, log, message)

    for cycle in range(1, max_cycles + 1):
        result: LLMResult | None = None
        failure = ""
        for attempt in range(2):  # one retry on LLM failure; it does not consume a cycle
            if usage.total_tokens >= token_budget:
                return finish(Status.BUDGET, f"token budget of {token_budget} reached before the next LLM call")
            try:
                result = author.draft(screens) if cycle == 1 else author.revise(screens, previous, errors)
                break
            except LLMError as exc:
                failure = str(exc)
        if result is None:
            return finish(Status.ERROR, f"LLM failed twice: {failure}")

        before = usage.total_tokens
        usage.add(result.usage)
        errors = (["no structured output returned"] if result.structured is None
                  else validate(result.structured, screen_ids, max_issues))
        log.append(CycleLog(cycle, usage.total_tokens - before, len(errors)))
        if not errors:
            return finish(Status.DONE, draft=BacklogDraft.model_validate(result.structured))
        previous = result.structured if isinstance(result.structured, dict) else None

    return finish(Status.MAX_CYCLES, f"no valid draft after {max_cycles} cycles")
