"""Shared retry engine (R-09). Used by the Figma and GitHub clients. Written before the implementation."""
import pytest

from d2b.http import HttpError, Response, RetryPolicy, TransportError, send_with_retry


def R(status, headers=None, body=b""):
    return Response(status, headers or {}, body)


class Script:
    """Fake transport: yields scripted responses or raises scripted exceptions."""
    def __init__(self, *items):
        self.items, self.calls = list(items), 0

    def __call__(self):
        self.calls += 1
        item = self.items.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def run(script, policy=None, rng=lambda: 1.0):
    sleeps = []
    result = send_with_retry(script, policy or RetryPolicy(), sleep=sleeps.append, rng=rng)
    return result, sleeps


def test_R_09_success_on_first_try_does_not_sleep():
    s = Script(R(200))
    result, sleeps = run(s)
    assert result.status == 200 and s.calls == 1 and sleeps == []


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_R_09_retryable_statuses_are_retried(status):
    s = Script(R(status), R(200))
    result, sleeps = run(s)
    assert result.status == 200 and s.calls == 2 and len(sleeps) == 1


@pytest.mark.parametrize("status", [400, 401, 403, 404, 422, 501])
def test_R_09_other_statuses_are_returned_without_retry(status):
    s = Script(R(status))
    result, sleeps = run(s)
    assert result.status == status and s.calls == 1 and sleeps == []


def test_R_09_retry_after_seconds_is_honored():
    _, sleeps = run(Script(R(429, {"Retry-After": "7"}), R(200)))
    assert sleeps == [7.0]


def test_R_09_retry_after_header_is_case_insensitive():
    _, sleeps = run(Script(R(429, {"retry-after": "3"}), R(200)))
    assert sleeps == [3.0]


@pytest.mark.parametrize("bad", ["soon", "-5", "nan", "inf", "", "1e999"])
def test_R_09_invalid_retry_after_falls_back_to_backoff(bad):
    _, sleeps = run(Script(R(429, {"Retry-After": bad}), R(200)))
    assert sleeps == [1.0]


def test_R_09_huge_retry_after_fails_fast_without_sleeping():
    s = Script(R(429, {"Retry-After": "99999"}), R(200))
    sleeps = []
    with pytest.raises(HttpError, match="99999") as exc:
        send_with_retry(s, RetryPolicy(), sleep=sleeps.append, rng=lambda: 1.0)
    assert exc.value.status == 429 and s.calls == 1 and sleeps == []


def test_R_09_backoff_is_exponential():
    s = Script(R(503), R(503), R(503), R(200))
    result, sleeps = run(s, RetryPolicy(max_tries=4))
    assert result.status == 200 and sleeps == [1.0, 2.0, 4.0]


def test_R_09_jitter_stays_within_half_to_full_delay():
    _, sleeps = run(Script(R(503), R(503), R(503), R(200)), rng=lambda: 0.0)
    assert sleeps == [0.5, 1.0, 2.0]


def test_R_09_backoff_is_capped():
    _, sleeps = run(Script(R(503), R(503), R(503), R(200)), RetryPolicy(max_delay=3.0))
    assert sleeps == [1.0, 2.0, 3.0]


def test_R_09_gives_up_after_max_tries():
    s = Script(R(503), R(503), R(503), R(503), R(200))
    sleeps = []
    with pytest.raises(HttpError, match="4 attempts") as exc:
        send_with_retry(s, RetryPolicy(max_tries=4), sleep=sleeps.append, rng=lambda: 1.0)
    assert exc.value.status == 503 and s.calls == 4 and len(sleeps) == 3


def test_R_09_max_tries_of_one_means_no_retry():
    s = Script(R(503), R(200))
    with pytest.raises(HttpError):
        send_with_retry(s, RetryPolicy(max_tries=1), sleep=lambda _: None, rng=lambda: 1.0)
    assert s.calls == 1


def test_R_09_network_errors_are_retried_then_surface_as_http_error():
    result, _ = run(Script(TransportError("timeout"), R(200)))
    assert result.status == 200
    s = Script(*[TransportError("timeout")] * 4)
    with pytest.raises(HttpError, match="network") as exc:
        send_with_retry(s, RetryPolicy(), sleep=lambda _: None, rng=lambda: 1.0)
    assert exc.value.status is None and s.calls == 4


def test_R_09_programming_errors_are_not_swallowed_or_retried():
    s = Script(ValueError("bug"), R(200))
    with pytest.raises(ValueError):
        run(s)
    assert s.calls == 1


def test_R_09_default_jitter_is_randomized_within_bounds():
    for _ in range(20):
        sleeps = []
        send_with_retry(Script(R(503), R(200)), RetryPolicy(), sleep=sleeps.append)
        assert 0.5 <= sleeps[0] <= 1.0


# ---- configurable policy (used for non-idempotent writes) ----

def test_R_09_policy_can_restrict_which_statuses_are_retried():
    s = Script(R(503), R(200))
    result, sleeps = run(s, RetryPolicy(retry_statuses=frozenset({429})))
    assert result.status == 503 and s.calls == 1 and sleeps == []


def test_R_09_policy_can_disable_network_retries():
    s = Script(TransportError("reset"), R(200))
    with pytest.raises(HttpError, match="network") as exc:
        run(s, RetryPolicy(retry_network=False))
    assert s.calls == 1 and exc.value.status is None and "processed" in str(exc.value)
