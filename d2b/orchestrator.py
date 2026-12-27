"""Orchestrator (R-31): runs the agents in a fixed order and always returns one RunReport. No LLM.

Scout -> Guard -> Author loop -> Planner -> Publisher. A stage failure ends the run with status ERROR
and later stages do not run. If the loop is not DONE, GitHub is never touched, not even for a read.
A DONE draft is cached immediately, so a rerun after a partial publish reuses the same titles.
"""
import secrets as _secrets
import time
from collections import Counter
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, Callable

from d2b.author import DEFAULT_MODEL, PROMPT_VERSION, SYSTEM_PROMPT, Author
from d2b.cache import CachingFigmaClient, DiskCache, sha
from d2b.config import redact
from d2b.figma import FigmaError
from d2b.github import GitHubError
from d2b.guard import guard_screens
from d2b.ledger import Ledger
from d2b.loop import MAX_CYCLES, TOKEN_BUDGET, LoopResult, Status, run_loop
from d2b.models import BacklogDraft, Screen
from d2b.planner import PlanError, Planner
from d2b.publisher import DEFAULT_WRITE_DELAY, Publisher
from d2b.report import Metrics, RunReport
from d2b.scout import Scout, ScoutError
from d2b.validator import DEFAULT_MAX_ISSUES, validate


def default_run_id() -> str:
    return f"{datetime.now():%Y%m%d-%H%M%S}-{_secrets.token_hex(3)}"


@dataclass
class Settings:
    model: str = DEFAULT_MODEL
    max_cycles: int = MAX_CYCLES
    token_budget: int = TOKEN_BUDGET
    max_issues: int = DEFAULT_MAX_ISSUES
    write_delay: float = DEFAULT_WRITE_DELAY
    offline: bool = False        # never contact Figma; use the cached design only
    allow_stale: bool = False    # let --apply proceed on a design served from cache after a Figma outage


@dataclass
class Deps:
    figma: Any
    llm: Any
    github: Any
    cache: DiskCache | None
    metrics: Metrics
    secrets: list = field(default_factory=list)
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic
    make_id: Callable[[], str] = default_run_id
    repo_id: str = ""   # "owner/repo", keys the ledger


@contextmanager
def _stage(report: RunReport, name: str, clock: Callable[[], float]):
    start = clock()
    entry = {"name": name, "seconds": 0.0, "ok": True}
    report.stages.append(entry)
    try:
        yield entry
    except BaseException:
        entry["ok"] = False
        raise
    finally:
        entry["seconds"] = round(clock() - start, 3)


def draft_key(screens: list[Screen], settings: Settings) -> str:
    content = [s.model_dump(exclude={"frame_url"}) for s in screens]
    return sha("draft", PROMPT_VERSION, SYSTEM_PROMPT, settings.model, settings.max_issues, content)


def run_pipeline(file_key: str, deps: Deps, *, node_id: str | None = None, apply: bool = False,
                 settings: Settings | None = None) -> RunReport:
    settings = settings or Settings()
    started = deps.clock()
    report = RunReport(run_id=deps.make_id(), file_key=file_key, node_id=node_id, apply=apply, model=settings.model)
    try:
        _execute(report, file_key, deps, node_id, apply, settings)
    finally:
        report.seconds = round(deps.clock() - started, 3)
        report.retries = dict(deps.metrics.retries)
        if report.error:
            report.error = redact(report.error, deps.secrets)
        report.finalize()
    return report


def _fail(report: RunReport, stage: str, exc: Exception) -> None:
    report.status, report.outcome, report.failed_stage, report.error = "ERROR", "not_published", stage, str(exc)


def _execute(report: RunReport, file_key: str, deps: Deps, node_id: str | None, apply: bool, settings: Settings) -> None:
    clock = deps.clock
    figma = CachingFigmaClient(deps.figma, deps.cache, offline=settings.offline) if deps.cache else deps.figma

    # 1. Scout
    try:
        with _stage(report, "scout", clock):
            if settings.offline and not deps.cache:
                raise FigmaError("offline mode needs the cache: remove --no-cache, and run once online first")
            scan = Scout(figma).scan(file_key, node_id)
    except (ScoutError, FigmaError) as exc:
        _record_cache(report, figma, None)
        return _fail(report, "scout", exc)
    report.scout = {"screens": len(scan.screens), "truncated": scan.truncated}

    # 2. Guard
    with _stage(report, "guard", clock):
        screens, sanitize = guard_screens(scan.screens)
    report.guard = {"flagged": len(sanitize.flagged), "reasons": dict(Counter(f.reason for f in sanitize.flagged))}

    # 3. Author <-> Validator loop, with the draft cache in front of it
    screen_ids = {s.id for s in screens}
    key = draft_key(screens, settings)
    result: LoopResult | None = None
    cached = deps.cache.get("draft", key) if deps.cache else None
    with _stage(report, "author", clock) as stage:
        if isinstance(cached, dict) and not validate(cached, screen_ids, settings.max_issues):
            result = LoopResult(Status.DONE, BacklogDraft.model_validate(cached), cycles=0)
            draft_hit: bool | None = True
        else:
            draft_hit = False if deps.cache else None
            result = run_loop(Author(deps.llm, settings.model, settings.max_issues), screens, max_cycles=settings.max_cycles,
                              token_budget=settings.token_budget, max_issues=settings.max_issues)
        stage["ok"] = result.status is Status.DONE
    _record_cache(report, figma, draft_hit)
    report.status, report.cycles = result.status.value, result.cycles
    report.usage = {**asdict(result.usage), "total_tokens": result.usage.total_tokens}
    if not result.publishable:
        report.outcome = "not_published"
        report.error = result.message or "; ".join(result.errors[:5])
        return
    if draft_hit is False and deps.cache:
        deps.cache.put("draft", key, result.draft.model_dump())

    # 4. Planner (the first and only GitHub read)
    try:
        with _stage(report, "planner", clock):
            ledger = Ledger(deps.cache, deps.repo_id, file_key)
            plan = Planner(deps.github, settings.max_issues).plan(result, screens, file_key, ledger=ledger.entries())
    except (GitHubError, PlanError) as exc:
        return _fail(report, "planner", exc)
    report.plan = {"create": plan.count("create"), "link": plan.count("link"), "skip": plan.count("skip"),
                   "truncated": plan.truncated}

    # 5. Publisher (dry-run unless apply)
    with _stage(report, "publisher", clock) as stage:
        # An outage fallback is not consent to write from a possibly outdated design; --offline and --allow-stale are.
        blocked = apply and getattr(figma, "stale", False) and not getattr(figma, "offline", False) and not settings.allow_stale
        published = Publisher(deps.github, write_delay=settings.write_delay, sleep=deps.sleep,
                              on_created=lambda item, number: ledger.record(item.key, number)).publish(plan, apply=apply and not blocked)
        stage["ok"] = published.error is None
    made = {c["key"]: c["number"] for c in published.created}
    report.items = [{"action": i.action, "kind": i.kind, "title": i.title, "number": i.number or made.get(i.key)}
                    for i in plan.items]
    report.created = published.created
    report.linked = [list(pair) for pair in published.linked]
    report.outcome = "dry_run" if not apply else ("applied" if published.completed else "partial")
    report.error = published.error
    if blocked:
        report.outcome = "stale_blocked"
        report.error = (f"Figma is unavailable and the design is the cached copy from version {figma.stale_version}, which may "
                        "be out of date. Nothing was written. Re-run with --allow-stale to apply it anyway.")


def _record_cache(report: RunReport, figma: Any, draft_hit: bool | None) -> None:
    report.cache = {"figma_hits": getattr(figma, "hits", 0), "figma_misses": getattr(figma, "misses", 0),
                    "draft_hit": draft_hit, "figma_stale": bool(getattr(figma, "stale", False)),
                    "figma_offline": bool(getattr(figma, "offline", False)), "figma_version": getattr(figma, "stale_version", None)}
