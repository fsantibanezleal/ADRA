"""I-17: PR lifecycle operations behind the caller's gate. Every write is listed in
WRITE_OPERATIONS; skills build drafts and never write; post_comment(draft) is the only
posting path and records the provider's id; the emulator implements every write in memory;
the real adapters send the documented requests on recorded responses."""

from __future__ import annotations

import inspect
import json
import warnings
from pathlib import Path

import pytest
from _helpers import make_settings

httpx = pytest.importorskip("httpx")

DATA = Path(__file__).resolve().parent / "data"
ADO = json.loads((DATA / "ado_pr42.json").read_text(encoding="utf-8"))
GH = json.loads((DATA / "github_pr7.json").read_text(encoding="utf-8"))

PROTOCOL_WRITES = {"post_comment", "comment_on_pull_request", "create_issue", "vote",
                   "complete", "set_auto_complete", "create_pull_request", "link_work_item"}


class RaiseOnWriteRepo:
    """Wraps the emulator; every write method raises, so a skill that writes fails."""

    def __new__(cls, *args, **kwargs):
        from adra.connectors.base import WRITE_OPERATIONS
        from adra.connectors.emulator import EmulatorRepo

        repo = EmulatorRepo(*args, **kwargs)

        def refuse(name):
            def method(*a, **k):
                raise AssertionError(f"write {name} called without the caller's write step")
            return method

        for name in WRITE_OPERATIONS:
            if hasattr(repo, name):
                setattr(repo, name, refuse(name))
        return repo


def test_write_operations_list_every_protocol_write() -> None:
    from adra.connectors.base import WRITE_OPERATIONS, RepoProvider, is_write

    assert PROTOCOL_WRITES <= set(WRITE_OPERATIONS) and "publish" in WRITE_OPERATIONS
    doc = inspect.getsource(RepoProvider)
    for name in PROTOCOL_WRITES:
        assert is_write(name)
        line = next(ln for ln in doc.splitlines() if f"def {name}(" in ln or f"def {name} (" in ln)
        block = doc[doc.index(line):].split("\n    def ")[0]
        assert "gated write" in block, name
    for read in ("get_pull_request", "list_threads", "list_iterations", "get_diff",
                 "get_checks", "list_pull_requests"):
        assert not is_write(read)


def test_every_adapter_implements_every_protocol_method() -> None:
    from adra.connectors.azure_devops import AzureDevOpsRepo
    from adra.connectors.base import RepoProvider
    from adra.connectors.emulator import EmulatorRepo
    from adra.connectors.github import GitHubRepo

    for cls in (AzureDevOpsRepo, GitHubRepo, EmulatorRepo):
        for name in PROTOCOL_WRITES | {"list_threads", "list_iterations", "get_diff",
                                       "get_checks"}:
            assert callable(getattr(cls, name, None)), (cls.__name__, name)
    assert isinstance(EmulatorRepo(), RepoProvider)


def test_emulator_implements_every_write_in_memory_and_records_calls() -> None:
    from adra.connectors.base import CompletionOptions, DraftComment
    from adra.connectors.emulator import EmulatorRepo

    repo = EmulatorRepo()
    posted = repo.post_comment(DraftComment(id="d01", run_id="r1", pr_number=101, body="hello",
                                            path="payments/settlement/py_retry_test.py", line=2))
    assert posted.provider == "emulator" and posted.provider_id and posted.thread_id
    assert any(t.id == posted.thread_id for t in repo.list_threads(101))
    assert repo.vote(101, "approve", reviewer_id="reviewer-a").vote == "approve"
    created = repo.create_pull_request("task/x", "main", "a title", draft=True, work_items=(7,))
    assert created.is_draft and created.number not in (101, 102, 103, 104)
    assert repo.link_work_item(created.number, 9).work_item_id == 9
    assert repo.set_auto_complete(102, True, CompletionOptions(merge_strategy="squash"),
                                  set_by_id="u-1").number == 102
    done = repo.complete(103, CompletionOptions(merge_strategy="squash",
                                                delete_source_branch=True))
    assert done.status == "completed" and repo.get_pull_request(103).status == "completed"
    assert repo.create_issue("t", "b").number
    assert [name for name, _ in repo.calls] == [
        "post_comment", "vote", "create_pull_request", "link_work_item", "set_auto_complete",
        "complete", "create_issue"]


def test_a_provider_without_an_operation_raises_operation_unsupported() -> None:
    from adra.connectors.base import OperationUnsupported
    from adra.connectors.emulator import EmulatorRepo

    repo = EmulatorRepo(unsupported=("set_auto_complete",))
    with pytest.raises(OperationUnsupported) as info:
        repo.set_auto_complete(101)
    assert "emulator" in str(info.value) and "set_auto_complete" in str(info.value)
    assert not repo.calls


def test_comment_on_pull_request_is_a_deprecated_wrapper_over_a_draft_and_a_post() -> None:
    from adra.connectors.emulator import EmulatorRepo

    repo = EmulatorRepo()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        url = repo.comment_on_pull_request(101, "plain comment")
    assert url and any(issubclass(w.category, DeprecationWarning) for w in caught)
    assert [name for name, _ in repo.calls] == ["post_comment"]


# --- no skill writes ----------------------------------------------------------------------

@pytest.mark.parametrize("skill", ["code_review", "pr_eval"])
def test_review_skills_build_drafts_and_never_write(tmp_path, skill) -> None:
    from adra.run import PullRequestSource, run_skill

    repo = RaiseOnWriteRepo()
    result = run_skill(skill, settings=make_settings(tmp_path, repo_path=tmp_path),
                       source=PullRequestSource(number=101, provider=repo))
    assert result.status in ("accepted", "escalated"), result.error
    decided = next(ev for ev in _events(result) if ev.type == "run.decided")
    drafts = decided.payload.drafts
    assert drafts and all(d.pr_number == 101 and d.run_id == result.run_id for d in drafts)
    assert {d.kind for d in drafts} >= {"summary"}


def test_a_re_review_never_writes(tmp_path) -> None:
    from adra.run import PullRequestSource, run_skill

    repo = RaiseOnWriteRepo()
    first = run_skill("code_review", settings=make_settings(tmp_path),
                      source=PullRequestSource(number=101, provider=repo))
    repo.push_revision(101)
    again = run_skill("code_review", settings=make_settings(tmp_path),
                      source=PullRequestSource(number=101, provider=repo,
                                               re_review_of=first.run_id))
    assert again.status in ("accepted", "escalated"), again.error


@pytest.mark.parametrize(("skill", "intake"), [
    ("experiment", {"slug": "exp", "probes": [{"id": "p01", "sql": "SELECT 1"}]}),
    ("document", {"doc_type": "experiment", "slug": "doc", "summary": "a summary"}),
    ("data_validation", {}),
    ("production_health", {}),
    ("cost_review", {}),
])
def test_data_and_document_skills_never_publish_or_write(tmp_path, skill, intake) -> None:
    from adra.connectors.emulator import EmulatorData
    from adra.run import run_skill

    result = run_skill(skill, intake, settings=make_settings(tmp_path,
                                                             data_provider=EmulatorData()))
    assert result.status in ("accepted", "escalated"), result.error
    # nothing outside the run's own record was written
    assert sorted(p.suffix for p in (tmp_path / "runs").iterdir()) == [".json", ".jsonl"]


def _events(result):
    from adra.run import RunStore

    return RunStore(result.record_path.parent).open(result.run_id).snapshot()


# --- posting through the store records the provider's id ------------------------------------

def test_post_comment_through_the_store_records_the_provider_id(tmp_path) -> None:
    from adra.connectors.emulator import EmulatorRepo
    from adra.run import PullRequestSource, RunStore, run_skill

    repo = EmulatorRepo()
    result = run_skill("code_review", settings=make_settings(tmp_path),
                       source=PullRequestSource(number=101, provider=repo))
    store = RunStore(tmp_path / "runs")
    drafts = store.drafts(result.run_id)
    assert drafts and not repo.calls                      # building drafts wrote nothing
    record_before = result.record_path.read_bytes()
    posted = store.post_comment(result.run_id, drafts[0].id, repo)
    assert posted.provider_id and posted.draft_id == drafts[0].id
    assert [name for name, _ in repo.calls] == ["post_comment"]
    assert store.posts(result.run_id) == [posted]
    assert result.record_path.read_bytes() == record_before   # the sealed record is untouched
    assert store.open(result.run_id).summary.verified
    with pytest.raises(KeyError):
        store.post_comment(result.run_id, "no-such-draft", repo)


# --- Azure DevOps writes on recorded responses ------------------------------------------------

def _ado(writes: list, *, allow_external: bool = True, token: str | None = "fake-pat"):
    from adra.connectors.azure_devops import AzureDevOpsRepo
    from adra.connectors.credentials import NoCredentialSource

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method != "GET":
            writes.append(request)
        if request.method == "POST" and path.endswith("/threads"):
            return httpx.Response(200, json=ADO["created_thread"])
        if request.method == "POST" and "/threads/" in path and path.endswith("/comments"):
            return httpx.Response(200, json={"id": 3, "parentCommentId": 1})
        if request.method == "PUT" and "/reviewers/" in path:
            return httpx.Response(200, json={"id": "me", "displayName": "Bot", "vote": 10})
        if request.method == "PATCH" and path.endswith("/pullrequests/42"):
            body = json.loads(request.content)
            if body.get("status") == "completed":
                return httpx.Response(200, json=ADO["completed_pull_request"])
            return httpx.Response(200, json=ADO["pull_request"])
        if request.method == "POST" and path.endswith("/pullrequests"):
            return httpx.Response(201, json=ADO["created_pull_request"])
        if request.method == "PATCH" and "/wit/workitems/" in path:
            return httpx.Response(200, json=ADO["work_item"])
        if path.endswith("/statuses"):
            return httpx.Response(200, json=ADO["statuses"])
        if path.endswith("/policy/evaluations"):
            return httpx.Response(200, json=ADO["policy_evaluations"])
        if path.endswith("/pullrequests/42"):
            return httpx.Response(200, json=ADO["pull_request"])
        return httpx.Response(404, json={"message": f"unhandled {path}"})

    kw = {"token": token} if token else {"credentials": NoCredentialSource()}
    repo = AzureDevOpsRepo("example-org", "example-project", "repo", allow_external=allow_external,
                           sleep=lambda s: None, **kw)
    repo._client = httpx.Client(base_url="https://dev.azure.com", headers=repo._client.headers,
                                transport=httpx.MockTransport(handler))
    return repo


def test_ado_post_comment_anchored_thread_and_reply() -> None:
    from adra.connectors.base import DraftComment

    writes: list = []
    repo = _ado(writes)
    posted = repo.post_comment(DraftComment(id="d01", run_id="r", pr_number=42, body="fix this",
                                            path="telemetry/models/route.py", line=3))
    body = json.loads(writes[0].content)
    assert body["threadContext"]["filePath"] == "/telemetry/models/route.py"
    assert body["threadContext"]["rightFileStart"]["line"] == 3
    assert body["comments"][0]["content"] == "fix this" and body["status"] == "active"
    assert posted.provider_id == "777" and posted.thread_id == "777"
    assert posted.web_url.endswith("/_git/repo/pullrequest/42?discussionId=777")
    reply = repo.post_comment(DraftComment(id="d02", pr_number=42, body="agreed",
                                           reply_to_thread="5", kind="reply"))
    assert writes[1].url.path.endswith("/threads/5/comments")
    assert json.loads(writes[1].content)["parentCommentId"] == 1
    assert reply.thread_id == "5"


def test_ado_vote_complete_auto_complete_create_and_link() -> None:
    from adra.connectors.base import CompletionOptions

    writes: list = []
    repo = _ado(writes)
    assert repo.vote(42, "approve-with-suggestions", reviewer_id="me").vote == "approve"
    put = writes[-1]
    assert put.method == "PUT" and put.url.path.endswith("/reviewers/me")
    assert json.loads(put.content)["vote"] == 5
    done = repo.complete(42, CompletionOptions(merge_strategy="squash", delete_source_branch=True,
                                               transition_work_items=True))
    patch = json.loads(writes[-1].content)
    assert patch["status"] == "completed"
    assert patch["lastMergeSourceCommit"]["commitId"].startswith("aaaa1111")
    assert patch["completionOptions"] == {"mergeStrategy": "squash", "deleteSourceBranch": True,
                                          "transitionWorkItems": True}
    assert done.status == "completed" and done.merge_commit.startswith("dddd")
    repo.set_auto_complete(42, True, CompletionOptions(merge_strategy="rebase"), set_by_id="me")
    auto = json.loads(writes[-1].content)
    assert auto["autoCompleteSetBy"] == {"id": "me"}
    assert auto["completionOptions"]["mergeStrategy"] == "rebase"
    created = repo.create_pull_request("feature/eta", "main", "feat: add eta", "why",
                                       draft=True, work_items=(314,))
    post = json.loads(writes[-1].content)
    assert post["sourceRefName"] == "refs/heads/feature/eta" and post["isDraft"] is True
    assert post["workItemRefs"] == [{"id": "314"}]
    assert created.number == 43 and created.url.endswith("/pullrequest/43")
    link = repo.link_work_item(42, 314)
    ops = json.loads(writes[-1].content)
    assert writes[-1].headers["Content-Type"].startswith("application/json-patch+json")
    assert ops[0]["op"] == "add" and ops[0]["path"] == "/relations/-"
    assert ops[0]["value"]["url"] == ADO["pull_request"]["artifactId"]
    assert link.web_url.endswith("/_workitems/edit/314")


def test_ado_get_checks_reads_statuses_and_policies() -> None:
    checks = _ado([]).get_checks(42)
    by_name = {c.name: c for c in checks}
    assert by_name["build"].kind == "status" and by_name["build"].state == "succeeded"
    assert by_name["Build"].kind == "policy" and by_name["Build"].state == "failed"
    assert by_name["Build"].required is True
    assert by_name["Minimum number of reviewers"].state == "succeeded"


def test_ado_writes_are_gated_and_need_a_credential() -> None:
    from adra.connectors.base import ConnectorUnavailable, DraftComment

    writes: list = []
    with pytest.raises(PermissionError):
        _ado(writes, allow_external=False).vote(42, "approve", reviewer_id="me")
    with pytest.raises(ConnectorUnavailable) as info:
        _ado(writes, token=None).post_comment(DraftComment(id="d", pr_number=42, body="x"))
    assert "credential" in str(info.value)
    with pytest.raises(ConnectorUnavailable):
        _ado(writes, token=None).get_pull_request(42)
    assert not writes


def test_ado_a_non_idempotent_write_is_not_retried_on_503() -> None:
    from adra.connectors.azure_devops import AzureDevOpsRepo
    from adra.connectors.base import DraftComment, ProviderHTTPError

    posts: list = []

    def handler(request):
        posts.append(request)
        return httpx.Response(503)

    repo = AzureDevOpsRepo("o", "p", "r", token="fake-pat", allow_external=True,
                           sleep=lambda s: None)
    repo._client = httpx.Client(base_url="https://dev.azure.com", headers=repo._client.headers,
                                transport=httpx.MockTransport(handler))
    with pytest.raises(ProviderHTTPError):
        repo.post_comment(DraftComment(id="d", pr_number=1, body="x"))
    assert len(posts) == 1


# --- GitHub writes on recorded responses ------------------------------------------------------

def _gh(writes: list):
    from adra.connectors.credentials import StaticCredentialSource
    from adra.connectors.github import GitHubRepo

    def handler(request):
        path = request.url.path
        if request.method != "GET":
            writes.append(request)
        if request.method == "POST" and path.endswith("/pulls/7/comments"):
            return httpx.Response(201, json=GH["created_review_comment"])
        if request.method == "POST" and path.endswith("/replies"):
            return httpx.Response(201, json={**GH["created_review_comment"], "id": 201})
        if request.method == "POST" and path.endswith("/issues/7/comments"):
            return httpx.Response(201, json=GH["created_issue_comment"])
        if request.method == "POST" and path.endswith("/pulls/7/reviews"):
            return httpx.Response(200, json=GH["created_review"])
        if request.method == "PUT" and path.endswith("/pulls/7/merge"):
            return httpx.Response(200, json=GH["merge"])
        if request.method == "POST" and path.endswith("/pulls"):
            return httpx.Response(201, json=GH["created_pull"])
        if path.endswith("/check-runs"):
            return httpx.Response(200, json=GH["check_runs"])
        if path.endswith("/status"):
            return httpx.Response(200, json=GH["combined_status"])
        if path.endswith("/pulls/7"):
            return httpx.Response(200, json=GH["pull"])
        return httpx.Response(404, json={"message": f"unhandled {path}"})

    repo = GitHubRepo("example-org", "example-repo", credentials=StaticCredentialSource("tok"),
                      allow_external=True, sleep=lambda s: None)
    repo._client = httpx.Client(base_url="https://api.github.com", headers=repo._client.headers,
                                transport=httpx.MockTransport(handler))
    return repo


def test_github_post_comment_vote_merge_create_and_checks() -> None:
    from adra.connectors.base import CompletionOptions, DraftComment, OperationUnsupported

    writes: list = []
    repo = _gh(writes)
    anchored = repo.post_comment(DraftComment(id="d1", pr_number=7, body="b", path="src/settle.py",
                                              line=3))
    body = json.loads(writes[-1].content)
    assert body == {"body": "b", "commit_id": GH["pull"]["head"]["sha"], "path": "src/settle.py",
                    "line": 3, "side": "RIGHT"}
    assert anchored.provider_id == "200" and anchored.web_url.endswith("#discussion_r200")
    repo.post_comment(DraftComment(id="d2", pr_number=7, body="r", reply_to_thread="100",
                                   kind="reply"))
    assert writes[-1].url.path.endswith("/pulls/7/comments/100/replies")
    general = repo.post_comment(DraftComment(id="d3", pr_number=7, body="g", kind="summary"))
    assert writes[-1].url.path.endswith("/issues/7/comments") and general.provider_id == "300"
    repo.vote(7, "reject", body="blocking findings")
    assert json.loads(writes[-1].content)["event"] == "REQUEST_CHANGES"
    with pytest.raises(OperationUnsupported):
        repo.vote(7, "none")
    done = repo.complete(7, CompletionOptions(merge_strategy="squash"))
    merge = json.loads(writes[-1].content)
    assert merge["merge_method"] == "squash" and merge["sha"] == GH["pull"]["head"]["sha"]
    assert done.status == "completed" and done.merge_commit.startswith("4444")
    with pytest.raises(OperationUnsupported) as info:
        repo.set_auto_complete(7)
    assert "github" in str(info.value) and "set_auto_complete" in str(info.value)
    with pytest.raises(OperationUnsupported):
        repo.link_work_item(7, 1)
    created = repo.create_pull_request("feature/eta", "main", "feat: add eta", draft=True)
    assert json.loads(writes[-1].content)["draft"] is True and created.number == 9
    checks = {c.name: c for c in repo.get_checks(7)}
    assert checks["build"].state == "succeeded" and checks["lint"].state == "pending"
    assert checks["legacy-ci"].kind == "status" and checks["legacy-ci"].state == "failed"


def test_github_merge_is_not_retried_and_writes_need_a_credential() -> None:
    from adra.connectors.base import CompletionOptions, ConnectorUnavailable, ProviderHTTPError
    from adra.connectors.credentials import NoCredentialSource
    from adra.connectors.github import GitHubRepo

    calls: list = []

    def handler(request):
        calls.append(request)
        if request.method == "GET":
            return httpx.Response(200, json=GH["pull"])
        return httpx.Response(502)

    repo = GitHubRepo("o", "r", token="tok", allow_external=True, sleep=lambda s: None)
    repo._client = httpx.Client(base_url="https://api.github.com", headers=repo._client.headers,
                                transport=httpx.MockTransport(handler))
    with pytest.raises(ProviderHTTPError):
        repo.complete(7, CompletionOptions())
    assert [r.method for r in calls].count("PUT") == 1
    anonymous = GitHubRepo("o", "r", credentials=NoCredentialSource(), allow_external=True)
    with pytest.raises(ConnectorUnavailable):
        anonymous.create_pull_request("a", "main", "t")
