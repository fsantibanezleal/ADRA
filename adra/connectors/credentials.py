"""Credential sources for the connectors (improvement I-18).

A connector takes a :class:`CredentialSource` instead of reading the environment. The
sources are:

- :class:`EnvCredentialSource`: a token from named variables of an environment snapshot
  taken when the source is built (outside any run);
- :class:`AzureCliBearerSource`: an Azure AD bearer from ``az account get-access-token``
  (Azure DevOps by default);
- :class:`GhCliTokenSource`: the token of the GitHub CLI (``gh auth token``);
- :class:`DatabricksProfileSource`: a named profile of the Databricks CLI configuration,
  checked with ``databricks auth profiles``;
- :class:`StaticCredentialSource` and :class:`NoCredentialSource` for explicit values.

Every CLI probe is an argv list run through :func:`adra.tools.commands.run_command` with
a timeout and stdin closed, so a source never prompts. A CLI that is not installed or not
logged in makes the source report ``missing`` with the probe that failed. A secret is a
:class:`pydantic.SecretStr` and never appears in a ``repr``, a status or a log line.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, SecretStr

from adra.tools.commands import CommandError, CommandPolicy, run_command

AZURE_DEVOPS_RESOURCE = "499b84ac-1321-427f-aa17-267ca6975798"
LOG_ANALYTICS_RESOURCE = "https://api.loganalytics.io"
CLI_PROGRAMS: tuple[str, ...] = ("az", "gh", "databricks")
CLI_TIMEOUT_S = 30.0

CredentialKind = Literal["token", "bearer", "profile"]
SourceState = Literal["available", "missing", "error"]


def default_cli_policy(timeout_s: float = CLI_TIMEOUT_S) -> CommandPolicy:
    """The policy a CLI source uses when none is given: only the three CLIs."""
    return CommandPolicy(allowed=CLI_PROGRAMS, timeout_s=timeout_s)


class Credential(BaseModel):
    """A resolved credential. ``secret`` is ``None`` for a profile, which the client
    library resolves itself."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: CredentialKind
    source: str
    secret: SecretStr | None = None
    profile: str | None = None
    host: str | None = None
    expires_at: str | None = None

    def value(self) -> str:
        """The secret in clear text (empty for a profile)."""
        return self.secret.get_secret_value() if self.secret is not None else ""


class CredentialStatus(BaseModel):
    """Whether a source can produce a credential, without its value."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source: str
    state: SourceState
    reason: str = ""
    probe: list[str] | None = None


@runtime_checkable
class CredentialSource(Protocol):
    """Anything that resolves a credential for a connector."""

    name: str

    def resolve(self) -> Credential | None: ...

    def status(self) -> CredentialStatus: ...


class NoCredentialSource:
    """No credential (anonymous access where the service allows it)."""

    name = "none"

    def resolve(self) -> Credential | None:
        return None

    def status(self) -> CredentialStatus:
        return CredentialStatus(source=self.name, state="missing", reason="no credential configured")

    def __repr__(self) -> str:
        return "NoCredentialSource()"


class StaticCredentialSource:
    """A credential given in code (held as a secret)."""

    name = "static"

    def __init__(self, token: str | SecretStr, kind: CredentialKind = "token",
                 host: str | None = None) -> None:
        self._secret = token if isinstance(token, SecretStr) else SecretStr(token)
        self.kind = kind
        self.host = host

    def resolve(self) -> Credential | None:
        if not self._secret.get_secret_value().strip():
            return None
        return Credential(kind=self.kind, source=self.name, secret=self._secret, host=self.host)

    def status(self) -> CredentialStatus:
        if self.resolve() is None:
            return CredentialStatus(source=self.name, state="missing", reason="empty value")
        return CredentialStatus(source=self.name, state="available")

    def __repr__(self) -> str:
        return f"StaticCredentialSource(kind={self.kind!r}, secret='**********')"


class EnvCredentialSource:
    """A token from the first non-empty variable among ``names``.

    The variables are read from ``environ`` (a mapping) or, when it is ``None``, copied
    from the process environment when the source is built; :meth:`resolve` never reads
    the process environment again.
    """

    name = "env"

    def __init__(self, *names: str, environ: Mapping[str, str] | None = None,
                 host_names: tuple[str, ...] = (), kind: CredentialKind = "token") -> None:
        if not names:
            raise ValueError("EnvCredentialSource needs at least one variable name")
        if environ is None:
            import os

            environ = os.environ
        self.names = tuple(names)
        self.kind = kind
        self._values = {n: environ[n] for n in (*names, *host_names) if environ.get(n, "").strip()}
        self._host_names = tuple(host_names)

    def _found(self) -> str | None:
        return next((n for n in self.names if n in self._values), None)

    def resolve(self) -> Credential | None:
        found = self._found()
        if found is None:
            return None
        host = next((self._values[h] for h in self._host_names if h in self._values), None)
        return Credential(kind=self.kind, source=f"{self.name}:{found}",
                          secret=SecretStr(self._values[found].strip()), host=host)

    def status(self) -> CredentialStatus:
        found = self._found()
        if found is None:
            return CredentialStatus(source=self.name, state="missing",
                                    reason=f"none of {list(self.names)} is set")
        return CredentialStatus(source=self.name, state="available", reason=f"{found} is set")

    def __repr__(self) -> str:
        return f"EnvCredentialSource(names={list(self.names)})"


class _CliSource:
    """Shared probe logic of the CLI-backed sources."""

    name = "cli"

    def __init__(self, policy: CommandPolicy | None, timeout_s: float) -> None:
        self.policy = policy if policy is not None else default_cli_policy(timeout_s)
        self.timeout_s = min(timeout_s, self.policy.timeout_s)

    def probe(self) -> list[str]:
        raise NotImplementedError

    def _parse(self, output: str) -> tuple[Credential | None, str]:
        raise NotImplementedError

    def _attempt(self) -> tuple[Credential | None, CredentialStatus]:
        argv = self.probe()
        try:
            result = run_command(argv, policy=self.policy, timeout_s=self.timeout_s)
        except CommandError as exc:
            reason = str(exc)
            if "not found" not in reason and "allowlist" not in reason:
                reason = f"probe failed: {reason}"
            return None, CredentialStatus(source=self.name, state="missing", reason=reason,
                                          probe=argv)
        if result.timed_out:
            return None, CredentialStatus(source=self.name, state="error", probe=argv,
                                          reason=f"probe timed out after {self.timeout_s:.0f}s")
        if result.exit_code != 0:
            first = next((ln.strip() for ln in result.output.splitlines() if ln.strip()), "")
            return None, CredentialStatus(
                source=self.name, state="missing", probe=argv,
                reason=f"probe exit code {result.exit_code}: {first[:200]}".rstrip(": "))
        try:
            cred, reason = self._parse(result.output)
        except (ValueError, KeyError, TypeError) as exc:
            return None, CredentialStatus(source=self.name, state="error", probe=argv,
                                          reason=f"unreadable probe output ({type(exc).__name__})")
        if cred is None:
            return None, CredentialStatus(source=self.name, state="missing", reason=reason,
                                          probe=argv)
        return cred, CredentialStatus(source=self.name, state="available", reason=reason,
                                      probe=argv)

    def resolve(self) -> Credential | None:
        return self._attempt()[0]

    def status(self) -> CredentialStatus:
        return self._attempt()[1]


class GhCliTokenSource(_CliSource):
    """The token the GitHub CLI holds for ``hostname``."""

    name = "gh-cli"

    def __init__(self, hostname: str = "github.com", policy: CommandPolicy | None = None,
                 timeout_s: float = CLI_TIMEOUT_S) -> None:
        super().__init__(policy, timeout_s)
        self.hostname = hostname

    def probe(self) -> list[str]:
        return ["gh", "auth", "token", "--hostname", self.hostname]

    def _parse(self, output: str) -> tuple[Credential | None, str]:
        token = output.strip()
        if not token or any(ch.isspace() for ch in token):
            return None, "the GitHub CLI returned no token"
        return Credential(kind="token", source=self.name, secret=SecretStr(token)), \
            f"token for {self.hostname}"

    def __repr__(self) -> str:
        return f"GhCliTokenSource(hostname={self.hostname!r})"


class AzureCliBearerSource(_CliSource):
    """An Azure AD bearer token from the Azure CLI for ``resource`` (Azure DevOps by
    default)."""

    name = "az-cli"

    def __init__(self, resource: str = AZURE_DEVOPS_RESOURCE,
                 policy: CommandPolicy | None = None, timeout_s: float = CLI_TIMEOUT_S) -> None:
        super().__init__(policy, timeout_s)
        self.resource = resource

    def probe(self) -> list[str]:
        return ["az", "account", "get-access-token", "--resource", self.resource,
                "--output", "json"]

    def _parse(self, output: str) -> tuple[Credential | None, str]:
        data = json.loads(output)
        token = str(data.get("accessToken", "")).strip()
        if not token:
            return None, "the Azure CLI returned no access token"
        expires = data.get("expiresOn") or data.get("expires_on")
        return Credential(kind="bearer", source=self.name, secret=SecretStr(token),
                          expires_at=str(expires) if expires is not None else None), \
            "bearer token issued"

    def __repr__(self) -> str:
        return f"AzureCliBearerSource(resource={self.resource!r})"


class DatabricksProfileSource(_CliSource):
    """A named profile of the Databricks CLI configuration. The credential carries the
    profile name and host; the Databricks SDK resolves the secret itself."""

    name = "databricks-profile"

    def __init__(self, profile: str, policy: CommandPolicy | None = None,
                 timeout_s: float = CLI_TIMEOUT_S) -> None:
        if not profile.strip():
            raise ValueError("a Databricks profile name is required")
        super().__init__(policy, timeout_s)
        self.profile = profile

    def probe(self) -> list[str]:
        return ["databricks", "auth", "profiles", "--output", "json"]

    def _parse(self, output: str) -> tuple[Credential | None, str]:
        data = json.loads(output)
        profiles = data.get("profiles", []) if isinstance(data, dict) else data
        for entry in profiles:
            if entry.get("name") != self.profile:
                continue
            if entry.get("valid") is False:
                return None, f"profile {self.profile!r} is not valid (log in again)"
            return Credential(kind="profile", source=self.name, profile=self.profile,
                              host=entry.get("host") or None), f"profile {self.profile!r}"
        return None, f"profile {self.profile!r} is not configured"

    def __repr__(self) -> str:
        return f"DatabricksProfileSource(profile={self.profile!r})"


_ENV_NAMES: dict[str, tuple[str, ...]] = {
    "github": ("GITHUB_TOKEN", "GH_TOKEN"),
    "azure_devops": ("AZURE_DEVOPS_PAT", "AZURE_DEVOPS_EXT_PAT", "SYSTEM_ACCESSTOKEN"),
    "databricks": ("DATABRICKS_TOKEN",),
}
_ENV_HOSTS: dict[str, tuple[str, ...]] = {"databricks": ("DATABRICKS_HOST",)}


def env_source(connector: str, environ: Mapping[str, str] | None = None) -> EnvCredentialSource:
    """The environment source with the conventional variable names of ``connector``."""
    try:
        names = _ENV_NAMES[connector]
    except KeyError:
        raise ValueError(f"no environment variables known for connector {connector!r}") from None
    return EnvCredentialSource(*names, environ=environ, host_names=_ENV_HOSTS.get(connector, ()))


def source_from_spec(spec: str, connector: str,
                     environ: Mapping[str, str] | None = None) -> CredentialSource:
    """Build a source from a short spec: ``env``, ``gh-cli``, ``az-cli``,
    ``databricks-profile:<name>`` or ``none``."""
    spec = spec.strip()
    if spec == "env":
        return env_source(connector, environ)
    if spec == "gh-cli":
        return GhCliTokenSource()
    if spec == "az-cli":
        return AzureCliBearerSource(
            resource=LOG_ANALYTICS_RESOURCE if connector == "azure" else AZURE_DEVOPS_RESOURCE)
    if spec.startswith("databricks-profile:") and spec.split(":", 1)[1].strip():
        return DatabricksProfileSource(spec.split(":", 1)[1].strip())
    if spec == "none":
        return NoCredentialSource()
    raise ValueError(f"unknown credential source spec {spec!r} (env, gh-cli, az-cli, "
                     "databricks-profile:<name>, none)")


__all__ = [
    "AZURE_DEVOPS_RESOURCE",
    "LOG_ANALYTICS_RESOURCE",
    "AzureCliBearerSource",
    "Credential",
    "CredentialSource",
    "CredentialStatus",
    "DatabricksProfileSource",
    "EnvCredentialSource",
    "GhCliTokenSource",
    "NoCredentialSource",
    "StaticCredentialSource",
    "default_cli_policy",
    "env_source",
    "source_from_spec",
]
