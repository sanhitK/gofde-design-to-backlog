"""Verify (R-37..R-40): read-only audit of the published backlog against the design. No LLM, no writes.

The question it answers: does the backlog on GitHub still cover the design, and is it well formed?
Issues are attributed to a file by the Figma links the Publisher put in their bodies. Screen coverage and
structure are exact checks. Element coverage is a lexical heuristic (the criteria are LLM paraphrases), so by
default it only warns.
"""
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from d2b.cache import CachingFigmaClient
from d2b.figma import FigmaError
from d2b.github import GitHubError
from d2b.guard import PLACEHOLDER, guard_screens, sanitize_output
from d2b.ledger import Ledger
from d2b.models import Screen
from d2b.render import MARKER_RE
from d2b.scout import Scout, ScoutError
from d2b.validator import _GWT

LABEL = "d2b"
MAX_TEXT_FINDINGS = 20
MAX_FINDINGS = 100
_LINK = re.compile(r"https://www\.figma\.com/design/([A-Za-z0-9]+)\?node-id=(\d+-\d+)")
_CHECKBOX = re.compile(r"^- \[[ xX]\] (.*)$")


class VerifyError(Exception):
    """Verification could not run (design or GitHub unreadable). Never a pass."""


@dataclass
class VerifySettings:
    min_text_coverage: float = 0.0
    offline: bool = False


@dataclass
class Finding:
    severity: str          # "error" | "warning"
    code: str
    message: str
    issue: int | None = None

    def to_dict(self) -> dict:
        return {"severity": self.severity, "code": self.code, "message": self.message, "issue": self.issue}


@dataclass
class VerifyReport:
    file_key: str
    screens: int = 0
    covered_screens: int = 0
    epics: int = 0
    stories: int = 0
    texts_total: int = 0
    texts_mentioned: int = 0
    stale: bool = False
    offline: bool = False
    findings: list[Finding] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not any(f.severity == "error" for f in self.findings)

    @property
    def text_coverage(self) -> float:
        return self.texts_mentioned / self.texts_total if self.texts_total else 1.0

    def to_dict(self) -> dict:
        return {"ok": self.ok, "file_key": self.file_key, "screens": self.screens, "covered_screens": self.covered_screens,
                "epics": self.epics, "stories": self.stories, "texts_total": self.texts_total,
                "texts_mentioned": self.texts_mentioned, "text_coverage": round(self.text_coverage, 3),
                "stale": self.stale, "offline": self.offline, "findings": [f.to_dict() for f in self.findings]}


def _norm(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


@dataclass
class _Issue:
    number: int
    title: str
    body: str
    kind: str                       # "epic" | "story"
    nodes: list[str]
    marker: str | None

    @property
    def text(self) -> str:
        body = MARKER_RE.sub("", re.sub(r"### Design\n(?:- .*\n?)*", "", self.body))
        return _norm(f"{self.title}\n{body}")

    @property
    def criteria(self) -> list[str]:
        match = re.search(r"### Acceptance criteria\n(.*?)(?:\n###|\n<!--|\Z)", self.body, re.DOTALL)
        lines = (match.group(1) if match else "").splitlines()
        return [m.group(1) for m in (_CHECKBOX.match(line.strip()) for line in lines) if m]


def _parse(issue: dict, file_key: str) -> _Issue | None:
    labels = set(issue.get("labels") or [])
    kind = "epic" if "type:epic" in labels else "story" if "type:story" in labels else None
    body = issue.get("body") or ""
    links = _LINK.findall(body)
    if kind is None or not any(key == file_key for key, _ in links):
        return None
    marker = MARKER_RE.search(body)
    nodes = sorted({node.replace("-", ":") for key, node in links if key == file_key})
    return _Issue(issue["number"], str(issue.get("title", "")), body, kind, nodes, marker.group(1) if marker else None)


def verify_backlog(file_key: str, screens: list[Screen], issues: list[dict], sub_issues: dict[int, set[int]], *,
                   scoped: bool = False, min_text_coverage: float = 0.0) -> VerifyReport:
    """Pure audit. `issues` are compact GitHub issues; `sub_issues` maps an epic number to its child numbers."""
    report = VerifyReport(file_key, screens=len(screens))
    ours = [i for i in (_parse(raw, file_key) for raw in issues) if i]
    epics = [i for i in ours if i.kind == "epic"]
    stories = [i for i in ours if i.kind == "story"]
    report.epics, report.stories = len(epics), len(stories)
    add = report.findings.append
    if not epics and not stories:
        add(Finding("error", "no_backlog", "No d2b backlog issues for this design were found on GitHub."))
        return report

    by_id = {s.id: s for s in screens}
    covering: dict[str, list[_Issue]] = {sid: [] for sid in by_id}
    for story in stories:
        for node in story.nodes:
            if node in by_id:
                covering[node].append(story)
            elif not scoped:
                add(Finding("warning", "unknown_node", f"Story links design node {node}, which is no longer in the design.",
                            story.number))
    report.covered_screens = sum(1 for sid in by_id if covering[sid])
    for sid, screen in by_id.items():
        if not covering[sid]:
            add(Finding("error", "uncovered_screen",
                        f"Screen {sid} '{sanitize_output(screen.name, 60)}' is not covered by any story."))

    story_numbers = {s.number for s in stories}
    children = set()
    for epic in epics:
        mine = sub_issues.get(epic.number, set()) & story_numbers
        children |= mine
        if not mine:
            add(Finding("error", "empty_epic", "Epic has no stories linked as sub-issues.", epic.number))
    for story in stories:
        criteria = story.criteria
        if len(criteria) < 2 or not all(_GWT.match(c) for c in criteria):
            add(Finding("error", "bad_criteria",
                        "Story needs at least two acceptance criteria, each Given/When/Then.", story.number))
        if story.number not in children:
            add(Finding("error", "orphan_story", "Story is not a sub-issue of any epic.", story.number))

    seen: dict[str, int] = {}
    for issue in sorted(ours, key=lambda i: i.number):
        if issue.marker and issue.marker in seen:
            add(Finding("warning", "duplicate_marker", f"Same stable ID as #{seen[issue.marker]}.", issue.number))
        elif issue.marker:
            seen[issue.marker] = issue.number

    _text_coverage(report, by_id, covering, min_text_coverage)
    del report.findings[MAX_FINDINGS:]
    return report


def _text_coverage(report: VerifyReport, by_id: dict[str, Screen], covering: dict[str, list[_Issue]], minimum: float) -> None:
    shown = 0
    for sid, screen in by_id.items():
        haystack = "\n".join(s.text for s in covering[sid])
        for raw in screen.texts:
            clean = sanitize_output(raw, 400)
            if raw == PLACEHOLDER or not any(ch.isalpha() for ch in clean):
                continue
            report.texts_total += 1
            if _norm(clean) in haystack:
                report.texts_mentioned += 1
            elif shown < MAX_TEXT_FINDINGS:
                shown += 1
                report.findings.append(Finding(
                    "warning", "text_not_mentioned",
                    f"Screen '{sanitize_output(screen.name, 40)}' text not mentioned in its stories: "
                    f"\"{sanitize_output(raw, 60)}\""))
    if report.texts_total and report.text_coverage < minimum:
        report.findings.append(Finding(
            "error", "low_text_coverage",
            f"Only {report.text_coverage:.0%} of design texts are mentioned in stories (required {minimum:.0%})."))


def run_verify(file_key: str, deps: Any, *, node_id: str | None = None,
               settings: VerifySettings | None = None) -> VerifyReport:
    settings = settings or VerifySettings()
    if settings.offline and not deps.cache:
        raise VerifyError("offline mode needs the cache: remove --no-cache, and run once online first")
    figma = CachingFigmaClient(deps.figma, deps.cache, offline=settings.offline) if deps.cache else deps.figma
    try:
        scan = Scout(figma).scan(file_key, node_id)
    except (ScoutError, FigmaError) as exc:
        raise VerifyError(str(exc)) from exc
    screens, _ = guard_screens(scan.screens)

    try:
        issues = deps.github.list_issues(LABEL)
        listed = {i["number"] for i in issues}
        for number in sorted(set(Ledger(deps.cache, deps.repo_id, file_key).entries().values()) - listed):
            issue = deps.github.get_issue(number)          # the list can lag behind recent creates
            if issue and LABEL in issue.get("labels", []):
                issues.append(issue)
        subs = {i["number"]: deps.github.list_sub_issue_numbers(i["number"])
                for i in issues if (p := _parse(i, file_key)) and p.kind == "epic"}
    except GitHubError as exc:
        raise VerifyError(str(exc)) from exc

    report = verify_backlog(file_key, screens, issues, subs, scoped=node_id is not None,
                            min_text_coverage=settings.min_text_coverage)
    report.offline = settings.offline
    report.stale = bool(getattr(figma, "stale", False)) and not settings.offline
    return report


def format_verify(report: VerifyReport) -> str:
    lines = [f"Verify: {'PASS' if report.ok else 'FAIL'}  (file {report.file_key})",
             f"  Screens covered:  {report.covered_screens}/{report.screens}",
             f"  Backlog:          {report.epics} epics, {report.stories} stories",
             f"  Design texts mentioned: {report.texts_mentioned}/{report.texts_total} ({report.text_coverage:.0%}, heuristic)"]
    if report.stale:
        lines.append("  NOTE: Figma was unavailable; this used the cached design, which may be out of date.")
    elif report.offline:
        lines.append("  NOTE: offline mode; this used the cached design, which may be out of date.")
    for severity in ("error", "warning"):
        for f in (x for x in report.findings if x.severity == severity):
            where = f" #{f.issue}" if f.issue else ""
            lines.append(f"  {severity.upper():7} {f.code}{where}: {f.message}")
    return "\n".join(lines)
