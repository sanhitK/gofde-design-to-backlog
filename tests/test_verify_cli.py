"""`d2b verify` CLI (R-41). Same harness as the run command. Written before the implementation."""
import io
import json

from d2b.cli import main
from d2b.figma import FigmaError
from d2b.github import GitHubError
from tests.fakes import FakeFigmaClient, FakeGitHub
from tests.test_cli import KEY, SECRET_F, URL, Harness


def verify(h, *argv):
    out, err = io.StringIO(), io.StringIO()
    code = main(["verify", *argv, "--env-file", str(h.env)], deps_factory=h.factory, environ={}, stdout=out, stderr=err)
    return code, out.getvalue(), err.getvalue()


def published(tmp_path, **kw):
    h = Harness(tmp_path, **kw)
    assert h.run("run", URL, "--apply")[0] == 0
    return h


def test_R_41_a_published_backlog_passes_with_exit_0(tmp_path):
    h = published(tmp_path)
    writes = list(h.gh.writes)
    code, out, err = verify(h, URL)
    assert code == 0 and "PASS" in out and h.gh.writes == writes
    assert h.seen_args.command == "verify"


def test_R_41_gaps_exit_1_and_are_listed(tmp_path):
    h = published(tmp_path)
    h.gh.issues.clear()
    h.gh.sub.clear()
    code, out, _ = verify(h, URL)
    assert code == 1 and "FAIL" in out and "no_backlog" in out


def test_R_41_json_output_is_a_single_json_document(tmp_path):
    h = published(tmp_path)
    code, out, _ = verify(h, KEY, "--json")
    data = json.loads(out)
    assert code == 0 and data["ok"] is True and data["file_key"] == KEY and data["covered_screens"] == data["screens"]


def test_R_41_min_text_coverage_is_enforced_and_bounded(tmp_path):
    h = published(tmp_path)
    code, out, _ = verify(h, URL, "--min-text-coverage", "1.0")
    assert code == 1 and "low_text_coverage" in out
    code, _, err = verify(h, URL, "--min-text-coverage", "2")
    assert code == 2 and "between" in err


def test_R_41_make_urls_and_missing_config_are_usage_errors(tmp_path):
    h = Harness(tmp_path, env_text=None)
    code, _, err = verify(h, "https://www.figma.com/make/abc/Name")
    assert code == 2 and "Make" in err and h.factory_calls == 0
    code, _, err = verify(h, URL)
    assert code == 2 and h.factory_calls == 0


def test_R_41_a_github_failure_exits_1_with_a_message_and_no_secret(tmp_path):
    class Broken(FakeGitHub):
        def list_issues(self, label):
            raise GitHubError(f"boom {SECRET_F}", 500)
    h = Harness(tmp_path, gh=Broken())
    code, out, err = verify(h, URL)
    assert code == 1 and "boom" in err and SECRET_F not in out + err


def test_R_41_a_figma_failure_exits_1(tmp_path):
    h = Harness(tmp_path, figma=FakeFigmaClient(error=FigmaError("File not found")))
    code, _, err = verify(h, URL)
    assert code == 1 and "File not found" in err


def test_R_41_an_unexpected_exception_exits_4_naming_only_the_type(tmp_path):
    class Bug(FakeGitHub):
        def list_issues(self, label):
            raise KeyError(SECRET_F)
    h = Harness(tmp_path, gh=Bug())
    code, out, err = verify(h, URL)
    assert code == 4 and "KeyError" in err and SECRET_F not in out + err


def test_R_41_verify_never_calls_the_llm(tmp_path):
    h = published(tmp_path)
    before = len(h.llm.calls)
    verify(h, URL)
    assert len(h.llm.calls) == before
