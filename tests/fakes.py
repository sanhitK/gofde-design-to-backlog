"""Test doubles and builders. No network."""
import json
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures"


def load_fixture(name="figma_file_zfk.json"):
    return json.loads((FIXTURES / name).read_text())


class FakeFigmaClient:
    """Implements the Scout's FigmaClient protocol from in-memory data and counts calls."""

    def __init__(self, version="v1", pages=(), nodes=None, error=None, info_error=None, nodes_version=True):
        self.version = version
        self.pages = [{"id": i, "name": n} for i, n in pages]
        self.nodes = nodes or {}
        self.error = error
        self.info_error = info_error          # fails only get_file_info (Figma rate limits endpoints separately)
        self.nodes_version = nodes_version    # the real nodes response carries the file version
        self.calls = {"get_file_info": 0, "get_nodes": 0}
        self.requested_ids = []

    def get_file_info(self, file_key):
        self.calls["get_file_info"] += 1
        if self.info_error:
            raise self.info_error
        if self.error:
            raise self.error
        return {"version": self.version, "pages": self.pages}

    def get_nodes(self, file_key, ids):
        self.calls["get_nodes"] += 1
        self.requested_ids.append(list(ids))
        if self.error:
            raise self.error
        out = {"nodes": {i: ({"document": self.nodes[i]} if i in self.nodes else None) for i in ids}}
        if self.nodes_version:
            out["version"] = self.version
        return out

    @classmethod
    def from_fixture(cls, fixture=None):
        fx = fixture or load_fixture()
        return cls(version=str(fx["version"]), pages=[(p["id"], p["name"]) for p in fx["pages"]],
                   nodes={i: v["document"] for i, v in fx["nodes"].items()})


def text(id, chars, **kw):
    return {"id": id, "name": "t", "type": "TEXT", "characters": chars, **kw}


def frame(id, name, children=(), **kw):
    return {"id": id, "name": name, "type": "FRAME", "children": list(children), **kw}


def section(id, name, children=(), **kw):
    return {"id": id, "name": name, "type": "SECTION", "children": list(children), **kw}


def canvas(id, name, children=()):
    return {"id": id, "name": name, "type": "CANVAS", "children": list(children)}


def client_for(*canvases, version="v1"):
    return FakeFigmaClient(version=version, pages=[(c["id"], c["name"]) for c in canvases],
                           nodes={c["id"]: c for c in canvases})


# ---- LLM doubles and builders (Author / loop tests) ----
from d2b.llm import LLMResult, Usage  # noqa: E402
from d2b.models import Screen  # noqa: E402

GWT_A = "Given a new user When they open the app Then the welcome screen is shown"
GWT_B = "Given the screen is open When the user taps the button Then the next screen opens"


def make_screens(n=2, texts=("Welcome", "Get started")):
    return [Screen(id=f"1:{i}", name=f"Screen {i}", page="P", frame_url=f"https://www.figma.com/design/K?node-id=1-{i}",
                   texts=list(texts)) for i in range(1, n + 1)]


def make_draft(screen_ids):
    """A structurally valid BacklogDraft covering every screen id."""
    return {"epics": [{"key": "E1", "title": "Core flow", "summary": "All screens", "stories": [
        {"key": f"S{i}", "title": f"Story for {sid}", "as_a": "user", "i_want": "to use it", "so_that": "I get value",
         "acceptance_criteria": [GWT_A, GWT_B], "screen_ids": [sid]} for i, sid in enumerate(screen_ids, 1)]}]}


def res(structured, tokens=1000, cost=0.001):
    half = tokens // 2
    return LLMResult(structured=structured, usage=Usage(input_tokens=half, output_tokens=tokens - half, cost_usd=cost))


class ScriptedLLM:
    """Fake LLMClient: returns/raises scripted items in order; any extra call is a test failure."""

    def __init__(self, *items):
        self.items, self.calls = list(items), []

    def complete(self, **kw):
        self.calls.append(kw)
        assert self.items, "unexpected extra LLM call"
        item = self.items.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


# ---- GitHub double and plan helpers (Planner / Publisher tests) ----
from d2b.github import GitHubError  # noqa: E402
from d2b.loop import LoopResult, Status  # noqa: E402
from d2b.models import BacklogDraft  # noqa: E402


def done_result(draft: dict) -> LoopResult:
    return LoopResult(Status.DONE, BacklogDraft.model_validate(draft), cycles=1)


class FakeGitHub:
    """In-memory GitHub Issues with sub-issues. Records every read and write; can fail the Nth call of an op."""

    def __init__(self, fail_on=None):
        self.issues, self.sub, self.labels = [], {}, {}
        self.reads, self.writes = [], []
        self.fail_on, self._count = dict(fail_on or {}), {}

    # -- helpers for tests --
    def seed(self, kind, title, stable_id="0" * 12, state="open", labels=None, body=None, parent=None):
        number = len(self.issues) + 1
        issue = {"number": number, "id": 1000 + number, "state": state, "title": title,
                 "body": body if body is not None else f"text\n\n<!-- d2b:id={stable_id} -->",
                 "labels": labels if labels is not None else ["d2b", f"type:{kind}"]}
        self.issues.append(issue)
        if parent:
            self.sub.setdefault(parent, set()).add(number)
        return issue

    def _tick(self, op):
        self._count[op] = self._count.get(op, 0) + 1
        if self.fail_on.get(op) == self._count[op]:
            raise GitHubError(f"simulated failure in {op}", 502)

    def by_title(self, title):
        return [i for i in self.issues if i["title"] == title]

    # -- GitHubClient protocol --
    def hide_latest(self, n=1):
        """Simulate GitHub's eventually consistent list endpoint: the n newest issues are missing from list_issues
        (direct get_issue still sees them). Seen live: an issue created seconds earlier was not listed."""
        self.hidden = {i["number"] for i in self.issues[-n:]}

    hidden = frozenset()

    def get_issue(self, number):
        self.reads.append(("get_issue", number))
        found = next((i for i in self.issues if i["number"] == number), None)
        return dict(found) if found else None

    def list_issues(self, label):
        self.reads.append(("list_issues", label))
        return [dict(i) for i in self.issues if label in i["labels"] and i["number"] not in self.hidden]

    def list_sub_issue_numbers(self, number):
        self.reads.append(("list_sub_issue_numbers", number))
        return set(self.sub.get(number, set()))

    def ensure_labels(self, labels):
        self._tick("ensure_labels")
        self.writes.append(("ensure_labels", dict(labels)))
        self.labels.update(labels)

    def create_issue(self, title, body, labels):
        self._tick("create_issue")
        number = len(self.issues) + 1
        self.issues.append({"number": number, "id": 1000 + number, "state": "open", "title": title, "body": body,
                            "labels": list(labels)})
        self.writes.append(("create_issue", title))
        return {"number": number, "id": 1000 + number}

    def add_sub_issue(self, parent_number, child_id):
        self._tick("add_sub_issue")
        child = next(i for i in self.issues if i["id"] == child_id)
        self.sub.setdefault(parent_number, set()).add(child["number"])
        self.writes.append(("add_sub_issue", parent_number, child["number"]))
