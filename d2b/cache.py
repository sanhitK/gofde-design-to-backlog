"""Disk cache (R-13): Figma responses keyed by file version, drafts keyed by design content. No LLM.

Entries are plain JSON under `<root>/<namespace>/<key>.json`. Keys must be hex digests, so a key can
never point outside the cache. Corrupt or unreadable entries are misses, never errors. Nothing
secret is ever stored: the Figma token lives in the client, not in requests' payloads.
"""
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from d2b.figma import FigmaError, FigmaUnavailable

_NAMESPACE = re.compile(r"^[a-z]{1,20}$")
_KEY = re.compile(r"^[0-9a-f]{16,64}$")


def sha(*parts: Any) -> str:
    payload = parts[0] if len(parts) == 1 else list(parts)
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


class DiskCache:
    def __init__(self, root: str | Path):
        self.root = Path(root)

    def _path(self, namespace: str, key: str) -> Path:
        if not (isinstance(namespace, str) and _NAMESPACE.match(namespace)):
            raise ValueError("invalid cache namespace")
        if not (isinstance(key, str) and _KEY.match(key)):
            raise ValueError("invalid cache key: expected a lowercase hex digest")
        return self.root / namespace / f"{key}.json"

    def get(self, namespace: str, key: str) -> Any | None:
        path = self._path(namespace, key)
        try:
            return json.loads(path.read_text())
        except (OSError, ValueError):
            return None

    def put(self, namespace: str, key: str, value: Any) -> None:
        path = self._path(namespace, key)
        text = json.dumps(value)  # fails first, before anything touches the disk
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as f:
                f.write(text)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise


class CachingFigmaClient:
    """Wraps a FigmaClient (R-13, R-35).

    Normal: `get_file_info` always goes through (it carries the version); the heavy `get_nodes`
    response is reused while the version is unchanged; errors are never cached.
    Outage: if Figma is *unavailable* (FigmaUnavailable only; auth, not-found and bad-input errors always
    surface) the last cached copy is served and `stale` is set. `offline=True` never contacts Figma.
    """

    def __init__(self, inner, cache: DiskCache, *, offline: bool = False):
        self._inner, self._cache, self.offline = inner, cache, offline
        self._versions: dict[str, str] = {}
        self.hits = 0
        self.misses = 0
        self.stale = False
        self.stale_version: str | None = None

    # ---- FigmaClient protocol ----

    def get_file_info(self, file_key: str) -> dict:
        latest = sha("figma-info-latest", file_key)
        if self.offline:
            return self._serve_stale_info(file_key, latest,
                                          FigmaError("offline mode: no cached design for this file; run once online first"))
        try:
            info = self._inner.get_file_info(file_key)
        except FigmaUnavailable as exc:
            return self._serve_stale_info(file_key, latest, exc)
        self._versions[file_key] = str(info.get("version", ""))
        if self._valid_info(info):
            self._cache.put("figma", latest, info)
        return info

    def get_nodes(self, file_key: str, ids: list[str]) -> dict:
        latest = sha("figma-nodes-latest", file_key, sorted(ids))
        version = self._versions.get(file_key)
        if version:
            key = sha("figma", file_key, version, sorted(ids))
            hit = self._cache.get("figma", key)
            if self._valid_nodes(hit):
                self.hits += 1
                return hit
        elif self.offline:   # node-first scan (R-42): no file-info call happened, so serve the latest cached copy
            return self._serve_latest_nodes(latest, FigmaError(
                "offline mode: no cached design for this file; run once online first"))
        self.misses += 1
        try:
            result = self._inner.get_nodes(file_key, ids)
        except FigmaUnavailable as exc:
            return self._serve_latest_nodes(latest, exc)
        if not version and isinstance(result, dict) and result.get("version"):
            version = str(result["version"])                 # node-first: the response says which version this is
            self._versions[file_key] = version
        if version and self._valid_nodes(result):
            self._cache.put("figma", sha("figma", file_key, version, sorted(ids)), result)
            self._cache.put("figma", latest, {"version": version, "response": result})
        return result

    # ---- internals ----

    @staticmethod
    def _valid_info(info) -> bool:
        return isinstance(info, dict) and info.get("version") is not None and isinstance(info.get("pages"), list)

    @staticmethod
    def _valid_nodes(value) -> bool:
        return isinstance(value, dict) and isinstance(value.get("nodes"), dict)

    def _serve_latest_nodes(self, latest: str, original: Exception) -> dict:
        fallback = self._cache.get("figma", latest)
        if isinstance(fallback, dict) and self._valid_nodes(fallback.get("response")):
            self.stale, self.stale_version = True, str(fallback.get("version"))
            return fallback["response"]
        raise original

    def _serve_stale_info(self, file_key: str, latest: str, original: Exception) -> dict:
        info = self._cache.get("figma", latest)
        if not self._valid_info(info):
            raise original
        self.stale, self.stale_version = True, str(info["version"])
        self._versions[file_key] = self.stale_version
        return info
