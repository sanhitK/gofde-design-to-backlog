"""GitHub REST client (R-27). Issues, labels and sub-issues only. No LLM.

Reads retry normally. Writes are NOT blindly retried: only rate-limit rejections (which GitHub did
not process) are retried; a 5xx or network error on a write may have created the issue, so it fails
and the rerun resumes through the Planner's dedupe instead of risking a duplicate.
"""
import json
import re
import time
import urllib.parse
from typing import Any, Callable

from d2b.http import (MAX_BYTES, HttpError, Response, RetryPolicy, send_with_retry,
                      urllib_request_transport)

BASE_URL = "https://api.github.com"
TIMEOUT_SECONDS = 30.0
PER_PAGE = 100
MAX_PAGES = 10
_OWNER = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
_REPO = re.compile(r"^(?!\.{1,2}$)[A-Za-z0-9._-]{1,100}$")
_WRITE_POLICY = RetryPolicy(retry_statuses=frozenset({429}), retry_network=False)


class GitHubError(Exception):
    """GitHub call failed; the message says what to do. Never contains the token."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _number(value: Any, what: str) -> int:
    if not _is_int(value) or value <= 0:
        raise GitHubError(f"invalid {what}: expected a positive integer")
    return value


class HttpGitHubClient:
    def __init__(self, token: str | None, owner: str, repo: str, *, transport: Callable = urllib_request_transport,
                 read_policy: RetryPolicy = RetryPolicy(), write_policy: RetryPolicy = _WRITE_POLICY,
                 sleep: Callable | None = None, rng: Callable | None = None, now: Callable[[], float] = time.time,
                 max_bytes: int = MAX_BYTES):
        if not isinstance(token, str) or not token.strip():
            raise ValueError("a GitHub token is required")
        if not (isinstance(owner, str) and _OWNER.match(owner) and isinstance(repo, str) and _REPO.match(repo)):
            raise GitHubError("invalid owner or repo name")
        self._token, self._owner, self._repo = token.strip(), owner, repo
        self._transport, self._now, self._max_bytes = transport, now, max_bytes
        self._read_policy, self._write_policy = read_policy, write_policy
        self._extra = {k: v for k, v in (("sleep", sleep), ("rng", rng)) if v is not None}

    def __repr__(self) -> str:
        return f"HttpGitHubClient({self._owner}/{self._repo}, token=<hidden>)"

    # ---- GitHubClient protocol ----

    def get_login(self) -> str:
        data = self._data(self._request("GET", "/user"))
        if not isinstance(data, dict) or not isinstance(data.get("login"), str):
            raise GitHubError("unexpected response shape from GitHub (user)")
        return data["login"]

    def list_issues(self, label: str) -> list[dict]:
        out: list[dict] = []
        for page in range(1, MAX_PAGES + 1):
            path = (f"{self._base()}/issues?labels={urllib.parse.quote(str(label), safe='')}"
                    f"&state=all&per_page={PER_PAGE}&page={page}")
            data = self._data(self._request("GET", path))
            if not isinstance(data, list):
                raise GitHubError("unexpected response shape from GitHub (issues)")
            for item in data:
                compact = self._compact(item)
                if compact:
                    out.append(compact)
            if len(data) < PER_PAGE:
                break
        return out

    def get_issue(self, number: int) -> dict | None:
        """Direct fetch by number: unlike the list endpoint it is read-after-write consistent."""
        n = _number(number, "issue number")
        response = self._request("GET", f"{self._base()}/issues/{n}")
        if response.status == 404:
            return None
        data = self._data(response)
        if not isinstance(data, dict):
            raise GitHubError("unexpected response shape from GitHub (issue)")
        return self._compact(data)

    @staticmethod
    def _compact(item: Any) -> dict | None:
        if not isinstance(item, dict) or "pull_request" in item:
            return None
        if not (_is_int(item.get("number")) and _is_int(item.get("id"))):
            return None
        labels = [(x.get("name") if isinstance(x, dict) else x) for x in item.get("labels") or []]
        return {"number": item["number"], "id": item["id"], "state": str(item.get("state", "")),
                "title": str(item.get("title", "")), "body": item.get("body") or "",
                "labels": [x for x in labels if isinstance(x, str)]}

    def list_sub_issue_numbers(self, number: int) -> set[int]:
        n = _number(number, "issue number")
        data = self._data(self._request("GET", f"{self._base()}/issues/{n}/sub_issues?per_page={PER_PAGE}"))
        if not isinstance(data, list):
            raise GitHubError("unexpected response shape from GitHub (sub-issues)")
        return {i["number"] for i in data if isinstance(i, dict) and _is_int(i.get("number"))}

    def ensure_labels(self, labels: dict[str, str]) -> None:
        for name, color in labels.items():
            response = self._request("POST", f"{self._base()}/labels", {"name": name, "color": color}, write=True)
            if response.status == 422 and self._error_codes(response) & {"already_exists"}:
                continue
            self._data(response, write=True)

    def create_issue(self, title: str, body: str, labels: list[str]) -> dict:
        response = self._request("POST", f"{self._base()}/issues", {"title": title, "body": body, "labels": labels}, write=True)
        data = self._data(response, write=True)
        if not (isinstance(data, dict) and _is_int(data.get("number")) and _is_int(data.get("id"))):
            raise GitHubError("unexpected response shape from GitHub (created issue)")
        return {"number": data["number"], "id": data["id"]}

    def add_sub_issue(self, parent_number: int, child_id: int) -> None:
        parent = _number(parent_number, "issue number")
        child = _number(child_id, "issue id")
        response = self._request("POST", f"{self._base()}/issues/{parent}/sub_issues", {"sub_issue_id": child}, write=True)
        if response.status == 422 and self._messages(response) & {"duplicate", "already"}:
            return  # already linked: idempotent success
        self._data(response, write=True)

    # ---- internals ----

    def _base(self) -> str:
        return f"/repos/{self._owner}/{self._repo}"

    def _scrub(self, text: str) -> str:
        return text.replace(self._token, "<hidden>")

    def _request(self, method: str, path: str, payload: Any = None, *, write: bool = False) -> Response:
        url = BASE_URL + path
        headers = {"Authorization": f"Bearer {self._token}", "Accept": "application/vnd.github+json",
                   "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "d2b-design-to-backlog"}
        body = None
        if payload is not None:
            body = json.dumps(payload).encode()
            headers["Content-Type"] = "application/json"
        policy = self._write_policy if write else self._read_policy
        try:
            return send_with_retry(lambda: self._once(method, url, headers, body), policy, **self._extra)
        except HttpError as e:
            if e.status == 429:
                raise GitHubError(self._scrub(f"GitHub rate limit: {e}"), 429) from None
            hint = "; rerun to resume" if write else ""
            raise GitHubError(self._scrub(f"GitHub request failed: {e}{hint}"), e.status) from None

    def _once(self, method: str, url: str, headers: dict, body: bytes | None) -> Response:
        response = self._transport(method, url, headers, body, TIMEOUT_SECONDS)
        h = {str(k).lower(): v for k, v in response.headers.items()}
        if response.status in (403, 429) and self._is_rate_limit(response, h):
            new = dict(response.headers)
            if "retry-after" not in h and "x-ratelimit-reset" in h:
                try:
                    new["Retry-After"] = str(max(0, int(h["x-ratelimit-reset"]) - int(self._now())) + 1)
                except (TypeError, ValueError):
                    pass
            return Response(429, new, response.body)
        return response

    @staticmethod
    def _is_rate_limit(response: Response, h: dict) -> bool:
        if response.status == 429:
            return True
        return "retry-after" in h or h.get("x-ratelimit-remaining") == "0" or b"rate limit" in response.body.lower()

    def _json(self, response: Response) -> Any:
        try:
            return json.loads(response.body or b"null")
        except ValueError:
            return _BAD

    def _messages(self, response: Response) -> set[str]:
        data = self._json(response)
        found: set[str] = set()
        if isinstance(data, dict):
            texts = [str(data.get("message", ""))] + [str(e.get("message", "")) for e in data.get("errors") or [] if isinstance(e, dict)]
            for text in texts:
                found |= {w for w in ("duplicate", "already") if w in text.lower()}
        return found

    def _error_codes(self, response: Response) -> set[str]:
        data = self._json(response)
        if not isinstance(data, dict):
            return set()
        return {str(e.get("code")) for e in data.get("errors") or [] if isinstance(e, dict)}

    def _data(self, response: Response, *, write: bool = False) -> Any:
        status = response.status
        if len(response.body) > self._max_bytes:
            raise GitHubError("GitHub response too large", status)
        if 200 <= status < 300:
            data = self._json(response)
            if data is _BAD:
                raise GitHubError("unexpected non-JSON response from GitHub", status)
            return data
        if status == 401:
            raise GitHubError("GitHub rejected the token (HTTP 401): check github_pat", status)
        if status == 403:
            raise GitHubError("GitHub denied access (HTTP 403): the token lacks permission for this repository "
                              "(needs Issues read/write)", status)
        if status == 404:
            raise GitHubError("GitHub repository or resource not found (HTTP 404): check repo_name and token access", status)
        if status == 410:
            raise GitHubError("Issues are disabled for this repository (HTTP 410)", status)
        if status == 422:
            data = self._json(response)
            message = str(data.get("message", "")) if isinstance(data, dict) else ""
            raise GitHubError(self._scrub(f"GitHub rejected the request (HTTP 422): {message[:150]}"), status)
        if 300 <= status < 400:
            raise GitHubError(f"GitHub redirected the request (HTTP {status}); redirects are not followed", status)
        if write and status >= 500:
            raise GitHubError(f"GitHub returned HTTP {status} on a write; the outcome is unknown, rerun to resume", status)
        raise GitHubError(f"GitHub returned HTTP {status}", status)



def resolve_login(token: str, **kwargs) -> str:
    """The GitHub login the token belongs to; the repo owner is derived from it."""
    return HttpGitHubClient(token, "me", "me", **kwargs).get_login()


_BAD = object()
