"""Validator (R-02) and loop-feeding error format. Written before the implementation."""
import copy

import pytest

from d2b.validator import MAX_ERRORS, validate

SCREENS = {"1:1", "1:2"}

GWT = "Given a new user When they open the app Then the welcome screen is shown"
GWT2 = "Given the welcome screen When the user taps Start Then sign-up opens"


def story(key="S1", title="Welcome screen", screens=("1:1",), criteria=(GWT, GWT2)):
    return {
        "key": key, "title": title, "as_a": "new user", "i_want": "to see a welcome screen",
        "so_that": "I understand the app", "acceptance_criteria": list(criteria),
        "screen_ids": list(screens),
    }


def draft(**kw):
    d = {"epics": [
        {"key": "E1", "title": "Onboarding", "summary": "First-run experience",
         "stories": [story(), story(key="S2", title="Sign up", screens=("1:2",))]}
    ]}
    d.update(kw)
    return d


def test_R_02_valid_draft_is_done():
    assert validate(draft(), SCREENS) == []


@pytest.mark.parametrize("bad", [None, "just a string", 42, [], {}])
def test_R_02_non_object_or_empty_is_rejected(bad):
    assert validate(bad, SCREENS)


def test_R_02_extra_fields_are_rejected():
    d = draft()
    d["epics"][0]["stories"][0]["run_command"] = "rm -rf /"
    assert any("run_command" in e for e in validate(d, SCREENS))


def test_R_02_epic_without_stories_is_rejected():
    d = draft()
    d["epics"][0]["stories"] = []
    assert validate(d, SCREENS)


def test_R_02_story_needs_at_least_two_criteria():
    d = draft()
    d["epics"][0]["stories"][0]["acceptance_criteria"] = [GWT]
    errs = validate(d, SCREENS)
    assert any("criteria" in e for e in errs)


@pytest.mark.parametrize("criterion", [
    "The app should be nice",
    "Given a user Then it works",      # missing When
    "When tapped Then it opens",       # missing Given
    "",
])
def test_R_02_criteria_must_be_given_when_then(criterion):
    d = draft()
    d["epics"][0]["stories"][0]["acceptance_criteria"] = [GWT, criterion]
    assert any("Given/When/Then" in e for e in validate(d, SCREENS))


def test_R_02_given_when_then_is_case_insensitive():
    d = draft()
    d["epics"][0]["stories"][0]["acceptance_criteria"] = [GWT.lower(), GWT2.upper()]
    assert validate(d, SCREENS) == []


def test_R_02_unknown_screen_id_is_rejected():
    d = draft()
    d["epics"][0]["stories"][0]["screen_ids"] = ["9:9"]
    assert any("9:9" in e for e in validate(d, SCREENS))


def test_R_02_story_without_screens_is_rejected():
    d = draft()
    d["epics"][0]["stories"][0]["screen_ids"] = []
    assert validate(d, SCREENS)


def test_R_02_every_screen_must_be_covered():
    d = draft()
    d["epics"][0]["stories"].pop()  # leaves 1:2 uncovered
    assert any("1:2" in e and "not covered" in e for e in validate(d, SCREENS))


def test_R_02_duplicate_titles_are_rejected_case_insensitively():
    d = draft()
    d["epics"][0]["stories"][1]["title"] = "WELCOME SCREEN"
    assert any("duplicate" in e.lower() for e in validate(d, SCREENS))


def test_R_02_epic_and_story_titles_may_not_collide():
    d = draft()
    d["epics"][0]["stories"][0]["title"] = "Onboarding"
    assert any("duplicate" in e.lower() for e in validate(d, SCREENS))


def test_R_02_issue_cap_is_enforced():
    d = draft()  # 1 epic + 2 stories = 3 issues
    assert any("max" in e.lower() for e in validate(d, SCREENS, max_issues=2))
    assert validate(d, SCREENS, max_issues=3) == []


def test_R_02_overlong_title_is_rejected():
    d = draft()
    d["epics"][0]["stories"][0]["title"] = "x" * 121
    assert validate(d, SCREENS)


def test_R_02_control_characters_in_text_are_rejected():
    d = draft()
    d["epics"][0]["title"] = "Onboard\x00ing"
    assert validate(d, SCREENS)


def test_R_02_huge_draft_yields_bounded_error_list():
    d = {"epics": [
        {"key": f"E{i}", "title": f"Epic {i}", "summary": "s", "stories": [story(key=f"S{i}", title=f"Story {i}", screens=("9:9",))]}
        for i in range(500)
    ]}
    errs = validate(d, SCREENS)
    assert errs and len(errs) <= MAX_ERRORS  # keeps revision prompts (tokens) small


def test_R_02_errors_are_short_strings():
    errs = validate({"epics": [{"nope": 1}]}, SCREENS)
    assert errs and all(isinstance(e, str) and len(e) <= 200 for e in errs)


def test_R_02_validate_does_not_mutate_input():
    d = draft()
    snapshot = copy.deepcopy(d)
    validate(d, SCREENS)
    assert d == snapshot
