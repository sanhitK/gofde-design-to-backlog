"""Verify (R-37..R-40): a read-only audit of the published backlog against the design. Written before the implementation.

Most tests publish a real backlog through the pipeline into FakeGitHub, then damage it the way real life does
(a design that grew, an edited issue, an unlinked story) and check that verify notices.
"""
import re
from itertools import count

import pytest

from d2b.cache import DiskCache
from d2b.figma import FigmaError, FigmaUnavailable
from d2b.github import GitHubError
from d2b.orchestrator import Deps, Settings, run_pipeline
from d2b.report import Metrics
from d2b.verifier import VerifyError, VerifySettings, format_verify, run_verify
from tests.fakes import (GWT_A, GWT_B, FakeFigmaClient, FakeGitHub, ScriptedLLM, canvas, client_for, frame, load_fixture,
                         make_draft, res, text)

FX = load_fixture()
KEY = FX["file_key"]


def design(*frames):
    return client_for(canvas("0:1", "Page", list(frames)))


A = frame("1:1", "Welcome", [text("t1", "Get started"), text("t2", "Create your space")])
B = frame("1:2", "Profile", [text("t3", "Save profile"), text("t4", "12345")])
C = frame("1:3", "Settings", [text("t5", "Log out")])


def deps(figma, gh, cache=None, llm=None):
    ticks = count()
    return Deps(figma=figma, llm=llm, github=gh, cache=cache, metrics=Metrics(), sleep=lambda _: None,
                clock=lambda: next(ticks) * 0.1, make_id=lambda: "v-1", repo_id="me/repo")


def publish(figma, draft, gh=None, cache=None):
    gh = gh or FakeGitHub()
    d = deps(figma, gh, cache, ScriptedLLM(res(draft)))
    r = run_pipeline(KEY, d, apply=True, settings=Settings(write_delay=0.0))
    assert (r.status, r.outcome) == ("DONE", "applied"), r.error
    return gh


def verify(figma, gh, cache=None, node=None, **kw):
    return run_verify(KEY, deps(figma, gh, cache), node_id=node, settings=VerifySettings(**kw))


def codes(report, severity=None):
    return sorted(f.code for f in report.findings if severity in (None, f.severity))


def draft_for(*ids, mention=()):
    d = make_draft(list(ids))
    if mention:
        d["epics"][0]["stories"][0]["acceptance_criteria"][0] = f"Given a user When they tap {mention[0]} Then it works"
    return d


# ---- R-37: read-only, no LLM ----

def test_R_37_a_complete_backlog_passes_and_verify_only_reads():
    fig = design(A, B)
    gh = publish(fig, draft_for("1:1", "1:2"))
    writes = list(gh.writes)
    r = verify(fig, gh)
    assert r.ok and codes(r, "error") == [] and r.screens == 2 and r.covered_screens == 2
    assert (r.epics, r.stories) == (1, 2)
    assert gh.writes == writes                                    # not one create, label or link call


def test_R_37_verify_needs_no_llm():
    fig, gh = design(A), None
    gh = publish(fig, draft_for("1:1"))
    assert run_verify(KEY, deps(fig, gh, llm=None), settings=VerifySettings()).ok


def test_R_37_issues_that_link_to_another_figma_file_are_ignored():
    fig = design(A)
    gh = publish(fig, draft_for("1:1"))
    gh.seed("story", "Other file story", "a" * 12,
            body="x\n\n### Design\n- [S](https://www.figma.com/design/OTHERFILE?node-id=9-9)\n\n<!-- d2b:id=" + "a" * 12 + " -->")
    r = verify(fig, gh)
    assert r.ok and r.stories == 1


def test_R_37_a_github_failure_is_an_error_not_a_pass():
    class Broken(FakeGitHub):
        def list_issues(self, label):
            raise GitHubError("GitHub is down", 502)
    with pytest.raises(VerifyError) as e:
        verify(design(A), Broken())
    assert "GitHub is down" in str(e.value)


def test_R_37_a_design_failure_is_an_error_not_a_pass():
    with pytest.raises(VerifyError) as e:
        verify(FakeFigmaClient(error=FigmaError("File not found")), FakeGitHub())
    assert "File not found" in str(e.value)


def test_R_37_offline_without_a_cached_design_is_an_error(tmp_path):
    with pytest.raises(VerifyError):
        verify(design(A), FakeGitHub(), cache=DiskCache(tmp_path), offline=True)


def test_R_37_a_cached_design_served_during_an_outage_is_reported_as_stale(tmp_path):
    cache = DiskCache(tmp_path)
    fig = design(A)
    gh = publish(fig, draft_for("1:1"), cache=cache)
    down = FakeFigmaClient.from_fixture(FX)
    r1 = verify(fig, gh, cache=cache)
    assert not r1.stale
    fig.error = FigmaUnavailable("rate limited", 429)
    r2 = verify(fig, gh, cache=cache)
    assert r2.stale and r2.ok and "out of date" in format_verify(r2)


def test_R_37_ledger_issues_missing_from_a_lagging_list_are_fetched_directly(tmp_path):
    from d2b.ledger import Ledger
    cache = DiskCache(tmp_path)
    fig = design(A)
    gh = publish(fig, draft_for("1:1"), cache=cache)
    gh.hide_latest(1)                                              # the story is missing from the list endpoint
    lagging = run_verify(KEY, Deps(figma=fig, llm=None, github=gh, cache=None, metrics=Metrics(), repo_id="me/repo"),
                         settings=VerifySettings())
    assert "uncovered_screen" in codes(lagging)                    # without the ledger the lag looks like a gap
    r = verify(fig, gh, cache=cache)
    assert r.ok and r.stories == 1


# ---- R-38: coverage of screens ----

def test_R_38_no_backlog_at_all_is_an_error():
    r = verify(design(A), FakeGitHub())
    assert not r.ok and "no_backlog" in codes(r, "error")


def test_R_38_a_screen_added_after_publishing_is_reported_uncovered():
    gh = publish(design(A, B), draft_for("1:1", "1:2"))
    r = verify(design(A, B, C), gh)
    assert not r.ok and codes(r, "error") == ["uncovered_screen"] and r.covered_screens == 2 and r.screens == 3
    assert any("Settings" in f.message for f in r.findings)


def test_R_38_a_screen_removed_from_the_design_is_a_warning_not_an_error():
    gh = publish(design(A, B), draft_for("1:1", "1:2"))
    r = verify(design(A), gh)
    assert r.ok and codes(r, "warning").count("unknown_node") == 1


def test_R_38_node_scope_limits_the_audit_to_that_frame():
    gh = publish(design(A, B), draft_for("1:1", "1:2"))
    fig = design(A, B)
    fig.nodes["1:1"] = A                                            # a frame is addressable on its own, like on Figma
    r = verify(fig, gh, node="1:1")
    assert r.ok and r.screens == 1 and "unknown_node" not in codes(r)


# ---- R-39: structure of the issues ----

def _edit(gh, number, old, new):
    issue = next(i for i in gh.issues if i["number"] == number)
    assert old in issue["body"]
    issue["body"] = issue["body"].replace(old, new)


def test_R_39_a_criterion_edited_away_from_given_when_then_is_flagged():
    gh = publish(design(A), draft_for("1:1"))
    _edit(gh, 2, f"- [ ] {GWT_A}", "- [ ] make it nice")
    r = verify(design(A), gh)
    assert not r.ok and codes(r, "error") == ["bad_criteria"]


def test_R_39_a_story_with_fewer_than_two_criteria_is_flagged():
    gh = publish(design(A), draft_for("1:1"))
    _edit(gh, 2, f"- [ ] {GWT_B}\n", "")
    r = verify(design(A), gh)
    assert "bad_criteria" in codes(r, "error")


def test_R_39_a_story_unlinked_from_its_epic_is_an_orphan_and_leaves_the_epic_empty():
    gh = publish(design(A), draft_for("1:1"))
    gh.sub.clear()
    r = verify(design(A), gh)
    assert codes(r, "error") == ["empty_epic", "orphan_story"]


def test_R_39_two_issues_with_one_stable_id_are_a_warning():
    gh = publish(design(A), draft_for("1:1"))
    story = gh.issues[1]
    gh.seed("story", "Copy of story", body=story["body"])
    gh.sub[1].add(3)
    r = verify(design(A), gh)
    assert r.ok and codes(r, "warning").count("duplicate_marker") == 1


def test_R_39_closed_issues_still_count_as_coverage():
    gh = publish(design(A), draft_for("1:1"))
    gh.issues[1]["state"] = "closed"
    assert verify(design(A), gh).ok


# ---- R-40: element coverage (heuristic) ----

def test_R_40_texts_mentioned_in_a_covering_story_are_counted_and_others_warned():
    fig = design(A, B)
    gh = publish(fig, draft_for("1:1", "1:2", mention=("Get started",)))
    r = verify(fig, gh)
    assert r.ok and r.texts_total == 3                             # "12345" has no letters and is ignored
    assert r.texts_mentioned == 1 and round(r.text_coverage, 2) == 0.33
    missing = [f.message for f in r.findings if f.code == "text_not_mentioned"]
    assert len(missing) == 2 and any("Create your space" in m for m in missing) and not any("Get started" in m for m in missing)


def test_R_40_matching_ignores_case_spacing_and_unicode_forms():
    fig = design(frame("1:1", "Welcome", [text("t1", "Get   Started")]))
    d = make_draft(["1:1"])
    d["epics"][0]["stories"][0]["acceptance_criteria"][0] = "Given a user When they tap get started Then it works"
    gh = publish(fig, d)
    assert verify(fig, gh).text_coverage == 1.0


def test_R_40_a_mention_in_a_story_for_a_different_screen_does_not_count():
    fig = design(A, B)
    gh = publish(fig, draft_for("1:1", "1:2", mention=("Save profile",)))     # mentioned in the story of screen 1:1
    r = verify(fig, gh)
    assert not any("Save profile" in f.message and f.code != "text_not_mentioned" for f in r.findings)
    assert "Save profile" in " ".join(f.message for f in r.findings if f.code == "text_not_mentioned")


def test_R_40_min_text_coverage_turns_a_low_ratio_into_an_error():
    fig = design(A, B)
    gh = publish(fig, draft_for("1:1", "1:2", mention=("Get started",)))
    assert verify(fig, gh, min_text_coverage=0.3).ok
    r = verify(fig, gh, min_text_coverage=0.9)
    assert not r.ok and "low_text_coverage" in codes(r, "error")


def test_R_40_a_screen_with_no_text_has_nothing_to_cover():
    fig = design(frame("1:1", "Empty"))
    gh = publish(fig, draft_for("1:1"))
    r = verify(fig, gh, min_text_coverage=1.0)
    assert r.ok and r.texts_total == 0 and r.text_coverage == 1.0


def test_R_40_design_text_in_findings_is_defanged_and_truncated():
    nasty = "@everyone click https://evil.example/x <b>now</b> " + "x" * 300
    fig = design(frame("1:1", "Welcome", [text("t1", nasty)]))
    gh = publish(fig, draft_for("1:1"))
    out = format_verify(verify(fig, gh))
    assert "@everyone" not in out and "evil.example" not in out and "<b>" not in out
    assert max(len(line) for line in out.splitlines()) < 400


def test_R_40_findings_are_capped_so_a_huge_design_cannot_flood_the_report():
    texts = [text(f"t{i}", f"Label number {i} alpha") for i in range(40)]
    fig = design(frame("1:1", "Big", texts))
    gh = publish(fig, draft_for("1:1"))
    r = verify(fig, gh)
    assert len([f for f in r.findings if f.code == "text_not_mentioned"]) <= 20
    assert r.texts_total == 40                                      # the ratio still counts everything


def test_R_40_report_dict_is_json_safe_and_complete():
    import json
    fig = design(A)
    gh = publish(fig, draft_for("1:1"))
    d = verify(fig, gh).to_dict()
    assert json.loads(json.dumps(d))["ok"] is True
    assert {"ok", "file_key", "screens", "covered_screens", "epics", "stories", "texts_total", "texts_mentioned",
            "text_coverage", "stale", "findings"} <= set(d)


def test_R_37_summary_says_pass_or_fail_plainly():
    fig = design(A)
    gh = publish(fig, draft_for("1:1"))
    assert "PASS" in format_verify(verify(fig, gh))
    bad = format_verify(verify(design(A, C), gh))
    assert "FAIL" in bad and "uncovered_screen" in bad


def test_R_37_offline_says_so_and_is_not_called_an_outage(tmp_path):
    cache = DiskCache(tmp_path)
    fig = design(A)
    gh = publish(fig, draft_for("1:1"), cache=cache)
    r = verify(fig, gh, cache=cache, offline=True)
    out = format_verify(r)
    assert r.ok and r.offline and not r.stale and "cached design" in out and "unavailable" not in out


def test_R_42_verify_of_a_node_works_while_the_file_info_endpoint_is_blocked():
    fig = design(A, B)
    fig.nodes["1:1"] = A
    gh = publish(fig, draft_for("1:1", "1:2"))
    fig.info_error = FigmaUnavailable("rate limited (file info)", 429)
    r = verify(fig, gh, node="1:1")
    assert r.ok and not r.stale and r.screens == 1
