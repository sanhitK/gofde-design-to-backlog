"""Planner agent (R-28, R-12): decide create / skip / link for every epic and story. No LLM.

It reads GitHub once (issues labelled `d2b`, open and closed) and never writes. Only a DONE loop
result can be planned, so nothing unvalidated can ever reach the Publisher.
"""
from dataclasses import dataclass, field
from typing import Protocol

from d2b.loop import LoopResult, Status
from d2b.models import Screen
from d2b.render import MARKER_RE, Rendered, normalize_title, render_epic, render_story
from d2b.validator import DEFAULT_MAX_ISSUES

LABEL = "d2b"


class PlanError(Exception):
    """The loop result cannot be planned (not DONE, or no draft)."""


class GitHubReader(Protocol):
    def list_issues(self, label: str) -> list[dict]: ...
    def get_issue(self, number: int) -> dict | None: ...
    def list_sub_issue_numbers(self, number: int) -> set[int]: ...


@dataclass
class PlanItem:
    kind: str                    # "epic" | "story"
    key: str                     # unique within the plan (the stable id, not the LLM's key)
    parent_key: str | None
    stable_id: str
    action: str                  # "create" | "skip" | "link"
    title: str
    body: str
    labels: list
    number: int | None = None    # existing issue number (skip / link)
    issue_id: int | None = None  # existing issue id (needed to link it)


@dataclass
class PublishPlan:
    file_key: str
    status: Status
    items: list[PlanItem] = field(default_factory=list)
    truncated: bool = False

    def count(self, action: str) -> int:
        return sum(1 for i in self.items if i.action == action)


class Planner:
    def __init__(self, github: GitHubReader, max_creates: int = DEFAULT_MAX_ISSUES):
        self.github, self.max_creates = github, max_creates

    def plan(self, result: LoopResult, screens: list[Screen], file_key: str,
             ledger: dict[str, int] | None = None) -> PublishPlan:
        if not result.publishable:
            raise PlanError(f"only a DONE draft can be planned (status is {result.status.value})")
        by_id = {s.id: s for s in screens}
        by_marker, by_title = self._index(self.github.list_issues(LABEL))
        sub_cache: dict[int, set[int]] = {}

        ledger = ledger or {}

        def find(kind: str, r: Rendered) -> dict | None:
            hit = by_marker.get(r.stable_id) or by_title.get((kind, normalize_title(r.title)))
            if hit or r.stable_id not in ledger:
                return hit
            # The list can lag behind recent creates: trust a direct fetch of what we created.
            issue = self.github.get_issue(ledger[r.stable_id])
            if issue and "d2b" in issue.get("labels", []):
                marker = MARKER_RE.search(issue.get("body") or "")
                if marker and marker.group(1) == r.stable_id:
                    by_marker[r.stable_id] = {"number": issue["number"], "id": issue["id"]}
                    return by_marker[r.stable_id]
            return None

        items: list[PlanItem] = []
        for epic in result.draft.epics:
            er = render_epic(epic, file_key, by_id)
            found = find("epic", er)
            items.append(PlanItem("epic", er.stable_id, None, er.stable_id, "skip" if found else "create",
                                  er.title, er.body, er.labels, found["number"] if found else None,
                                  found["id"] if found else None))
            for story in epic.stories:
                sr = render_story(story, file_key, by_id)
                hit = find("story", sr)
                action = "create"
                if hit:
                    action = "link"
                    if found:  # parent exists: is the story already one of its sub-issues?
                        if found["number"] not in sub_cache:
                            sub_cache[found["number"]] = self.github.list_sub_issue_numbers(found["number"])
                        if hit["number"] in sub_cache[found["number"]]:
                            action = "skip"
                items.append(PlanItem("story", sr.stable_id, er.stable_id, sr.stable_id, action, sr.title, sr.body,
                                      sr.labels, hit["number"] if hit else None, hit["id"] if hit else None))
        kept, truncated = self._apply_cap(items)
        return PublishPlan(file_key, result.status, kept, truncated)

    @staticmethod
    def _index(issues: list[dict]) -> tuple[dict, dict]:
        by_marker: dict[str, dict] = {}
        by_title: dict[tuple[str, str], dict] = {}
        for issue in sorted(issues, key=lambda i: i["number"]):  # oldest first: the original wins over later duplicates
            labels = set(issue.get("labels") or [])
            kind = "epic" if "type:epic" in labels else "story" if "type:story" in labels else None
            record = {"number": issue["number"], "id": issue["id"]}
            marker = MARKER_RE.search(issue.get("body") or "")
            if marker:
                by_marker.setdefault(marker.group(1), record)
            if kind:
                by_title.setdefault((kind, normalize_title(issue.get("title", ""))), record)
        return by_marker, by_title

    def _apply_cap(self, items: list[PlanItem]) -> tuple[list[PlanItem], bool]:
        kept: list[PlanItem] = []
        dropped_parents: set[str] = set()
        creates, truncated = 0, False
        for item in items:
            orphaned = item.parent_key in dropped_parents and item.action != "skip"
            over = item.action == "create" and creates >= self.max_creates
            if orphaned or over:
                truncated = True
                if item.kind == "epic":
                    dropped_parents.add(item.key)
                continue
            if item.action == "create":
                creates += 1
            kept.append(item)
        return kept, truncated
