"""HttpFigmaClient (R-26) with a fake transport; plus Scout integration. Written before the implementation."""
import json

import pytest

from d2b.figma import FigmaError, HttpFigmaClient, NoRedirect
from d2b.http import Response, TransportError
from d2b.scout import Scout
from tests.fakes import load_fixture

TOKEN = "figd_SUPER_SECRET_TOKEN_123"
KEY = "zfkISUpUXWJ0c0BGwW6owZ"


def J(status, payload, headers=None):
    return Response(status, headers or {}, json.dumps(payload).encode())


class Transport:
    def __init__(self, *responses):
        self.responses, self.requests = list(responses), []

    def __call__(self, url, headers, timeout):
        self.requests.append((url, dict(headers), timeout))
        item = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(item, Exception):
            raise item
        return item


def client(*responses, **kw):
    t = Transport(*responses)
    sleeps = []
    c = HttpFigmaClient(TOKEN, transport=t, sleep=sleeps.append, rng=lambda: 1.0, **kw)
    return c, t, sleeps


INFO = {"version": "123", "document": {"children": [
    {"id": "2:2", "name": "Page 2", "type": "CANVAS"}, {"id": "9:9", "name": "stray", "type": "FRAME"}]}}


# ---- requests ----

def test_R_26_file_info_request_shape_and_parsing():
    c, t, _ = client(J(200, INFO))
    assert c.get_file_info(KEY) == {"version": "123", "pages": [{"id": "2:2", "name": "Page 2"}]}
    url, headers, timeout = t.requests[0]
    assert url == f"https://api.figma.com/v1/files/{KEY}?depth=1"
    assert headers == {"X-Figma-Token": TOKEN} and timeout > 0


def test_R_26_token_is_never_in_the_url():
    c, t, _ = client(J(200, INFO))
    c.get_file_info(KEY)
    assert TOKEN not in t.requests[0][0]


def test_R_26_nodes_request_shape():
    payload = {"nodes": {"2:2": {"document": {"id": "2:2"}}}}
    c, t, _ = client(J(200, payload))
    assert c.get_nodes(KEY, ["2:2", "3:4"]) == payload
    assert t.requests[0][0] == f"https://api.figma.com/v1/files/{KEY}/nodes?ids=2:2,3:4"


@pytest.mark.parametrize("bad_key", ["", "../me", "a b", "key?x=1", "key/../../v1/me", "x" * 100, "k\x00ey", "ключ"])
def test_R_26_bad_file_keys_are_rejected_before_any_request(bad_key):
    c, t, _ = client(J(200, INFO))
    with pytest.raises(FigmaError, match="file key"):
        c.get_file_info(bad_key)
    assert t.requests == []


@pytest.mark.parametrize("bad_ids", [[], [""], ["1:1&depth=9"], ["../x"], ["1:1", "a b"], ["1:1#frag"], ["x" * 200]])
def test_R_26_bad_node_ids_are_rejected_before_any_request(bad_ids):
    c, t, _ = client(J(200, {"nodes": {}}))
    with pytest.raises(FigmaError, match="node id"):
        c.get_nodes(KEY, bad_ids)
    assert t.requests == []


# ---- error mapping ----

def test_R_26_unsupported_file_type_explains_design_file():
    c, _, _ = client(J(400, {"status": 400, "err": "File type not supported by this endpoint"}))
    with pytest.raises(FigmaError, match="Design file") as exc:
        c.get_file_info(KEY)
    assert exc.value.status == 400


@pytest.mark.parametrize("status,hint", [(401, "token"), (403, "token"), (404, "not found")])
def test_R_26_auth_and_missing_errors_are_actionable(status, hint):
    c, t, sleeps = client(J(status, {"err": "nope"}))
    with pytest.raises(FigmaError, match=hint) as exc:
        c.get_file_info(KEY)
    assert exc.value.status == status and len(t.requests) == 1 and sleeps == []


def test_R_26_rate_limit_is_retried_then_succeeds():
    c, t, sleeps = client(J(429, {}, {"Retry-After": "2"}), J(200, INFO))
    assert c.get_file_info(KEY)["version"] == "123"
    assert len(t.requests) == 2 and sleeps == [2.0]


def test_R_26_rate_limit_after_retries_is_reported():
    c, t, _ = client(J(429, {}))
    with pytest.raises(FigmaError, match="rate limit") as exc:
        c.get_file_info(KEY)
    assert exc.value.status == 429 and len(t.requests) == 4


def test_R_26_long_retry_after_fails_fast_with_rate_limit_message():
    c, t, sleeps = client(J(429, {}, {"Retry-After": "3600"}))
    with pytest.raises(FigmaError, match="rate limit"):
        c.get_file_info(KEY)
    assert len(t.requests) == 1 and sleeps == []


def test_R_26_server_errors_then_recovery():
    c, _, sleeps = client(Response(503, {}, b"oops"), J(200, INFO))
    assert c.get_file_info(KEY)["version"] == "123" and len(sleeps) == 1


def test_R_26_network_failure_surfaces_as_figma_error():
    c, _, _ = client(TransportError("timeout"))
    with pytest.raises(FigmaError, match="network"):
        c.get_file_info(KEY)


# ---- hostile / malformed responses ----

@pytest.mark.parametrize("body", [b"not json", b"[1,2]", b'"str"', b"null", b"{}", b'{"document": 5}', b'{"version": 1}'])
def test_R_26_malformed_info_responses_raise_figma_error(body):
    c, _, _ = client(Response(200, {}, body))
    with pytest.raises(FigmaError, match="unexpected"):
        c.get_file_info(KEY)


@pytest.mark.parametrize("body", [b"nope", b"[]", b'{"nodes": []}', b"{}"])
def test_R_26_malformed_nodes_responses_raise_figma_error(body):
    c, _, _ = client(Response(200, {}, body))
    with pytest.raises(FigmaError, match="unexpected"):
        c.get_nodes(KEY, ["1:1"])


def test_R_26_oversized_response_is_rejected():
    c, _, _ = client(Response(200, {}, b"x" * 1000), max_bytes=100)
    with pytest.raises(FigmaError, match="too large"):
        c.get_file_info(KEY)


def test_R_26_redirects_are_not_followed():
    assert NoRedirect().redirect_request(None, None, 302, "Found", {}, "https://evil.example") is None


@pytest.mark.parametrize("status", [301, 302, 307])
def test_R_26_redirect_status_is_an_error_not_followed(status):
    c, t, _ = client(Response(status, {"Location": "https://evil.example"}, b""))
    with pytest.raises(FigmaError):
        c.get_file_info(KEY)
    assert len(t.requests) == 1


# ---- secrecy ----

def test_R_26_token_never_appears_in_repr_or_errors():
    scenarios = [J(400, {"err": f"echo {TOKEN}"}), J(403, {}), J(404, {}), J(429, {}), Response(500, {}, TOKEN.encode()),
                 TransportError(TOKEN), Response(200, {}, TOKEN.encode())]
    for response in scenarios:
        c, _, _ = client(response)
        assert TOKEN not in repr(c) and TOKEN not in str(c)
        with pytest.raises(FigmaError) as exc:
            c.get_file_info(KEY)
        assert TOKEN not in str(exc.value) and TOKEN not in repr(exc.value)


@pytest.mark.parametrize("token", ["", "   ", None])
def test_R_26_missing_token_is_rejected_at_construction(token):
    with pytest.raises(ValueError):
        HttpFigmaClient(token, transport=Transport(J(200, INFO)))


# ---- integration with the Scout, using the recorded real file ----

def test_R_26_scout_runs_end_to_end_over_the_http_client():
    fx = load_fixture()
    info = {"version": fx["version"], "document": {"children": [{**p, "type": "CANVAS"} for p in fx["pages"]]}}

    def route(url, headers, timeout):
        return J(200, info) if "depth=1" in url else J(200, {"nodes": fx["nodes"]})

    c = HttpFigmaClient(TOKEN, transport=route, sleep=lambda _: None)
    result = Scout(c).scan(fx["file_key"])
    assert result.version == str(fx["version"])
    assert "Go beyond and create your space" in result.screens[0].texts


@pytest.mark.parametrize("status,err", [(401, "Token has expired"), (403, "Token expired")])
def test_R_26_expired_token_is_called_out_with_the_fix(status, err):
    c, t, sleeps = client(J(status, {"status": status, "err": err}))
    with pytest.raises(FigmaError, match="expired") as exc:
        c.get_file_info(KEY)
    assert "figma_pat" in str(exc.value) and "new" in str(exc.value) and exc.value.status == status
    assert len(t.requests) == 1 and sleeps == []


def test_R_26_expired_message_never_echoes_the_response_body():
    c, _, _ = client(J(403, {"err": f"Token expired {TOKEN}"}))
    with pytest.raises(FigmaError) as exc:
        c.get_file_info(KEY)
    assert TOKEN not in str(exc.value)


# ---- transient vs permanent failures (R-35) ----

def test_R_35_rate_limit_after_retries_is_figma_unavailable():
    from d2b.figma import FigmaUnavailable
    c, _, _ = client(J(429, {}))
    with pytest.raises(FigmaUnavailable) as exc:
        c.get_file_info(KEY)
    assert exc.value.status == 429 and isinstance(exc.value, FigmaError)


def test_R_35_long_retry_after_is_figma_unavailable_without_sleeping():
    from d2b.figma import FigmaUnavailable
    c, t, sleeps = client(J(429, {}, {"Retry-After": "48233"}))
    with pytest.raises(FigmaUnavailable, match="48233"):
        c.get_file_info(KEY)
    assert len(t.requests) == 1 and sleeps == []


@pytest.mark.parametrize("response", [Response(503, {}, b""), TransportError("reset")])
def test_R_35_server_errors_and_network_failures_are_figma_unavailable(response):
    from d2b.figma import FigmaUnavailable
    c, _, _ = client(response)
    with pytest.raises(FigmaUnavailable):
        c.get_file_info(KEY)


@pytest.mark.parametrize("status", [400, 401, 403, 404])
def test_R_35_auth_not_found_and_unsupported_errors_are_never_unavailable(status):
    from d2b.figma import FigmaUnavailable
    c, _, _ = client(J(status, {"err": "nope"}))
    with pytest.raises(FigmaError) as exc:
        c.get_file_info(KEY)
    assert not isinstance(exc.value, FigmaUnavailable)


def test_R_35_input_validation_errors_are_never_unavailable():
    from d2b.figma import FigmaUnavailable
    c, _, _ = client(J(200, INFO))
    with pytest.raises(FigmaError) as exc:
        c.get_file_info("../me")
    assert not isinstance(exc.value, FigmaUnavailable)


# ---- R-43: errors name the endpoint ----

def test_R_43_rate_limit_message_names_the_file_info_endpoint():
    c, _, _ = client(J(429, {}, {"Retry-After": "3600"}))
    with pytest.raises(FigmaError, match=r"rate limit \(file info\)"):
        c.get_file_info(KEY)


def test_R_43_rate_limit_message_names_the_nodes_endpoint():
    c, _, _ = client(J(429, {}, {"Retry-After": "3600"}))
    with pytest.raises(FigmaError, match=r"rate limit \(nodes\)"):
        c.get_nodes(KEY, ["2:2"])


def test_R_43_network_failure_names_the_endpoint_too():
    c, _, _ = client(TransportError("timeout"))
    with pytest.raises(FigmaError, match=r"\(nodes\)"):
        c.get_nodes(KEY, ["2:2"])
