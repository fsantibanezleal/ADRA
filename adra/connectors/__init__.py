"""ADRA connector layer: one Protocol family, real adapters + the offline emulator.

    get_repo_provider({"provider": "github", "owner": "...", "repo": "..."},
                      credentials=GhCliTokenSource())
    get_repo_provider({"provider": "emulator"})

Read-only by default. A repository connector's writes need ``allow_external=True`` (a
gated, human-confirmed action). A data connector (:data:`DATA_CONNECTORS`) gives
``allow_external`` one meaning: false (the default) means no query leaves the machine (no
client, credential or process is used, and the refusal names the setting); true means read
queries may be sent. Every data connector also applies the read guard of
:mod:`adra.connectors.readonly` before anything else, whatever ``allow_external`` says;
only ``allow_write=True`` passed in code lifts it, and a binding never sets it.
Every connector has a read-only ``health()``; :func:`connector_health` reports a binding's
health, construction failures (missing SDK, missing id) included.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from adra.connectors.base import (
    DataProvider,
    Issue,
    PullRequest,
    RepoProvider,
    code_review_intake,
    pr_eval_intake,
)
from adra.connectors.credentials import CredentialSource, NoCredentialSource
from adra.health import Health, unavailable

if TYPE_CHECKING:
    from adra.config import Settings

__all__ = [
    "DATA_CONNECTORS",
    "REPO_CONNECTORS",
    "DataProvider",
    "Issue",
    "PullRequest",
    "RepoProvider",
    "code_review_intake",
    "connector_health",
    "connector_name",
    "data_provider_of",
    "get_data_provider",
    "get_repo_provider",
    "pr_eval_intake",
]

#: The repository connectors :func:`get_repo_provider` builds, by provider name.
REPO_CONNECTORS: tuple[str, ...] = ("github", "azure_devops", "emulator")
#: The data connectors :func:`get_data_provider` builds, by provider name.
DATA_CONNECTORS: tuple[str, ...] = ("databricks", "azure", "emulator")
# Deprecated aliases (issue 54), kept for one minor release and removed in 0.10.0: use
# REPO_CONNECTORS and DATA_CONNECTORS.
_REPO = REPO_CONNECTORS
_DATA = DATA_CONNECTORS
_ALIASES = {"azuredevops": "azure_devops", "ado": "azure_devops"}


def connector_name(binding: dict) -> str:
    """The canonical connector name of a binding (``azure_devops`` for its aliases)."""
    provider = str(binding.get("provider", "emulator"))
    return _ALIASES.get(provider, provider)


def get_repo_provider(binding: dict, credentials: CredentialSource | None = None) -> RepoProvider:
    """Wire a repo provider from a client binding. ``credentials`` is the connector's
    credential source; without it (and without a ``token`` in the binding) the adapter
    falls back to its conventional environment variables, read once at construction."""
    provider = connector_name(binding)
    if provider == "github":
        from adra.connectors.github import GitHubRepo
        return GitHubRepo(
            binding["owner"], binding["repo"],
            token=binding.get("token"), allow_external=binding.get("allow_external", False),
            credentials=credentials,
        )
    if provider == "azure_devops":
        from adra.connectors.azure_devops import AzureDevOpsRepo
        return AzureDevOpsRepo(
            binding["organization"], binding["project"], binding["repo"],
            token=binding.get("token"), bearer=binding.get("bearer", False),
            base_url=binding.get("base_url"),
            allow_external=binding.get("allow_external", False),
            credentials=credentials,
        )
    if provider == "emulator":
        from adra.connectors.emulator import EmulatorRepo
        revision = binding.get("revision")
        number = binding.get("number")
        if revision is not None and number is None:
            # a revision without a number applies to every PR that has that revision
            from adra.connectors.emulator import REVISIONS
            return EmulatorRepo(revision={n: int(revision) for n, revs in REVISIONS.items()
                                          if int(revision) in revs})
        return EmulatorRepo(revision={int(number): int(revision)} if revision else None)
    raise ValueError(
        f"unknown repo provider {provider!r}; known: github, azure_devops, emulator"
    )


def get_data_provider(binding: dict, credentials: CredentialSource | None = None) -> DataProvider:
    """Wire a data provider from a client binding (read-only probes).

    The binding's ``allow_external`` (default false) is the connector's and must be a bool
    (``ValueError`` otherwise, so a string ``"false"`` never opens a connector); the emulator
    never leaves the machine and ignores it. ``allow_write`` is never read from a binding:
    every connector built here applies the read guard."""
    from adra.connectors.readonly import require_flag

    provider = connector_name(binding)
    allow_external = require_flag("allow_external", binding.get("allow_external", False))
    if provider == "databricks":
        from adra.connectors.databricks import DatabricksData
        return DatabricksData(
            binding.get("warehouse_id"),
            host=binding.get("host"), token=binding.get("token"),
            catalog=binding.get("catalog"), schema=binding.get("schema"),
            allow_external=allow_external,
            profile=binding.get("profile"), credentials=credentials,
        )
    if provider == "azure":
        from adra.connectors.azure import AzureMonitorData
        return AzureMonitorData(
            binding.get("workspace_id"),
            timespan_hours=binding.get("timespan_hours", 24),
            credentials=credentials,
            allow_external=allow_external,
        )
    if provider == "emulator":
        from adra.connectors.emulator import EmulatorData
        return EmulatorData()
    raise ValueError(
        f"unknown data provider {provider!r}; known: databricks, azure, emulator"
    )


def build_connector(binding: dict, settings: Settings | None = None):
    """Build the connector of ``binding``. With ``settings``, the credential source is the
    settings' own for that connector, or none (never the process environment)."""
    name = connector_name(binding)
    if name not in (*REPO_CONNECTORS, *DATA_CONNECTORS):
        raise ValueError(f"unknown connector {name!r}; known: "
                         f"{sorted({*REPO_CONNECTORS, *DATA_CONNECTORS})}")
    credentials: CredentialSource | None = None
    if settings is not None:
        credentials = settings.credentials.get(name)
        if credentials is None and name != "azure":
            # A token connector built for a run gets no credential rather than the process
            # environment; Azure without a source keeps the SDK's own credential chain.
            credentials = NoCredentialSource()
    if name in REPO_CONNECTORS and not (name == "emulator" and binding.get("kind") == "data"):
        return get_repo_provider(binding, credentials)
    return get_data_provider(binding, credentials)


def data_provider_of(settings: Settings | None) -> DataProvider | None:
    """The run's DataProvider: ``settings.data_provider`` as given (an instance), built
    from a binding with the settings' own credential sources, or ``None``."""
    value = getattr(settings, "data_provider", None) if settings is not None else None
    if value is None:
        return None
    if isinstance(value, dict):
        return build_connector({**value, "kind": "data"}, settings)
    return value


def connector_health(binding: dict, settings: Settings | None = None) -> Health:
    """Health of the connector a binding describes. A connector that cannot be built
    (missing SDK, missing id, bad binding) is ``unavailable`` with the reason; an
    unknown provider raises ``ValueError``."""
    name = connector_name(binding)
    if name not in (*REPO_CONNECTORS, *DATA_CONNECTORS):
        raise ValueError(f"unknown connector {name!r}; known: "
                         f"{sorted({*REPO_CONNECTORS, *DATA_CONNECTORS})}")
    try:
        connector = build_connector(binding, settings)
    except (RuntimeError, KeyError, PermissionError, ImportError) as exc:
        return unavailable(name, f"{type(exc).__name__}: {exc}")
    return connector.health()
