"""Connector layer: one Protocol family so the engine runs against a real platform
(GitHub, Azure DevOps, Databricks, Azure) or the self-contained offline emulator,
transparently.

Reads are free; every operation that changes remote state is a **gated write**: it is
listed in :data:`WRITE_OPERATIONS`, marked ``(gated write)`` in the protocol docstrings,
refused unless the adapter was built with ``allow_external=True``, and never called by a
skill. A skill builds draft objects (:class:`DraftComment`, a page set); only the caller
posts or publishes them, behind its own identity check and owner confirmation.

The pull request model (improvement I-16) carries head and base SHA, the draft flag, the
status, reviewers with votes, threads, iterations and the browser URL. Every model here is
a pydantic model; its JSON shape is documented in
``docs/data-contract/06_pull-requests-and-publishing.md``.

This module is dependency-free beyond pydantic; concrete adapters (``httpx``) live in
sibling modules and are imported lazily by :func:`adra.connectors.get_repo_provider`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

if TYPE_CHECKING:
    from adra.health import Health


# --- errors ----------------------------------------------------------------------------


class ConnectorUnavailable(RuntimeError):
    """The connector cannot be used (no credential, rejected credential, missing SDK, no
    data provider configured); the operation or the run refuses with this error instead
    of guessing or failing mid-way."""


class DataProviderMissing(ConnectorUnavailable):
    """A skill that grounds on data has no ``DataProvider`` configured."""


class OperationUnsupported(NotImplementedError):
    """The provider has no such operation (for example auto-complete through the GitHub
    REST API); the message names the provider and the operation."""

    def __init__(self, provider: str, operation: str, reason: str = "") -> None:
        self.provider = provider
        self.operation = operation
        self.reason = reason
        text = f"provider {provider!r} does not support operation {operation!r}"
        super().__init__(f"{text}: {reason}" if reason else text)


class ProviderHTTPError(RuntimeError):
    """A provider call that failed after the transport's retry policy: the HTTP status
    (``None`` for a network error), the method, the URL path and the attempts made."""

    def __init__(self, provider: str, method: str, url: str, status_code: int | None,
                 attempts: int, detail: str = "") -> None:
        self.provider = provider
        self.method = method
        self.url = url
        self.status_code = status_code
        self.attempts = attempts
        self.detail = detail
        what = f"HTTP {status_code}" if status_code is not None else "network error"
        super().__init__(f"{provider} {method} {url}: {what} after {attempts} attempt(s)"
                         + (f": {detail}" if detail else ""))


class PagedList(list):
    """A list read page by page. ``truncated`` is True when the hard cap stopped the
    reading before the provider said the list was exhausted (``reason`` says why); a
    truncated list is never returned silently: callers and reports read the flag."""

    truncated: bool = False
    cap: int | None = None
    pages: int = 0
    reason: str = ""

    def mark(self, *, truncated: bool, cap: int | None, pages: int, reason: str = "") -> PagedList:
        self.truncated, self.cap, self.pages, self.reason = truncated, cap, pages, reason
        return self


# --- the pull request model -------------------------------------------------------------

ThreadStatus = Literal["active", "fixed", "closed", "wont-fix", "by-design", "pending",
                       "unknown"]
VoteName = Literal["approve", "approve-with-suggestions", "none", "wait-for-author", "reject"]
PullRequestStatus = Literal["open", "completed", "abandoned", "unknown"]
ChangeType = Literal["add", "edit", "delete", "rename", "other"]
CheckState = Literal["pending", "succeeded", "failed", "error", "not-applicable", "unknown"]
MergeStrategy = Literal["merge", "squash", "rebase", "rebase-merge"]
SeverityName = Literal["blocker", "major", "minor", "nit"]

#: Thread statuses that mean a human (or the author) settled the thread.
SETTLED_THREAD_STATUSES: frozenset[str] = frozenset(
    {"fixed", "closed", "wont-fix", "by-design"})


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Reviewer(_Model):
    """A reviewer of a pull request and the vote cast (``none`` when not voted)."""

    id: str = ""
    name: str = ""
    vote: VoteName = "none"
    required: bool = False


class ThreadComment(_Model):
    """One comment of a thread."""

    id: str
    author: str = ""
    body: str = ""
    created_at: str = ""
    kind: str = "text"
    parent_id: str | None = None


class Thread(_Model):
    """A comment thread: anchored at ``path``/``line`` (the new file) when it is about a
    line, with its status and its comments. ``web_url`` is the browser URL."""

    id: str
    status: ThreadStatus = "unknown"
    path: str | None = None
    line: int | None = None
    comments: list[ThreadComment] = Field(default_factory=list)
    web_url: str = ""

    @property
    def settled(self) -> bool:
        return self.status in SETTLED_THREAD_STATUSES


class Iteration(_Model):
    """One pushed revision of a pull request (an Azure DevOps iteration; for GitHub, the
    head commits in order)."""

    id: int
    head_sha: str = ""
    base_sha: str = ""
    created_at: str = ""
    description: str = ""


class LineChange(_Model):
    """One changed line: ``add`` (``new_line`` in the new file) or ``delete``
    (``old_line`` in the old file)."""

    kind: Literal["add", "delete"]
    old_line: int | None = None
    new_line: int | None = None
    text: str


class FileChange(_Model):
    """The line-level changes of one file. A file whose content was not read (too big,
    binary, unavailable) has ``skipped`` set with the reason, and no lines."""

    path: str
    change_type: ChangeType = "edit"
    old_path: str | None = None
    lines: list[LineChange] = Field(default_factory=list)
    skipped: bool = False
    skip_reason: str = ""


class Diff(_Model):
    """The line-level diff of a pull request (its latest iteration, or one iteration)."""

    number: int
    iteration: int | None = None
    base_sha: str = ""
    head_sha: str = ""
    files: list[FileChange] = Field(default_factory=list)

    @property
    def skipped(self) -> list[FileChange]:
        return [f for f in self.files if f.skipped]

    def deleted_paths(self) -> list[str]:
        return [f.path for f in self.files if f.change_type == "delete"]

    def added_lines(self) -> dict[tuple[str, int], str]:
        """``(path, new line) -> text`` of every added line."""
        return {(f.path, ln.new_line): ln.text for f in self.files for ln in f.lines
                if ln.kind == "add" and ln.new_line is not None}

    def unified(self) -> str:
        """The diff as unified-diff text: one hunk per run of changed lines, so the
        deterministic tools (language scan, deletion scan) read it like a patch. A
        skipped file is one comment line with its change type and the reason."""
        out: list[str] = []
        for f in self.files:
            old = f.old_path or f.path
            out.append(f"diff --git a/{old} b/{f.path}")
            if f.change_type == "delete":
                out.append("deleted file mode 100644")
            if f.skipped:
                out.append(f"# adra: {f.change_type} {f.path} skipped: {f.skip_reason}")
                continue
            out.append(f"--- {'/dev/null' if f.change_type == 'add' else 'a/' + old}")
            out.append(f"+++ {'/dev/null' if f.change_type == 'delete' else 'b/' + f.path}")
            for hunk in _hunks(f.lines):
                out.extend(hunk)
        return "\n".join(out) + ("\n" if out else "")


def _hunks(lines: list[LineChange]) -> list[list[str]]:
    hunks: list[list[str]] = []
    current: list[LineChange] = []

    def flush() -> None:
        if not current:
            return
        old_start = next((ln.old_line for ln in current if ln.old_line), 0) or 0
        new_start = next((ln.new_line for ln in current if ln.new_line), 0) or 0
        n_old = sum(1 for ln in current if ln.kind == "delete")
        n_new = sum(1 for ln in current if ln.kind == "add")
        body = [f"@@ -{old_start},{n_old} +{new_start},{n_new} @@"]
        body += [("+" if ln.kind == "add" else "-") + ln.text for ln in current]
        hunks.append(body)
        current.clear()

    last_new: int | None = None
    last_old: int | None = None
    for ln in lines:
        contiguous = ((ln.kind == "add" and last_new is not None and ln.new_line == last_new + 1)
                      or (ln.kind == "delete" and last_old is not None
                          and ln.old_line == last_old + 1)
                      or not current)
        if not contiguous and current and ln.kind == "add" and current[-1].kind == "delete":
            contiguous = True
        if not contiguous:
            flush()
        current.append(ln)
        if ln.kind == "add":
            last_new = ln.new_line
        else:
            last_old = ln.old_line
    flush()
    return hunks


class Check(_Model):
    """One CI, policy or status check of a pull request."""

    name: str
    kind: Literal["ci", "policy", "status"]
    state: CheckState = "unknown"
    required: bool | None = None
    url: str = ""


class PullRequest(_Model):
    """A platform-agnostic pull/merge request.

    ``url`` is the browser URL (never the REST URL, which is ``api_url``). ``threads``
    and ``iterations`` are filled by :meth:`RepoProvider.list_threads` and
    :meth:`RepoProvider.list_iterations`, or by the emulator.
    """

    number: int
    title: str
    source_branch: str
    target_branch: str
    diff: str = ""
    files: list[str] = Field(default_factory=list)
    author: str = ""
    body: str = ""
    url: str = ""
    api_url: str = ""
    head_sha: str = ""
    base_sha: str = ""
    is_draft: bool = False
    status: PullRequestStatus = "unknown"
    reviewers: list[Reviewer] = Field(default_factory=list)
    threads: list[Thread] = Field(default_factory=list)
    iterations: list[Iteration] = Field(default_factory=list)
    # Optional synthetic git state (emulator / fixtures) for pr_eval grounding.
    git_state: dict[str, Any] | None = None
    ci: dict[str, Any] | None = None

    @property
    def web_url(self) -> str:
        return self.url

    def to_dict(self) -> dict[str, Any]:
        return {
            "number": self.number, "title": self.title, "source_branch": self.source_branch,
            "target_branch": self.target_branch, "files": self.files, "author": self.author,
            "url": self.url, "diff_len": len(self.diff), "head_sha": self.head_sha,
            "base_sha": self.base_sha, "is_draft": self.is_draft, "status": self.status,
            "reviewers": [r.model_dump() for r in self.reviewers],
            "threads": len(self.threads), "iterations": len(self.iterations),
        }


@dataclass
class Issue:
    number: int
    title: str
    url: str = ""


# --- drafts and gated writes ------------------------------------------------------------


class DraftComment(_Model):
    """A comment a run proposes and never posts. ``post_comment(draft)`` on a provider
    is the only way it reaches the pull request; the post records the provider's id.

    The target is the pull request (``pr_number``), optionally a file and line of the
    new revision (``path``, ``line``), or an existing thread to reply to
    (``reply_to_thread``)."""

    id: str
    run_id: str = ""
    pr_number: int
    body: str
    path: str | None = None
    line: int | None = None
    reply_to_thread: str | None = None
    rubric_id: str = ""
    severity: SeverityName | None = None
    kind: Literal["finding", "summary", "reply"] = "finding"
    fingerprint: str = ""


class PostedComment(_Model):
    """What a provider returned for a posted draft: its own id, the thread id, and the
    browser URL."""

    draft_id: str
    run_id: str = ""
    provider: str
    pr_number: int
    provider_id: str
    thread_id: str | None = None
    web_url: str = ""
    api_url: str = ""
    posted_at: AwareDatetime


class CompletionOptions(_Model):
    """How ``complete`` merges: the merge strategy, whether the source branch is deleted
    and whether linked work items transition."""

    merge_strategy: MergeStrategy = "merge"
    delete_source_branch: bool = False
    transition_work_items: bool = False
    merge_commit_message: str = ""


class CompletionResult(_Model):
    number: int
    status: PullRequestStatus
    merge_commit: str = ""
    web_url: str = ""


class WorkItemLink(_Model):
    number: int
    work_item_id: int
    web_url: str = ""


# --- re-review buckets -------------------------------------------------------------------


class BucketEntry(_Model):
    """One finding of a re-review, in exactly one bucket, with the reason it is there.

    ``location`` is where the current run raised it (empty when it no longer fires);
    ``prior_location`` is where the prior run raised it (empty for a new finding).
    ``fingerprint`` is the content fingerprint used for matching (rubric id, file and the
    normalized text at the location; never the line number alone). ``thread_id`` and
    ``thread_status`` come from the thread the prior finding was posted to, when it was;
    ``human_closed`` is True when that thread was settled by a person while the finding
    still fires."""

    rubric_id: str
    severity: SeverityName
    message: str
    location: str = ""
    prior_location: str = ""
    fingerprint: str
    reason: str
    thread_id: str | None = None
    thread_status: ThreadStatus | None = None
    human_closed: bool = False


class ReReview(_Model):
    """The three buckets of a re-review against a prior run of the same pull request.
    Every prior finding is in ``resolved`` or ``still_open`` (``prior_count`` equals their
    sum); ``new`` holds the current findings that match no prior one."""

    pr_number: int
    prior_run_id: str
    prior_count: int = Field(ge=0)
    resolved: list[BucketEntry] = Field(default_factory=list)
    still_open: list[BucketEntry] = Field(default_factory=list)
    new: list[BucketEntry] = Field(default_factory=list)


#: Every operation that changes remote state, with what it changes. A caller puts its gate
#: (identity check, owner confirmation, allowed reviewer or work item) in front of each.
WRITE_OPERATIONS: dict[str, str] = {
    "post_comment": "posts a draft comment (a new thread or a reply) on a pull request",
    "comment_on_pull_request": "deprecated 2026-12-17: a draft plus post_comment",
    "create_issue": "creates an issue or work item",
    "vote": "casts or changes a reviewer vote",
    "complete": "completes (merges) a pull request",
    "set_auto_complete": "turns auto-complete on or off for a pull request",
    "create_pull_request": "creates a pull request",
    "link_work_item": "links a work item to a pull request",
    "publish": "publishes a page set to a wiki (WikiPublisher.publish)",
}


def is_write(operation: str) -> bool:
    """True when ``operation`` changes remote state."""
    return operation in WRITE_OPERATIONS


@runtime_checkable
class RepoProvider(Protocol):
    """Source-control surface ADRA reads and, through gated writes, changes.

    Reads: ``list_pull_requests``, ``get_pull_request``, ``list_threads``,
    ``list_iterations``, ``get_diff``, ``get_checks``, ``health``. Every other method is a
    gated write (:data:`WRITE_OPERATIONS`). A provider without an operation raises
    :class:`OperationUnsupported`; a provider without a credential raises
    :class:`ConnectorUnavailable`.
    """

    name: str

    def list_pull_requests(self, state: str = "open") -> list[PullRequest]: ...
    def get_pull_request(self, number: int) -> PullRequest: ...
    def list_threads(self, number: int) -> list[Thread]: ...
    def list_iterations(self, number: int) -> list[Iteration]: ...
    def get_diff(self, number: int, iteration: int | None = None) -> Diff: ...
    def get_checks(self, number: int) -> list[Check]: ...
    def health(self) -> Health: ...

    def post_comment(self, draft: DraftComment) -> PostedComment: ...      # gated write
    def comment_on_pull_request(self, number: int, body: str) -> str: ...   # gated write (deprecated)
    def create_issue(self, title: str, body: str) -> Issue: ...             # gated write
    def vote(self, number: int, vote: VoteName, *, reviewer_id: str | None = None,
             body: str = "") -> Reviewer: ...                               # gated write
    def complete(self, number: int,
                 options: CompletionOptions | None = None) -> CompletionResult: ...  # gated write
    def set_auto_complete(self, number: int, enabled: bool = True,
                          options: CompletionOptions | None = None, *,
                          set_by_id: str | None = None) -> PullRequest: ...  # gated write
    def create_pull_request(self, source_branch: str, target_branch: str, title: str,
                            body: str = "", *, draft: bool = False,
                            work_items: tuple[int, ...] = ()) -> PullRequest: ...  # gated write
    def link_work_item(self, number: int, work_item_id: int) -> WorkItemLink: ...  # gated write


@runtime_checkable
class DataProvider(Protocol):
    """Read-only data/warehouse surface for experiments and the data skills.

    ``run_sql`` returns ``{"columns": [...], "rows": [[...]]}`` or raises: a probe that
    fails is an exception the probe runner records with its reason, never zero rows. An
    optional ``describe() -> {table: [columns]}`` exposes the schema the probe planner
    reads.
    """

    name: str

    def run_sql(self, sql: str) -> dict: ...
    def health(self) -> Health: ...


def deprecated_comment(provider: Any, number: int, body: str) -> PostedComment:
    """``comment_on_pull_request`` (deprecated 2026-12-17) as a draft plus a post."""
    draft = DraftComment(id="adhoc", pr_number=number, body=body, kind="summary")
    return provider.post_comment(draft)


def now_utc() -> datetime:
    from adra.events import utc_now

    return utc_now()


# --- intake builders: turn a PullRequest into an engine intake -------------------------

def code_review_intake(pr: PullRequest, ci_command: str | list[str] | None = None) -> dict:
    """Build a ``code_review`` intake from a pull request (the title is the objective the
    report's intended-change paragraph falls back to)."""
    intake: dict = {"diff": pr.diff, "objective": pr.title}
    if ci_command:
        intake["ci_command"] = ci_command
    if pr.ci:
        intake.setdefault("ci_command", pr.ci.get("command", ""))
        intake["ci_fixture"] = pr.ci.get("fixture")
    return intake


def pr_eval_intake(pr: PullRequest) -> dict:
    """Build a ``pr_eval`` intake from a pull request (incl. synthetic git state if any)."""
    intake: dict = {
        "source_branch": pr.source_branch,
        "target_branch": pr.target_branch,
        "diff": pr.diff,
        "objective": pr.title,
    }
    if pr.git_state:
        intake["git_fixture"] = pr.git_state
    if pr.ci:
        intake["bundle_fixture"] = pr.ci.get("bundle_fixture")
    return intake
