"""Local ledger of issues this tool created: stable id -> issue number (R-12, R-28). No LLM.

GitHub's list endpoint is eventually consistent (an issue created seconds earlier can be missing),
but fetching an issue by number is read-after-write consistent. The Planner uses this ledger to
fetch recently created issues directly instead of trusting a lagging list. It holds ids and numbers
only (no secrets) and lives in the cache directory, one file per repo and Figma file.
"""
import re

from d2b.cache import DiskCache, sha

_ID = re.compile(r"^[0-9a-f]{12}$")


def _valid(stable_id: object, number: object) -> bool:
    return (isinstance(stable_id, str) and bool(_ID.match(stable_id))
            and isinstance(number, int) and not isinstance(number, bool) and number > 0)


class Ledger:
    MAX_ENTRIES = 500

    def __init__(self, cache: DiskCache | None, repo_id: str, file_key: str):
        self._cache = cache
        self._key = sha("ledger", repo_id, file_key)

    def entries(self) -> dict[str, int]:
        if self._cache is None:
            return {}
        data = self._cache.get("ledger", self._key)
        raw = data.get("entries") if isinstance(data, dict) else None
        if not isinstance(raw, dict):
            return {}
        return {k: v for k, v in raw.items() if _valid(k, v)}

    def record(self, stable_id: str, number: int) -> None:
        if not _valid(stable_id, number):
            raise ValueError("invalid ledger entry")
        if self._cache is None:
            return
        entries = self.entries()
        entries.pop(stable_id, None)          # re-insert at the end so the newest survive the cap
        entries[stable_id] = number
        while len(entries) > self.MAX_ENTRIES:
            entries.pop(next(iter(entries)))
        self._cache.put("ledger", self._key, {"entries": entries})
