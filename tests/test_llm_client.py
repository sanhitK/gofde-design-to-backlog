"""SdkLLMClient (R-15 lean config, R-10 failures). Fake `query`; no network. Written before the implementation."""
import asyncio
from pathlib import Path

import pytest

from d2b.llm import LLMError, SdkLLMClient, Usage, build_options

SCHEMA = {"type": "object", "properties": {"epics": {"type": "array"}}}
CALL = dict(system="sys", prompt="p", schema=SCHEMA, model="claude-haiku-5-5")


class FakeResult:
    def __init__(self, **kw):
        self.is_error = kw.get("is_error", False)
        self.usage = kw.get("usage", {"input_tokens": 2, "output_tokens": 50, "cache_creation_input_tokens": 1200,
                                      "cache_read_input_tokens": 0})
        self.total_cost_usd = kw.get("cost", 0.0007)
        self.structured_output = kw.get("structured", {"epics": []})
        self.result = ""


class FakeAssistant:
    content = []


def fake_query(*messages, delay=0.0, raises=None):
    seen = {}

    async def q(*, prompt, options):
        seen.update(prompt=prompt, options=options)
        if delay:
            await asyncio.sleep(delay)
        if raises:
            raise raises
        for m in messages:
            yield m
    q.seen = seen
    return q


# ---- lean configuration (R-15) ----

def test_R_15_options_have_no_tools_settings_or_mcp():
    o = build_options("sys", SCHEMA, "claude-haiku-5-5")
    assert o.tools == [] and o.allowed_tools == []
    assert o.setting_sources == [] and o.mcp_servers == {} and o.strict_mcp_config is True


def test_R_15_options_carry_schema_model_and_custom_system_prompt():
    o = build_options("short system", SCHEMA, "claude-haiku-5-5")
    assert o.output_format == {"type": "json_schema", "schema": SCHEMA}
    assert o.model == "claude-haiku-5-5" and o.system_prompt == "short system"
    assert o.max_turns is not None and o.max_turns <= 4


def test_R_15_options_run_from_a_neutral_directory_not_the_project():
    cwd = Path(build_options("s", SCHEMA, "m").cwd)
    project = Path(__file__).resolve().parent.parent
    assert project not in (cwd, *cwd.parents) and not (cwd / "CLAUDE.md").exists()


def test_R_15_client_passes_the_lean_options_to_query():
    q = fake_query(FakeAssistant(), FakeResult())
    SdkLLMClient(query_fn=q).complete(**CALL)
    assert q.seen["prompt"] == "p" and q.seen["options"].tools == []


# ---- results and usage ----

def test_R_15_structured_output_and_usage_are_extracted():
    r = SdkLLMClient(query_fn=fake_query(FakeAssistant(), FakeResult())).complete(**CALL)
    assert r.structured == {"epics": []}
    assert r.usage == Usage(input_tokens=2, output_tokens=50, cache_creation_tokens=1200, cache_read_tokens=0, cost_usd=0.0007)
    assert r.usage.total_tokens == 1252


def test_R_15_missing_usage_fields_count_as_zero():
    r = SdkLLMClient(query_fn=fake_query(FakeResult(usage={"output_tokens": 5, "input_tokens": None}, cost=None))).complete(**CALL)
    assert r.usage.total_tokens == 5 and r.usage.cost_usd == 0.0


@pytest.mark.parametrize("bad", [None, "text", [1, 2], 5])
def test_R_10_non_object_structured_output_becomes_none(bad):
    r = SdkLLMClient(query_fn=fake_query(FakeResult(structured=bad))).complete(**CALL)
    assert r.structured is None


# ---- failures (R-10) ----

def test_R_10_error_result_raises_llm_error():
    with pytest.raises(LLMError):
        SdkLLMClient(query_fn=fake_query(FakeResult(is_error=True))).complete(**CALL)


def test_R_10_no_result_message_raises_llm_error():
    with pytest.raises(LLMError, match="no result"):
        SdkLLMClient(query_fn=fake_query(FakeAssistant())).complete(**CALL)


def test_R_10_timeout_raises_llm_error():
    with pytest.raises(LLMError, match="timeout"):
        SdkLLMClient(query_fn=fake_query(FakeResult(), delay=1.0), timeout=0.05).complete(**CALL)


def test_R_10_sdk_exceptions_become_llm_error_without_leaking_details():
    boom = RuntimeError("secret detail: /Users/someone/.claude token=abc123")
    with pytest.raises(LLMError) as exc:
        SdkLLMClient(query_fn=fake_query(raises=boom)).complete(**CALL)
    assert "abc123" not in str(exc.value) and "RuntimeError" in str(exc.value)
