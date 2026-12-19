"""Test doubles and builders. No network."""
import json
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures"


def load_fixture(name="figma_file_zfk.json"):
    return json.loads((FIXTURES / name).read_text())


class FakeFigmaClient:
    """Implements the Scout's FigmaClient protocol from in-memory data and counts calls."""

    def __init__(self, version="v1", pages=(), nodes=None, error=None):
        self.version = version
        self.pages = [{"id": i, "name": n} for i, n in pages]
        self.nodes = nodes or {}
        self.error = error
        self.calls = {"get_file_info": 0, "get_nodes": 0}
        self.requested_ids = []

    def get_file_info(self, file_key):
        self.calls["get_file_info"] += 1
        if self.error:
            raise self.error
        return {"version": self.version, "pages": self.pages}

    def get_nodes(self, file_key, ids):
        self.calls["get_nodes"] += 1
        self.requested_ids.append(list(ids))
        if self.error:
            raise self.error
        return {"nodes": {i: ({"document": self.nodes[i]} if i in self.nodes else None) for i in ids}}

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
