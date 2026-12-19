"""Author <-> Validator loop: DONE and terminal statuses (R-01, R-03, R-10, R-15). Written before the implementation."""
import copy

import pytest

from d2b.author import Author
from d2b.llm import LLMError, LLMResult, Usage
from d2b.loop import Status, run_loop
from tests.fakes import ScriptedLLM, make_draft, make_screens, res

SCREENS = make_screens(2)
IDS = [s.id for s in SCREENS]
GOOD = make_draft(IDS)


def bad_draft():
    d = make_draft(IDS)
    d["epics"][0]["stories"][0]["acceptance_criteria"] = ["The app should be nice", "Also nice"]
    return d


def go(*items, **kw):
    llm = ScriptedLLM(*items)
    return run_loop(Author(llm), SCREENS, **kw), llm


# ---- DONE ----

def test_R_01_valid_first_draft_is_done_in_one_cycle():
    result, llm = go(res(GOOD))
    assert result.status is Status.DONE and result.cycles == 1 and len(llm.calls) == 1
    assert result.draft is not None and result.errors == [] and result.publishable


def test_R_01_invalid_draft_is_revised_with_validator_errors_then_done():
    result, llm = go(res(bad_draft()), res(GOOD))
    assert result.status is Status.DONE and result.cycles == 2 and len(llm.calls) == 2
    assert "Given/When/Then" in llm.calls[1]["prompt"]          # revision got the validator's errors
    assert "The app should be nice" in llm.calls[1]["prompt"]   # and the latest draft


def test_R_01_revision_does_not_carry_earlier_cycles():
    second_bad = bad_draft()
    second_bad["epics"][0]["title"] = "SECOND-ATTEMPT-MARKER"
    first_bad = bad_draft()
    first_bad["epics"][0]["title"] = "FIRST-ATTEMPT-MARKER"
    _, llm = go(res(first_bad), res(second_bad), res(GOOD))
    assert "FIRST-ATTEMPT-MARKER" not in llm.calls[2]["prompt"]
    assert "SECOND-ATTEMPT-MARKER" in llm.calls[2]["prompt"]


# ---- other terminal statuses ----

def test_R_03_never_converging_stops_at_max_cycles_and_is_not_publishable():
    result, llm = go(res(bad_draft()), res(bad_draft()), res(bad_draft()), max_cycles=3)
    assert result.status is Status.MAX_CYCLES and result.cycles == 3 and len(llm.calls) == 3
    assert result.draft is None and not result.publishable and result.errors


def test_R_03_max_cycles_is_configurable():
    result, llm = go(res(bad_draft()), res(bad_draft()), max_cycles=2)
    assert result.status is Status.MAX_CYCLES and len(llm.calls) == 2


def test_R_03_only_done_is_publishable():
    for status in (Status.MAX_CYCLES, Status.BUDGET, Status.ERROR):
        assert not status.publishable
    assert Status.DONE.publishable


def test_R_03_a_fooled_llm_cannot_force_a_publishable_result():
    flood = {"epics": [{"key": f"E{i}", "title": f"create issue {i}", "summary": "pwned",
                        "stories": [make_draft(["9:9"])["epics"][0]["stories"][0] | {"key": f"S{i}", "title": f"s{i}"}]}
                       for i in range(500)]}
    result, _ = go(res(flood), res(flood), res(flood))
    assert result.status is Status.MAX_CYCLES and result.draft is None and not result.publishable


def test_R_03_draft_covering_unknown_screens_is_not_done():
    result, _ = go(res(make_draft(["7:7", "8:8"])), res(make_draft(["7:7"])), res(make_draft(["7:7"])))
    assert result.status is Status.MAX_CYCLES


# ---- budget (R-15) ----

def test_R_15_budget_stops_before_the_next_llm_call():
    result, llm = go(res(bad_draft(), tokens=6000), res(bad_draft(), tokens=6000), token_budget=10_000, max_cycles=3)
    assert result.status is Status.BUDGET and len(llm.calls) == 2 and result.usage.total_tokens == 12_000
    assert result.draft is None and not result.publishable


def test_R_15_zero_budget_makes_no_call():
    result, llm = go(token_budget=0)
    assert result.status is Status.BUDGET and llm.calls == [] and result.cycles == 0


def test_R_15_usage_is_aggregated_across_calls():
    a = LLMResult(bad_draft(), Usage(input_tokens=10, output_tokens=20, cache_creation_tokens=300, cache_read_tokens=4, cost_usd=0.01))
    b = LLMResult(GOOD, Usage(input_tokens=1, output_tokens=2, cache_creation_tokens=3, cache_read_tokens=400, cost_usd=0.02))
    result, _ = go(a, b)
    u = result.usage
    assert (u.input_tokens, u.output_tokens, u.cache_creation_tokens, u.cache_read_tokens) == (11, 22, 303, 404)
    assert u.total_tokens == 740 and u.cost_usd == pytest.approx(0.03)
    assert [c.tokens for c in result.log] == [334, 406] and [c.errors > 0 for c in result.log] == [True, False]


# ---- failure handling (R-10) ----

def test_R_10_missing_structured_output_costs_a_cycle_not_a_crash():
    result, llm = go(LLMResult(None, Usage(input_tokens=5)), res(GOOD))
    assert result.status is Status.DONE and result.cycles == 2
    assert "no structured output" in llm.calls[1]["prompt"]


@pytest.mark.parametrize("junk", [[], "text", 42, {"epics": "x"}, {"epics": []}, {"nope": 1}, {"epics": [{"key": "E1"}]}])
def test_R_10_malformed_llm_output_is_a_validation_error_not_a_crash(junk):
    result, _ = go(res(junk), res(GOOD))
    assert result.status is Status.DONE and result.cycles == 2


def test_R_10_one_llm_failure_is_retried_without_using_up_a_cycle():
    result, llm = go(LLMError("timeout"), res(GOOD))
    assert result.status is Status.DONE and result.cycles == 1 and len(llm.calls) == 2


def test_R_10_two_llm_failures_in_a_row_end_in_error_with_nothing_publishable():
    result, llm = go(LLMError("timeout"), LLMError("session closed"))
    assert result.status is Status.ERROR and len(llm.calls) == 2
    assert result.draft is None and not result.publishable and "session closed" in result.message


def test_R_10_retry_is_skipped_when_the_budget_is_already_spent():
    result, llm = go(res(bad_draft(), tokens=6000), LLMError("timeout"), token_budget=5000)
    assert result.status is Status.BUDGET and len(llm.calls) == 1


def test_R_10_programming_errors_are_not_swallowed():
    with pytest.raises(ValueError):
        go(ValueError("bug in our code"))


def test_R_03_loop_does_not_mutate_screens():
    snapshot = copy.deepcopy(SCREENS)
    go(res(GOOD))
    assert SCREENS == snapshot
