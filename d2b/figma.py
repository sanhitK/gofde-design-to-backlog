"""Real Figma REST client (R-26). Implements the Scout's FigmaClient protocol. No LLM."""
import json
import re
import urllib.error
import urllib.request
from typing import Callable

from d2b.http import (MAX_BYTES, OPENER as _opener, HttpError, NoRedirect, Response, RetryPolicy,  # noqa: F401
                      TransportError, send_with_retry)

BASE_URL = "https://api.figma.com"
TIMEOUT_SECONDS = 30.0
_FILE_KEY = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
_NODE_ID = re.compile(r"^[A-Za-z0-9:;_-]{1,64}$")


class FigmaError(Exception):
    """Figma call failed; the message says what to do. Never contains the token."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class FigmaUnavailable(FigmaError):
    """Figma could not be reached or is throttling us (rate limit, 5xx, network) after retries.
    Transient: the cache may serve its last copy. Auth, not-found and bad-input errors are never this type."""


def urllib_transport(url: str, headers: dict, timeout: float) -> Response:
    request = urllib.request.Request(url, headers=headers)
    try:
        with _opener.open(request, timeout=timeout) as r:
            return Response(r.status, dict(r.headers), r.read(MAX_BYTES + 1))
    except urllib.error.HTTPError as e:
        return Response(e.code, dict(e.headers), e.read(MAX_BYTES + 1))
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise TransportError(type(e).__name__) from None


class HttpFigmaClient:
    def __init__(self, token: str | None, *, transport: Callable = urllib_transport, policy: RetryPolicy = RetryPolicy(),
                 sleep: Callable | None = None, rng: Callable | None = None, max_bytes: int = MAX_BYTES):
        if not isinstance(token, str) or not token.strip():
            raise ValueError("a Figma token is required")
        self._token = token.strip()
        self._transport = transport
        self._policy = policy
        self._extra = {k: v for k, v in (("sleep", sleep), ("rng", rng)) if v is not None}
        self._max_bytes = max_bytes

    def __repr__(self) -> str:
        return "HttpFigmaClient(token=<hidden>)"

    # ---- FigmaClient protocol ----

    def get_file_info(self, file_key: str) -> dict:
        body = self._get(f"/v1/files/{self._key(file_key)}?depth=1", "file info")
        document, version = body.get("document"), body.get("version")
        children = document.get("children") if isinstance(document, dict) else None
        if not isinstance(children, list) or version is None:
            raise FigmaError("unexpected response shape from Figma (file info)")
        pages = [{"id": c["id"], "name": str(c.get("name", ""))}
                 for c in children if isinstance(c, dict) and c.get("type") == "CANVAS" and isinstance(c.get("id"), str)]
        return {"version": str(version), "pages": pages}

    def get_nodes(self, file_key: str, ids: list[str]) -> dict:
        if not ids or not all(isinstance(i, str) and _NODE_ID.match(i) for i in ids):
            raise FigmaError("invalid node id: use ids like '2:2'")
        body = self._get(f"/v1/files/{self._key(file_key)}/nodes?ids={','.join(ids)}", "nodes")
        if not isinstance(body.get("nodes"), dict):
            raise FigmaError("unexpected response shape from Figma (nodes)")
        return body

    # ---- internals ----

    @staticmethod
    def _key(file_key: str) -> str:
        if not isinstance(file_key, str) or not _FILE_KEY.match(file_key):
            raise FigmaError("invalid file key: copy it from the Figma URL (figma.com/design/<key>/...)")
        return file_key

    def _get(self, path: str, what: str) -> dict:
        url = BASE_URL + path
        headers = {"X-Figma-Token": self._token}
        try:
            response = send_with_retry(lambda: self._transport(url, headers, TIMEOUT_SECONDS), self._policy, **self._extra)
        except HttpError as e:
            if e.status == 429:
                raise FigmaUnavailable(f"Figma rate limit ({what}): {e}", 429) from None
            raise FigmaUnavailable(f"Figma request failed ({what}): {e}", e.status) from None
        return self._parse(response)

    def _parse(self, response: Response) -> dict:
        status = response.status
        if len(response.body) > self._max_bytes:
            raise FigmaError("Figma response too large", status)
        if 200 <= status < 300:
            try:
                data = json.loads(response.body)
            except ValueError:
                raise FigmaError("unexpected non-JSON response from Figma", status) from None
            if not isinstance(data, dict):
                raise FigmaError("unexpected response shape from Figma", status)
            return data
        if status == 400 and b"File type not supported" in response.body:
            raise FigmaError("Figma file type not supported: this is not a Design file (Make and FigJam files "
                             "are unsupported); open a Design file and use its URL", status)
        if status in (401, 403) and b"expired" in response.body.lower():
            raise FigmaError(f"Figma token has expired (HTTP {status}): create a new personal access token in Figma "
                             "and update figma_pat in .env", status)
        if status in (401, 403):
            raise FigmaError(f"Figma rejected the token or file access (HTTP {status}): check the token's scopes "
                             "and that you can open the file", status)
        if status == 404:
            raise FigmaError("Figma file or node not found (HTTP 404): check the file key and node id", status)
        raise FigmaError(f"Figma returned HTTP {status}", status)
