"""Planner (R-28, R-12, R-06, R-11). Written before the implementation."""
import pytest

from d2b.loop import LoopResult, Status
from d2b.planner import PlanError, Planner
from d2b.render import render_epic, render_story
from tests.fakes import FakeGitHub, done_result, make_draft, make_screens

KEY = "FILEKEY"
SCREENS = make_screens(2)
BY_ID = {s.id: s for s in SCREENS}


def plan(gh, draft=None, **kw):
    return Planner(gh, **kw).plan(done_result(draft or make_draft([s.id for s in SCREENS])), SCREENS, KEY)


def actions(p):
    return [(i.kind, i.action) for i in p.items]


# ---- gate (R-06, R-11) ----

@pytest.mark.parametrize("status", [Status.MAX_CYCLES, Status.BUDGET, Status.ERROR])
def test_R_06_planner_refuses_anything_but_done_and_touches_nothing(status):
    gh = FakeGitHub()
    with pytest.raises(PlanError, match=status.value):
        Planner(gh).plan(LoopResult(status), SCREENS, KEY)
    assert gh.reads == [] and gh.writes == []


def test_R_06_done_status_without_a_draft_is_refused():
    with pytest.raises(PlanError):
        Planner(FakeGitHub()).plan(LoopResult(Status.DONE, None), SCREENS, KEY)


# ---- fresh repo ----

def test_R_28_fresh_repo_plans_all_creates_epics_before_their_stories():
    gh = FakeGitHub()
    p = plan(gh)
    assert p.status is Status.DONE and p.file_key == KEY and not p.truncated
    assert actions(p) == [("epic", "create"), ("story", "create"), ("story", "create")]
    epic = p.items[0]
    assert all(i.parent_key == epic.key for i in p.items[1:]) and epic.parent_key is None
    assert gh.reads == [("list_issues", "d2b")] and gh.writes == []      # exactly one read, zero writes


def test_R_28_plan_holds_the_final_rendered_text():
    p = plan(FakeGitHub())
    draft = make_draft([s.id for s in SCREENS])
    from d2b.models import BacklogDraft
    d = BacklogDraft.model_validate(draft)
    expected = render_story(d.epics[0].stories[0], KEY, BY_ID)
    story_item = p.items[1]
    assert (story_item.title, story_item.body, story_item.labels, story_item.stable_id) == \
        (expected.title, expected.body, expected.labels, expected.stable_id)
    assert p.items[0].stable_id == render_epic(d.epics[0], KEY, BY_ID).stable_id


# ---- idempotent reruns (R-12) ----

def _seed_from(gh, p, state="open"):
    for i in p.items:
        gh.seed(i.kind, i.title, i.stable_id, state=state)


def test_R_12_everything_that_already_exists_is_skipped():
    first = plan(FakeGitHub())
    gh = FakeGitHub()
    _seed_from(gh, first)
    for epic_issue in [i for i in gh.issues if "type:epic" in i["labels"]]:
        gh.sub[epic_issue["number"]] = {i["number"] for i in gh.issues if "type:story" in i["labels"]}
    second = plan(gh)
    assert {i.action for i in second.items} == {"skip"}


def test_R_12_closed_issues_count_as_existing():
    first = plan(FakeGitHub())
    gh = FakeGitHub()
    _seed_from(gh, first, state="closed")
    assert "create" not in {i.action for i in plan(gh).items}


def test_R_12_same_title_of_same_kind_is_skipped_even_with_a_different_id():
    gh = FakeGitHub()
    gh.seed("story", "  STORY FOR 1:1 ", stable_id="f" * 12)          # re-worded run: different id, same title
    p = plan(gh)
    story = next(i for i in p.items if i.title == "Story for 1:1")
    assert story.action in ("skip", "link") and story.number == 1


def test_R_12_title_match_is_per_kind():
    gh = FakeGitHub()
    gh.seed("epic", "Story for 1:1")                                   # an epic with a story's title
    p = plan(gh)
    assert next(i for i in p.items if i.kind == "story" and i.title == "Story for 1:1").action == "create"


def test_R_28_issues_without_the_label_or_marker_are_ignored_safely():
    gh = FakeGitHub()
    gh.seed("story", "Story for 1:1", labels=["bug"])                  # not ours
    gh.seed("story", "Story for 1:2", body=None, labels=["d2b", "type:story"])
    gh.issues[-1]["body"] = None                                       # GitHub can return null bodies
    gh.seed("story", "Other", body="no marker here")
    p = plan(gh)
    assert next(i for i in p.items if i.title == "Story for 1:1").action == "create"


# ---- resume after partial publish (R-11) ----

def test_R_11_existing_epic_and_linked_story_skip_new_story_creates_under_the_epic():
    first = plan(FakeGitHub())
    gh = FakeGitHub()
    epic = gh.seed("epic", first.items[0].title, first.items[0].stable_id)
    gh.seed("story", first.items[1].title, first.items[1].stable_id, parent=epic["number"])
    p = plan(gh)
    assert actions(p) == [("epic", "skip"), ("story", "skip"), ("story", "create")]
    assert p.items[0].number == epic["number"]
    assert ("list_sub_issue_numbers", epic["number"]) in gh.reads


def test_R_11_existing_but_unlinked_story_is_planned_as_link_with_its_issue_id():
    first = plan(FakeGitHub())
    gh = FakeGitHub()
    gh.seed("epic", first.items[0].title, first.items[0].stable_id)
    orphan = gh.seed("story", first.items[1].title, first.items[1].stable_id)       # created, link never happened
    p = plan(gh)
    link = p.items[1]
    assert link.action == "link" and link.issue_id == orphan["id"] and link.number == orphan["number"]


def test_R_11_existing_story_under_a_new_epic_is_planned_as_link():
    first = plan(FakeGitHub())
    gh = FakeGitHub()
    gh.seed("story", first.items[1].title, first.items[1].stable_id)
    p = plan(gh)
    assert actions(p)[:2] == [("epic", "create"), ("story", "link")]


def test_R_28_sub_issue_lookups_only_happen_for_existing_epics_with_existing_stories():
    gh = FakeGitHub()
    plan(gh)
    assert [r for r in gh.reads if r[0] == "list_sub_issue_numbers"] == []


# ---- cap (R-28) ----

def _wide_draft(n_epics, stories_each=1):
    ids = [s.id for s in SCREENS]
    epics = []
    for e in range(n_epics):
        base = make_draft(ids)["epics"][0]
        epics.append({**base, "key": f"E{e}", "title": f"Epic {e}",
                      "stories": [{**base["stories"][0], "key": f"S{e}-{k}", "title": f"Story {e}-{k}"} for k in range(stories_each)]})
    return {"epics": epics}


def test_R_28_creates_beyond_the_cap_are_dropped_with_their_stories_and_reported():
    p = plan(FakeGitHub(), _wide_draft(4, 2), max_creates=5)               # 12 creates wanted
    creates = [i for i in p.items if i.action == "create"]
    assert p.truncated and len(creates) <= 5
    kept_epics = {i.key for i in p.items if i.kind == "epic"}
    assert all(i.parent_key in kept_epics for i in p.items if i.kind == "story")


def test_R_28_exactly_at_the_cap_is_not_truncated():
    p = plan(FakeGitHub(), _wide_draft(2, 2), max_creates=6)
    assert not p.truncated and len([i for i in p.items if i.action == "create"]) == 6


# ---- eventually consistent listing (seen live): ledger + direct fetch ----

def _first_plan():
    return plan(FakeGitHub())


def test_R_28_issue_missing_from_the_list_is_found_through_the_ledger():
    first = _first_plan()
    gh = FakeGitHub()
    epic = gh.seed("epic", first.items[0].title, first.items[0].stable_id)
    s1 = gh.seed("story", first.items[1].title, first.items[1].stable_id, parent=epic["number"])
    s2 = gh.seed("story", first.items[2].title, first.items[2].stable_id, parent=epic["number"])
    gh.hide_latest(1)                                                    # newest issue lags in the list
    p = Planner(gh).plan(done_result(make_draft([s.id for s in SCREENS])), SCREENS, KEY, ledger={first.items[2].stable_id: s2["number"]})
    assert [i.action for i in p.items] == ["skip", "skip", "skip"]
    assert ("get_issue", s2["number"]) in gh.reads


def test_R_28_the_ledger_is_only_consulted_for_issues_the_list_did_not_show():
    first = _first_plan()
    gh = FakeGitHub()
    epic = gh.seed("epic", first.items[0].title, first.items[0].stable_id)
    for it in first.items[1:]:
        gh.seed("story", it.title, it.stable_id, parent=epic["number"])
    ledger = {it.stable_id: n for it, n in zip(first.items, (1, 2, 3))}
    Planner(gh).plan(done_result(make_draft([s.id for s in SCREENS])), SCREENS, KEY, ledger=ledger)
    assert [r for r in gh.reads if r[0] == "get_issue"] == []


def test_R_28_ledger_entry_for_a_deleted_issue_is_ignored_and_the_item_is_created():
    first = _first_plan()
    gh = FakeGitHub()
    p = Planner(gh).plan(done_result(make_draft([s.id for s in SCREENS])), SCREENS, KEY, ledger={first.items[1].stable_id: 99})
    assert p.items[1].action == "create" and ("get_issue", 99) in gh.reads


def test_R_28_ledger_entry_whose_issue_has_a_different_marker_is_ignored():
    first = _first_plan()
    gh = FakeGitHub()
    gh.seed("story", "Something unrelated", stable_id="f" * 12)
    gh.hide_latest(1)
    p = Planner(gh).plan(done_result(make_draft([s.id for s in SCREENS])), SCREENS, KEY, ledger={first.items[1].stable_id: 1})
    assert p.items[1].action == "create"


def test_R_28_ledger_entry_whose_issue_lost_the_d2b_label_is_ignored():
    first = _first_plan()
    gh = FakeGitHub()
    gh.seed("story", first.items[1].title, first.items[1].stable_id, labels=["bug"])
    p = Planner(gh).plan(done_result(make_draft([s.id for s in SCREENS])), SCREENS, KEY, ledger={first.items[1].stable_id: 1})
    assert p.items[1].action == "create"


def test_R_28_a_ledger_hit_for_an_unlinked_story_plans_a_link_not_a_create():
    first = _first_plan()
    gh = FakeGitHub()
    epic = gh.seed("epic", first.items[0].title, first.items[0].stable_id)
    orphan = gh.seed("story", first.items[1].title, first.items[1].stable_id)       # no parent
    gh.hide_latest(1)
    p = Planner(gh).plan(done_result(make_draft([s.id for s in SCREENS])), SCREENS, KEY, ledger={first.items[1].stable_id: orphan["number"]})
    assert p.items[1].action == "link" and p.items[1].issue_id == orphan["id"] and p.items[0].number == epic["number"]


# ---- duplicates sharing a stable id: the original (oldest) wins, whatever order GitHub lists them in ----

def test_R_12_when_two_issues_share_an_id_the_oldest_is_the_one_matched_even_if_it_is_listed_last():
    first = plan(FakeGitHub())
    gh = FakeGitHub()
    epic = gh.seed("epic", first.items[0].title, first.items[0].stable_id)
    original = gh.seed("story", first.items[1].title, first.items[1].stable_id, parent=epic["number"])
    gh.seed("story", first.items[1].title, first.items[1].stable_id, state="closed")        # the later duplicate
    gh.seed("story", first.items[2].title, first.items[2].stable_id, parent=epic["number"])
    gh.issues.reverse()                                                                      # GitHub lists newest first
    p = plan(gh)
    story = next(i for i in p.items if i.stable_id == first.items[1].stable_id)
    assert story.number == original["number"] and story.action == "skip"


def test_R_12_title_matches_also_prefer_the_oldest_issue():
    gh = FakeGitHub()
    gh.seed("story", "Story for 1:1", stable_id="1" * 12)
    gh.seed("story", "Story for 1:1", stable_id="2" * 12)
    gh.issues.reverse()
    p = plan(gh)
    assert next(i for i in p.items if i.title == "Story for 1:1").number == 1
