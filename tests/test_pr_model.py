"""I-16 and I-20: the pull request model, threads, iterations and the line-level diff, read
from recorded Azure DevOps and GitHub responses and from the emulator; the contract models
validate and round-trip (one recorded example per model)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

httpx = pytest.importorskip("httpx")

DATA = Path(__file__).resolve().parent / "data"
ADO = json.loads((DATA / "ado_pr42.json").read_text(encoding="utf-8"))
GH = json.loads((DATA / "github_pr7.json").read_text(encoding="utf-8"))
CONTRACTS = json.loads((DATA / "contracts_pr_publish.json").read_text(encoding="utf-8"))
ADO_BASE = "https://dev.azure.com"
GH_BASE = "https://api.github.com"


def ado_handler(seen: list, *, big: int = 300_000):
    """Serve the recorded Azure DevOps responses; ``seen`` collects every request."""

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        path, params = request.url.path, request.url.params
        if path.endswith("/threads"):
            return httpx.Response(200, json=ADO["threads"])
        if path.endswith("/changes"):
            page = ADO["changes_page_2"] if params.get("$skip") == "1" else ADO["changes_page_1"]
            return httpx.Response(200, json=page)
        if path.endswith("/iterations"):
            return httpx.Response(200, json=ADO["iterations"])
        if path.endswith("/statuses"):
            return httpx.Response(200, json=ADO["statuses"])
        if path.endswith("/policy/evaluations"):
            return httpx.Response(200, json=ADO["policy_evaluations"])
        if path.endswith("/items"):
            item = params.get("path", "")
            if item == "/data/big.csv":
                return httpx.Response(200, json={"path": item, "content": "x" * big})
            key = f"{item}@{params.get('versionDescriptor.version', '')}"
            if key in ADO["items"]:
                return httpx.Response(200, json={"path": item, "content": ADO["items"][key]})
            return httpx.Response(404, json={"message": "item not found"})
        if path.endswith(("/pullrequests/42", "/pullRequests/42")):
            return httpx.Response(200, json=ADO["pull_request"])
        if path.endswith("/pullrequests"):
            return httpx.Response(200, json={"value": [ADO["pull_request"]], "count": 1})
        return httpx.Response(404, json={"message": f"unhandled {path}"})

    return handler


def make_ado(seen: list, **kw):
    from adra.connectors.azure_devops import AzureDevOpsRepo

    repo = AzureDevOpsRepo("example-org", "example-project", "repo", token="fake-pat",
                           sleep=lambda s: None, **kw)
    repo._client = httpx.Client(base_url=ADO_BASE, headers=repo._client.headers,
                                transport=httpx.MockTransport(ado_handler(seen)))
    return repo


def gh_handler(seen: list):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        path = request.url.path
        if request.headers.get("Accept") == "application/vnd.github.v3.diff":
            return httpx.Response(200, text=GH["diff"])
        if path.endswith("/pulls/7/comments"):
            return httpx.Response(200, json=GH["review_comments"])
        if path.endswith("/pulls/7/commits"):
            return httpx.Response(200, json=GH["commits"])
        if path.endswith("/files"):
            return httpx.Response(200, json=GH["files"] if "/pulls/7/" in path else [])
        if path.endswith("/pulls/7"):
            return httpx.Response(200, json=GH["pull"])
        if path.endswith("/pulls/8"):
            return httpx.Response(200, json=GH["pull_closed_merged"])
        return httpx.Response(404, json={"message": f"unhandled {path}"})

    return handler


def make_gh(seen: list):
    from adra.connectors.credentials import StaticCredentialSource
    from adra.connectors.github import GitHubRepo

    repo = GitHubRepo("example-org", "example-repo", credentials=StaticCredentialSource("tok"),
                      sleep=lambda s: None)
    repo._client = httpx.Client(base_url=GH_BASE, headers=repo._client.headers,
                                transport=httpx.MockTransport(gh_handler(seen)))
    return repo


# --- contract models ---------------------------------------------------------------------

@pytest.mark.parametrize("name", ["PullRequest", "Thread", "Iteration", "Diff", "Check",
                                  "DraftComment", "PostedComment", "ReReview", "PageSet",
                                  "PublishPlan", "PublishResult"])
def test_each_contract_example_validates_and_round_trips(name: str) -> None:
    from adra import publish
    from adra.connectors import base

    model = getattr(base, name, None) or getattr(publish, name)
    obj = model.model_validate(CONTRACTS[name])
    again = model.model_validate_json(obj.model_dump_json())
    assert again == obj
    assert json.loads(obj.model_dump_json()) == json.loads(again.model_dump_json())


def test_contract_models_refuse_unknown_fields() -> None:
    from pydantic import ValidationError

    from adra.connectors.base import Thread

    with pytest.raises(ValidationError):
        Thread.model_validate({**CONTRACTS["Thread"], "resolved": True})


# --- Azure DevOps -----------------------------------------------------------------------

def test_ado_pull_request_carries_shas_draft_status_reviewers_and_web_url() -> None:
    seen: list = []
    pr = make_ado(seen).get_pull_request(42)
    assert pr.head_sha.startswith("aaaa1111") and pr.base_sha.startswith("bbbb2222")
    assert pr.is_draft is True and pr.status == "open"
    assert [(r.name, r.vote, r.required) for r in pr.reviewers] == [
        ("Reviewer One", "approve", True), ("Reviewer Two", "wait-for-author", False),
        ("Reviewer Three", "none", False)]
    assert pr.url == "https://dev.azure.com/example-org/example-project/_git/repo/pullrequest/42"
    assert "_apis" not in pr.url and "_apis" in pr.api_url


def test_ado_list_threads_maps_status_anchor_comments_and_web_url() -> None:
    threads = make_ado([]).list_threads(42)
    assert [t.status for t in threads] == ["active", "fixed", "by-design", "wont-fix"]
    first = threads[0]
    assert first.path == "telemetry/models/route.py" and first.line == 3
    assert [c.body for c in first.comments] == ["Name the rollback.", "Added."]
    assert first.comments[1].parent_id == "1"
    assert first.web_url.endswith("/_git/repo/pullrequest/42?discussionId=5")
    assert threads[1].settled and not first.settled


def test_ado_list_iterations_in_order_with_shas() -> None:
    its = make_ado([]).list_iterations(42)
    assert [i.id for i in its] == [1, 2]
    assert its[1].head_sha.startswith("aaaa1111") and its[1].base_sha.startswith("bbbb2222")


def test_ado_diff_is_line_level_paged_and_reports_a_file_skipped_for_size() -> None:
    seen: list = []
    diff = make_ado(seen, max_file_bytes=200_000).get_diff(42)
    by_path = {f.path: f for f in diff.files}
    assert set(by_path) == {"telemetry/models/route.py", "telemetry/tests/test_route.py",
                            "data/big.csv", "telemetry/legacy.py"}
    route = by_path["telemetry/models/route.py"]
    assert [(ln.kind, ln.new_line, ln.text) for ln in route.lines] == [
        ("add", 3, "    eta_seconds = Integer")]
    added = by_path["telemetry/tests/test_route.py"]
    assert added.change_type == "add" and len(added.lines) == 2
    deleted = by_path["telemetry/legacy.py"]
    assert deleted.change_type == "delete" and all(ln.kind == "delete" for ln in deleted.lines)
    big = by_path["data/big.csv"]
    assert big.skipped and "300000" in big.skip_reason and "200000" in big.skip_reason
    assert diff.skipped == [big]
    # the iteration changes were read on two pages (nextSkip / nextTop)
    skips = [r.url.params.get("$skip") for r in seen if r.url.path.endswith("/changes")]
    assert skips == ["0", "1"]
    unified = diff.unified()
    assert "+    eta_seconds = Integer" in unified and "skipped:" in unified
    assert "deleted file mode" in unified


def test_ado_diff_of_an_earlier_iteration_compares_to_its_own_commit() -> None:
    seen: list = []
    make_ado(seen).get_diff(42, iteration=1)
    changes = [r for r in seen if r.url.path.endswith("/changes")]
    assert changes and all("/iterations/1/changes" in r.url.path for r in changes)


def test_ado_get_pull_request_diff_text_is_the_line_level_diff() -> None:
    pr = make_ado([]).get_pull_request(42)
    assert "+    eta_seconds = Integer" in pr.diff
    assert "telemetry/models/route.py" in pr.files


# --- GitHub -----------------------------------------------------------------------------

def test_github_pull_request_has_draft_flag_shas_status_and_web_url() -> None:
    repo = make_gh([])
    pr = repo.get_pull_request(7)
    assert pr.is_draft is True and pr.status == "open"
    assert pr.head_sha.startswith("1111") and pr.base_sha.startswith("2222")
    assert pr.url == "https://github.com/example-org/example-repo/pull/7"
    assert [r.name for r in pr.reviewers] == ["reviewer-one"]
    merged = repo.get_pull_request(8)
    assert merged.status == "completed" and merged.is_draft is False


def test_github_threads_group_review_comments_by_reply() -> None:
    threads = make_gh([]).list_threads(7)
    assert [t.id for t in threads] == ["100", "102"]
    assert [c.body for c in threads[0].comments] == ["Name the rollback.", "Added."]
    assert threads[0].path == "src/settle.py" and threads[0].line == 2
    assert threads[0].web_url.endswith("#discussion_r100")
    # the REST API exposes no resolved state: the status is reported as unknown
    assert {t.status for t in threads} == {"unknown"}


def test_github_iterations_are_the_head_commits_in_order() -> None:
    its = make_gh([]).list_iterations(7)
    assert [i.id for i in its] == [1, 2] and its[-1].head_sha.startswith("1111")


def test_github_diff_is_line_level() -> None:
    diff = make_gh([]).get_diff(7)
    by_path = {f.path: f for f in diff.files}
    settle = by_path["src/settle.py"]
    assert [(ln.kind, ln.old_line, ln.new_line) for ln in settle.lines] == [
        ("delete", 2, None), ("add", None, 2), ("add", None, 3)]
    assert by_path["src/old.py"].change_type == "delete"


# --- emulator ---------------------------------------------------------------------------

def test_emulator_pull_request_model_threads_iterations_and_revision() -> None:
    from adra.connectors.emulator import EmulatorRepo

    repo = EmulatorRepo()
    pr = repo.get_pull_request(101)
    assert pr.head_sha and pr.base_sha and pr.status == "open" and pr.url
    assert [i.id for i in repo.list_iterations(101)] == [1]
    original = pr.diff
    repo.push_revision(101)
    assert [i.id for i in repo.list_iterations(101)] == [1, 2]
    revised = repo.get_pull_request(101)
    assert revised.diff != original and revised.head_sha != pr.head_sha
    diff = repo.get_diff(101)
    assert diff.iteration == 2 and diff.files
    # the default emulator is unchanged: existing runs see iteration 1
    assert EmulatorRepo().get_pull_request(101).diff == original
    assert EmulatorRepo(revision={101: 2}).get_pull_request(101).diff == revised.diff
