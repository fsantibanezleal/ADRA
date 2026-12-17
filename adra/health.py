"""Typed live status for connectors and model providers (improvement I-19).

``health()`` answers "can this be used right now?" with a read-only probe: no write, no
billable model call, no prompt, no browser. ``ok`` means the probe succeeded;
``unavailable`` means the target cannot be used as configured (no credential, credential
rejected, SDK missing, target not found); ``error`` means the probe itself failed in an
unexpected way (network error, server error).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from adra.events import utc_now

HealthStatus = Literal["ok", "unavailable", "error"]


class Health(BaseModel):
    """The outcome of one health probe."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    target: str
    status: HealthStatus
    reason: str = ""
    latency_ms: float | None = Field(default=None, ge=0)
    checked_at: AwareDatetime = Field(default_factory=utc_now)

    @property
    def ok(self) -> bool:
        return self.status == "ok"


def unavailable(target: str, reason: str) -> Health:
    """A probe that did not need to run: the target cannot be used as configured."""
    return Health(target=target, status="unavailable", reason=reason)


def timed(target: str, probe: Callable[[], tuple[HealthStatus, str]]) -> Health:
    """Run ``probe`` (which returns ``(status, reason)``) and time it.

    Any exception from the probe becomes ``error`` with the exception type and text.
    """
    started = time.perf_counter()
    try:
        status, reason = probe()
    except Exception as exc:  # noqa: BLE001 - a probe failure is reported, never raised
        status, reason = "error", f"{type(exc).__name__}: {exc}"
    latency = (time.perf_counter() - started) * 1000.0
    return Health(target=target, status=status, reason=reason, latency_ms=latency)


def http_status_health(code: int, what: str) -> tuple[HealthStatus, str]:
    """Map an HTTP status of a read-only probe to a health status."""
    if 200 <= code < 300:
        return "ok", f"{what}: HTTP {code}"
    if code in (401, 403, 404):
        return "unavailable", f"{what}: HTTP {code}"
    return "error", f"{what}: HTTP {code}"
