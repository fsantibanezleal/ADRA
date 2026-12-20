"""Shared test fixtures.

``environ_guard`` (autouse) replaces ``os.environ`` for every test with a wrapper that
delegates to the real environment, except when the access happens inside a run (the
run context of :mod:`adra.runtime` is set on the worker thread). An access from inside
a run raises and is recorded, and the test fails at teardown. The whole suite passing
with the guard on is the evidence that no engine code reads or writes ``os.environ``
while a run executes (per-run settings, improvement I-05).
"""

from __future__ import annotations

import os
from collections.abc import Iterator, MutableMapping

import pytest


def _current_run_id() -> str | None:
    try:
        from adra import runtime
    except ImportError:  # before the run API exists (red phase)
        return None
    current = getattr(runtime, "current", None)
    if current is None:  # adra.runtime is still being imported: no run can be active yet
        return None
    ctx = current()
    return ctx.run_id if ctx is not None else None


class GuardedEnviron(MutableMapping):
    """``os.environ`` stand-in that refuses any access made from inside a run."""

    def __init__(self, real: MutableMapping[str, str]) -> None:
        self._real = real
        self.violations: list[tuple[str, str, str]] = []

    def _check(self, op: str, key: object = "") -> None:
        run_id = _current_run_id()
        if run_id is not None:
            self.violations.append((run_id, op, str(key)))
            raise RuntimeError(f"os.environ {op} {key!r} inside run {run_id}")

    def __getitem__(self, key: str) -> str:
        self._check("getitem", key)
        return self._real[key]

    def __setitem__(self, key: str, value: str) -> None:
        self._check("setitem", key)
        self._real[key] = value

    def __delitem__(self, key: str) -> None:
        self._check("delitem", key)
        del self._real[key]

    def __iter__(self) -> Iterator[str]:
        self._check("iter")
        return iter(self._real)

    def __len__(self) -> int:
        self._check("len")
        return len(self._real)

    def __contains__(self, key: object) -> bool:
        self._check("contains", key)
        return key in self._real

    def get(self, key: str, default: str | None = None) -> str | None:  # type: ignore[override]
        self._check("get", key)
        return self._real.get(key, default)

    def copy(self) -> dict[str, str]:
        self._check("copy")
        return dict(self._real)

    def __getattr__(self, name: str):
        return getattr(self._real, name)


@pytest.fixture(autouse=True)
def environ_guard(monkeypatch: pytest.MonkeyPatch) -> Iterator[GuardedEnviron]:
    guard = GuardedEnviron(os.environ)
    monkeypatch.setattr(os, "environ", guard)
    yield guard
    assert not guard.violations, f"os.environ accessed inside a run: {guard.violations}"
