"""Issue rendering (R-29): the only place LLM and Figma text becomes GitHub text. No LLM.

Everything untrusted goes through `sanitize_output`. The stable-ID marker is added last, after
truncation, so content can neither spoof nor cut it. Output is deterministic.
"""
import hashlib
import re
from dataclasses import dataclass

from d2b.guard import sanitize_output
from d2b.models import Epic, Screen, Story

LABELS = {"d2b": "5319e7", "type:epic": "3e4b9e", "type:story": "0e8a16"}
MARKER_RE = re.compile(r"<!-- d2b:id=([0-9a-f]{12}) -->")
TITLE_MAX = 120
BODY_MAX = 8000
_FIGMA_PREFIX = "https://www.figma.com/design/"


@dataclass(frozen=True)
class Rendered:
    title: str
    body: str
    labels: list
    stable_id: str


def normalize_title(title: str) -> str:
    return " ".join(str(title).lower().split())


def stable_id(file_key: str, kind: str, node_ids: list[str], title: str) -> str:
    raw = "\x1f".join([file_key, kind, ",".join(sorted(node_ids)), normalize_title(title)])
    return hashlib.sha256(raw.encode()).hexdigest()[:12]


def _title(text: str) -> str:
    return sanitize_output(text, TITLE_MAX) or "(untitled)"


def _screen_links(screen_ids: list[str], screens: dict[str, Screen]) -> list[str]:
    lines = []
    for sid in screen_ids:
        screen = screens.get(sid)
        if screen is None:
            continue
        name = re.sub(r"[\[\]]", "", sanitize_output(screen.name, 80)) or sid
        url = screen.frame_url
        if url.startswith(_FIGMA_PREFIX) and not re.search(r"[\s()]", url):
            lines.append(f"- [{name}]({url})")
        else:
            lines.append(f"- {name}")
    return lines


def _finish(content: str, sid: str) -> str:
    if len(content) > BODY_MAX:
        content = content[: BODY_MAX - 30].rstrip() + "\n\n_(truncated)_"
    return f"{content}\n\n<!-- d2b:id={sid} -->"


def render_story(story: Story, file_key: str, screens: dict[str, Screen]) -> Rendered:
    title = _title(story.title)
    sid = stable_id(file_key, "story", story.screen_ids, title)
    criteria = "\n".join(f"- [ ] {sanitize_output(c, 400)}" for c in story.acceptance_criteria)
    parts = [
        f"**As a** {sanitize_output(story.as_a, 300)}\n"
        f"**I want** {sanitize_output(story.i_want, 300)}\n"
        f"**So that** {sanitize_output(story.so_that, 300)}",
        f"### Acceptance criteria\n{criteria}",
    ]
    links = _screen_links(story.screen_ids, screens)
    if links:
        parts.append("### Design\n" + "\n".join(links))
    return Rendered(title, _finish("\n\n".join(parts), sid), ["d2b", "type:story"], sid)


def render_epic(epic: Epic, file_key: str, screens: dict[str, Screen]) -> Rendered:
    title = _title(epic.title)
    node_ids = sorted({sid for story in epic.stories for sid in story.screen_ids})
    sid = stable_id(file_key, "epic", node_ids, title)
    parts = [sanitize_output(epic.summary, 500)]
    links = _screen_links(node_ids, screens)
    if links:
        parts.append("### Screens\n" + "\n".join(links))
    parts.append("Stories are linked below as sub-issues.")
    return Rendered(title, _finish("\n\n".join(parts), sid), ["d2b", "type:epic"], sid)
