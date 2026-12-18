"""Real Azure DevOps connector (REST API 7.1 over httpx).

A thin, fully-owned REST client (ADR-0008: the official ``azure-devops`` SDK is a stale,
sync-only, untyped beta with no native Entra auth, so the few endpoints needed are owned
here). Every call goes through the shared transport (:mod:`adra.connectors.transport`):
retry with backoff on 429 and 5xx for idempotent requests only, and paging to the end of a
list with a reported cap.

Reads: pull requests (head and base SHA, draft flag, status, reviewers with votes, the
browser URL), threads, iterations, the line-level content diff of an iteration (file
content at the base and head commits, compared line by line; a file too big, binary or
unavailable is reported as skipped with the reason), and checks (statuses and policy
evaluations). Gated writes (``allow_external=True``, a deliberate, human-confirmed action):
post a draft comment, vote, complete, set auto-complete, create a pull request, link a
work item, create a work item.

Auth is a Personal Access Token (Basic auth, empty username) or an Entra bearer token,
from a credential source (:mod:`adra.connectors.credentials`) or passed in; it is never
logged. Without a source and a token the conventional PAT variables are read once, at
construction.

API reference (Microsoft Learn, REST 7.1, read 2026-12-17):
- pull requests:   GET  .../git/repositories/{repo}/pullrequests[/{id}]
- threads:         GET  .../pullRequests/{id}/threads; POST (gated) new thread or
                   POST .../threads/{threadId}/comments (reply)
- iterations:      GET  .../pullRequests/{id}/iterations
- iteration diff:  GET  .../pullRequests/{id}/iterations/{i}/changes ($top, $skip,
                   nextSkip/nextTop)
- item content:    GET  .../git/repositories/{repo}/items?path=&versionDescriptor.version=
                   &versionDescriptor.versionType=commit&includeContent=true
- statuses:        GET  .../pullRequests/{id}/statuses
- policies:        GET  /{org}/{project}/_apis/policy/evaluations?artifactId=
                   vstfs:///CodeReview/CodeReviewId/{projectId}/{id} (7.1-preview.1)
- vote:            PUT  .../pullRequests/{id}/reviewers/{reviewerId}     (gated)
- complete, auto-complete: PATCH .../pullrequests/{id}                   (gated)
- create:          POST .../pullrequests                                  (gated)
- link work item:  PATCH /{org}/{project}/_apis/wit/workitems/{id}        (gated)
"""

from __future__ import annotations

import base64
import difflib
import json
import warnings
from typing import Any

from adra.connectors.base import (
    Check,
    CompletionOptions,
    CompletionResult,
    ConnectorUnavailable,
    Diff,
    DraftComment,
    FileChange,
    Issue,
    Iteration,
    LineChange,
    PostedComment,
    PullRequest,
    Reviewer,
    Thread,
    ThreadComment,
    WorkItemLink,
    now_utc,
)
from adra.connectors.credentials import CredentialSource, EnvCredentialSource
from adra.connectors.transport import HttpTransport, RetryPolicy
from adra.health import Health, http_status_health, timed, unavailable

_API_VERSION = "7.1"
_POLICY_API_VERSION = "7.1-preview.1"
_DEFAULT_BASE = "https://dev.azure.com"
_ZERO_ID = "00000000-0000-0000-0000-000000000000"

_VOTE_FROM = {10: "approve", 5: "approve-with-suggestions", 0: "none",
              -5: "wait-for-author", -10: "reject"}
_VOTE_TO = {v: k for k, v in _VOTE_FROM.items()}
_PR_STATUS = {"active": "open", "completed": "completed", "abandoned": "abandoned"}
_THREAD_STATUS = {"active": "active", "fixed": "fixed", "closed": "closed",
                  "wontFix": "wont-fix", "byDesign": "by-design", "pending": "pending"}
_STATUS_STATE = {"pending": "pending", "succeeded": "succeeded", "failed": "failed",
                 "error": "error", "notApplicable": "not-applicable"}
_POLICY_STATE = {"queued": "pending", "running": "pending", "approved": "succeeded",
                 "rejected": "failed", "notApplicable": "not-applicable", "broken": "error"}
_MERGE = {"merge": "noFastForward", "squash": "squash", "rebase": "rebase",
          "rebase-merge": "rebaseMerge"}
_CHANGE = {"add": "add", "edit": "edit", "delete": "delete", "rename": "rename"}


class AzureDevOpsRepo:
    """A single Azure DevOps Git repository as a :class:`RepoProvider`.

    ``repo`` is the repository name or id; ``organization`` + ``project`` scope it.
    ``base_url`` defaults to the cloud (``https://dev.azure.com``); point it at an
    on-prem Azure DevOps Server collection URL when needed. ``page_size`` and ``page_cap``
    bound the paging (a list cut by the cap is flagged ``truncated``); ``max_file_bytes``
    bounds the content read per file for the line-level diff.
    """

    name = "azure_devops"

    def __init__(
        self,
        organization: str,
        project: str,
        repo: str,
        token: str | None = None,
        *,
        bearer: bool = False,
        base_url: str | None = None,
        allow_external: bool = False,
        credentials: CredentialSource | None = None,
        retry: RetryPolicy | None = None,
        sleep: Any = None,
        page_size: int = 100,
        page_cap: int = 5000,
        max_file_bytes: int = 1_000_000,
    ) -> None:
        try:
            import httpx
        except ImportError as exc:  # pragma: no cover - only when extra missing
            raise RuntimeError(
                "the Azure DevOps connector requires `pip install adra[azuredevops]` (httpx)."
            ) from exc
        self.organization = organization
        self.project = project
        self.repo = repo
        self.allow_external = allow_external
        if not token:
            source = credentials if credentials is not None else EnvCredentialSource(
                "AZURE_DEVOPS_EXT_PAT", "AZURE_DEVOPS_PAT", "AZURE_DEVOPS_TOKEN")
            self.credential_source = getattr(source, "name", type(source).__name__)
            cred = source.resolve()
            if cred is not None:
                token = cred.value()
                bearer = bearer or cred.kind == "bearer"
        else:
            self.credential_source = "token"
        self._token = token or None
        self.base_url = (base_url or _DEFAULT_BASE).rstrip("/")
        headers = {"Accept": "application/json", "User-Agent": "adra"}
        if self._token:
            if bearer:
                headers["Authorization"] = f"Bearer {self._token}"
            else:
                # PAT: HTTP Basic with an empty username (Azure DevOps convention).
                pair = base64.b64encode(f":{self._token}".encode()).decode()
                headers["Authorization"] = f"Basic {pair}"
        self._http = httpx
        self._client = httpx.Client(base_url=self.base_url, headers=headers, timeout=30.0)
        self.transport = HttpTransport(lambda: self._client, self.name, policy=retry,
                                       sleep=sleep)
        self.page_size = page_size
        self.page_cap = page_cap
        self.max_file_bytes = max_file_bytes

    # ---- url helpers -------------------------------------------------------------------
    def _proj(self) -> str:
        return f"/{self.organization}/{self.project}/_apis"

    def _git(self) -> str:
        return f"{self._proj()}/git/repositories/{self.repo}"

    def _pr(self, number: int) -> str:
        return f"{self._git()}/pullrequests/{number}"

    def _v(self, params: dict | None = None, version: str = _API_VERSION) -> dict:
        params = dict(params or {})
        params["api-version"] = version
        return params

    def _repo_web(self, repository: dict | None = None) -> str:
        web = (repository or {}).get("webUrl")
        return (web or f"{self.base_url}/{self.organization}/{self.project}/_git/{self.repo}"
                ).rstrip("/")

    def _pr_web(self, number: int, repository: dict | None = None) -> str:
        return f"{self._repo_web(repository)}/pullrequest/{number}"

    def _need_credential(self, what: str) -> None:
        if not self._token:
            raise ConnectorUnavailable(
                f"azure_devops: no credential configured (source: {self.credential_source}) "
                f"for {what}; use a PAT, the Azure CLI bearer or a static token")

    def _get(self, path: str, params: dict | None = None, version: str = _API_VERSION) -> Any:
        self._need_credential(f"GET {path}")
        return self.transport.request("GET", path, params=self._v(params, version)).json()

    # ---- reads -------------------------------------------------------------------------
    def health(self) -> Health:
        """Read the project (``GET /{org}/_apis/projects/{project}``); without a credential
        it is ``unavailable`` without a request."""
        target = f"azure_devops:{self.organization}/{self.project}"
        if not self._token:
            return unavailable(target, f"no credential configured (source: "
                                       f"{self.credential_source}); use a PAT, the Azure CLI "
                                       "bearer or a static token")

        def probe() -> tuple[str, str]:
            r = self._client.get(f"/{self.organization}/_apis/projects/{self.project}",
                                 params=self._v())
            return http_status_health(r.status_code, f"Azure DevOps project {self.project}")
        return timed(target, probe)

    def list_repositories(self) -> list[dict]:
        """List repositories in the project (id + name + default branch + url)."""
        body = self._get(f"{self._proj()}/git/repositories")
        return [{"id": j.get("id", ""), "name": j.get("name", ""),
                 "default_branch": j.get("defaultBranch", ""),
                 "url": j.get("webUrl") or j.get("remoteUrl", "")}
                for j in body.get("value", [])]

    def list_pull_requests(self, state: str = "open") -> list[PullRequest]:
        """Every pull request in ``state`` (paged to the end; a list cut by the cap carries
        ``truncated``)."""
        self._need_credential("list_pull_requests")
        status = {"open": "active", "closed": "completed", "all": "all"}.get(state, state)
        rows = self.transport.paginate_ado(
            f"{self._git()}/pullrequests", self._v({"searchCriteria.status": status}),
            top=self.page_size, cap=self.page_cap)
        out = type(rows)(self._to_pr(j) for j in rows)
        return out.mark(truncated=rows.truncated, cap=rows.cap, pages=rows.pages,
                        reason=rows.reason)

    def get_pull_request(self, number: int) -> PullRequest:
        """The pull request with its latest iteration's line-level diff (threads are read
        on demand with :meth:`list_threads`)."""
        pr = self._to_pr(self._get(self._pr(number)))
        iterations = self.list_iterations(number)
        diff = self._diff(number, iterations, None)
        return pr.model_copy(update={"files": [f.path for f in diff.files],
                                     "diff": diff.unified(), "iterations": iterations})

    def _to_pr(self, j: dict) -> PullRequest:
        number = j.get("pullRequestId", 0)
        reviewers = [Reviewer(id=str(r.get("id", "")), name=r.get("displayName", ""),
                              vote=_VOTE_FROM.get(int(r.get("vote") or 0), "none"),
                              required=bool(r.get("isRequired", False)))
                     for r in j.get("reviewers") or []]
        return PullRequest(
            number=number, title=j.get("title", ""),
            source_branch=_short_ref(j.get("sourceRefName", "")),
            target_branch=_short_ref(j.get("targetRefName", "")),
            author=(j.get("createdBy") or {}).get("displayName", ""),
            body=j.get("description") or "",
            url=self._pr_web(number, j.get("repository")), api_url=j.get("url", ""),
            head_sha=(j.get("lastMergeSourceCommit") or {}).get("commitId", ""),
            base_sha=(j.get("lastMergeTargetCommit") or {}).get("commitId", ""),
            is_draft=bool(j.get("isDraft", False)),
            status=_PR_STATUS.get(j.get("status", ""), "unknown"), reviewers=reviewers)

    def list_threads(self, number: int) -> list[Thread]:
        """The comment threads of a pull request (deleted comments left out)."""
        body = self._get(f"{self._pr(number)}/threads")
        web = self._pr_web(number)
        out = []
        for t in body.get("value", []):
            ctx = t.get("threadContext") or {}
            start = ctx.get("rightFileStart") or {}
            comments = [ThreadComment(
                id=str(c.get("id", "")), author=(c.get("author") or {}).get("displayName", ""),
                body=c.get("content") or "", created_at=c.get("publishedDate") or "",
                kind=c.get("commentType") or "text",
                parent_id=str(c["parentCommentId"]) if c.get("parentCommentId") else None)
                for c in t.get("comments") or [] if not c.get("isDeleted")]
            out.append(Thread(
                id=str(t.get("id", "")), status=_THREAD_STATUS.get(t.get("status", ""), "unknown"),
                path=(ctx.get("filePath") or "").lstrip("/") or None,
                line=start.get("line"), comments=comments,
                web_url=f"{web}?discussionId={t.get('id', '')}"))
        return out

    def list_iterations(self, number: int) -> list[Iteration]:
        body = self._get(f"{self._pr(number)}/iterations")
        out = []
        for it in body.get("value", []):
            out.append(Iteration(
                id=int(it.get("id", 0)),
                head_sha=(it.get("sourceRefCommit") or {}).get("commitId", ""),
                base_sha=((it.get("commonRefCommit") or {}).get("commitId", "")
                          or (it.get("targetRefCommit") or {}).get("commitId", "")),
                created_at=it.get("createdDate") or "", description=it.get("description") or ""))
        return sorted(out, key=lambda i: i.id)

    def get_diff(self, number: int, iteration: int | None = None) -> Diff:
        """The line-level diff of the latest iteration (or of ``iteration``) against the
        pull request's base."""
        return self._diff(number, self.list_iterations(number), iteration)

    def _diff(self, number: int, iterations: list[Iteration], iteration: int | None) -> Diff:
        if not iterations:
            return Diff(number=number)
        if iteration is None:
            target = iterations[-1]
        else:
            target = next((i for i in iterations if i.id == iteration), None)
            if target is None:
                raise KeyError(f"pull request {number} has no iteration {iteration}; "
                               f"iterations: {[i.id for i in iterations]}")
        entries = self.transport.paginate_ado(
            f"{self._pr(number)}/iterations/{target.id}/changes", self._v(),
            items_key="changeEntries", top=self.page_size, cap=self.page_cap)
        files = [self._file_change(e, target) for e in entries]
        return Diff(number=number, iteration=target.id, base_sha=target.base_sha,
                    head_sha=target.head_sha, files=[f for f in files if f is not None])

    def _file_change(self, entry: dict, it: Iteration) -> FileChange | None:
        item = entry.get("item") or {}
        path = item.get("path") or ""
        if not path or item.get("isFolder"):
            return None
        kind = str(entry.get("changeType") or "edit").split(",")[0].strip()
        change = _CHANGE.get(kind, "other")
        rel = path.lstrip("/")
        old_path = (entry.get("originalPath") or "").lstrip("/") or None
        old_text = new_text = ""
        if change != "add":
            ok, old_text, why = self._content(entry.get("originalPath") or path, it.base_sha)
            if not ok:
                return FileChange(path=rel, change_type=change, old_path=old_path, skipped=True,
                                  skip_reason=why)
        if change != "delete":
            ok, new_text, why = self._content(path, it.head_sha)
            if not ok:
                return FileChange(path=rel, change_type=change, old_path=old_path, skipped=True,
                                  skip_reason=why)
        return FileChange(path=rel, change_type=change, old_path=old_path,
                          lines=line_changes(old_text, new_text))

    def _content(self, path: str, commit: str) -> tuple[bool, str, str]:
        """``(ok, text, reason)`` for the content of ``path`` at ``commit``."""
        if not commit:
            return False, "", "content unavailable: the iteration names no commit"
        try:
            body = self._get(f"{self._git()}/items", {
                "path": path, "versionDescriptor.version": commit,
                "versionDescriptor.versionType": "commit", "includeContent": "true",
                "$format": "json"})
        except Exception as exc:  # noqa: BLE001 - reported as the skip reason
            return False, "", f"content unavailable: {exc}"
        text = body.get("content") if isinstance(body, dict) else None
        if text is None:
            return False, "", "content unavailable: no content in the item response"
        size = len(text.encode("utf-8", "surrogatepass"))
        if size > self.max_file_bytes:
            return False, "", (f"content of {size} bytes is over the "
                               f"{self.max_file_bytes}-byte limit")
        if "\x00" in text:
            return False, "", "binary content"
        return True, text, ""

    def get_checks(self, number: int) -> list[Check]:
        """Statuses posted on the pull request and its branch policy evaluations."""
        pr = self._get(self._pr(number))
        checks = [Check(name=(s.get("context") or {}).get("name", "") or "status",
                        kind="status", state=_STATUS_STATE.get(s.get("state", ""), "unknown"),
                        url=s.get("targetUrl") or "")
                  for s in self._get(f"{self._pr(number)}/statuses").get("value", [])]
        project_id = ((pr.get("repository") or {}).get("project") or {}).get("id")
        if project_id:
            artifact = f"vstfs:///CodeReview/CodeReviewId/{project_id}/{number}"
            body = self._get(f"{self._proj()}/policy/evaluations", {"artifactId": artifact},
                             version=_POLICY_API_VERSION)
            for ev in body.get("value", []):
                cfg = ev.get("configuration") or {}
                checks.append(Check(
                    name=((cfg.get("type") or {}).get("displayName") or "policy"), kind="policy",
                    state=_POLICY_STATE.get(ev.get("status", ""), "unknown"),
                    required=cfg.get("isBlocking")))
        return checks

    # ---- gated writes ------------------------------------------------------------------
    def _require_write(self, operation: str = "write") -> None:
        if not self.allow_external:
            raise PermissionError(
                f"write blocked ({operation}): set allow_external=True (and confirm) to change "
                "a pull request")
        self._need_credential(operation)

    def _send(self, method: str, path: str, body: Any, *, version: str = _API_VERSION,
              patch: bool = False) -> Any:
        if patch:
            r = self.transport.request(method, path, params=self._v(None, version),
                                       content=json.dumps(body),
                                       headers={"Content-Type": "application/json-patch+json"})
        else:
            r = self.transport.request(method, path, params=self._v(None, version), json=body)
        return r.json() if r.content else {}

    def post_comment(self, draft: DraftComment) -> PostedComment:
        """Post a draft as a new thread (anchored at ``path``/``line`` when set) or as a
        reply to ``reply_to_thread`` (gated write; never retried)."""
        self._require_write("post_comment")
        n = draft.pr_number
        if draft.reply_to_thread:
            body = {"content": draft.body, "parentCommentId": 1, "commentType": "text"}
            j = self._send("POST", f"{self._pr(n)}/threads/{draft.reply_to_thread}/comments",
                           body)
            thread_id = str(draft.reply_to_thread)
            provider_id = str(j.get("id", ""))
        else:
            body: dict[str, Any] = {
                "comments": [{"parentCommentId": 0, "content": draft.body,
                              "commentType": "text"}],
                "status": "active"}
            if draft.path:
                pos = {"line": int(draft.line or 1), "offset": 1}
                body["threadContext"] = {"filePath": "/" + draft.path.lstrip("/"),
                                         "rightFileStart": pos, "rightFileEnd": pos}
            j = self._send("POST", f"{self._pr(n)}/threads", body)
            thread_id = provider_id = str(j.get("id", ""))
        return PostedComment(
            draft_id=draft.id, run_id=draft.run_id, provider=self.name, pr_number=n,
            provider_id=provider_id, thread_id=thread_id,
            web_url=f"{self._pr_web(n)}?discussionId={thread_id}",
            api_url=f"{self.base_url}{self._pr(n)}/threads/{thread_id}", posted_at=now_utc())

    def comment_on_pull_request(self, number: int, body: str) -> str:
        """Deprecated 2026-12-17: build a :class:`DraftComment` and call
        :meth:`post_comment`. Kept as a thin wrapper; returns the thread's REST URL."""
        warnings.warn("comment_on_pull_request is deprecated since 2026-12-17; build a "
                      "DraftComment and call post_comment", DeprecationWarning, stacklevel=2)
        posted = self.post_comment(DraftComment(id="adhoc", pr_number=number, body=body,
                                                kind="summary"))
        return posted.api_url

    def vote(self, number: int, vote: str, *, reviewer_id: str | None = None,
             body: str = "") -> Reviewer:
        """Cast ``vote`` as reviewer ``reviewer_id`` (gated write; a PUT, retried)."""
        self._require_write("vote")
        if vote not in _VOTE_TO:
            raise ValueError(f"unknown vote {vote!r}; known: {sorted(_VOTE_TO)}")
        if not reviewer_id:
            raise ValueError("azure_devops vote needs reviewer_id (the voting identity's id)")
        j = self._send("PUT", f"{self._pr(number)}/reviewers/{reviewer_id}",
                       {"vote": _VOTE_TO[vote]})
        return Reviewer(id=str(j.get("id", reviewer_id)), name=j.get("displayName", ""),
                        vote=_VOTE_FROM.get(int(j.get("vote") or 0), "none"),
                        required=bool(j.get("isRequired", False)))

    @staticmethod
    def _completion(options: CompletionOptions) -> dict[str, Any]:
        out: dict[str, Any] = {"mergeStrategy": _MERGE[options.merge_strategy],
                               "deleteSourceBranch": options.delete_source_branch,
                               "transitionWorkItems": options.transition_work_items}
        if options.merge_commit_message:
            out["mergeCommitMessage"] = options.merge_commit_message
        return out

    def complete(self, number: int, options: CompletionOptions | None = None) -> CompletionResult:
        """Complete (merge) the pull request at its current source commit (gated write)."""
        self._require_write("complete")
        options = options or CompletionOptions()
        current = self._get(self._pr(number))
        body = {"status": "completed",
                "lastMergeSourceCommit": current.get("lastMergeSourceCommit") or {},
                "completionOptions": self._completion(options)}
        j = self._send("PATCH", self._pr(number), body)
        return CompletionResult(number=number,
                                status=_PR_STATUS.get(j.get("status", ""), "unknown"),
                                merge_commit=(j.get("lastMergeCommit") or {}).get("commitId", ""),
                                web_url=self._pr_web(number, j.get("repository")))

    def set_auto_complete(self, number: int, enabled: bool = True,
                          options: CompletionOptions | None = None, *,
                          set_by_id: str | None = None) -> PullRequest:
        """Turn auto-complete on (as identity ``set_by_id``) or off (gated write)."""
        self._require_write("set_auto_complete")
        if enabled and not set_by_id:
            raise ValueError("azure_devops auto-complete needs set_by_id (an identity id)")
        body: dict[str, Any] = {"autoCompleteSetBy": {"id": set_by_id if enabled else _ZERO_ID}}
        if enabled:
            body["completionOptions"] = self._completion(options or CompletionOptions())
        return self._to_pr(self._send("PATCH", self._pr(number), body))

    def create_pull_request(self, source_branch: str, target_branch: str, title: str,
                            body: str = "", *, draft: bool = False,
                            work_items: tuple[int, ...] = ()) -> PullRequest:
        """Create a pull request, optionally as a draft with linked work items (gated)."""
        self._require_write("create_pull_request")
        payload: dict[str, Any] = {
            "sourceRefName": _full_ref(source_branch), "targetRefName": _full_ref(target_branch),
            "title": title, "description": body, "isDraft": draft}
        if work_items:
            payload["workItemRefs"] = [{"id": str(w)} for w in work_items]
        return self._to_pr(self._send("POST", f"{self._git()}/pullrequests", payload))

    def link_work_item(self, number: int, work_item_id: int) -> WorkItemLink:
        """Link work item ``work_item_id`` to the pull request: a JSON patch adding an
        ``ArtifactLink`` relation whose URL is the pull request's ``artifactId`` (gated)."""
        self._require_write("link_work_item")
        artifact = self._get(self._pr(number)).get("artifactId")
        if not artifact:
            raise ConnectorUnavailable(f"pull request {number} has no artifactId to link")
        ops = [{"op": "add", "path": "/relations/-", "value": {
            "rel": "ArtifactLink", "url": artifact, "attributes": {"name": "Pull Request"}}}]
        j = self._send("PATCH", f"{self._proj()}/wit/workitems/{work_item_id}", ops, patch=True)
        href = ((j.get("_links") or {}).get("html") or {}).get("href", "")
        return WorkItemLink(number=number, work_item_id=work_item_id, web_url=href)

    def create_issue(self, title: str, body: str) -> Issue:
        """Create a work item of type *Issue* in the project (gated write)."""
        self._require_write("create_issue")
        ops = [{"op": "add", "path": "/fields/System.Title", "value": title},
               {"op": "add", "path": "/fields/System.Description", "value": body}]
        j = self._send("POST", f"{self._proj()}/wit/workitems/$Issue", ops, patch=True)
        return Issue(number=j.get("id", 0), title=title,
                     url=((j.get("_links") or {}).get("html") or {}).get("href", j.get("url", "")))


def line_changes(old: str, new: str) -> list[LineChange]:
    """The added and deleted lines between two texts, with old and new line numbers."""
    a, b = old.splitlines(), new.splitlines()
    out: list[LineChange] = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(a=a, b=b, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        if tag in ("replace", "delete"):
            out += [LineChange(kind="delete", old_line=i + 1, text=a[i]) for i in range(i1, i2)]
        if tag in ("replace", "insert"):
            out += [LineChange(kind="add", new_line=j + 1, text=b[j]) for j in range(j1, j2)]
    return out


def _short_ref(ref: str) -> str:
    """``refs/heads/feature/x`` -> ``feature/x``."""
    return ref.removeprefix("refs/heads/") if ref else ""


def _full_ref(branch: str) -> str:
    return branch if branch.startswith("refs/") else f"refs/heads/{branch}"
