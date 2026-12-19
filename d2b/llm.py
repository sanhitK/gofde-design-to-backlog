"""LLM boundary: one small interface, one lean SDK-backed implementation (R-15, R-10).

The real client uses the Claude Agent SDK on the logged-in session (no API key) configured to
carry as few tokens as possible: no built-in tools, no settings/MCP/CLAUDE.md, a short custom
system prompt, and JSON-schema output. Swap in an API-key client behind the same interface.
"""
import asyncio
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Protocol

DEFAULT_TIMEOUT = 120.0
MAX_TURNS = 3  # structured output needs 2


class LLMError(Exception):
    """The LLM call failed (timeout, SDK/session failure, error result). Message is safe to log."""


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_tokens: int = 0
    cache_read_tokens: int = 0
    cost_usd: float = 0.0

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens + self.cache_creation_tokens + self.cache_read_tokens

    def add(self, other: "Usage") -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cache_creation_tokens += other.cache_creation_tokens
        self.cache_read_tokens += other.cache_read_tokens
        self.cost_usd += other.cost_usd


@dataclass
class LLMResult:
    structured: Any  # dict when the model returned schema-shaped JSON, else None
    usage: Usage


class LLMClient(Protocol):
    def complete(self, *, system: str, prompt: str, schema: dict, model: str) -> LLMResult: ...


def _neutral_cwd() -> str:
    path = Path(tempfile.gettempdir()) / "d2b-neutral"
    path.mkdir(exist_ok=True)
    return str(path)


def build_options(system: str, schema: dict, model: str):
    """Lean, tool-less options. The Author must never have tools, settings or MCP servers."""
    from claude_agent_sdk import ClaudeAgentOptions

    return ClaudeAgentOptions(
        cwd=_neutral_cwd(),
        tools=[],
        allowed_tools=[],
        setting_sources=[],
        mcp_servers={},
        strict_mcp_config=True,
        max_turns=MAX_TURNS,
        model=model,
        system_prompt=system,
        output_format={"type": "json_schema", "schema": schema},
    )


def _int(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


class SdkLLMClient:
    def __init__(self, *, query_fn: Callable | None = None, timeout: float = DEFAULT_TIMEOUT):
        self._query_fn = query_fn
        self._timeout = timeout

    def complete(self, *, system: str, prompt: str, schema: dict, model: str) -> LLMResult:
        try:
            return asyncio.run(asyncio.wait_for(self._run(system, prompt, schema, model), self._timeout))
        except asyncio.TimeoutError:
            raise LLMError("timeout waiting for the LLM") from None
        except LLMError:
            raise
        except Exception as exc:  # SDK/CLI/session failures; type name only, never the message
            raise LLMError(f"LLM call failed: {type(exc).__name__}") from None

    async def _run(self, system: str, prompt: str, schema: dict, model: str) -> LLMResult:
        query_fn = self._query_fn
        if query_fn is None:
            from claude_agent_sdk import query as query_fn
        final = None
        async for message in query_fn(prompt=prompt, options=build_options(system, schema, model)):
            if hasattr(message, "total_cost_usd"):  # the SDK's final ResultMessage
                final = message
        if final is None:
            raise LLMError("no result message from the LLM")
        if getattr(final, "is_error", False):
            raise LLMError("the LLM returned an error result")
        raw = getattr(final, "usage", None) or {}
        usage = Usage(
            input_tokens=_int(raw.get("input_tokens")),
            output_tokens=_int(raw.get("output_tokens")),
            cache_creation_tokens=_int(raw.get("cache_creation_input_tokens")),
            cache_read_tokens=_int(raw.get("cache_read_input_tokens")),
            cost_usd=float(final.total_cost_usd or 0.0),
        )
        structured = final.structured_output if isinstance(final.structured_output, dict) else None
        return LLMResult(structured=structured, usage=usage)
