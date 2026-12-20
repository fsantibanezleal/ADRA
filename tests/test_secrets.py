"""No key or token appears in any record, event or log line: runs carry fake keys and
fake connector tokens, and every byte the runs wrote (record, summary, events, log
records, settings views) is scanned for them, plain and base64-encoded."""

from __future__ import annotations

import base64
import logging

import pytest
from _helpers import make_settings

from adra.connectors.credentials import EnvCredentialSource, StaticCredentialSource

FAKES = ["sk-ant-FAKEKEY-111111111111", "sk-openai-FAKEKEY-222222222",
         "ghp_FAKETOKEN3333333333333", "fakepat4444444444444444"]


def _needles() -> list[bytes]:
    out = []
    for fake in FAKES:
        out.append(fake.encode())
        out.append(base64.b64encode(f":{fake}".encode()))
        out.append(base64.b64encode(fake.encode()))
    return out


def test_no_secret_in_records_events_or_logs(tmp_path, caplog) -> None:
    httpx = pytest.importorskip("httpx")
    from adra.connectors.azure_devops import AzureDevOpsRepo
    from adra.run import PullRequestSource, run_skill

    caplog.set_level(logging.DEBUG)
    settings = make_settings(
        tmp_path, api_keys={"anthropic": FAKES[0]}, api_key=FAKES[1],
        credentials={"github": StaticCredentialSource(FAKES[2]),
                     "azure_devops": EnvCredentialSource(
                         "AZURE_DEVOPS_PAT", environ={"AZURE_DEVOPS_PAT": FAKES[3]})})

    def ado(request):
        if request.url.path.endswith("/iterations"):
            return httpx.Response(200, json={"value": [{"id": 1}]})
        if request.url.path.endswith("/changes"):
            return httpx.Response(200, json={"changeEntries": [
                {"changeType": "edit", "item": {"path": "/src/a.py"}}]})
        if "/pullrequests/" in request.url.path:
            return httpx.Response(200, json={"pullRequestId": 9, "title": "t",
                                             "sourceRefName": "refs/heads/a",
                                             "targetRefName": "refs/heads/main"})
        return httpx.Response(200, json={"id": "p"})

    repo = AzureDevOpsRepo("o", "p", "r", credentials=settings.credentials["azure_devops"])
    repo._client = httpx.Client(base_url="https://dev.azure.com", headers=repo._client.headers,
                                transport=httpx.MockTransport(ado))
    collected: list = []
    results = [
        run_skill("code_review", settings=settings, on_event=collected.append,
                  source=PullRequestSource(number=101, binding={"provider": "emulator"})),
        run_skill("pr_eval", settings=settings, on_event=collected.append,
                  source=PullRequestSource(number=9, provider=repo)),
        run_skill("improve", {"context": "rotate nothing"}, settings=settings,
                  on_event=collected.append),
    ]
    assert all(r.status in ("accepted", "escalated") for r in results), [r.error for r in results]
    blobs = [p.read_bytes() for p in (tmp_path / "runs").iterdir()]
    blobs += [ev.model_dump_json().encode() for ev in collected]
    blobs += [caplog.text.encode(), repr(settings).encode(), str(settings.public_dict()).encode()]
    blobs += [repr(r).encode() for r in results]
    for needle in _needles():
        assert not any(needle in blob for blob in blobs), needle


def test_source_descriptor_in_run_started_drops_tokens(tmp_path) -> None:
    from adra.run import PullRequestSource, run_skill

    collected: list = []
    run_skill("code_review", settings=make_settings(tmp_path), on_event=collected.append,
              source=PullRequestSource(number=101, binding={"provider": "emulator",
                                                            "token": FAKES[2]}))
    source = collected[0].payload.source
    assert source == {"provider": "emulator", "number": 101}
    raw = b"".join(p.read_bytes() for p in (tmp_path / "runs").iterdir())
    assert FAKES[2].encode() not in raw
