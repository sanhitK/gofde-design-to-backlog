"""Scout agent (R-21..R-25): skim a Figma file into compact Screen objects. No LLM.

The Scout only extracts. It does not clean text; the Guard does that next. Traversal is
iterative with a depth cap, so huge or hostile files cannot crash it.
"""
from dataclasses import dataclass, field
from typing import Any, Iterator, Protocol

from d2b.models import Screen

MAX_SCREENS = 20
MAX_TEXTS = 40
MAX_DEPTH = 40


class ScoutError(Exception):
    """The design cannot be turned into screens; the message says what to change."""


class FigmaClient(Protocol):
    def get_file_info(self, file_key: str) -> dict: ...  # {"version": str, "pages": [{"id", "name"}]}
    def get_nodes(self, file_key: str, ids: list[str]) -> dict: ...  # {"nodes": {id: {"document": ...} | None}}


@dataclass
class ScoutResult:
    version: str
    screens: list[Screen] = field(default_factory=list)
    truncated: bool = False


def _visible(node: dict) -> bool:
    return node.get("visible", True) is not False


def _children(node: dict) -> list[dict]:
    kids = node.get("children")
    return [k for k in kids if isinstance(k, dict)] if isinstance(kids, list) else []


def _top_level_frames(container: dict) -> Iterator[dict]:
    for child in _children(container):
        if not _visible(child):
            continue
        kind = child.get("type")
        if kind == "FRAME":
            yield child
        elif kind == "SECTION":
            yield from (g for g in _children(child) if _visible(g) and g.get("type") == "FRAME")


def _collect_texts(frame: dict) -> list[str]:
    seen: set[str] = set()
    texts: list[str] = []
    stack: list[tuple[dict, int]] = [(frame, 0)]
    while stack and len(texts) < MAX_TEXTS:
        node, depth = stack.pop()
        if node.get("type") == "TEXT" and isinstance(node.get("characters"), str):
            value = node["characters"].strip()
            if value and value not in seen:
                seen.add(value)
                texts.append(value)
        if depth < MAX_DEPTH:
            stack.extend((c, depth + 1) for c in reversed(_children(node)) if _visible(c))
    return texts


def _build_screen(file_key: str, frame: dict, page: str) -> Screen | None:
    node_id = frame.get("id")
    if not isinstance(node_id, str) or not node_id:
        return None
    return Screen(
        id=node_id,
        name=str(frame.get("name", "")),
        page=page,
        frame_url=f"https://www.figma.com/design/{file_key}?node-id={node_id.replace(':', '-')}",
        texts=_collect_texts(frame),
    )


class Scout:
    def __init__(self, client: FigmaClient):
        self.client = client

    def scan(self, file_key: str, node_id: str | None = None) -> ScoutResult:
        if node_id is not None:
            # Node-first (R-42): the nodes response carries the file version, so the separately rate-limited
            # file-info endpoint is only needed if a response lacks it.
            ids = [node_id]
            response = self.client.get_nodes(file_key, ids)
            version = str(response.get("version") or "") if isinstance(response, dict) else ""
            if not version:
                version = str(self.client.get_file_info(file_key).get("version", ""))
        else:
            info = self.client.get_file_info(file_key)
            version = str(info.get("version", ""))
            pages = info.get("pages") or []
            ids = [p["id"] for p in pages if isinstance(p, dict) and isinstance(p.get("id"), str)]
            if not ids:
                raise ScoutError(f"file {file_key} has no pages to scan")
            response = self.client.get_nodes(file_key, ids)
        nodes = response.get("nodes", {}) if isinstance(response, dict) else {}

        screens: list[Screen] = []
        for nid in ids:
            entry = nodes.get(nid)
            doc: Any = entry.get("document") if isinstance(entry, dict) else None
            if not isinstance(doc, dict):
                raise ScoutError(f"node {nid} was not found in file {file_key}; check the node id and file access")
            kind = doc.get("type")
            if kind in ("CANVAS", "SECTION"):
                page = str(doc.get("name", "")) if kind == "CANVAS" else ""
                frames = _top_level_frames(doc)
            elif kind == "FRAME":
                page, frames = "", iter([doc])
            else:
                raise ScoutError(f"node {nid} is a {kind}; expected a page, section or frame")
            screens += [s for s in (_build_screen(file_key, f, page) for f in frames) if s]

        if not screens:
            raise ScoutError("no screens found: the design has no visible top-level frames")
        truncated = len(screens) > MAX_SCREENS
        return ScoutResult(version=version, screens=screens[:MAX_SCREENS], truncated=truncated)
