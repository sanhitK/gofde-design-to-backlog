"""Live eval: real Figma file -> Scout -> Guard -> Author loop on the real LLM. Run with: pytest -m live -s"""
from pathlib import Path

import pytest

from d2b.author import Author
from d2b.figma import HttpFigmaClient
from d2b.guard import guard_screens
from d2b.llm import SdkLLMClient
from d2b.loop import Status, run_loop
from d2b.scout import Scout

pytestmark = pytest.mark.live
ROOT = Path(__file__).resolve().parent.parent
DESIGN_FILE = "zfkISUpUXWJ0c0BGwW6owZ"


def _token():
    for line in (ROOT / ".env").read_text().splitlines():
        if "=" in line and line.split("=", 1)[0].strip() == "figma_pat":
            return line.split("=", 1)[1].strip().strip("\"'")
    pytest.skip("figma_pat not set in .env")


def test_live_real_design_reaches_done_within_budget():
    screens, report = guard_screens(Scout(HttpFigmaClient(_token())).scan(DESIGN_FILE).screens)
    result = run_loop(Author(SdkLLMClient()), screens, token_budget=20_000)
    u = result.usage
    print(f"\nstatus={result.status.value} cycles={result.cycles} flagged={len(report.flagged)} "
          f"tokens={u.total_tokens} (in={u.input_tokens} out={u.output_tokens} cache_create={u.cache_creation_tokens} "
          f"cache_read={u.cache_read_tokens}) cost=${u.cost_usd:.4f}")
    if result.draft:
        for e in result.draft.epics:
            print(f"EPIC {e.key}: {e.title}")
            for s in e.stories:
                print(f"  {s.key}: {s.title}  [{len(s.acceptance_criteria)} criteria, screens {s.screen_ids}]")
    else:
        print("errors:", result.errors, result.message)
    assert result.status is Status.DONE and u.total_tokens < 20_000
