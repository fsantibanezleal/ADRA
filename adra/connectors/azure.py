"""Small Azure health / data connector (``azure-identity`` + optional ``azure-monitor-query``).

A read-only :class:`~adra.connectors.base.DataProvider` for cloud-health probes used by the
experiment / maintenance skills (ADR-0008 / dossier §2): a single least-privilege
``DefaultAzureCredential`` drives Log Analytics **KQL** queries via ``azure-monitor-query``
(the GA availability signal; ``azure-mgmt-resourcehealth`` can layer on later).

The :meth:`run_sql` method takes **KQL** (not ANSI SQL) and returns the engine's
``{"columns": [...], "rows": [[...]]}`` shape, so it composes with the experiment skill's
probe runner. A ``workspace_id`` (Log Analytics workspace GUID) scopes the query.

A ``credential`` (any object with ``get_token``) or a credential source
(``credentials=``, for example ``AzureCliBearerSource(resource=LOG_ANALYTICS_RESOURCE)``)
can be passed in; ``azure-identity`` is imported only when neither is given. Degrades cleanly: missing ``azure-identity`` (and no
credential) → clear error at construction; missing
``azure-monitor-query`` → clear error only when a KQL probe is actually run; missing /
unusable credentials → a clear error from the credential chain at query time, never an
opaque failure. Requires the ``azure`` extra: ``pip install adra[azure]``.

Read-only, in this order (issue 54, ADR-0008 amendment 2026-12-21): the KQL read guard
(:func:`adra.connectors.readonly.check_kql`) refuses control commands, several statements
and code-running plugins whatever ``allow_external`` says, unless a caller passes
``allow_write=True`` in code (no ADRA code path does); ``allow_external`` false (the
default) means no query leaves the machine (no SDK import, no credential, no environment
lookup, no client) and ``run_sql`` raises
:class:`~adra.connectors.readonly.ExternalCallsDisabled`; ``allow_external`` true sends
read queries.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from datetime import timedelta

from adra.connectors.credentials import CredentialSource
from adra.connectors.readonly import ExternalCallsDisabled, guard, require_flag
from adra.health import Health, timed, unavailable

_LOG_ANALYTICS_SCOPE = "https://api.loganalytics.io/.default"
# The dialect the read guard applies: fixed for the class, never read from an instance.
_DIALECT = "kql"


@dataclass(frozen=True)
class _AccessToken:
    token: str
    expires_on: int


class SourceTokenCredential:
    """Adapts a :class:`CredentialSource` that yields a bearer token (for example an
    ``AzureCliBearerSource`` for the Log Analytics resource) to the ``get_token``
    interface the Azure SDK clients call."""

    def __init__(self, source: CredentialSource) -> None:
        self.source = source

    def get_token(self, *scopes: str, **kwargs: object) -> _AccessToken:
        cred = self.source.resolve()
        if cred is None or not cred.value():
            status = self.source.status()
            raise PermissionError(f"no credential from source {status.source}: {status.reason}")
        try:
            expires = int(float(cred.expires_at)) if cred.expires_at else 0
        except ValueError:
            expires = 0
        return _AccessToken(cred.value(), expires or int(time.time()) + 300)

    def __repr__(self) -> str:
        return f"SourceTokenCredential({self.source!r})"


class AzureMonitorData:
    """Azure Log Analytics (KQL) as a read-only ``DataProvider``.

    ``allow_external`` and ``allow_write`` must be bools (``ValueError`` otherwise);
    ``allow_write`` and ``dialect`` are read-only."""

    name = "azure"

    @property
    def dialect(self) -> str:
        """The query dialect the read guard applies (``kql``); read-only."""
        return _DIALECT

    @property
    def allow_write(self) -> bool:
        """The caller's ``allow_write`` argument, set once at construction; read-only."""
        return self._allow_write

    def __init__(
        self,
        workspace_id: str | None = None,
        *,
        credential=None,
        timespan_hours: int = 24,
        credentials: CredentialSource | None = None,
        allow_external: bool = False,
        allow_write: bool = False,
    ) -> None:
        self.allow_external = require_flag("allow_external", allow_external)
        self._allow_write = require_flag("allow_write", allow_write)
        self.timespan = timedelta(hours=timespan_hours)
        self._client = None
        self._credential = None
        if not self.allow_external:
            # Nothing leaves the machine: no SDK import, no credential, no environment
            # lookup, no client. run_sql and health() refuse with the setting's name.
            self.workspace_id = workspace_id
            return
        if credential is None and credentials is not None:
            credential = SourceTokenCredential(credentials)
        if credential is None:
            try:
                from azure.identity import DefaultAzureCredential
            except ImportError as exc:  # only when the extra is missing
                raise RuntimeError(
                    "the Azure connector requires `pip install adra[azure]` "
                    "(azure-identity, azure-monitor-query)."
                ) from exc
        self.workspace_id = workspace_id or os.environ.get("AZURE_LOG_ANALYTICS_WORKSPACE_ID")
        if not self.workspace_id:
            raise RuntimeError(
                "Azure needs a Log Analytics workspace id (pass workspace_id= or set "
                "AZURE_LOG_ANALYTICS_WORKSPACE_ID)."
            )
        # Constructing the credential is cheap and does not hit the network; the actual
        # token is acquired lazily on the first query (so we degrade at query time if the
        # chain can't resolve a usable identity).
        self._credential = credential or DefaultAzureCredential()
        # the client is built lazily so a missing monitor-query extra is a query-time error

    def health(self) -> Health:
        """Acquire a Log Analytics token from the credential; no query is run. With
        ``allow_external`` false nothing is asked: ``unavailable`` naming the setting."""
        if not self.allow_external:
            return unavailable(f"azure:{self.workspace_id}", str(ExternalCallsDisabled(self.name)))

        def probe() -> tuple[str, str]:
            try:
                self._credential.get_token(_LOG_ANALYTICS_SCOPE)
            except Exception as exc:  # noqa: BLE001 - any credential failure means unusable
                return "unavailable", f"{type(exc).__name__}: {exc}"
            return "ok", f"token acquired for workspace {self.workspace_id}"
        return timed(f"azure:{self.workspace_id}", probe)

    def _logs_client(self):
        if self._client is None:
            try:
                from azure.monitor.query import LogsQueryClient
            except ImportError as exc:  # pragma: no cover - only when extra missing
                raise RuntimeError(
                    "Azure KQL probes need `azure-monitor-query` "
                    "(`pip install adra[azure]`)."
                ) from exc
            self._client = LogsQueryClient(self._credential)
        return self._client

    def _guard(self, kql: str) -> None:
        """The read guard (KQL): raises ``ReadOnlyViolation`` unless ``allow_write`` was
        passed in code. It holds whatever ``allow_external`` says, in the class's fixed
        dialect."""
        guard(kql, _DIALECT, allow_write=self._allow_write)

    def run_sql(self, kql: str) -> dict:
        """Run a **KQL** probe against the workspace; returns ``{"columns", "rows"}``.

        Named ``run_sql`` to satisfy the ``DataProvider`` Protocol; the dialect is KQL. The
        read guard runs first, then ``allow_external``; only then is a client built.
        """
        self._guard(kql)
        if not self.allow_external or self._credential is None:
            raise ExternalCallsDisabled(self.name)
        from azure.monitor.query import LogsQueryStatus

        client = self._logs_client()
        resp = client.query_workspace(
            workspace_id=self.workspace_id, query=kql, timespan=self.timespan
        )
        if resp.status == LogsQueryStatus.FAILURE:  # pragma: no cover - needs live creds
            raise RuntimeError(f"Azure KQL query failed: {getattr(resp, 'partial_error', resp)}")
        tables = list(getattr(resp, "tables", None) or [])
        if not tables:
            return {"columns": [], "rows": []}
        t = tables[0]
        cols = list(getattr(t, "columns", []) or [])
        rows = [list(r) for r in (getattr(t, "rows", []) or [])]
        return {"columns": cols, "rows": rows}
