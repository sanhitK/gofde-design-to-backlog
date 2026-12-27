"""RunReport, KPIs and the console summary (R-14, R-16). Contains no secrets by construction:
the orchestrator redacts every message before it is stored."""
import json
import os
import re
import tempfile
import time
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Callable

_RUN_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _check_id(run_id: str) -> str:
    if not (isinstance(run_id, str) and _RUN_ID.match(run_id)):
        raise ValueError("invalid run id: use letters, digits, '-' and '_'")
    return run_id


class Metrics:
    """Counts retries per API: the clients' backoff sleeps go through `sleeper`."""

    def __init__(self) -> None:
        self.retries: dict[str, int] = {}

    def sleeper(self, name: str, sleep: Callable[[float], None] = time.sleep) -> Callable[[float], None]:
        def counted(seconds: float) -> None:
            self.retries[name] = self.retries.get(name, 0) + 1
            sleep(seconds)
        return counted


def _usage0() -> dict:
    return {"input_tokens": 0, "output_tokens": 0, "cache_creation_tokens": 0, "cache_read_tokens": 0,
            "total_tokens": 0, "cost_usd": 0.0}


@dataclass
class RunReport:
    run_id: str
    file_key: str
    node_id: str | None
    apply: bool
    model: str
    status: str = ""             # DONE | MAX_CYCLES | BUDGET | ERROR
    outcome: str = ""            # dry_run | applied | partial | not_published
    failed_stage: str | None = None
    error: str | None = None
    cycles: int = 0
    usage: dict = field(default_factory=_usage0)
    cache: dict = field(default_factory=lambda: {"figma_hits": 0, "figma_misses": 0, "draft_hit": None,
                                                 "figma_stale": False, "figma_offline": False, "figma_version": None})
    guard: dict = field(default_factory=lambda: {"flagged": 0, "reasons": {}})
    scout: dict = field(default_factory=lambda: {"screens": 0, "truncated": False})
    plan: dict = field(default_factory=lambda: {"create": 0, "link": 0, "skip": 0, "truncated": False})
    items: list = field(default_factory=list)
    created: list = field(default_factory=list)
    linked: list = field(default_factory=list)
    stages: list = field(default_factory=list)
    retries: dict = field(default_factory=dict)
    kpis: dict = field(default_factory=dict)
    seconds: float = 0.0

    def finalize(self) -> None:
        total = self.plan.get("create", 0) + self.plan.get("link", 0) + self.plan.get("skip", 0)
        done = self.status == "DONE"
        c = self.cache
        lookups = c.get("figma_hits", 0) + c.get("figma_misses", 0) + (0 if c.get("draft_hit") is None else 1)
        hits = c.get("figma_hits", 0) + (1 if c.get("draft_hit") else 0)
        self.kpis = {
            "tokens_per_issue": self.usage.get("total_tokens", 0) / total if total else None,
            "cycles_to_done": self.cycles if done else None,
            "first_pass": (self.cycles == 1) if done and self.cycles >= 1 else None,
            "dedupe_skip_rate": self.plan.get("skip", 0) / total if total else None,
            "cache_hit_rate": hits / lookups if lookups else None,
            "wall_seconds": self.seconds,
        }

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "RunReport":
        return cls(**{f.name: data[f.name] for f in fields(cls) if f.name in data})

    def write(self, directory: str | Path) -> Path:
        _check_id(self.run_id)
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{self.run_id}.json"
        fd, tmp = tempfile.mkstemp(dir=directory, suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(self.to_dict(), f, indent=2)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        return path

    @classmethod
    def load(cls, directory: str | Path, run_id: str) -> "RunReport":
        path = Path(directory) / f"{_check_id(run_id)}.json"
        if not path.exists():
            raise FileNotFoundError(f"no report for run {run_id} in {directory}")
        try:
            return cls.from_dict(json.loads(path.read_text()))
        except (ValueError, TypeError):
            raise ValueError(f"report {run_id} is corrupt") from None


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.0%}"


def format_summary(r: RunReport) -> str:
    u, k, c = r.usage, r.kpis, r.cache
    lines = [f"Run {r.run_id} | file {r.file_key}" + (f" | node {r.node_id}" if r.node_id else "")]
    if r.outcome == "dry_run":
        lines.append("DRY RUN: nothing was written. Re-run with --apply to create these issues.")
    lines.append(f"Status: {r.status} | outcome: {r.outcome} | {r.cycles} cycles | {r.seconds:.1f}s")
    if c.get("figma_stale"):
        version = c.get("figma_version") or "unknown"
        if c.get("figma_offline"):
            lines.append(f"OFFLINE: used the cached design (Figma version {version}); it may be out of date.")
        else:
            lines.append(f"STALE DESIGN: Figma was unavailable, so the cached copy (version {version}) was used; "
                         "it may be out of date.")
    if r.outcome == "stale_blocked":
        lines.append("BLOCKED: nothing was written. Re-run with --allow-stale to apply this cached design anyway, "
                     "or re-run once Figma is reachable.")
    elif r.error:
        where = f"Failed stage: {r.failed_stage}: " if r.failed_stage else "Note: "
        lines.append(where + r.error)
    lines.append(f"Tokens: {u['total_tokens']:,} (in {u['input_tokens']:,}, out {u['output_tokens']:,}, "
                 f"cache-create {u['cache_creation_tokens']:,}, cache-read {u['cache_read_tokens']:,}) | cost ${u['cost_usd']:.4f}")
    draft = {True: "hit", False: "miss", None: "n/a"}[c.get("draft_hit")]
    lines.append(f"Cache: figma {c['figma_hits']}/{c['figma_hits'] + c['figma_misses']} hits, draft {draft}")
    reasons = ", ".join(f"{n}={v}" for n, v in sorted(r.guard.get("reasons", {}).items()))
    lines.append(f"Guard: {r.guard.get('flagged', 0)} flagged" + (f" ({reasons})" if reasons else ""))
    if r.retries:
        lines.append("API retries: " + ", ".join(f"{n}={v}" for n, v in sorted(r.retries.items())))
    p = r.plan
    lines.append(f"Plan: create {p['create']}, link {p['link']}, skip {p['skip']}" + (" (truncated)" if p.get("truncated") else ""))
    for item in r.items:
        number = f" (#{item['number']})" if item.get("number") else ""
        lines.append(f"  {item['action']:6} {item['kind']:5} {item['title']}{number}")
    if r.created:
        lines.append("Created: " + ", ".join(f"#{x['number']} ({x['kind']})" for x in r.created))
    if r.outcome == "partial":
        lines.append("Partial publish: some issues were written before a failure. Rerun the same command to resume; "
                     "existing issues are skipped.")
    if k:
        lines.append(f"KPIs: tokens/issue {k['tokens_per_issue']:.0f}" if k.get("tokens_per_issue") is not None
                     else "KPIs: tokens/issue n/a")
        lines[-1] += (f" | first pass {_pct(1.0 if k.get('first_pass') else (0.0 if k.get('first_pass') is False else None))}"
                      f" | dedupe skip {_pct(k.get('dedupe_skip_rate'))} | cache hit {_pct(k.get('cache_hit_rate'))}")
    return "\n".join(lines)
