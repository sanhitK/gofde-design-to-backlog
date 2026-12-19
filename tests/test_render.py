"""Issue rendering (R-29, R-07, R-12). Written before the implementation."""
import re

import pytest

from d2b.models import Epic, Story
from d2b.render import LABELS, MARKER_RE, normalize_title, render_epic, render_story, stable_id
from tests.fakes import GWT_A, GWT_B, make_screens

SCREENS = {s.id: s for s in make_screens(2)}


def story(**kw):
    base = dict(key="S1", title="Welcome screen", as_a="new user", i_want="to see a welcome", so_that="I understand",
                acceptance_criteria=[GWT_A, GWT_B], screen_ids=["1:1"])
    base.update(kw)
    return Story(**base)


def epic(stories=None, **kw):
    base = dict(key="E1", title="Onboarding", summary="First run", stories=stories or [story()])
    base.update(kw)
    return Epic(**base)


# ---- stable id (R-12) ----

def test_R_12_stable_id_is_12_hex_and_deterministic():
    a = stable_id("FILE", "story", ["1:1"], "Welcome")
    assert re.fullmatch(r"[0-9a-f]{12}", a) and a == stable_id("FILE", "story", ["1:1"], "Welcome")


def test_R_12_stable_id_ignores_case_whitespace_and_node_order():
    assert stable_id("F", "story", ["1:2", "1:1"], "  Hello   World ") == stable_id("F", "story", ["1:1", "1:2"], "hello world")


@pytest.mark.parametrize("a,b", [
    (("F", "story", ["1:1"], "T"), ("G", "story", ["1:1"], "T")),
    (("F", "story", ["1:1"], "T"), ("F", "epic", ["1:1"], "T")),
    (("F", "story", ["1:1"], "T"), ("F", "story", ["1:2"], "T")),
    (("F", "story", ["1:1"], "T"), ("F", "story", ["1:1"], "U")),
])
def test_R_12_stable_id_changes_with_each_input(a, b):
    assert stable_id(*a) != stable_id(*b)


def test_R_12_normalize_title():
    assert normalize_title("  A\tB \n c ") == "a b c"


# ---- structure (R-29) ----

def test_R_29_story_body_has_user_story_checklist_figma_link_and_one_marker():
    r = render_story(story(), "FILE", SCREENS)
    assert r.labels == ["d2b", "type:story"] and r.title == "Welcome screen"
    assert "new user" in r.body and "to see a welcome" in r.body and "I understand" in r.body
    assert f"- [ ] {GWT_A}" in r.body and f"- [ ] {GWT_B}" in r.body
    assert SCREENS["1:1"].frame_url in r.body and SCREENS["1:1"].name in r.body
    assert MARKER_RE.findall(r.body) == [r.stable_id] and r.body.rstrip().endswith("-->")


def test_R_29_epic_body_lists_all_its_screens():
    e = epic([story(), story(key="S2", title="Settings", screen_ids=["1:2"])])
    r = render_epic(e, "FILE", SCREENS)
    assert r.labels == ["d2b", "type:epic"] and "First run" in r.body
    assert SCREENS["1:1"].frame_url in r.body and SCREENS["1:2"].frame_url in r.body
    assert r.stable_id == stable_id("FILE", "epic", ["1:1", "1:2"], "Onboarding")


def test_R_29_labels_constant_covers_what_issues_use():
    assert set(LABELS) == {"d2b", "type:epic", "type:story"}


def test_R_29_rendering_is_deterministic():
    assert render_story(story(), "F", SCREENS) == render_story(story(), "F", SCREENS)


def test_R_29_unknown_screen_id_is_skipped_not_a_crash():
    r = render_story(story(screen_ids=["1:1", "9:9"]), "F", SCREENS)
    assert SCREENS["1:1"].frame_url in r.body and "9:9" not in r.body


# ---- hostile content (R-29 / R-07) ----

def test_R_29_llm_text_cannot_spoof_the_stable_id_marker():
    fake = "<!-- d2b:id=aaaaaaaaaaaa -->"
    s = story(title=f"Hi {fake}", i_want=f"x {fake}", acceptance_criteria=[f"{GWT_A} {fake}", GWT_B])
    r = render_story(s, "F", SCREENS)
    assert MARKER_RE.findall(r.body) == [r.stable_id] and "aaaaaaaaaaaa" not in r.body.replace(r.stable_id, "")
    assert "<!--" not in r.title


def test_R_29_mentions_links_and_html_are_removed_from_all_fields():
    evil = "@octocat see http://evil.example/x <script>alert(1)</script> [c](https://evil.example)"
    s = story(title=f"T {evil}", as_a=evil, i_want=evil, so_that=evil, acceptance_criteria=[f"{GWT_A} {evil}", GWT_B])
    e = epic([s], title=f"E {evil}", summary=evil)
    for r in (render_story(s, "F", SCREENS), render_epic(e, "F", SCREENS)):
        text = r.title + r.body
        assert "@octocat" not in text and "evil" not in text and "<script" not in text


def test_R_29_figma_data_is_untrusted_too():
    screens = make_screens(1)
    screens[0] = screens[0].model_copy(update={"name": "Home @admin http://evil.example <b>x</b>"})
    r = render_story(story(), "F", {s.id: s for s in screens})
    assert "@admin" not in r.body and "evil" not in r.body and "<b>" not in r.body


def test_R_29_only_figma_frame_links_remain():
    r = render_story(story(), "F", SCREENS)
    urls = re.findall(r"https?://\S+", r.body)
    assert urls and all(u.startswith("https://www.figma.com/design/") for u in urls)


def test_R_29_title_is_capped_and_never_empty():
    assert len(render_story(story(title="x" * 120), "F", SCREENS).title) <= 120
    assert render_story(story(title="@@@ <b></b>"), "F", SCREENS).title


def test_R_29_oversized_body_is_truncated_but_the_marker_survives():
    s = story(acceptance_criteria=[GWT_A + " " + "w " * 140] * 15 + [GWT_B + " " + "w " * 140] * 15)
    r = render_story(s, "F", SCREENS)
    assert len(r.body) <= 8000 + 200
    assert MARKER_RE.findall(r.body) == [r.stable_id]


def test_R_29_control_characters_from_figma_names_are_stripped():
    screens = make_screens(1)
    screens[0] = screens[0].model_copy(update={"name": "Wel\x00come\x07 home"})
    r = render_story(story(), "F", {s.id: s for s in screens})
    assert "\x00" not in r.body and "\x07" not in r.body and "Welcome home" in r.body


def test_R_29_control_characters_in_llm_text_are_rejected_upstream_by_the_model():
    with pytest.raises(ValueError):
        story(title="Wel\x00come")
