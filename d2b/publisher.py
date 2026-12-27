"""Publisher agent (R-30): the only code that writes to GitHub. No LLM.

Dry-run is the default. It refuses any plan that is not DONE, throttles writes, stops at the first
failure and reports what was created; a rerun resumes through the Planner without duplicates.
"""
import time
from dataclasses import dataclass, field
from typing import Callable, Protocol

from d2b.github import GitHubError
from d2b.loop import Status
from d2b.planner import PublishPlan
from d2b.render import LABELS

DEFAULT_WRITE_DELAY = 1.0  # GitHub asks clients to pace content-creating requests


class PublishRefused(Exception):
    """The plan is not publishable (status is not DONE)."""


class GitHubWriter(Protocol):
    def ensure_labels(self, labels: dict[str, str]) -> None: ...
    def create_issue(self, title: str, body: str, labels: list[str]) -> dict: ...
    def add_sub_issue(self, parent_number: int, child_id: int) -> None: ...


@dataclass
class PublishResult:
    applied: bool
    would_create: int = 0
    would_link: int = 0
    skipped: int = 0
    created: list[dict] = field(default_factory=list)
    linked: list[tuple[int, int]] = field(default_factory=list)
    completed: bool = False
    error: str | None = None


class Publisher:
    def __init__(self, github: GitHubWriter, *, write_delay: float = DEFAULT_WRITE_DELAY,
                 sleep: Callable[[float], None] = time.sleep, on_created: Callable | None = None):
        self.github, self.write_delay, self._sleep, self._on_created = github, write_delay, sleep, on_created
        self._wrote = False

    def publish(self, plan: PublishPlan, apply: bool = False) -> PublishResult:
        if plan.status is not Status.DONE:
            raise PublishRefused(f"refusing to publish a plan whose status is {plan.status.value}")
        result = PublishResult(applied=apply, would_create=plan.count("create"), would_link=plan.count("link"),
                               skipped=plan.count("skip"))
        if not apply:
            return result
        self._wrote = False
        numbers = {i.key: i.number for i in plan.items if i.kind == "epic" and i.number}
        try:
            self._write(lambda: self.github.ensure_labels(LABELS))
            for item in plan.items:
                if item.action == "skip":
                    continue
                if item.action == "create":
                    made = self._write(lambda i=item: self.github.create_issue(i.title, i.body, i.labels))
                    result.created.append({"key": item.key, "kind": item.kind, "number": made["number"]})
                    if self._on_created:  # record before linking, so a failed link still leaves a ledger entry
                        self._on_created(item, made["number"])
                    number, child_id = made["number"], made["id"]
                else:  # link an existing, unlinked issue
                    number, child_id = item.number, item.issue_id
                if item.kind == "epic":
                    numbers[item.key] = number
                    continue
                parent = numbers.get(item.parent_key)
                if parent is None:
                    raise GitHubError("parent epic was not created; rerun to resume")
                self._write(lambda p=parent, c=child_id: self.github.add_sub_issue(p, c))
                result.linked.append((parent, number))
            result.completed = True
        except GitHubError as exc:
            result.error = str(exc)
        return result

    def _write(self, call: Callable):
        if self._wrote and self.write_delay > 0:
            self._sleep(self.write_delay)
        self._wrote = True
        return call()
