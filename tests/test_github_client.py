"""HttpGitHubClient (R-27) with a fake transport. Written before the implementation."""
import json

import pytest

from d2b.github import GitHubError, HttpGitHubClient
from d2b.http import Response, TransportError

TOKEN = "github_pat_SUPER_SECRET_123"
NOW = 1_000_000


def J(status, payload, headers=None):
    return Response(status, headers or {}, json.dumps(payload).encode())


class Transport:
    def __init__(self, *responses):
        self.responses, self.requests = list(responses), []

    def __call__(self, method, url, headers, body, timeout):
        self.requests.append((method, url, dict(headers), body, timeout))
        item = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(item, Exception):
            raise item
        return item


def make(*responses, owner="octo", repo="my-repo", **kw):
    t = Transport(*responses)
    sleeps = []
    c = HttpGitHubClient(TOKEN, owner, repo, transport=t, sleep=sleeps.append, rng=lambda: 1.0, now=lambda: NOW, **kw)
    return c, t, sleeps


def issue(n, labels=("d2b",), body="b", pr=False):
    d = {"number": n, "id": 1000 + n, "state": "open", "title": f"t{n}", "body": body,
         "labels": [{"name": x} for x in labels]}
    if pr:
        d["pull_request"] = {}
    return d


# ---- reads ----

def test_R_27_list_issues_request_shape_and_mapping():
    c, t, _ = make(J(200, [issue(1, ("d2b", "type:epic")), issue(2, body=None)]))
    out = c.list_issues("d2b")
    assert out[0] == {"number": 1, "id": 1001, "state": "open", "title": "t1", "body": "b", "labels": ["d2b", "type:epic"]}
    assert out[1]["body"] == ""
    method, url, headers, body, _ = t.requests[0]
    assert (method, body) == ("GET", None)
    assert url == "https://api.github.com/repos/octo/my-repo/issues?labels=d2b&state=all&per_page=100&page=1"
    assert headers["Authorization"] == f"Bearer {TOKEN}" and "User-Agent" in headers
    assert headers["Accept"] == "application/vnd.github+json" and TOKEN not in url


def test_R_27_pull_requests_are_ignored():
    c, _, _ = make(J(200, [issue(1), issue(2, pr=True), issue(3)]))
    assert [i["number"] for i in c.list_issues("d2b")] == [1, 3]


def test_R_27_pagination_follows_full_pages_and_stops_on_a_short_one():
    c, t, _ = make(J(200, [issue(i) for i in range(100)]), J(200, [issue(200)]))
    assert len(c.list_issues("d2b")) == 101 and len(t.requests) == 2 and "page=2" in t.requests[1][1]


def test_R_27_pagination_is_capped():
    c, t, _ = make(J(200, [issue(i) for i in range(100)]))
    c.list_issues("d2b")
    assert len(t.requests) == 10


def test_R_27_label_cannot_inject_query_parameters():
    c, t, _ = make(J(200, []))
    c.list_issues("d2b&state=closed#x")
    assert t.requests[0][1].count("state=") == 1 and "%26" in t.requests[0][1]


def test_R_27_sub_issue_numbers():
    c, t, _ = make(J(200, [{"number": 5}, {"number": 9}]))
    assert c.list_sub_issue_numbers(3) == {5, 9}
    assert t.requests[0][1] == "https://api.github.com/repos/octo/my-repo/issues/3/sub_issues?per_page=100"


# ---- writes ----

def test_R_27_create_issue_request_and_result():
    c, t, _ = make(J(201, {"number": 7, "id": 4242, "html_url": "x"}))
    assert c.create_issue("T", "B", ["d2b"]) == {"number": 7, "id": 4242}
    method, url, headers, body, _ = t.requests[0]
    assert (method, url) == ("POST", "https://api.github.com/repos/octo/my-repo/issues")
    assert json.loads(body) == {"title": "T", "body": "B", "labels": ["d2b"]} and headers["Content-Type"] == "application/json"


@pytest.mark.parametrize("payload", [{}, {"number": "7", "id": 1}, {"number": 7}, [1]])
def test_R_27_create_issue_with_unexpected_response_raises(payload):
    c, _, _ = make(J(201, payload))
    with pytest.raises(GitHubError, match="unexpected"):
        c.create_issue("T", "B", [])


def test_R_27_add_sub_issue_request():
    c, t, _ = make(J(201, {}))
    c.add_sub_issue(3, 4242)
    method, url, _, body, _ = t.requests[0]
    assert (method, url) == ("POST", "https://api.github.com/repos/octo/my-repo/issues/3/sub_issues")
    assert json.loads(body) == {"sub_issue_id": 4242}


@pytest.mark.parametrize("parent,child", [(0, 1), (-1, 1), (1, 0), (True, 1), ("3", 1), (1, "9"), (1.5, 1)])
def test_R_27_bad_issue_numbers_are_rejected_before_any_request(parent, child):
    c, t, _ = make(J(201, {}))
    with pytest.raises(GitHubError, match="invalid"):
        c.add_sub_issue(parent, child)
    assert t.requests == []


def test_R_27_linking_an_already_linked_issue_is_success():
    c, _, _ = make(J(422, {"message": "Validation Failed", "errors": [{"message": "Issue may not contain duplicate sub-issues"}]}))
    c.add_sub_issue(3, 4242)  # idempotent


def test_R_27_other_422_on_link_raises():
    c, _, _ = make(J(422, {"message": "Validation Failed", "errors": [{"message": "cannot add parent to itself"}]}))
    with pytest.raises(GitHubError, match="422"):
        c.add_sub_issue(3, 4242)


def test_R_27_ensure_labels_creates_each_and_tolerates_existing():
    c, t, _ = make(J(201, {}), J(422, {"message": "Validation Failed", "errors": [{"code": "already_exists"}]}), J(201, {}))
    c.ensure_labels({"d2b": "5319e7", "type:epic": "3e4b9e", "type:story": "0e8a16"})
    assert len(t.requests) == 3 and json.loads(t.requests[0][3]) == {"name": "d2b", "color": "5319e7"}


def test_R_27_ensure_labels_other_failures_raise():
    c, _, _ = make(J(403, {"message": "Resource not accessible by personal access token"}))
    with pytest.raises(GitHubError):
        c.ensure_labels({"d2b": "5319e7"})


def test_R_27_get_login():
    c, t, _ = make(J(200, {"login": "octo", "id": 5}))
    assert c.get_login() == "octo" and t.requests[0][1] == "https://api.github.com/user"


# ---- validation ----

@pytest.mark.parametrize("owner,repo", [("", "r"), ("../x", "r"), ("a/b", "r"), ("o" * 60, "r"), ("o", ""), ("o", "."), ("o", ".."),
                                         ("o", "a/b"), ("o", "r?x=1"), ("o", "x" * 200), ("-bad", "r"), ("o", "r r")])
def test_R_27_bad_owner_or_repo_rejected_at_construction(owner, repo):
    with pytest.raises(GitHubError, match="invalid"):
        HttpGitHubClient(TOKEN, owner, repo, transport=Transport(J(200, [])))


@pytest.mark.parametrize("token", ["", "  ", None])
def test_R_27_missing_token_rejected(token):
    with pytest.raises(ValueError):
        HttpGitHubClient(token, "o", "r", transport=Transport(J(200, [])))


# ---- error mapping ----

@pytest.mark.parametrize("status,hint", [(401, "token"), (403, "permission"), (404, "not found"), (410, "disabled")])
def test_R_27_statuses_map_to_actionable_errors(status, hint):
    c, t, sleeps = make(J(status, {"message": "x"}))
    with pytest.raises(GitHubError, match=hint) as exc:
        c.list_issues("d2b")
    assert exc.value.status == status and len(t.requests) == 1 and sleeps == []


def test_R_27_422_includes_githubs_short_message():
    c, _, _ = make(J(422, {"message": "Validation Failed: title is too long"}))
    with pytest.raises(GitHubError, match="title is too long"):
        c.create_issue("T", "B", [])


def test_R_27_redirects_are_errors_not_followed():
    c, t, _ = make(Response(302, {"Location": "https://evil.example"}, b""))
    with pytest.raises(GitHubError):
        c.list_issues("d2b")
    assert len(t.requests) == 1


@pytest.mark.parametrize("body", [b"nope", b"null", b"5"])
def test_R_27_malformed_json_raises(body):
    c, _, _ = make(Response(200, {}, body))
    with pytest.raises(GitHubError, match="unexpected"):
        c.list_issues("d2b")


def test_R_27_oversized_response_rejected():
    c, _, _ = make(Response(200, {}, b"x" * 500), max_bytes=100)
    with pytest.raises(GitHubError, match="too large"):
        c.list_issues("d2b")


# ---- rate limits ----

def test_R_27_primary_rate_limit_waits_until_reset_then_succeeds():
    limited = J(403, {"message": "API rate limit exceeded"}, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(NOW + 10)})
    c, t, sleeps = make(limited, J(200, []))
    assert c.list_issues("d2b") == [] and len(t.requests) == 2 and sleeps == [11.0]


def test_R_27_secondary_rate_limit_honors_retry_after():
    c, _, sleeps = make(J(403, {"message": "You have exceeded a secondary rate limit"}, {"retry-after": "3"}), J(200, []))
    c.list_issues("d2b")
    assert sleeps == [3.0]


def test_R_27_429_is_retried():
    c, _, sleeps = make(J(429, {}), J(200, []))
    c.list_issues("d2b")
    assert len(sleeps) == 1


def test_R_27_rate_limit_far_in_the_future_fails_fast():
    limited = J(403, {"message": "API rate limit exceeded"}, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(NOW + 3000)})
    c, t, sleeps = make(limited)
    with pytest.raises(GitHubError, match="rate limit") as exc:
        c.list_issues("d2b")
    assert exc.value.status == 429 and len(t.requests) == 1 and sleeps == []


def test_R_27_permission_403_is_not_mistaken_for_a_rate_limit():
    c, t, sleeps = make(J(403, {"message": "Resource not accessible by personal access token"}, {"x-ratelimit-remaining": "4999"}))
    with pytest.raises(GitHubError, match="permission"):
        c.list_issues("d2b")
    assert len(t.requests) == 1 and sleeps == []


# ---- writes are not blindly retried ----

@pytest.mark.parametrize("failure", [Response(502, {}, b"bad gateway"), Response(503, {}, b""), TransportError("reset")])
def test_R_27_write_failures_that_may_have_succeeded_are_not_retried(failure):
    c, t, _ = make(failure, J(201, {"number": 1, "id": 2}))
    with pytest.raises(GitHubError, match="rerun") as exc:
        c.create_issue("T", "B", [])
    assert len(t.requests) == 1 and "retry" not in str(exc.value).lower().replace("rerun", "")


def test_R_27_write_rejected_by_rate_limit_is_retried_because_it_was_not_processed():
    c, t, sleeps = make(J(403, {"message": "secondary rate limit"}, {"retry-after": "2"}), J(201, {"number": 1, "id": 2}))
    assert c.create_issue("T", "B", []) == {"number": 1, "id": 2} and len(t.requests) == 2 and sleeps == [2.0]


def test_R_27_reads_are_retried_on_server_errors():
    c, t, sleeps = make(Response(502, {}, b""), J(200, []))
    assert c.list_issues("d2b") == [] and len(t.requests) == 2 and len(sleeps) == 1


# ---- secrecy ----

def test_R_27_token_never_appears_in_repr_or_errors():
    scenarios = [J(422, {"message": f"echo {TOKEN}"}), J(401, {}), J(403, {"message": TOKEN}), J(404, {}), J(500, {"message": TOKEN}),
                 Response(200, {}, TOKEN.encode()), TransportError(TOKEN), J(429, {})]
    for response in scenarios:
        c, _, _ = make(response)
        assert TOKEN not in repr(c) and TOKEN not in str(c)
        with pytest.raises(GitHubError) as exc:
            c.list_issues("d2b")
        assert TOKEN not in str(exc.value) and TOKEN not in repr(exc.value)


def test_R_27_resolve_login_returns_the_tokens_owner():
    from d2b.github import resolve_login
    t = Transport(J(200, {"login": "octo", "id": 5}))
    assert resolve_login(TOKEN, transport=t, sleep=lambda _: None) == "octo"
    assert t.requests[0][1] == "https://api.github.com/user" and t.requests[0][2]["Authorization"] == f"Bearer {TOKEN}"


# ---- direct fetch (read-after-write consistent) ----

def test_R_27_get_issue_request_and_mapping():
    c, t, _ = make(J(200, issue(7, ("d2b", "type:story"))))
    got = c.get_issue(7)
    assert got == {"number": 7, "id": 1007, "state": "open", "title": "t7", "body": "b", "labels": ["d2b", "type:story"]}
    assert t.requests[0][0] == "GET" and t.requests[0][1] == "https://api.github.com/repos/octo/my-repo/issues/7"


def test_R_27_get_issue_returns_none_for_a_missing_issue():
    c, _, _ = make(J(404, {"message": "Not Found"}))
    assert c.get_issue(7) is None


def test_R_27_get_issue_returns_none_for_a_pull_request():
    c, _, _ = make(J(200, issue(7, pr=True)))
    assert c.get_issue(7) is None


@pytest.mark.parametrize("n", [0, -1, True, "7", 1.5])
def test_R_27_get_issue_rejects_bad_numbers_before_any_request(n):
    c, t, _ = make(J(200, issue(1)))
    with pytest.raises(GitHubError, match="invalid"):
        c.get_issue(n)
    assert t.requests == []


def test_R_27_get_issue_other_errors_still_raise():
    c, _, _ = make(J(403, {"message": "Resource not accessible by personal access token"}))
    with pytest.raises(GitHubError, match="permission"):
        c.get_issue(7)


def test_R_27_get_issue_with_an_unexpected_shape_raises():
    c, _, _ = make(J(200, ["not", "an", "issue"]))
    with pytest.raises(GitHubError, match="unexpected"):
        c.get_issue(7)
