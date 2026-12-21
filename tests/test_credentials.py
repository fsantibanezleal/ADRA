"""I-18: credential sources behind one protocol (environment snapshot, Azure CLI bearer
for Azure DevOps, the GitHub CLI token, a Databricks CLI profile). Every CLI call is an
argv list with a timeout and no stdin; the CLIs are stub executables written under the
test's temporary folder, so nothing real is called."""

from __future__ import annotations

import json
import sys
import types

import pytest
from _helpers import write_stub

from adra.connectors.credentials import (
    AZURE_DEVOPS_RESOURCE,
    LOG_ANALYTICS_RESOURCE,
    AzureCliBearerSource,
    CredentialSource,
    DatabricksProfileSource,
    EnvCredentialSource,
    GhCliTokenSource,
    NoCredentialSource,
    StaticCredentialSource,
    source_from_spec,
)
from adra.tools.commands import CommandPolicy

FAKE_GH = "gho_fakeStubToken0123456789"
FAKE_AZ = "eyFakeAzureBearer0123456789"


def _policy(folder) -> CommandPolicy:
    return CommandPolicy(allowed=("az", "gh", "databricks"), search_path=str(folder),
                         timeout_s=20)


def test_every_source_satisfies_the_protocol(tmp_path) -> None:
    sources = [NoCredentialSource(), StaticCredentialSource("x"),
               EnvCredentialSource("A", environ={}), GhCliTokenSource(policy=_policy(tmp_path)),
               AzureCliBearerSource(policy=_policy(tmp_path)),
               DatabricksProfileSource("dev", policy=_policy(tmp_path))]
    for source in sources:
        assert isinstance(source, CredentialSource)
        assert source.status().state in ("available", "missing", "error")


def test_env_source_reads_its_snapshot_only() -> None:
    source = EnvCredentialSource("GITHUB_TOKEN", "GH_TOKEN", environ={"GH_TOKEN": FAKE_GH})
    cred = source.resolve()
    assert cred is not None and cred.kind == "token"
    assert cred.secret.get_secret_value() == FAKE_GH
    assert source.status().state == "available"
    assert FAKE_GH not in repr(source) and FAKE_GH not in repr(cred)
    missing = EnvCredentialSource("GITHUB_TOKEN", environ={})
    assert missing.resolve() is None and missing.status().state == "missing"


def test_gh_cli_token_source(tmp_path) -> None:
    write_stub(tmp_path, "gh", stdout=FAKE_GH)
    source = GhCliTokenSource(policy=_policy(tmp_path))
    cred = source.resolve()
    assert cred is not None and cred.secret.get_secret_value() == FAKE_GH
    status = source.status()
    assert status.state == "available"
    assert status.probe == ["gh", "auth", "token", "--hostname", "github.com"]
    assert FAKE_GH not in repr(status) and FAKE_GH not in status.model_dump_json()


def test_gh_cli_not_logged_in_reports_missing_with_the_probe(tmp_path) -> None:
    write_stub(tmp_path, "gh", stderr="You are not logged into any GitHub hosts", code=1)
    source = GhCliTokenSource(policy=_policy(tmp_path))
    assert source.resolve() is None
    status = source.status()
    assert status.state == "missing"
    assert status.probe == ["gh", "auth", "token", "--hostname", "github.com"]
    assert "exit" in status.reason or "not logged" in status.reason


def test_cli_not_installed_reports_missing(tmp_path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    for source in (GhCliTokenSource(policy=_policy(empty)),
                   AzureCliBearerSource(policy=_policy(empty)),
                   DatabricksProfileSource("dev", policy=_policy(empty))):
        status = source.status()
        assert status.state == "missing" and "not found" in status.reason
        assert status.probe and source.resolve() is None


def test_cli_sources_never_wait_for_input(tmp_path) -> None:
    write_stub(tmp_path, "gh", stdout=FAKE_GH, read_stdin=True)
    cred = GhCliTokenSource(policy=_policy(tmp_path)).resolve()
    assert cred is not None and cred.secret.get_secret_value() == FAKE_GH


def test_azure_cli_bearer_source(tmp_path) -> None:
    payload = json.dumps({"accessToken": FAKE_AZ, "expiresOn": "2026-12-17 12:00:00.000000",
                          "tokenType": "Bearer"})
    write_stub(tmp_path, "az", stdout=payload)
    source = AzureCliBearerSource(policy=_policy(tmp_path))
    cred = source.resolve()
    assert cred is not None and cred.kind == "bearer"
    assert cred.secret.get_secret_value() == FAKE_AZ
    assert cred.expires_at == "2026-12-17 12:00:00.000000"
    assert source.status().probe == ["az", "account", "get-access-token", "--resource",
                                     AZURE_DEVOPS_RESOURCE, "--output", "json"]


def test_databricks_profile_source(tmp_path) -> None:
    profiles = json.dumps({"profiles": [
        {"name": "dev", "host": "https://example.cloud.databricks.com", "valid": True},
        {"name": "stale", "host": "https://other.example.com", "valid": False}]})
    write_stub(tmp_path, "databricks", stdout=profiles)
    cred = DatabricksProfileSource("dev", policy=_policy(tmp_path)).resolve()
    assert cred is not None and cred.kind == "profile" and cred.profile == "dev"
    assert cred.host == "https://example.cloud.databricks.com" and cred.secret is None
    stale = DatabricksProfileSource("stale", policy=_policy(tmp_path)).status()
    assert stale.state == "missing" and "not valid" in stale.reason
    absent = DatabricksProfileSource("nope", policy=_policy(tmp_path)).status()
    assert absent.state == "missing" and "nope" in absent.reason
    assert absent.probe == ["databricks", "auth", "profiles", "--output", "json"]


def test_source_from_spec(tmp_path) -> None:
    env = {"GITHUB_TOKEN": FAKE_GH}
    assert isinstance(source_from_spec("env", "github", env), EnvCredentialSource)
    assert isinstance(source_from_spec("gh-cli", "github", env), GhCliTokenSource)
    assert isinstance(source_from_spec("az-cli", "azure_devops", env), AzureCliBearerSource)
    azure = source_from_spec("az-cli", "azure", env)
    assert isinstance(azure, AzureCliBearerSource) and azure.resource == LOG_ANALYTICS_RESOURCE
    profile = source_from_spec("databricks-profile:dev", "databricks", env)
    assert isinstance(profile, DatabricksProfileSource) and profile.profile == "dev"
    with pytest.raises(ValueError):
        source_from_spec("bogus", "github", env)


def test_github_connector_accepts_a_source() -> None:
    pytest.importorskip("httpx")
    from adra.connectors.github import GitHubRepo

    repo = GitHubRepo("o", "r", credentials=StaticCredentialSource(FAKE_GH))
    assert repo._client.headers["Authorization"] == f"Bearer {FAKE_GH}"
    anonymous = GitHubRepo("o", "r", credentials=NoCredentialSource())
    assert "Authorization" not in anonymous._client.headers


def test_azure_devops_connector_accepts_cli_and_env_sources(tmp_path) -> None:
    pytest.importorskip("httpx")
    from adra.connectors.azure_devops import AzureDevOpsRepo

    write_stub(tmp_path, "az", stdout=json.dumps({"accessToken": FAKE_AZ,
                                                  "expiresOn": "x"}))
    bearer = AzureDevOpsRepo("o", "p", "r",
                             credentials=AzureCliBearerSource(policy=_policy(tmp_path)))
    assert bearer._client.headers["Authorization"] == f"Bearer {FAKE_AZ}"
    pat = AzureDevOpsRepo("o", "p", "r", credentials=EnvCredentialSource(
        "AZURE_DEVOPS_PAT", environ={"AZURE_DEVOPS_PAT": "fake-pat"}))
    assert pat._client.headers["Authorization"].startswith("Basic ")
    assert "fake-pat" not in pat._client.headers["Authorization"]


@pytest.fixture
def fake_databricks_sdk(monkeypatch):
    """A stand-in ``databricks.sdk`` module that records the client keyword arguments."""
    calls: list[dict] = []

    class WorkspaceClient:
        def __init__(self, **kwargs):
            calls.append(kwargs)

    sdk = types.ModuleType("databricks.sdk")
    sdk.WorkspaceClient = WorkspaceClient
    pkg = types.ModuleType("databricks")
    pkg.sdk = sdk
    monkeypatch.setitem(sys.modules, "databricks", pkg)
    monkeypatch.setitem(sys.modules, "databricks.sdk", sdk)
    return calls


def test_databricks_connector_takes_a_profile(fake_databricks_sdk, tmp_path) -> None:
    from adra.connectors.databricks import DatabricksData

    DatabricksData("w1", profile="dev", allow_external=True)
    assert fake_databricks_sdk[-1] == {"profile": "dev"}
    profiles = json.dumps({"profiles": [{"name": "ci", "host": "https://h.example.com",
                                         "valid": True}]})
    write_stub(tmp_path, "databricks", stdout=profiles)
    DatabricksData("w1", credentials=DatabricksProfileSource("ci", policy=_policy(tmp_path)),
                   allow_external=True)
    assert fake_databricks_sdk[-1] == {"profile": "ci", "host": "https://h.example.com"}
    DatabricksData("w1", host="https://h.example.com",
                   credentials=StaticCredentialSource("dapi-fake"), allow_external=True)
    assert fake_databricks_sdk[-1] == {"host": "https://h.example.com", "token": "dapi-fake"}
    # allow_external false: no client, and the profile source is never resolved
    built = len(fake_databricks_sdk)
    DatabricksData("w1", credentials=DatabricksProfileSource("ci", policy=_policy(tmp_path)))
    assert len(fake_databricks_sdk) == built


def test_databricks_factory_passes_profile_and_credentials(fake_databricks_sdk) -> None:
    from adra.connectors import get_data_provider

    get_data_provider({"provider": "databricks", "warehouse_id": "w1", "profile": "dev",
                       "allow_external": True})
    assert fake_databricks_sdk[-1] == {"profile": "dev"}
    get_data_provider({"provider": "databricks", "warehouse_id": "w1", "profile": "dev"})
    assert len(fake_databricks_sdk) == 1  # a closed binding builds no client


@pytest.mark.skipif(sys.platform != "win32", reason="Windows batch-file argument rule")
def test_batch_stub_arguments_with_metacharacters_are_refused(tmp_path) -> None:
    from adra.tools.commands import CommandRefused, run_command

    write_stub(tmp_path, "gh", stdout="x")
    with pytest.raises(CommandRefused):
        run_command(["gh", "auth", "token&calc"], policy=_policy(tmp_path))
