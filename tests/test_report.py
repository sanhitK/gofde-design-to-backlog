"""RunReport, KPIs, Metrics and the console summary (R-14, R-16, R-17). Written before the implementation."""
import json

import pytest

from d2b.report import Metrics, RunReport, format_summary


def report(**kw):
    base = dict(run_id="20261223-101500-ab12cd", file_key="KEY12345", node_id=None, apply=False, model="claude-haiku-5-5")
    base.update(kw)
    return RunReport(**base)


def full():
    r = report(status="DONE", outcome="applied", cycles=2)
    r.usage = {"input_tokens": 10, "output_tokens": 1000, "cache_creation_tokens": 2000, "cache_read_tokens": 0,
               "total_tokens": 3010, "cost_usd": 0.0013}
    r.cache = {"figma_hits": 1, "figma_misses": 0, "draft_hit": False}
    r.plan = {"create": 1, "link": 0, "skip": 1, "truncated": False}
    r.items = [{"action": "create", "kind": "epic", "title": "Epic A", "number": None},
               {"action": "skip", "kind": "story", "title": "Story B", "number": 7}]
    r.created = [{"key": "k", "kind": "epic", "number": 11}]
    r.guard = {"flagged": 2, "reasons": {"override_instructions": 2}}
    r.retries = {"figma": 1}
    r.stages = [{"name": "scout", "seconds": 0.5, "ok": True}]
    r.seconds = 4.0
    r.finalize()
    return r


def test_R_14_report_roundtrips_through_json(tmp_path):
    r = full()
    path = r.write(tmp_path / "runs")
    assert path.name == f"{r.run_id}.json" and path.parent == tmp_path / "runs"
    back = RunReport.load(tmp_path / "runs", r.run_id)
    assert back == r and json.loads(path.read_text())["usage"]["total_tokens"] == 3010


def test_R_14_write_is_atomic_and_leaves_no_temp_files(tmp_path):
    full().write(tmp_path)
    assert [p.suffix for p in tmp_path.iterdir()] == [".json"]


@pytest.mark.parametrize("bad", ["", "../x", "a/b", "..", "a b", "x" * 100, "a\x00b"])
def test_R_14_run_ids_cannot_escape_the_runs_directory(tmp_path, bad):
    with pytest.raises(ValueError):
        report(run_id=bad).write(tmp_path)
    with pytest.raises(ValueError):
        RunReport.load(tmp_path, bad)


def test_R_14_loading_a_missing_or_corrupt_report_raises_a_clear_error(tmp_path):
    with pytest.raises(FileNotFoundError):
        RunReport.load(tmp_path, "nope")
    (tmp_path / "bad.json").write_text("{nope")
    with pytest.raises(ValueError, match="corrupt"):
        RunReport.load(tmp_path, "bad")


# ---- KPIs (R-16) ----

def test_R_16_kpis_are_derived_from_the_run():
    k = full().kpis
    assert k["tokens_per_issue"] == pytest.approx(3010 / 2)       # planned items: 2
    assert k["cycles_to_done"] == 2 and k["first_pass"] is False
    assert k["dedupe_skip_rate"] == pytest.approx(0.5)
    assert k["cache_hit_rate"] == pytest.approx(0.5)               # 1 hit (figma) of 2 lookups (figma, draft miss)
    assert k["wall_seconds"] == 4.0


def test_R_16_kpis_handle_empty_runs_without_dividing_by_zero():
    r = report(status="ERROR", outcome="not_published")
    r.finalize()
    k = r.kpis
    assert k["tokens_per_issue"] is None and k["dedupe_skip_rate"] is None and k["cache_hit_rate"] is None
    assert k["first_pass"] is None and k["cycles_to_done"] is None


def test_R_16_a_cached_draft_counts_as_zero_cycles_and_a_hit():
    r = report(status="DONE", outcome="dry_run", cycles=0)
    r.cache = {"figma_hits": 0, "figma_misses": 1, "draft_hit": True}
    r.finalize()
    assert r.kpis["cycles_to_done"] == 0 and r.kpis["cache_hit_rate"] == pytest.approx(0.5)


# ---- summary (R-16) ----

def test_R_16_summary_shows_status_tokens_cost_cache_plan_and_guard():
    text = format_summary(full())
    for needle in ("DONE", "3,010", "$0.0013", "cycles", "Epic A", "Story B", "#11", "flagged", "retries"):
        assert needle in text, needle


def test_R_16_dry_run_summary_says_nothing_was_written():
    r = report(status="DONE", outcome="dry_run")
    r.plan = {"create": 1, "link": 0, "skip": 0, "truncated": False}
    r.finalize()
    text = format_summary(r)
    assert "DRY RUN" in text and "--apply" in text


def test_R_16_error_summary_names_the_failed_stage_and_message():
    r = report(status="ERROR", outcome="not_published", failed_stage="scout", error="Figma file type not supported")
    r.finalize()
    text = format_summary(r)
    assert "ERROR" in text and "scout" in text and "not supported" in text


def test_R_16_partial_publish_summary_says_how_to_resume():
    r = report(status="DONE", outcome="partial", apply=True, error="GitHub returned HTTP 502 on a write")
    r.created = [{"key": "k", "kind": "epic", "number": 5}]
    r.finalize()
    text = format_summary(r)
    assert "partial" in text.lower() and "rerun" in text.lower() and "#5" in text


# ---- Metrics ----

def test_R_16_metrics_sleeper_counts_retries_per_api_and_still_sleeps():
    slept = []
    m = Metrics()
    f, g = m.sleeper("figma", slept.append), m.sleeper("github", slept.append)
    f(1.0), f(2.0), g(0.5)
    assert slept == [1.0, 2.0, 0.5] and m.retries == {"figma": 2, "github": 1}


# ---- stale design (R-35, R-36) ----

def test_R_35_summary_warns_when_the_design_came_from_the_cache_after_an_outage():
    r = report(status="DONE", outcome="dry_run")
    r.cache = {"figma_hits": 1, "figma_misses": 0, "draft_hit": True, "figma_stale": True, "figma_offline": False, "figma_version": "123"}
    r.finalize()
    text = format_summary(r)
    assert "STALE" in text and "123" in text and "unavailable" in text.lower()


def test_R_35_summary_for_offline_mode_says_offline_not_outage():
    r = report(status="DONE", outcome="dry_run")
    r.cache = {"figma_hits": 1, "figma_misses": 0, "draft_hit": True, "figma_stale": True, "figma_offline": True, "figma_version": "123"}
    r.finalize()
    text = format_summary(r)
    assert "OFFLINE" in text and "123" in text and "unavailable" not in text.lower()


def test_R_36_blocked_apply_is_explained_with_the_way_out():
    r = report(status="DONE", outcome="stale_blocked", apply=True,
               error="Figma is unavailable and the cached design may be out of date")
    r.cache = {"figma_hits": 1, "figma_misses": 0, "draft_hit": True, "figma_stale": True, "figma_offline": False, "figma_version": "9"}
    r.finalize()
    text = format_summary(r)
    assert "BLOCKED" in text and "--allow-stale" in text and "nothing was written" in text.lower()


def test_R_35_old_reports_without_the_new_cache_fields_still_load_and_print(tmp_path):
    r = full()
    r.cache = {"figma_hits": 1, "figma_misses": 0, "draft_hit": False}
    r.write(tmp_path)
    assert "STALE" not in format_summary(RunReport.load(tmp_path, r.run_id))
