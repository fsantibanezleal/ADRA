"""Real Databricks data connector (``databricks-sdk``, Statement Execution API).

A read-only :class:`~adra.connectors.base.DataProvider` for warehouse probes used by the
experiment skill. It runs SQL through the **SQL Statement Execution API** on a SQL
warehouse via the official ``databricks-sdk`` (ADR-0008 / dossier §2: one unified auth for
the control plane + SQL; we skip ``databricks-sql-connector``).

Read-only, in this order (issue 54, ADR-0008 amendment 2026-12-21):

1. The read guard (:func:`adra.connectors.readonly.check_sql`) refuses every statement that
   is not one read statement, whatever ``allow_external`` says. Only a caller that passes
   ``allow_write=True`` in code lifts it; no ADRA code path does.
2. ``allow_external`` false (the default) means no query leaves the machine: the connector
   imports no SDK, reads no environment variable, resolves no credential and builds no
   client; ``run_sql`` raises :class:`~adra.connectors.readonly.ExternalCallsDisabled` and
   ``health()`` is ``unavailable``, both naming the setting.
3. ``allow_external`` true sends read statements. Back the connector with a SELECT-only
   service principal at the grant level (dossier §4): the guard is the second line.

Degrades cleanly: with ``allow_external`` true, a missing SDK, credential or warehouse id is
a clear :class:`RuntimeError` at construction rather than an opaque failure. Requires the
``databricks`` extra: ``pip install adra[databricks]``.

Auth: a Databricks CLI profile (``profile=`` or a :class:`DatabricksProfileSource`), a
credential source with a token and host, or an explicit host + token. Only when none of
them is given does the SDK's unified config resolve the rest of its chain from the
environment (``DATABRICKS_HOST`` + ``DATABRICKS_TOKEN``, OAuth, Azure CLI, etc.); the
warehouse id is passed in or read from ``DATABRICKS_WAREHOUSE_ID`` in that legacy case.
"""

from __future__ import annotations

import os
from typing import Any

from adra.connectors.credentials import CredentialSource
from adra.connectors.readonly import ExternalCallsDisabled, guard, require_flag
from adra.health import Health, timed, unavailable

# The dialect the read guard applies: fixed for the class, never read from an instance.
_DIALECT = "sql"


class DatabricksData:
    """A Databricks SQL warehouse as a read-only ``DataProvider``.

    ``allow_external`` and ``allow_write`` must be bools (``ValueError`` otherwise, so a
    binding's string ``"false"`` never opens the connector); ``allow_write`` and
    ``dialect`` are read-only."""

    name = "databricks"

    @property
    def dialect(self) -> str:
        """The query dialect the read guard applies (``sql``); read-only."""
        return _DIALECT

    @property
    def allow_write(self) -> bool:
        """The caller's ``allow_write`` argument, set once at construction; read-only."""
        return self._allow_write

    def __init__(
        self,
        warehouse_id: str | None = None,
        *,
        host: str | None = None,
        token: str | None = None,
        catalog: str | None = None,
        schema: str | None = None,
        wait_timeout: str = "30s",
        allow_external: bool = False,
        profile: str | None = None,
        credentials: CredentialSource | None = None,
        allow_write: bool = False,
    ) -> None:
        self.allow_external = require_flag("allow_external", allow_external)
        self._allow_write = require_flag("allow_write", allow_write)
        self.catalog = catalog
        self.schema = schema
        self.wait_timeout = wait_timeout
        self.profile = profile
        self.warehouse_id = warehouse_id
        self._client: Any = None
        if not self.allow_external:
            # Nothing leaves the machine: no SDK import, no environment or credential
            # lookup, no client. run_sql and health() refuse with the setting's name.
            return
        try:
            from databricks.sdk import WorkspaceClient
        except ImportError as exc:  # only when the extra is missing
            raise RuntimeError(
                "the Databricks connector requires `pip install adra[databricks]` (databricks-sdk)."
            ) from exc
        explicit = bool(profile or token or credentials is not None)
        self.warehouse_id = warehouse_id or (
            None if explicit else os.environ.get("DATABRICKS_WAREHOUSE_ID"))
        if not self.warehouse_id:
            raise RuntimeError(
                "Databricks needs a SQL warehouse id (pass warehouse_id= or set "
                "DATABRICKS_WAREHOUSE_ID)."
            )
        kwargs: dict[str, Any] = {}
        if profile:
            kwargs["profile"] = profile
        elif credentials is not None:
            cred = credentials.resolve()
            if cred is not None and cred.kind == "profile":
                kwargs["profile"] = cred.profile
                if cred.host:
                    kwargs["host"] = cred.host
            elif cred is not None:
                if host or cred.host:
                    kwargs["host"] = host or cred.host
                kwargs["token"] = cred.value()
        elif token:
            kwargs["token"] = token
        if host and "host" not in kwargs and "profile" not in kwargs:
            kwargs["host"] = host
        if not explicit and not host and os.environ.get("DATABRICKS_HOST"):
            kwargs["host"] = os.environ["DATABRICKS_HOST"]
        if not explicit and os.environ.get("DATABRICKS_TOKEN"):
            kwargs["token"] = os.environ["DATABRICKS_TOKEN"]
        self.profile = kwargs.get("profile")
        try:
            # The SDK resolves the rest of the auth chain (profile, OAuth, Azure CLI…).
            self._client = WorkspaceClient(**kwargs)
        except Exception as exc:  # pragma: no cover - depends on ambient creds
            raise RuntimeError(
                f"Databricks auth failed (no usable credentials): {exc}"
            ) from exc

    def health(self) -> Health:
        """Ask the workspace who the caller is (``current_user.me``); read-only. With
        ``allow_external`` false nothing is asked: ``unavailable`` naming the setting."""
        target = f"databricks:{self.profile or 'workspace'}"
        if not self.allow_external:
            return unavailable(target, str(ExternalCallsDisabled(self.name)))

        def probe() -> tuple[str, str]:
            try:
                me = self._client.current_user.me()
            except Exception as exc:  # noqa: BLE001 - any SDK auth failure means unusable
                return "unavailable", f"{type(exc).__name__}: {exc}"
            return "ok", f"authenticated as {getattr(me, 'user_name', None) or getattr(me, 'userName', '?')}"
        return timed(target, probe)

    def _guard(self, sql: str) -> None:
        """The read guard (SQL): raises ``ReadOnlyViolation`` unless ``allow_write`` was
        passed in code. It holds whatever ``allow_external`` says, in the class's fixed
        dialect."""
        guard(sql, _DIALECT, allow_write=self._allow_write)

    def run_sql(self, sql: str) -> dict:
        """Execute a read-only SQL probe and return ``{"columns": [...], "rows": [[...]]}``.

        The read guard runs first, then ``allow_external``; only then is the client used."""
        self._guard(sql)
        if not self.allow_external or self._client is None:
            raise ExternalCallsDisabled(self.name)
        try:
            from databricks.sdk.service.sql import StatementState
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError("databricks-sdk too old; need StatementState.") from exc
        resp = self._client.statement_execution.execute_statement(
            statement=sql,
            warehouse_id=self.warehouse_id,
            catalog=self.catalog,
            schema=self.schema,
            wait_timeout=self.wait_timeout,
        )
        status = getattr(resp, "status", None)
        state = getattr(status, "state", None)
        if state == StatementState.FAILED:
            err = getattr(status, "error", None)
            msg = getattr(err, "message", "") if err else ""
            raise RuntimeError(f"Databricks statement failed: {msg}")
        return _to_table(resp)


def _to_table(resp) -> dict:
    """Map a Databricks ``StatementResponse`` to the engine's column/row dict."""
    manifest = getattr(resp, "manifest", None)
    schema = getattr(manifest, "schema", None) if manifest else None
    cols = [c.name for c in getattr(schema, "columns", []) or []] if schema else []
    result = getattr(resp, "result", None)
    rows = list(getattr(result, "data_array", None) or []) if result else []
    return {"columns": cols, "rows": [list(r) for r in rows]}
