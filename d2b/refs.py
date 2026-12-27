"""Figma reference parsing (R-33): a raw file key or a design URL, strictly validated."""
import re
from urllib.parse import parse_qs, urlparse

_KEY = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
_HOSTS = {"www.figma.com", "figma.com"}
_UNSUPPORTED = {
    "make": "Figma Make files are not supported: open a Design file and use its URL",
    "board": "FigJam boards are not supported: open a Design file and use its URL",
    "slides": "Figma Slides files are not supported: open a Design file and use its URL",
}


class RefError(ValueError):
    """The reference is not a usable Figma design file. The message says what to do."""


def _node(value: str) -> str:
    if re.fullmatch(r"\d+-\d+", value):
        return value.replace("-", ":")
    if re.fullmatch(r"\d+:\d+", value):
        return value
    raise RefError("invalid node-id in the URL (expected something like node-id=2-2)")


def parse_figma_ref(text: object) -> tuple[str, str | None]:
    if not isinstance(text, str):
        raise RefError("expected a Figma file key or URL")
    text = text.strip()
    if _KEY.match(text):
        return text, None
    try:
        url = urlparse(text)
        port = url.port
    except ValueError:
        raise RefError("not a valid Figma URL") from None
    if url.scheme != "https" or url.hostname not in _HOSTS or url.username or url.password or port not in (None, 443):
        raise RefError("not a Figma design URL: expected https://www.figma.com/design/<file-key>/...")
    segments = [s for s in url.path.split("/") if s]
    if segments and segments[0] in _UNSUPPORTED:
        raise RefError(_UNSUPPORTED[segments[0]])
    if len(segments) < 2 or segments[0] not in ("design", "file"):
        raise RefError("not a Figma design URL: expected https://www.figma.com/design/<file-key>/...")
    key = segments[3] if len(segments) > 3 and segments[2] == "branch" else segments[1]
    if not _KEY.match(key):
        raise RefError("the file key in the URL is not valid")
    node = parse_qs(url.query).get("node-id")
    return key, (_node(node[0]) if node else None)
