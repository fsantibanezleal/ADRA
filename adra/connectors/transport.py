"""One transport helper for every provider HTTP call (improvement I-20).

- **Retry** with exponential backoff and jitter on HTTP 429 and 5xx and on network errors,
  only for idempotent requests (GET, HEAD, OPTIONS, PUT, DELETE, or a call the provider
  documents as idempotent, ``idempotent=True``). ``Retry-After`` (seconds or an HTTP date)
  is honored. Any other 4xx raises at once. Attempts are bounded; the final failure is a
  :class:`~adra.connectors.base.ProviderHTTPError` with the status and the attempts made.
- **Paging** that follows the provider's continuation until the list is exhausted: the
  Azure DevOps ``x-ms-continuationtoken`` response header (sent back as the
  ``continuationToken`` query parameter), the ``nextSkip``/``nextTop`` body fields of the
  iteration changes, or ``$top``/``$skip``; for GitHub the ``Link`` header ``rel="next"``.
  A hard cap stops runaway lists and is reported on the returned
  :class:`~adra.connectors.base.PagedList` (``truncated``, ``cap``, ``reason``), never
  silently.

Delay of retry ``n`` (1-based): ``min(max_delay_s, base_delay_s * 2**(n-1) * (1 + jitter *
rng()))``. The client is read through a getter on every call, so a test (or a refreshed
credential) can replace the adapter's ``httpx.Client``.
"""

from __future__ import annotations

import random
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

from adra.connectors.base import PagedList, ProviderHTTPError

IDEMPOTENT_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "PUT", "DELETE"})
_LINK_NEXT = re.compile(r'<([^>]+)>\s*;\s*rel="?next"?')


@dataclass(frozen=True)
class RetryPolicy:
    """Bounded retry: at most ``max_attempts`` calls in total."""

    max_attempts: int = 4
    base_delay_s: float = 0.5
    max_delay_s: float = 30.0
    jitter: float = 0.25
    max_retry_after_s: float = 300.0


def _retry_after(response: Any) -> float | None:
    value = response.headers.get("Retry-After")
    if not value:
        return None
    value = value.strip()
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - datetime.now(UTC)).total_seconds())


class HttpTransport:
    """Retrying, paging HTTP calls for one provider."""

    def __init__(self, client_getter: Callable[[], Any], provider: str, *,
                 policy: RetryPolicy | None = None, sleep: Callable[[float], Any] | None = None,
                 rng: Callable[[], float] | None = None) -> None:
        self._client = client_getter
        self.provider = provider
        self.policy = policy or RetryPolicy()
        self._sleep = sleep or time.sleep
        self._rng = rng or random.random

    def delay(self, attempt: int) -> float:
        """The backoff before retry ``attempt`` (1-based)."""
        p = self.policy
        raw = p.base_delay_s * (2 ** (attempt - 1)) * (1 + p.jitter * self._rng())
        return round(min(p.max_delay_s, raw), 6)

    def request(self, method: str, url: str, *, params: dict[str, Any] | None = None,
                json: Any = None, headers: dict[str, str] | None = None,
                content: bytes | str | None = None, idempotent: bool | None = None) -> Any:
        """Send one request with the retry policy; returns the ``httpx.Response`` of a 2xx
        (or 3xx) answer, raises :class:`ProviderHTTPError` otherwise."""
        import httpx

        method = method.upper()
        retryable = method in IDEMPOTENT_METHODS if idempotent is None else idempotent
        attempts = 0
        while True:
            attempts += 1
            try:
                response = self._client().request(method, url, params=params, json=json,
                                                  headers=headers, content=content)
            except httpx.TransportError as exc:
                if retryable and attempts < self.policy.max_attempts:
                    self._sleep(self.delay(attempts))
                    continue
                raise ProviderHTTPError(self.provider, method, _path(url), None, attempts,
                                        f"{type(exc).__name__}: {exc}") from exc
            status = response.status_code
            if status < 400:
                return response
            transient = status == 429 or status >= 500
            if transient and retryable and attempts < self.policy.max_attempts:
                wait = _retry_after(response) if status in (429, 503) else None
                if wait is not None:
                    wait = min(wait, self.policy.max_retry_after_s)
                self._sleep(wait if wait is not None else self.delay(attempts))
                continue
            raise ProviderHTTPError(self.provider, method, _path(url), status, attempts,
                                    _detail(response))

    def get_json(self, url: str, params: dict[str, Any] | None = None, **kw: Any) -> Any:
        return self.request("GET", url, params=params, **kw).json()

    # ---- paging ---------------------------------------------------------------------------
    def paginate_ado(self, path: str, params: dict[str, Any] | None = None, *,
                     items_key: str = "value", top: int = 100, cap: int = 5000) -> PagedList:
        """Read an Azure DevOps list to the end: continuation token, then
        ``nextSkip``/``nextTop``, then ``$top``/``$skip``; at most ``cap`` items."""
        base = dict(params or {})
        query: dict[str, Any] = {**base, "$top": top, "$skip": 0}
        out = PagedList()
        pages = 0
        more = False
        while True:
            response = self.request("GET", path, params=query)
            pages += 1
            body = response.json() if response.content else {}
            items = list(body.get(items_key) or []) if isinstance(body, dict) else []
            out.extend(items)
            token = response.headers.get("x-ms-continuationtoken")
            if token:
                more = True
                query = {**base, "$top": top, "continuationToken": token}
            elif isinstance(body, dict) and ("nextSkip" in body or "nextTop" in body):
                next_top = int(body.get("nextTop") or 0)
                more = next_top > 0
                query = {**base, "$top": next_top, "$skip": int(body.get("nextSkip") or 0)}
            else:
                more = len(items) >= int(query.get("$top", top)) and len(items) > 0
                query = {**base, "$top": top, "$skip": int(query.get("$skip", 0)) + len(items)}
            if len(out) >= cap:
                truncated = more or len(out) > cap
                del out[cap:]
                return out.mark(truncated=truncated, cap=cap, pages=pages,
                                reason=(f"stopped at the cap of {cap} items after {pages} "
                                        "page(s); the provider has more") if truncated else "")
            if not more:
                return out.mark(truncated=False, cap=cap, pages=pages)

    def paginate_link(self, path: str, params: dict[str, Any] | None = None, *,
                      cap: int = 5000, headers: dict[str, str] | None = None) -> PagedList:
        """Read a GitHub list to the end by following ``Link: <...>; rel="next"``; at most
        ``cap`` items."""
        out = PagedList()
        url: str | None = path
        query: dict[str, Any] | None = dict(params or {}) or None
        pages = 0
        while url is not None:
            response = self.request("GET", url, params=query, headers=headers)
            pages += 1
            body = response.json() if response.content else []
            out.extend(body if isinstance(body, list) else [])
            match = _LINK_NEXT.search(response.headers.get("Link", "") or "")
            url, query = (match.group(1), None) if match else (None, None)
            if len(out) >= cap:
                truncated = url is not None or len(out) > cap
                del out[cap:]
                return out.mark(truncated=truncated, cap=cap, pages=pages,
                                reason=(f"stopped at the cap of {cap} items after {pages} "
                                        "page(s); the provider has more") if truncated else "")
        return out.mark(truncated=False, cap=cap, pages=pages)


def _path(url: str) -> str:
    return url.split("?", 1)[0]


def _detail(response: Any) -> str:
    try:
        body = response.json()
    except ValueError:
        return (response.text or "")[:200]
    if isinstance(body, dict):
        return str(body.get("message") or body.get("error") or "")[:200]
    return ""


__all__ = ["IDEMPOTENT_METHODS", "HttpTransport", "RetryPolicy"]
