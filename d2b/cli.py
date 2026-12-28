"""Command line interface (R-34). `python -m d2b run <file-or-url> [--apply]`, `python -m d2b report <run_id>`.

Exit codes: 0 success, 1 not DONE or stage error, 2 usage/config error, 3 partial publish, 4 internal error.
Every line printed is passed through the secret redactor.
"""
import argparse
import json
import os
import sys
from typing import Callable, Mapping, TextIO

from d2b.author import DEFAULT_MODEL
from d2b.cache import DiskCache
from d2b.config import ConfigError, Settings as Config, load_settings, permission_warning, redact
from d2b.figma import FigmaError, HttpFigmaClient
from d2b.github import GitHubError, HttpGitHubClient, resolve_login
from d2b.llm import SdkLLMClient
from d2b.loop import MAX_CYCLES, TOKEN_BUDGET
from d2b.orchestrator import Deps, Settings, run_pipeline
from d2b.refs import RefError, parse_figma_ref
from d2b.report import Metrics, RunReport, format_summary
from d2b.validator import DEFAULT_MAX_ISSUES
from d2b.verifier import VerifyError, VerifySettings, format_verify, run_verify

MAX_ISSUES_LIMIT = 100


class _Usage(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message: str):  # raise instead of exiting, so main() can return a code
        raise _Usage(message)


def _bounded(low: int, high: int) -> Callable[[str], int]:
    def parse(text: str) -> int:
        try:
            value = int(text)
        except ValueError:
            raise argparse.ArgumentTypeError(f"expected an integer, got {text!r}") from None
        if not low <= value <= high:
            raise argparse.ArgumentTypeError(f"must be between {low} and {high}")
        return value
    return parse


def _fraction(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected a number, got {text!r}") from None
    if not 0.0 <= value <= 1.0:
        raise argparse.ArgumentTypeError("must be between 0 and 1")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="d2b", description="Turn a Figma design into a GitHub backlog.")
    sub = parser.add_subparsers(dest="command", required=True, parser_class=_Parser)
    run = sub.add_parser("run", help="scan a design, draft a backlog, and (with --apply) create it on GitHub")
    run.add_argument("file", help="Figma Design file key or URL")
    run.add_argument("--node", help="limit to one page or frame, e.g. 2:2 (overrides node-id in the URL)")
    run.add_argument("--apply", action="store_true", help="actually create issues (default is a dry run)")
    run.add_argument("--max-issues", type=_bounded(1, MAX_ISSUES_LIMIT), default=DEFAULT_MAX_ISSUES)
    run.add_argument("--token-budget", type=_bounded(1, 5_000_000), default=TOKEN_BUDGET)
    run.add_argument("--model", default=DEFAULT_MODEL)
    run.add_argument("--env-file", default=".env")
    run.add_argument("--runs-dir", default="runs")
    run.add_argument("--cache-dir", default=".cache")
    run.add_argument("--no-cache", action="store_true")
    run.add_argument("--offline", action="store_true", help="never contact Figma; use the cached design only")
    run.add_argument("--allow-stale", action="store_true",
                     help="allow --apply to proceed on a cached design served because Figma was unavailable")
    run.add_argument("--json", action="store_true", help="print the run report as JSON only")
    ver = sub.add_parser("verify", help="read-only audit: does the published backlog still cover the design? (no LLM)")
    ver.add_argument("file", help="Figma Design file key or URL")
    ver.add_argument("--node", help="limit to one page or frame, e.g. 2:2 (overrides node-id in the URL)")
    ver.add_argument("--min-text-coverage", type=_fraction, default=0.0,
                     help="fail if fewer than this fraction (0..1) of design texts are mentioned in stories (default 0: warn only)")
    ver.add_argument("--env-file", default=".env")
    ver.add_argument("--cache-dir", default=".cache")
    ver.add_argument("--no-cache", action="store_true")
    ver.add_argument("--offline", action="store_true", help="never contact Figma; use the cached design only")
    ver.add_argument("--json", action="store_true", help="print the result as JSON only")
    rep = sub.add_parser("report", help="show a saved run report")
    rep.add_argument("run_id")
    rep.add_argument("--runs-dir", default="runs")
    return parser


def build_deps(settings: Config, metrics: Metrics, args) -> Deps:
    login = resolve_login(settings.github_pat)
    return Deps(
        figma=HttpFigmaClient(settings.figma_pat, sleep=metrics.sleeper("figma")),
        llm=None if getattr(args, "command", "") == "verify" else SdkLLMClient(),
        github=HttpGitHubClient(settings.github_pat, login, settings.repo_name, sleep=metrics.sleeper("github")),
        cache=None if args.no_cache else DiskCache(args.cache_dir),
        metrics=metrics,
        secrets=settings.secrets(),
        repo_id=f"{login}/{settings.repo_name}",
    )


def main(argv: list[str] | None = None, *, deps_factory: Callable | None = None, environ: Mapping[str, str] | None = None,
         stdout: TextIO | None = None, stderr: TextIO | None = None) -> int:
    out, err = stdout or sys.stdout, stderr or sys.stderr
    environ = os.environ if environ is None else environ
    secrets: list[str] = []

    def say(stream: TextIO, text: str) -> None:
        stream.write(redact(text, secrets) + "\n")

    try:
        args = build_parser().parse_args(argv)
    except _Usage as exc:
        say(err, f"usage error: {exc}")
        return 2
    except SystemExit as exc:  # --help
        return int(exc.code or 0)

    if args.command == "report":
        try:
            say(out, format_summary(RunReport.load(args.runs_dir, args.run_id)))
            return 0
        except (ValueError, FileNotFoundError) as exc:
            say(err, f"error: {exc}")
            return 2

    try:
        file_key, url_node = parse_figma_ref(args.file)
        config = load_settings(args.env_file, environ)
    except (RefError, ConfigError) as exc:
        say(err, f"error: {exc}")
        return 2
    secrets.extend(config.secrets())
    warning = permission_warning(args.env_file)
    if warning:
        say(err, warning)

    metrics = Metrics()
    try:
        deps = (deps_factory or build_deps)(config, metrics, args)
    except (GitHubError, FigmaError, ConfigError, ValueError) as exc:
        say(err, f"error: could not set up dependencies: {exc}")
        return 2

    if args.command == "verify":
        return _verify(args, deps, node_id=args.node or url_node, file_key=file_key, say=say, out=out, err=err)

    settings = Settings(model=args.model, max_issues=args.max_issues, token_budget=args.token_budget,
                        offline=args.offline, allow_stale=args.allow_stale)
    try:
        report = run_pipeline(file_key, deps, node_id=args.node or url_node, apply=args.apply, settings=settings)
    except Exception as exc:  # a bug: report the type only, never the message or a traceback
        say(err, f"internal error: {type(exc).__name__}")
        return 4

    try:
        path = report.write(args.runs_dir)
    except OSError as exc:
        path = None
        say(err, f"warning: could not save the run report: {type(exc).__name__}")
    if args.json:
        say(out, json.dumps(report.to_dict(), indent=2))
    else:
        say(out, format_summary(report))
        if path:
            say(out, f"Report: {path}")
    if report.status != "DONE" or report.outcome == "stale_blocked":
        return 1
    return 3 if report.outcome == "partial" else 0


def _verify(args, deps: Deps, *, node_id: str | None, file_key: str, say, out: TextIO, err: TextIO) -> int:
    try:
        report = run_verify(file_key, deps, node_id=node_id,
                            settings=VerifySettings(min_text_coverage=args.min_text_coverage, offline=args.offline))
    except VerifyError as exc:
        say(err, f"error: could not verify: {exc}")
        return 1
    except Exception as exc:  # a bug: report the type only
        say(err, f"internal error: {type(exc).__name__}")
        return 4
    say(out, json.dumps(report.to_dict(), indent=2) if args.json else format_verify(report))
    return 0 if report.ok else 1
