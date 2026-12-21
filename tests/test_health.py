"""I-19: ``health()`` on every connector and on the model provider seam, returning a typed
status (``ok``, ``unavailable``, ``error``) with a reason and a latency, through read-only
probes. HTTP is served by ``httpx.MockTransport``; SDK clients are stand-ins."""

from __future__ import annotations

import sys
import types

import pytest
from _helpers import make_settings

from adra.connectors.credentials import NoCredentialSource, StaticCredentialSource
from adra.health import Health

httpx = pytest.importorskip("httpx")


def _transport(status: int, body: dict | None = None, seen: list | None = None):
    def handler(request):
        if seen is not None:
            seen.append(request)
        return httpx.Response(status, json=body or {})
    return httpx.MockTransport(handler)


def _rewire(repo, transport, base: str) -> None:
    repo._client = httpx.Client(base_url=base, headers=repo._client.headers,
                                transport=transport)


def _assert_typed(h: Health, status: str) -> None:
    assert isinstance(h, Health) and h.status == status
    assert h.latency_ms is None or h.latency_ms >= 0
    assert h.checked_at.utcoffset() is not None and h.target


def test_emulator_health_is_ok() -> None:
    from adra.connectors.emulator import EmulatorData, EmulatorRepo

    _assert_typed(EmulatorRepo().health(), "ok")
    _assert_typed(EmulatorData().health(), "ok")


def test_azure_devops_without_credentials_is_unavailable_without_a_call() -> None:
    from adra.connectors.azure_devops import AzureDevOpsRepo

    seen: list = []
    repo = AzureDevOpsRepo("o", "p", "r", credentials=NoCredentialSource())
    _rewire(repo, _transport(200, seen=seen), "https://dev.azure.com")
    h = repo.health()
    _assert_typed(h, "unavailable")
    assert "credential" in h.reason and not seen


def test_azure_devops_health_probes_read_only(tmp_path) -> None:
    from adra.connectors.azure_devops import AzureDevOpsRepo

    seen: list = []
    repo = AzureDevOpsRepo("o", "p", "r", credentials=StaticCredentialSource("fake-pat"))
    _rewire(repo, _transport(200, {"id": "p1", "name": "p"}, seen), "https://dev.azure.com")
    _assert_typed(repo.health(), "ok")
    assert seen and all(r.method == "GET" for r in seen)
    _rewire(repo, _transport(401), "https://dev.azure.com")
    h = repo.health()
    _assert_typed(h, "unavailable")
    assert "401" in h.reason


def test_github_health() -> None:
    from adra.connectors.github import GitHubRepo

    seen: list = []
    repo = GitHubRepo("o", "r", credentials=StaticCredentialSource("tok"))
    _rewire(repo, _transport(200, {"full_name": "o/r"}, seen), "https://api.github.com")
    _assert_typed(repo.health(), "ok")
    assert all(r.method == "GET" for r in seen)
    anonymous = GitHubRepo("o", "r", credentials=NoCredentialSource())
    _rewire(anonymous, _transport(404), "https://api.github.com")
    h = anonymous.health()
    _assert_typed(h, "unavailable")
    assert "token" in h.reason

    def broken(request):
        raise httpx.ConnectError("no route", request=request)

    _rewire(repo, httpx.MockTransport(broken), "https://api.github.com")
    _assert_typed(repo.health(), "error")


@pytest.fixture
def fake_sdk(monkeypatch):
    state = {"me": {"userName": "dev@example.com"}, "raise": None}

    class _CurrentUser:
        def me(self):
            if state["raise"]:
                raise state["raise"]
            return types.SimpleNamespace(**state["me"])

    class WorkspaceClient:
        def __init__(self, **kwargs):
            self.current_user = _CurrentUser()

    sdk = types.ModuleType("databricks.sdk")
    sdk.WorkspaceClient = WorkspaceClient
    pkg = types.ModuleType("databricks")
    pkg.sdk = sdk
    monkeypatch.setitem(sys.modules, "databricks", pkg)
    monkeypatch.setitem(sys.modules, "databricks.sdk", sdk)
    return state


def test_databricks_health(fake_sdk) -> None:
    from adra.connectors.databricks import DatabricksData

    closed = DatabricksData("w1", profile="dev")  # allow_external false: nothing is asked
    h = closed.health()
    _assert_typed(h, "unavailable")
    assert "allow_external" in h.reason
    db = DatabricksData("w1", profile="dev", allow_external=True)
    h = db.health()
    _assert_typed(h, "ok")
    assert "dev@example.com" in h.reason
    fake_sdk["raise"] = PermissionError("invalid token")
    h = db.health()
    _assert_typed(h, "unavailable")
    assert "invalid token" in h.reason


def test_connector_health_maps_construction_errors_to_unavailable(tmp_path) -> None:
    from adra.connectors import connector_health

    _assert_typed(connector_health({"provider": "emulator"}), "ok")
    try:
        import databricks.sdk  # noqa: F401
    except ImportError:
        h = connector_health({"provider": "databricks", "warehouse_id": "w1",
                              "allow_external": True}, make_settings(tmp_path))
        _assert_typed(h, "unavailable")
        assert "adra[databricks]" in h.reason
    h = connector_health({"provider": "databricks", "warehouse_id": "w1"},
                         make_settings(tmp_path))
    _assert_typed(h, "unavailable")
    assert "allow_external" in h.reason
    h = connector_health({"provider": "azure_devops", "organization": "o", "project": "p",
                          "repo": "r"}, make_settings(tmp_path))
    _assert_typed(h, "unavailable")
    with pytest.raises(ValueError):
        connector_health({"provider": "nope"})


def test_azure_monitor_health_with_a_given_credential() -> None:
    from adra.connectors.azure import AzureMonitorData

    class Cred:
        def __init__(self, fail=None):
            self.fail = fail

        def get_token(self, *scopes):
            if self.fail:
                raise self.fail
            return types.SimpleNamespace(token="t", expires_on=0)

    _assert_typed(AzureMonitorData("ws-1", credential=Cred(), allow_external=True).health(),
                  "ok")
    h = AzureMonitorData("ws-1", credential=Cred(RuntimeError("no identity")),
                         allow_external=True).health()
    _assert_typed(h, "unavailable")
    assert "no identity" in h.reason
    # allow_external false: the credential is never asked for a token
    h = AzureMonitorData("ws-1", credential=Cred(RuntimeError("never asked"))).health()
    _assert_typed(h, "unavailable")
    assert "allow_external" in h.reason and "never asked" not in h.reason


def test_azure_monitor_takes_a_credential_source() -> None:
    from adra.connectors.azure import AzureMonitorData

    ok = AzureMonitorData("ws-1", credentials=StaticCredentialSource("bearer", kind="bearer"),
                          allow_external=True)
    _assert_typed(ok.health(), "ok")
    h = AzureMonitorData("ws-1", credentials=NoCredentialSource(), allow_external=True).health()
    _assert_typed(h, "unavailable")
    assert "no credential" in h.reason


def test_provider_seam_health(tmp_path) -> None:
    from adra.llm import MockChatModel, provider_health

    _assert_typed(MockChatModel().health(), "ok")
    _assert_typed(provider_health(make_settings(tmp_path)), "ok")
    h = provider_health(make_settings(tmp_path, provider="openai"))
    _assert_typed(h, "unavailable")
    assert "key" in h.reason
    seen: list = []
    settings = make_settings(tmp_path, provider="openai", api_keys={"openai": "sk-fake"})
    client = httpx.Client(transport=_transport(200, {"data": []}, seen))
    _assert_typed(provider_health(settings, client=client), "ok")
    assert seen[0].method == "GET" and seen[0].url.path.endswith("/models")
    assert seen[0].headers["Authorization"] == "Bearer sk-fake"
    client = httpx.Client(transport=_transport(401))
    _assert_typed(provider_health(settings, client=client), "unavailable")
    anthropic = make_settings(tmp_path, provider="anthropic", api_keys={"anthropic": "sk-a"})
    seen.clear()
    client = httpx.Client(transport=_transport(200, {"data": []}, seen))
    _assert_typed(provider_health(anthropic, client=client), "ok")
    assert seen[0].headers["x-api-key"] == "sk-a"


def test_run_refuses_an_unavailable_connector_with_a_clear_error(tmp_path) -> None:
    from adra.run import PullRequestSource, run_skill

    result = run_skill("code_review", settings=make_settings(tmp_path), source=PullRequestSource(
        number=7, binding={"provider": "azure_devops", "organization": "o", "project": "p",
                           "repo": "r"}))
    assert result.status == "failed"
    assert result.error.error_type == "ConnectorUnavailable"
    assert "azure_devops" in result.error.message and "credential" in result.error.message
    assert "Traceback" not in result.error.message
    assert result.state is not None and result.state.critic_history == []


def test_run_uses_a_provider_instance_source(tmp_path) -> None:
    from adra.connectors.github import GitHubRepo
    from adra.run import PullRequestSource, run_skill

    def handler(request):
        path = request.url.path
        if path.endswith("/files"):
            return httpx.Response(200, json=[{"filename": "src/a.py"}])
        if request.headers.get("Accept") == "application/vnd.github.v3.diff":
            return httpx.Response(200, text="+++ b/src/a.py\n+x = 1\n")
        if path.endswith("/pulls/5"):
            return httpx.Response(200, json={"number": 5, "title": "t", "head": {"ref": "a"},
                                             "base": {"ref": "main"}, "user": {"login": "u"}})
        return httpx.Response(200, json={"full_name": "o/r"})

    repo = GitHubRepo("o", "r", credentials=StaticCredentialSource("tok"))
    _rewire(repo, httpx.MockTransport(handler), "https://api.github.com")
    result = run_skill("code_review", settings=make_settings(tmp_path),
                       source=PullRequestSource(number=5, provider=repo))
    assert result.status == "escalated"  # no CI command: the exact CI check blocks
    assert result.state.intake["diff"].startswith("+++ b/src/a.py")
