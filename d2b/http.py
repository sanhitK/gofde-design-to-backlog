"""Shared retry engine for external APIs (R-09). Transport, sleep and rng are injected for testing."""
import math
import random
import time
from dataclasses import dataclass, field
from typing import Callable

RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})


@dataclass
class Response:
    status: int
    headers: dict = field(default_factory=dict)
    body: bytes = b""


class TransportError(Exception):
    """Network-level failure (timeout, DNS, connection reset). Retryable."""


class HttpError(Exception):
    """Gave up: retries exhausted, or the server asked us to wait unreasonably long."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class RetryPolicy:
    max_tries: int = 4
    base_delay: float = 1.0
    max_delay: float = 30.0
    max_retry_after: float = 60.0


def _retry_after(headers: dict) -> float | None:
    for name, value in headers.items():
        if name.lower() == "retry-after":
            try:
                seconds = float(value)
            except (TypeError, ValueError):
                return None
            return seconds if math.isfinite(seconds) and seconds >= 0 else None
    return None


def send_with_retry(
    send: Callable[[], Response],
    policy: RetryPolicy = RetryPolicy(),
    sleep: Callable[[float], None] = time.sleep,
    rng: Callable[[], float] = random.random,
) -> Response:
    """Return the first non-retryable response (2xx or 4xx alike); callers map statuses to errors.

    Retries 429/5xx and network errors with Retry-After or exponential backoff plus jitter.
    Raises HttpError when attempts run out or Retry-After is unreasonably long.
    """
    last = "no attempt made"
    status: int | None = None
    for attempt in range(policy.max_tries):
        try:
            response = send()
        except TransportError:
            last, status = "network error", None
        else:
            if response.status not in RETRYABLE_STATUSES:
                return response
            last, status = f"HTTP {response.status}", response.status
            wait = _retry_after(response.headers)
            if wait is not None and wait > policy.max_retry_after:
                raise HttpError(
                    f"server asked to retry after {wait:g}s, longer than the {policy.max_retry_after:g}s limit", status)
        if attempt + 1 < policy.max_tries:
            if status is not None and wait is not None:
                delay = wait
            else:
                ceiling = min(policy.max_delay, policy.base_delay * 2 ** attempt)
                delay = ceiling * (0.5 + 0.5 * rng())
            sleep(delay)
        wait = None
    raise HttpError(f"gave up after {policy.max_tries} attempts: {last}", status)
