"""Real GitHub connector (REST over httpx, API version 2022-11-28).

Every call goes through the shared transport (:mod:`adra.connectors.transport`): retry
with backoff on 429 and 5xx (a secondary rate limit answers 403 or 429 with
``retry-after``; a 403 is never retried) for idempotent requests only, and paging that
follows ``Link: rel="next"`` to the end with a reported cap.

Reads: pull requests (head and base SHA, the draft flag, status, requested reviewers, the
browser URL), review-comment threads (grouped by reply; the REST API has no resolved state,
so the status is ``unknown``), iterations (the head commits in order), the line-level diff
of the latest iteration, and checks (check runs and the combined commit status). Gated
writes (``allow_external=True``): post a draft comment, vote (a review), merge, create a
pull request, create an issue. Auto-merge (GraphQL only) and work-item links have no REST
operation: they raise :class:`~adra.connectors.base.OperationUnsupported`.

The token comes from a credential source (:mod:`adra.connectors.credentials`) or is passed
in, and is never logged. Without a source and a token the conventional ``GITHUB_TOKEN`` /
``GH_TOKEN`` variables are read once, at construction.

API reference (docs.github.com, apiVersion=2022-11-28, read 2026-12-17): pulls, pulls
reviews, pulls review comments, checks runs, commit statuses, pagination, rate limits.
"""

from __future__ import annotations

import warnings
from typing import Any

from adra.connectors.base import (
    Check,
    CompletionOptions,
    CompletionResult,
    ConnectorUnavailable,
    Diff,
    DraftComment,
    Issue,
    Iteration,
    OperationUnsupported,
    PostedComment,
    PullRequest,
    Reviewer,
    Thread,
    ThreadComment,
    WorkItemLink,
    now_utc,
)
from adra.connectors.credentials import CredentialSource, env_source
from adra.connectors.transport import HttpTransport, RetryPolicy
from adra.health import Health, http_status_health, timed

_API = "https://api.github.com"
_JSON = "application/vnd.github+json"
_DIFF = "application/vnd.github.v3.diff"
_VER = "2022-11-28"

_EVENTS = {"approve": "APPROVE", "approve-with-suggestions": "APPROVE",
           "reject": "REQUEST_CHANGES", "wait-for-author": "REQUEST_CHANGES"}
_MERGE = {"merge": "merge", "squash": "squash", "rebase": "rebase"}
_CONCLUSION = {"success": "succeeded", "failure": "failed", "timed_out": "failed",
               "cancelled": "failed", "action_required": "failed", "startup_failure": "failed",
               "neutral": "not-applicable", "skipped": "not-applicable"}
_STATUS = {"success": "succeeded", "failure": "failed", "error": "error", "pending": "pending"}


class GitHubRepo:
    """A single GitHub repository as a :class:`~adra.connectors.base.RepoProvider`."""

    name = "github"

    def __init__(self, owner: str, repo: str, token: str | None = None,
                 allow_external: bool = False, *,
                 credentials: CredentialSource | None = None, retry: RetryPolicy | None = None,
                 sleep: Any = None, page_size: int = 100, page_cap: int = 5000) -> None:
        try:
            import httpx
        except ImportError as exc:  # pragma: no cover - only when extra missing
            raise RuntimeError("the GitHub connector requires `pip install adra[github]` (httpx).") from exc
        self.owner = owner
        self.repo = repo
        self.allow_external = allow_external
        if not token:
            source = credentials if credentials is not None else env_source("github")
            cred = source.resolve()
            token = cred.value() if cred is not None else None
        self._token = token or None
        headers = {"Accept": _JSON, "X-GitHub-Api-Version": _VER, "User-Agent": "adra"}
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        self._http = httpx
        self._client = httpx.Client(base_url=_API, headers=headers, timeout=30.0)
        self.transport = HttpTransport(lambda: self._client, self.name, policy=retry,
                                       sleep=sleep)
        self.page_size = page_size
        self.page_cap = page_cap

    def _base(self) -> str:
        return f"/repos/{self.owner}/{self.repo}"

    def _get(self, path: str, params: dict | None = None, **kw: Any) -> Any:
        return self.transport.request("GET", path, params=params, **kw)

    def _list(self, path: str, params: dict | None = None) -> list:
        return self.transport.paginate_link(path, {"per_page": self.page_size, **(params or {})},
                                            cap=self.page_cap)

    # ---- reads -------------------------------------------------------------------------
    def health(self) -> Health:
        """Read the repository (``GET /repos/{owner}/{repo}``); no write, no side effect."""
        def probe() -> tuple[str, str]:
            r = self._client.get(self._base())
            status, reason = http_status_health(r.status_code, f"GitHub {self.owner}/{self.repo}")
            if status == "unavailable" and not self._token:
                reason += " (no token configured; a private repository needs one)"
            return status, reason
        return timed(f"github:{self.owner}/{self.repo}", probe)

    def _to_pr(self, j: dict, **extra: Any) -> PullRequest:
        if j.get("state") == "open":
            status = "open"
        elif j.get("state") == "closed":
            status = "completed" if j.get("merged") or j.get("merged_at") else "abandoned"
        else:
            status = "unknown"
        reviewers = [Reviewer(id=str(r.get("id", "")), name=r.get("login", ""))
                     for r in j.get("requested_reviewers") or []]
        return PullRequest(
            number=j.get("number", 0), title=j.get("title", ""),
            source_branch=(j.get("head") or {}).get("ref", ""),
            target_branch=(j.get("base") or {}).get("ref", ""),
            author=(j.get("user") or {}).get("login", ""), body=j.get("body") or "",
            url=j.get("html_url", ""), api_url=j.get("url", ""),
            head_sha=(j.get("head") or {}).get("sha", ""),
            base_sha=(j.get("base") or {}).get("sha", ""), is_draft=bool(j.get("draft", False)),
            status=status, reviewers=reviewers, **extra)

    def get_pull_request(self, number: int) -> PullRequest:
        j = self._get(f"{self._base()}/pulls/{number}").json()
        diff = self._get(f"{self._base()}/pulls/{number}", headers={"Accept": _DIFF}).text
        files = [f["filename"] for f in self._list(f"{self._base()}/pulls/{number}/files")
                 if isinstance(f, dict) and "filename" in f]
        return self._to_pr(j, diff=diff, files=files)

    def list_pull_requests(self, state: str = "open") -> list[PullRequest]:
        rows = self._list(f"{self._base()}/pulls", {"state": state})
        out = type(rows)(self._to_pr(j) for j in rows)
        return out.mark(truncated=rows.truncated, cap=rows.cap, pages=rows.pages,
                        reason=rows.reason)

    def list_threads(self, number: int) -> list[Thread]:
        """Review comments grouped into threads by ``in_reply_to_id``."""
        roots: dict[int, dict] = {}
        order: list[int] = []
        replies: list[dict] = []
        for c in self._list(f"{self._base()}/pulls/{number}/comments"):
            if c.get("in_reply_to_id"):
                replies.append(c)
            else:
                roots[c["id"]] = {"root": c, "comments": [c]}
                order.append(c["id"])
        for c in replies:
            if c["in_reply_to_id"] in roots:
                roots[c["in_reply_to_id"]]["comments"].append(c)
        out = []
        for rid in order:
            root = roots[rid]["root"]
            out.append(Thread(
                id=str(rid), status="unknown", path=root.get("path"), line=root.get("line"),
                web_url=root.get("html_url", ""),
                comments=[ThreadComment(
                    id=str(c["id"]), author=(c.get("user") or {}).get("login", ""),
                    body=c.get("body") or "", created_at=c.get("created_at") or "",
                    parent_id=str(c["in_reply_to_id"]) if c.get("in_reply_to_id") else None)
                    for c in roots[rid]["comments"]]))
        return out

    def list_iterations(self, number: int) -> list[Iteration]:
        """The pull request's commits in order, one iteration each."""
        out = []
        for i, c in enumerate(self._list(f"{self._base()}/pulls/{number}/commits"), 1):
            commit = c.get("commit") or {}
            out.append(Iteration(id=i, head_sha=c.get("sha", ""),
                                 created_at=(commit.get("committer") or {}).get("date", ""),
                                 description=(commit.get("message") or "").splitlines()[0]
                                 if commit.get("message") else ""))
        return out

    def get_diff(self, number: int, iteration: int | None = None) -> Diff:
        """The line-level diff of the pull request (its latest iteration)."""
        from adra.tools.diff_lines import parse_unified

        if iteration is not None:
            its = self.list_iterations(number)
            if not its or iteration != its[-1].id:
                raise OperationUnsupported(self.name, "get_diff",
                                           "only the latest iteration's diff is read")
        pr = self.get_pull_request(number)
        return Diff(number=number, iteration=iteration, base_sha=pr.base_sha,
                    head_sha=pr.head_sha, files=parse_unified(pr.diff))

    def get_checks(self, number: int) -> list[Check]:
        head = self._get(f"{self._base()}/pulls/{number}").json().get("head", {}).get("sha", "")
        runs = self._get(f"{self._base()}/commits/{head}/check-runs").json()
        checks = [Check(name=r.get("name", ""), kind="ci",
                        state=(_CONCLUSION.get(r.get("conclusion") or "", "unknown")
                               if r.get("status") == "completed" else "pending"),
                        url=r.get("html_url") or "")
                  for r in runs.get("check_runs", [])]
        combined = self._get(f"{self._base()}/commits/{head}/status").json()
        checks += [Check(name=s.get("context", ""), kind="status",
                         state=_STATUS.get(s.get("state", ""), "unknown"),
                         url=s.get("target_url") or "")
                   for s in combined.get("statuses", [])]
        return checks

    # ---- gated writes ------------------------------------------------------------------
    def _require_write(self, operation: str = "write") -> None:
        if not self.allow_external:
            raise PermissionError(
                f"write blocked ({operation}): set allow_external=True (and confirm) to change "
                "a pull request")
        if not self._token:
            raise ConnectorUnavailable(f"github: no token configured for {operation}")

    def _post(self, path: str, body: dict, *, method: str = "POST") -> dict:
        r = self.transport.request(method, path, json=body, idempotent=False)
        return r.json() if r.content else {}

    def post_comment(self, draft: DraftComment) -> PostedComment:
        """Post a draft: a review comment on ``path``/``line`` of the head commit, a reply
        to ``reply_to_thread``, or a general comment (gated write; never retried)."""
        self._require_write("post_comment")
        n = draft.pr_number
        if draft.reply_to_thread:
            j = self._post(f"{self._base()}/pulls/{n}/comments/{draft.reply_to_thread}/replies",
                           {"body": draft.body})
            thread = str(draft.reply_to_thread)
        elif draft.path:
            head = self._get(f"{self._base()}/pulls/{n}").json().get("head", {}).get("sha", "")
            j = self._post(f"{self._base()}/pulls/{n}/comments",
                           {"body": draft.body, "commit_id": head, "path": draft.path,
                            "line": int(draft.line or 1), "side": "RIGHT"})
            thread = str(j.get("id", ""))
        else:
            j = self._post(f"{self._base()}/issues/{n}/comments", {"body": draft.body})
            thread = None
        return PostedComment(draft_id=draft.id, run_id=draft.run_id, provider=self.name,
                             pr_number=n, provider_id=str(j.get("id", "")), thread_id=thread,
                             web_url=j.get("html_url", ""), api_url=j.get("url", ""),
                             posted_at=now_utc())

    def comment_on_pull_request(self, number: int, body: str) -> str:
        """Deprecated 2026-12-17: build a :class:`DraftComment` and call
        :meth:`post_comment`. Kept as a thin wrapper; returns the comment's browser URL."""
        warnings.warn("comment_on_pull_request is deprecated since 2026-12-17; build a "
                      "DraftComment and call post_comment", DeprecationWarning, stacklevel=2)
        return self.post_comment(DraftComment(id="adhoc", pr_number=number, body=body,
                                              kind="summary")).web_url

    def vote(self, number: int, vote: str, *, reviewer_id: str | None = None,
             body: str = "") -> Reviewer:
        """Submit a review: approve or request changes (gated write). GitHub has no
        neutral vote: ``none`` is unsupported."""
        if vote not in _EVENTS:
            raise OperationUnsupported(self.name, "vote",
                                       f"vote {vote!r} has no review event on GitHub")
        self._require_write("vote")
        j = self._post(f"{self._base()}/pulls/{number}/reviews",
                       {"event": _EVENTS[vote], "body": body})
        user = j.get("user") or {}
        return Reviewer(id=str(user.get("id", "")), name=user.get("login", ""),
                        vote="approve" if _EVENTS[vote] == "APPROVE" else "wait-for-author")

    def complete(self, number: int, options: CompletionOptions | None = None) -> CompletionResult:
        """Merge the pull request at its current head (gated write; never retried)."""
        options = options or CompletionOptions()
        if options.merge_strategy not in _MERGE:
            raise OperationUnsupported(self.name, "complete",
                                       f"merge strategy {options.merge_strategy!r}")
        if options.delete_source_branch or options.transition_work_items:
            raise OperationUnsupported(self.name, "complete", "the merge endpoint neither "
                                       "deletes the branch nor transitions work items")
        self._require_write("complete")
        pr = self._get(f"{self._base()}/pulls/{number}").json()
        body: dict[str, Any] = {"merge_method": _MERGE[options.merge_strategy],
                                "sha": (pr.get("head") or {}).get("sha", "")}
        if options.merge_commit_message:
            body["commit_message"] = options.merge_commit_message
        j = self._post(f"{self._base()}/pulls/{number}/merge", body, method="PUT")
        return CompletionResult(number=number, status="completed" if j.get("merged") else "open",
                                merge_commit=j.get("sha", ""), web_url=pr.get("html_url", ""))

    def set_auto_complete(self, number: int, enabled: bool = True,
                          options: CompletionOptions | None = None, *,
                          set_by_id: str | None = None) -> PullRequest:
        raise OperationUnsupported(self.name, "set_auto_complete",
                                   "auto-merge is exposed only by the GraphQL API "
                                   "(enablePullRequestAutoMerge)")

    def link_work_item(self, number: int, work_item_id: int) -> WorkItemLink:
        raise OperationUnsupported(self.name, "link_work_item", "GitHub has no work items")

    def create_pull_request(self, source_branch: str, target_branch: str, title: str,
                            body: str = "", *, draft: bool = False,
                            work_items: tuple[int, ...] = ()) -> PullRequest:
        """Create a pull request, optionally as a draft (gated write)."""
        if work_items:
            raise OperationUnsupported(self.name, "create_pull_request",
                                       "GitHub has no work items to link")
        self._require_write("create_pull_request")
        return self._to_pr(self._post(f"{self._base()}/pulls", {
            "title": title, "head": source_branch, "base": target_branch, "body": body,
            "draft": draft}))

    def create_issue(self, title: str, body: str) -> Issue:
        self._require_write("create_issue")
        j = self._post(f"{self._base()}/issues", {"title": title, "body": body})
        return Issue(number=j["number"], title=j.get("title", title), url=j.get("html_url", ""))
