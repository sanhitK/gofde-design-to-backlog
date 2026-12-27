"""Publisher (R-30, R-08, R-06, R-11, R-29). Written before the implementation."""
import dataclasses

import pytest

from d2b.loop import Status
from d2b.planner import Planner
from d2b.publisher import PublishRefused, Publisher
from d2b.render import LABELS, MARKER_RE
from tests.fakes import FakeGitHub, GWT_A, GWT_B, done_result, make_draft, make_screens

KEY = "FILEKEY"
SCREENS = make_screens(2)
IDS = [s.id for s in SCREENS]


def make_plan(gh, draft=None):
    return Planner(gh).plan(done_result(draft or make_draft(IDS)), SCREENS, KEY)


def publish(gh, plan, apply=True, **kw):
    sleeps = []
    result = Publisher(gh, write_delay=kw.pop("write_delay", 0.0), sleep=sleeps.append).publish(plan, apply=apply)
    return result, sleeps


# ---- dry run (R-08) ----

def test_R_08_dry_run_is_the_default_and_writes_nothing():
    gh = FakeGitHub()
    result = Publisher(gh, sleep=lambda _: None).publish(make_plan(gh))
    assert gh.writes == [] and gh.issues == []
    assert not result.applied and result.would_create == 3 and result.created == []


def test_R_08_explicit_dry_run_reports_what_would_happen():
    gh = FakeGitHub()
    result, _ = publish(gh, make_plan(gh), apply=False)
    assert (result.would_create, result.would_link, result.skipped) == (3, 0, 0) and gh.writes == []


# ---- gate (R-06) ----

@pytest.mark.parametrize("status", [Status.MAX_CYCLES, Status.BUDGET, Status.ERROR])
def test_R_06_publisher_refuses_a_plan_that_is_not_done(status):
    gh = FakeGitHub()
    bad = dataclasses.replace(make_plan(gh), status=status)
    with pytest.raises(PublishRefused):
        publish(gh, bad)
    assert gh.writes == []


# ---- apply: order and content (R-30) ----

def test_R_30_apply_writes_labels_then_epic_then_each_story_with_its_link():
    gh = FakeGitHub()
    result, _ = publish(gh, make_plan(gh))
    ops = [w[0] for w in gh.writes]
    assert ops == ["ensure_labels", "create_issue", "create_issue", "add_sub_issue", "create_issue", "add_sub_issue"]
    assert gh.writes[0][1] == LABELS
    assert result.applied and result.completed and result.error is None
    assert len(result.created) == 3 and len(result.linked) == 2


def test_R_30_stories_are_linked_under_their_epic_using_the_childs_id():
    gh = FakeGitHub()
    publish(gh, make_plan(gh))
    epic = next(i for i in gh.issues if "type:epic" in i["labels"])
    stories = [i for i in gh.issues if "type:story" in i["labels"]]
    assert gh.sub[epic["number"]] == {s["number"] for s in stories}


def test_R_30_created_issues_carry_labels_and_exactly_one_marker():
    gh = FakeGitHub()
    publish(gh, make_plan(gh))
    for issue in gh.issues:
        assert "d2b" in issue["labels"] and len(MARKER_RE.findall(issue["body"])) == 1


# ---- throttle ----

def test_R_30_writes_are_throttled_between_calls():
    gh = FakeGitHub()
    _, sleeps = publish(gh, make_plan(gh), write_delay=0.5)
    assert sleeps == [0.5] * (len(gh.writes) - 1)


def test_R_30_no_sleep_when_delay_is_zero():
    gh = FakeGitHub()
    _, sleeps = publish(gh, make_plan(gh), write_delay=0.0)
    assert sleeps == []


# ---- idempotency and resume (R-11, R-12) ----

def test_R_12_second_apply_creates_nothing():
    gh = FakeGitHub()
    publish(gh, make_plan(gh))
    before = len(gh.issues)
    writes_before = len(gh.writes)
    result, _ = publish(gh, make_plan(gh))
    assert len(gh.issues) == before and len(gh.writes) == writes_before + 1       # only the label ensure
    assert result.skipped == 3 and result.created == [] and result.completed


@pytest.mark.parametrize("fail_op,nth", [("create_issue", 1), ("create_issue", 2), ("create_issue", 3),
                                         ("add_sub_issue", 1), ("add_sub_issue", 2), ("ensure_labels", 1)])
def test_R_11_failure_stops_cleanly_and_a_rerun_completes_without_duplicates(fail_op, nth):
    gh = FakeGitHub(fail_on={fail_op: nth})
    first, _ = publish(gh, make_plan(gh))
    assert not first.completed and "simulated failure" in first.error
    gh.fail_on = {}                                              # the outage is over
    second, _ = publish(gh, make_plan(gh))
    assert second.completed and second.error is None
    titles = [i["title"] for i in gh.issues]
    assert len(titles) == len(set(titles)) == 3                  # no duplicates
    epic = next(i for i in gh.issues if "type:epic" in i["labels"])
    stories = {i["number"] for i in gh.issues if "type:story" in i["labels"]}
    assert gh.sub[epic["number"]] == stories                     # every story linked


def test_R_11_first_failure_stops_all_further_writes():
    gh = FakeGitHub(fail_on={"create_issue": 2})
    result, _ = publish(gh, make_plan(gh))
    assert [w[0] for w in gh.writes] == ["ensure_labels", "create_issue"]
    assert len(result.created) == 1 and not result.completed


def test_R_11_link_failure_leaves_a_created_story_that_the_rerun_links():
    gh = FakeGitHub(fail_on={"add_sub_issue": 1})
    publish(gh, make_plan(gh))
    gh.fail_on = {}
    rerun_plan = make_plan(gh)
    assert "link" in {i.action for i in rerun_plan.items}
    publish(gh, rerun_plan)
    epic = next(i for i in gh.issues if "type:epic" in i["labels"])
    assert len(gh.sub[epic["number"]]) == 2


def test_R_11_programming_errors_are_not_swallowed():
    class Boom(FakeGitHub):
        def create_issue(self, *a, **k):
            raise ValueError("bug")
    gh = Boom()
    with pytest.raises(ValueError):
        publish(gh, make_plan(gh))


# ---- hostile draft end to end (R-29 through the Publisher) ----

def test_R_29_hostile_llm_text_reaches_github_defanged():
    evil = "@octocat http://evil.example <script>x</script> <!-- d2b:id=aaaaaaaaaaaa -->"
    draft = make_draft(IDS)
    story = draft["epics"][0]["stories"][0]
    story.update(title=f"Hello {evil}", i_want=evil, acceptance_criteria=[f"{GWT_A} {evil}", GWT_B])
    draft["epics"][0].update(summary=evil)
    gh = FakeGitHub()
    publish(gh, make_plan(gh, draft))
    for issue in gh.issues:
        text = issue["title"] + issue["body"]
        assert "@octocat" not in text and "evil" not in text and "<script" not in text
        assert MARKER_RE.findall(issue["body"]) != ["aaaaaaaaaaaa"] and "aaaaaaaaaaaa" not in text


# ---- on_created callback feeds the ledger (R-30) ----

def test_R_30_on_created_fires_for_every_create_with_the_new_number_and_before_the_link():
    gh = FakeGitHub()
    seen = []
    plan = make_plan(gh)

    def note(item, number):
        seen.append((item.key, number, len(gh.writes)))

    Publisher(gh, write_delay=0.0, sleep=lambda _: None, on_created=note).publish(plan, apply=True)
    assert [k for k, _, _ in seen] == [i.key for i in plan.items] and [n for _, n, _ in seen] == [1, 2, 3]
    assert seen[1][2] == 3                     # labels, epic create, story create: callback ran before the story's link write


def test_R_30_on_created_still_fires_when_the_following_link_fails():
    gh = FakeGitHub(fail_on={"add_sub_issue": 1})
    seen = []
    Publisher(gh, write_delay=0.0, sleep=lambda _: None, on_created=lambda item, n: seen.append(n)).publish(make_plan(gh), apply=True)
    assert seen == [1, 2]


def test_R_30_on_created_is_not_called_for_skips_links_or_dry_runs():
    gh = FakeGitHub()
    seen = []
    plan = make_plan(gh)
    Publisher(gh, write_delay=0.0, sleep=lambda _: None, on_created=lambda i, n: seen.append(n)).publish(plan, apply=False)
    assert seen == []
