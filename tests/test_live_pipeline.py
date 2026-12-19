"""Live, READ-ONLY pipeline check: real Figma + real LLM + real GitHub reads, Publisher in dry-run.
Writes nothing to GitHub. Run with: pytest -m live -s tests/test_live_pipeline.py"""
from pathlib import Path

import pytest

from d2b.author import Author
from d2b.figma import HttpFigmaClient
from d2b.github import HttpGitHubClient
from d2b.guard import guard_screens
from d2b.llm import SdkLLMClient
from d2b.loop import Status, run_loop
from d2b.planner import Planner
from d2b.publisher import Publisher
from d2b.scout import Scout

pytestmark = pytest.mark.live
ROOT = Path(__file__).resolve().parent.parent
DESIGN_FILE = "zfkISUpUXWJ0c0BGwW6owZ"


def _env():
    env = {}
    for line in (ROOT / ".env").read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip("\"'")
    return env


def test_live_dry_run_end_to_end_writes_nothing():
    env = _env()
    login = HttpGitHubClient(env["github_pat"], "x", "x").get_login()
    github = HttpGitHubClient(env["github_pat"], login, env["repo_name"])

    screens, _ = guard_screens(Scout(HttpFigmaClient(env["figma_pat"])).scan(DESIGN_FILE).screens)
    result = run_loop(Author(SdkLLMClient()), screens, token_budget=20_000)
    assert result.status is Status.DONE
    plan = Planner(github).plan(result, screens, DESIGN_FILE)
    out = Publisher(github).publish(plan)          # dry-run by default

    print(f"\nrepo={login}/{env['repo_name']} tokens={result.usage.total_tokens} cost=${result.usage.cost_usd:.4f}")
    print(f"plan: create={out.would_create} link={out.would_link} skip={out.skipped} truncated={plan.truncated}")
    for item in plan.items:
        print(f"  {item.action:6} {item.kind:5} {item.title}  [{item.stable_id}]")
    print("--- first story body ---\n" + next(i.body for i in plan.items if i.kind == "story"))
    assert not out.applied and out.created == []
