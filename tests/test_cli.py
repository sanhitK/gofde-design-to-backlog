"""CLI (R-34, R-17, R-33, R-32). Fake dependencies; real argument parsing, config loading, report files.
Written before the implementation."""
import io
import json
import os
from itertools import count

import pytest

import d2b.cli as cli_module
from d2b.cache import DiskCache
from d2b.cli import build_deps, main
from d2b.figma import FigmaError
from d2b.github import GitHubError
from d2b.llm import SdkLLMClient
from d2b.orchestrator import Deps
from d2b.report import Metrics, RunReport
from tests.fakes import FakeFigmaClient, FakeGitHub, ScriptedLLM, load_fixture, make_draft, res

FX = load_fixture()
KEY = FX["file_key"]
SCREEN = FX["nodes"]["2:2"]["document"]["children"][0]["id"]
SECRET_F, SECRET_G = "figd_SUPER_SECRET_FIGMA_TOKEN_123456", "github_pat_11AAAAAAA0abcdefghijklmnopqrstuvwxyz012345"
ENV_TEXT = f"figma_pat = {SECRET_F}\ngithub_pat = {SECRET_G}\nrepo_name = my-repo\n"
URL = f"https://www.figma.com/design/{KEY}/Untitled?node-id=2-2&p=f"


class Harness:
    def __init__(self, tmp_path, llm=None, gh=None, figma=None, env_text=ENV_TEXT, env_mode=0o600, factory_error=None):
        self.tmp, self.gh = tmp_path, gh or FakeGitHub()
        self.llm = llm or ScriptedLLM(res(make_draft([SCREEN])))
        self.figma = figma or FakeFigmaClient.from_fixture(FX)
        self.factory_error, self.factory_calls, self.seen_args = factory_error, 0, None
        self.env = tmp_path / ".env"
        if env_text is not None:
            self.env.write_text(env_text)
            os.chmod(self.env, env_mode)

    def factory(self, settings, metrics, args):
        self.factory_calls += 1
        self.seen_args = args
        if self.factory_error:
            raise self.factory_error
        ticks = count()
        return Deps(figma=self.figma, llm=self.llm, github=self.gh, cache=DiskCache(self.tmp / "cache"), metrics=metrics,
                    secrets=settings.secrets(), sleep=lambda _: None, clock=lambda: next(ticks) * 0.5, make_id=lambda: "run-cli-1")

    def run(self, *argv, environ=None):
        out, err = io.StringIO(), io.StringIO()
        full = list(argv)
        if argv and argv[0] in ("run", "report"):
            full += ["--runs-dir", str(self.tmp / "runs")]
            if argv[0] == "run":
                full += ["--env-file", str(self.env)]
        code = main(full, deps_factory=self.factory, environ=environ or {}, stdout=out, stderr=err)
        return code, out.getvalue(), err.getvalue()


def test_R_34_dry_run_is_the_default_and_says_so(tmp_path):
    h = Harness(tmp_path)
    code, out, err = h.run("run", URL)
    assert code == 0 and "DRY RUN" in out and "--apply" in out
    assert "create" in out and h.gh.writes == [] and h.gh.issues == []
    assert (tmp_path / "runs" / "run-cli-1.json").exists() and "Report:" in out


def test_R_34_apply_writes_the_backlog_and_prints_issue_numbers(tmp_path):
    h = Harness(tmp_path)
    code, out, _ = h.run("run", URL, "--apply")
    assert code == 0 and "DRY RUN" not in out and len(h.gh.issues) == 2
    assert "#1" in out and "#2" in out


def test_R_34_a_second_apply_creates_nothing_and_uses_no_tokens(tmp_path):
    h = Harness(tmp_path)
    h.run("run", URL, "--apply")
    h.llm.items.append(res(make_draft([SCREEN])))        # would be consumed by a second LLM call
    code, out, _ = h.run("run", URL, "--apply")
    assert code == 0 and len(h.gh.issues) == 2 and len(h.llm.items) == 1


def test_R_33_node_from_the_url_is_used_and_node_flag_overrides_it(tmp_path):
    h = Harness(tmp_path)
    h.run("run", URL)
    assert h.figma.requested_ids == [["2:2"]]
    h2 = Harness(tmp_path / "second") if (tmp_path / "second").mkdir() is None else None
    h2.run("run", URL, "--node", "3:5")
    assert h2.figma.requested_ids == [["3:5"]]


def test_R_33_a_raw_file_key_works(tmp_path):
    h = Harness(tmp_path)
    code, _, _ = h.run("run", KEY)
    assert code == 0 and h.figma.requested_ids == [["2:2"]]      # no node given: every page of the file (here, one)


def test_R_33_make_url_is_rejected_before_anything_runs(tmp_path):
    h = Harness(tmp_path)
    code, out, err = h.run("run", "https://www.figma.com/make/sGk2yAIRalPTSwQp8G3rBb/Collections-App?p=f")
    assert code == 2 and "Make" in err and h.factory_calls == 0 and out == ""


def test_R_32_missing_config_keys_are_named_and_nothing_runs(tmp_path):
    h = Harness(tmp_path, env_text=f"figma_pat = {SECRET_F}\n")
    code, _, err = h.run("run", URL)
    assert code == 2 and "github_pat" in err and "repo_name" in err and SECRET_F not in err and h.factory_calls == 0


def test_R_32_permissive_env_file_warns_on_stderr_but_runs(tmp_path):
    h = Harness(tmp_path, env_mode=0o644)
    code, _, err = h.run("run", URL)
    assert code == 0 and "readable" in err


def test_R_34_non_converging_llm_exits_1_and_reports_the_status(tmp_path):
    bad = make_draft([SCREEN])
    bad["epics"][0]["stories"][0]["acceptance_criteria"] = ["nice", "nice too"]
    h = Harness(tmp_path, llm=ScriptedLLM(res(bad), res(bad), res(bad)))
    code, out, _ = h.run("run", URL, "--apply")
    assert code == 1 and "MAX_CYCLES" in out and h.gh.writes == [] and h.gh.reads == []


def test_R_34_stage_error_exits_1_with_the_stage_and_message(tmp_path):
    h = Harness(tmp_path, figma=FakeFigmaClient(error=FigmaError("Figma rate limit: gave up after 4 attempts", 429)))
    code, out, _ = h.run("run", URL)
    assert code == 1 and "scout" in out and "rate limit" in out


def test_R_34_partial_publish_exits_3_and_says_how_to_resume(tmp_path):
    h = Harness(tmp_path, gh=FakeGitHub(fail_on={"create_issue": 2}))
    code, out, _ = h.run("run", URL, "--apply")
    assert code == 3 and "partial" in out.lower() and "rerun" in out.lower()


def test_R_34_internal_errors_exit_4_without_a_traceback_or_secrets(tmp_path):
    h = Harness(tmp_path, llm=ScriptedLLM(ValueError(f"bug with {SECRET_G}")))
    code, out, err = h.run("run", URL)
    assert code == 4 and "internal error" in err and "ValueError" in err
    assert "Traceback" not in err and SECRET_G not in out + err


def test_R_34_dependency_setup_failures_exit_2_and_are_redacted(tmp_path):
    h = Harness(tmp_path, factory_error=GitHubError(f"GitHub rejected the token {SECRET_G}", 401))
    code, out, err = h.run("run", URL)
    assert code == 2 and "rejected" in err and SECRET_G not in out + err


@pytest.mark.parametrize("argv", [
    [], ["run"], ["frobnicate"], ["run", URL, "--bogus"],
    ["run", URL, "--max-issues", "0"], ["run", URL, "--max-issues", "-1"], ["run", URL, "--max-issues", "101"],
    ["run", URL, "--max-issues", "abc"], ["run", URL, "--token-budget", "0"], ["run", URL, "--token-budget", "x"],
])
def test_R_34_usage_errors_exit_2_and_run_nothing(tmp_path, argv):
    h = Harness(tmp_path)
    out, err = io.StringIO(), io.StringIO()
    code = main(argv + (["--env-file", str(h.env), "--runs-dir", str(tmp_path / "runs")] if argv[:1] == ["run"] else []),
                deps_factory=h.factory, environ={}, stdout=out, stderr=err)
    assert code == 2 and h.factory_calls == 0


def test_R_34_options_reach_the_settings_and_the_factory(tmp_path):
    h = Harness(tmp_path)
    h.run("run", URL, "--model", "claude-sonnet-5-5", "--max-issues", "12", "--token-budget", "5000", "--no-cache",
          "--cache-dir", str(tmp_path / "c2"))
    a = h.seen_args
    assert a.no_cache is True and a.cache_dir == str(tmp_path / "c2") and a.max_issues == 12
    assert RunReport.load(tmp_path / "runs", "run-cli-1").model == "claude-sonnet-5-5"


def test_R_34_json_mode_prints_only_the_report(tmp_path):
    h = Harness(tmp_path)
    code, out, _ = h.run("run", URL, "--json")
    data = json.loads(out)
    assert code == 0 and data["run_id"] == "run-cli-1" and data["status"] == "DONE" and "DRY RUN" not in out


def test_R_17_no_secret_ever_appears_in_output_even_when_errors_echo_one(tmp_path):
    cases = [FigmaError(f"boom {SECRET_F}", 500), FigmaError(f"boom {SECRET_G}", 500)]
    for err_obj in cases:
        h = Harness(tmp_path, figma=FakeFigmaClient(error=err_obj))
        for extra in ([], ["--json"]):
            code, out, err = h.run("run", URL, *extra)
            assert SECRET_F not in out + err and SECRET_G not in out + err
            for f in (tmp_path / "runs").glob("*.json"):
                assert SECRET_F not in f.read_text() and SECRET_G not in f.read_text()


# ---- report command ----

def test_R_34_report_command_shows_a_saved_run(tmp_path):
    h = Harness(tmp_path)
    h.run("run", URL)
    code, out, _ = h.run("report", "run-cli-1")
    assert code == 0 and "DONE" in out and "tokens" in out.lower()


@pytest.mark.parametrize("run_id", ["nope", "../etc/passwd", "a b", ""])
def test_R_34_report_command_rejects_missing_or_unsafe_ids(tmp_path, run_id):
    code, out, err = Harness(tmp_path).run("report", run_id)
    assert code == 2 and err


# ---- real dependency wiring (no network) ----

def test_R_19_build_deps_wires_real_clients_without_leaking_secrets(tmp_path, monkeypatch):
    monkeypatch.setattr(cli_module, "resolve_login", lambda token, **kw: "octo")
    from d2b.config import Settings
    args = type("A", (), {"no_cache": False, "cache_dir": str(tmp_path / "cache")})()
    d = build_deps(Settings(SECRET_F, SECRET_G, "my-repo"), Metrics(), args)
    assert isinstance(d.llm, SdkLLMClient) and isinstance(d.cache, DiskCache)
    assert "octo/my-repo" in repr(d.github) and SECRET_G not in repr(d.github) and SECRET_F not in repr(d.figma)
    assert set(d.secrets) == {SECRET_F, SECRET_G}
    assert d.repo_id == "octo/my-repo"
    args.no_cache = True
    assert build_deps(Settings(SECRET_F, SECRET_G, "my-repo"), Metrics(), args).cache is None


# ---- outage flags (R-35, R-36) ----

def test_R_36_cli_blocks_apply_on_a_stale_design_with_exit_1_and_the_way_out(tmp_path):
    from d2b.figma import FigmaUnavailable
    h = Harness(tmp_path)
    h.run("run", URL)                                                # warm cache
    h.figma.error = FigmaUnavailable("Figma rate limit: server asked to retry after 48233s", 429)
    code, out, _ = h.run("run", URL, "--apply")
    assert code == 1 and "BLOCKED" in out and "--allow-stale" in out and h.gh.issues == []
    code2, out2, _ = h.run("run", URL, "--apply", "--allow-stale")
    assert code2 == 0 and "STALE" in out2 and len(h.gh.issues) == 2


def test_R_35_cli_offline_flag_uses_the_cache_without_calling_figma(tmp_path):
    h = Harness(tmp_path)
    h.run("run", URL)
    calls = dict(h.figma.calls)
    code, out, _ = h.run("run", URL, "--offline")
    assert code == 0 and h.figma.calls == calls and "OFFLINE" in out


def test_R_35_cli_offline_with_no_cache_exits_1_with_advice(tmp_path):
    code, out, _ = Harness(tmp_path).run("run", URL, "--offline")
    assert code == 1 and "offline" in out.lower()
