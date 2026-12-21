"""The emulator: a real, self-contained platform so the full ADRA flow runs offline
(no external dependency, not a toy): multi-industry synthetic pull requests (with planted,
deterministically-catchable flaws) and a seeded SQLite warehouse for experiments and the
data skills.

It implements the same connector protocols as the real adapters, so skills and the console
run against it transparently. Every gated write is implemented in memory, per instance, and
recorded in :attr:`EmulatorRepo.calls`; a fresh instance always starts from the seeded
state. A scripted revision (``push_revision``) lets a re-review run offline: pull request
101's revision 2 removes the session marker, fixes the swallowed error and adds a naive
timestamp. Add industries by appending to ``SYNTHETIC_PRS`` / ``SEED_SQL``.
"""

from __future__ import annotations

import hashlib
import sqlite3
import threading
import warnings
from typing import Any

from adra.connectors.base import (
    Check,
    CompletionOptions,
    CompletionResult,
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
from adra.connectors.readonly import guard, require_flag
from adra.health import Health

# The dialect EmulatorData's read guard applies: fixed for the class, never read from an
# instance.
_DATA_DIALECT = "sql"

# Synthetic PRs across industries. The fixtures (git_state / ci) reproduce real failure
# modes the deterministic floor catches even offline; the diffs are industry-flavored.
SYNTHETIC_PRS: dict[int, PullRequest] = {
    101: PullRequest(
        number=101, title="[fintech] payments: retry wrapper for settlement calls",
        source_branch="task/PAY-441/retry", target_branch="main",
        author="dev-fintech", url="emulator://fintech/pull/101",
        diff=(
            "+++ b/payments/settlement/py_retry_test.py\n"
            "+ # Co-Authored-By: Claude\n"
            "+ def settle(tx):\n"
            "+     try:\n"
            "+         return gateway.charge(tx)\n"
            "+     except Exception:\n"
            "+         pass  # swallow and continue\n"
        ),
        ci={"command": 'python -m coverage run -m unittest discover -s payments -p "test*.py"',
            "fixture": {"stdout": "Ran 0 tests in 0.000s\nNo data was collected", "returncode": 1}},
    ),
    102: PullRequest(
        number=102, title="[ecommerce] catalog: split current-state table build",
        source_branch="task/CAT-220/split", target_branch="main",
        author="dev-ecom", url="emulator://ecommerce/pull/102",
        diff="(stale-base diff; see git_state)",
        git_state={"behind": 8, "deletions": ["catalog/refined/nb-merch-scoring.py"],
                   "renames": [("R100\tcatalog/resources/bundle.resources.schemas.yml\t"
                                "catalog/resources/bundle.resources.schemas.yml.t")]},
        ci={"bundle_fixture": {"stdout": "Error: schema resource not found", "returncode": 1}},
    ),
    103: PullRequest(
        number=103, title="[healthtech] consent: add export endpoint",
        source_branch="task/CON-77/export", target_branch="main",
        author="dev-health", url="emulator://healthtech/pull/103",
        diff=(
            "+++ b/consent/api/export.py\n"
            "+ # esta funcion exporta sin validar el consentimiento\n"
            "+ def export(patient_id):\n"
            "+     return db.dump(patient_id)  # TODO: check consent flag\n"
        ),
        ci={"command": 'python -m coverage run -m unittest discover -s consent -p "test*.py"',
            "fixture": {"stdout": "Ran 3 tests in 0.10s\nOK\nTOTAL 81%", "returncode": 0}},
    ),
    104: PullRequest(
        number=104, title="[logistics] telemetry: widen route table schema",
        source_branch="task/TEL-310/widen", target_branch="main",
        author="dev-logistics", url="emulator://logistics/pull/104",
        diff=(
            "+++ b/telemetry/models/route.py\n"
            "+ # add a column consumed downstream\n"
            "+ route.add_column('eta_seconds', Integer)  # contract change\n"
        ),
        ci={"command": 'python -m coverage run -m unittest discover -s telemetry -p "test*.py"',
            "fixture": {"stdout": "Ran 6 tests in 0.20s\nOK\nTOTAL 92%", "returncode": 0}},
    ),
}

#: Scripted later revisions (pull request -> iteration -> diff), selected with
#: :meth:`EmulatorRepo.push_revision`, ``EmulatorRepo(revision={101: 2})`` or the binding
#: ``{"provider": "emulator", "revision": 2}``.
REVISIONS: dict[int, dict[int, str]] = {
    101: {2: (
        "+++ b/payments/settlement/py_retry_test.py\n"
        "+ def settle(tx):\n"
        "+     try:\n"
        "+         return gateway.charge(tx)\n"
        "+     except GatewayTimeout as exc:\n"
        "+         raise SettlementError(tx) from exc\n"
        "+++ b/payments/settlement/schedule.py\n"
        "+ RETRY_AT = datetime.now()\n"
    )},
}

# Seeded warehouse: one small table per industry, queried by the experiment skill, plus
# generic job-run and daily-cost tables for the data skills.
SEED_SQL = [
    "CREATE TABLE payments_settlement (id INTEGER, amount REAL, status TEXT)",
    "INSERT INTO payments_settlement VALUES (1,120.5,'ok'),(2,90.0,'ok'),(3,5.0,'failed')",
    "CREATE TABLE catalog_items (sku TEXT, price REAL, active INTEGER)",
    "INSERT INTO catalog_items VALUES ('A1',9.9,1),('A2',19.0,1),('A3',4.5,0)",
    "CREATE TABLE telemetry_routes (route_id INTEGER, eta_seconds INTEGER)",
    "INSERT INTO telemetry_routes VALUES (1,1800),(2,3600),(3,900)",
    ("CREATE TABLE job_runs (job_name TEXT, run_id INTEGER, status TEXT, started_at TEXT, "
    "duration_s REAL)"),
    ("INSERT INTO job_runs VALUES "
    "('ingest_orders',1,'SUCCESS','2026-12-16T00:00:00Z',310),"
    "('ingest_orders',2,'SUCCESS','2026-12-16T01:00:00Z',295),"
    "('ingest_orders',3,'FAILED','2026-12-16T02:00:00Z',40),"
    "('ingest_orders',4,'SUCCESS','2026-12-16T03:00:00Z',305),"
    "('score_routes',1,'SUCCESS','2026-12-16T00:30:00Z',820),"
    "('score_routes',2,'SUCCESS','2026-12-16T06:30:00Z',840)"),
    "CREATE TABLE cost_daily (day TEXT, resource TEXT, cost REAL)",
    ("INSERT INTO cost_daily VALUES "
    "('2026-12-14','ingest_orders',41.0),('2026-12-15','ingest_orders',40.5),"
    "('2026-12-16','ingest_orders',42.0),('2026-12-14','score_routes',120.0),"
    "('2026-12-15','score_routes',118.0),('2026-12-16','score_routes',260.0)"),
]


def _sha(*parts: Any) -> str:
    return hashlib.sha1(":".join(map(str, parts)).encode()).hexdigest()


class EmulatorRepo:
    """A synthetic source-control surface implementing ``RepoProvider``.

    ``revision`` maps a pull request to the scripted iteration it starts at;
    ``unsupported`` names operations this instance refuses with
    :class:`OperationUnsupported` (to exercise a caller's handling of a provider that lacks
    one)."""

    name = "emulator"

    def __init__(self, revision: dict[int, int] | None = None,
                 unsupported: tuple[str, ...] | list[str] = ()) -> None:
        self._prs: dict[int, PullRequest] = {n: pr.model_copy(deep=True)
                                             for n, pr in SYNTHETIC_PRS.items()}
        self._diffs: dict[int, dict[int, str]] = {
            n: {1: pr.diff, **REVISIONS.get(n, {})} for n, pr in SYNTHETIC_PRS.items()}
        self._current: dict[int, int] = dict.fromkeys(SYNTHETIC_PRS, 1)
        for number, it in (revision or {}).items():
            if it not in self._diffs.get(number, {}):
                raise KeyError(f"emulator PR {number} has no revision {it}")
            self._current[number] = it
        self._threads: dict[int, list[Thread]] = {n: [] for n in SYNTHETIC_PRS}
        self._next_thread = 1
        self._next_pr = 1001
        self.unsupported = tuple(unsupported)
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def health(self) -> Health:
        return Health(target="emulator:repo", status="ok",
                      reason=f"{len(SYNTHETIC_PRS)} synthetic pull requests", latency_ms=0.0)

    # ---- reads ---------------------------------------------------------------------------
    def _pr(self, number: int) -> PullRequest:
        if number not in self._prs:
            raise KeyError(f"emulator PR {number} not found; available: {sorted(self._prs)}")
        return self._prs[number]

    def list_iterations(self, number: int) -> list[Iteration]:
        self._pr(number)
        return [Iteration(id=i, head_sha=_sha(number, i), base_sha=_sha(number, "base"),
                          description=f"revision {i}")
                for i in sorted(self._diffs.get(number, {1: ""})) if i <= self._current[number]]

    def get_pull_request(self, number: int) -> PullRequest:
        pr = self._pr(number)
        it = self._current.get(number, 1)
        diff = self._diffs.get(number, {}).get(it, pr.diff)
        return pr.model_copy(deep=True, update={
            "diff": diff, "head_sha": pr.head_sha or _sha(number, it),
            "base_sha": pr.base_sha or _sha(number, "base"),
            "status": pr.status if pr.status != "unknown" else "open",
            "iterations": self.list_iterations(number) if number in self._diffs else [],
            "threads": [t.model_copy(deep=True) for t in self._threads.get(number, [])]})

    def list_pull_requests(self, state: str = "open") -> list[PullRequest]:
        return [self.get_pull_request(n) for n in sorted(self._prs)]

    def list_threads(self, number: int) -> list[Thread]:
        self._pr(number)
        return [t.model_copy(deep=True) for t in self._threads.get(number, [])]

    def get_diff(self, number: int, iteration: int | None = None) -> Diff:
        from adra.tools.diff_lines import parse_unified

        pr = self._pr(number)
        it = self._current[number] if iteration is None else iteration
        if it not in self._diffs.get(number, {}) or it > self._current[number]:
            raise KeyError(f"emulator PR {number} has no iteration {it}")
        return Diff(number=number, iteration=it, base_sha=_sha(number, "base"),
                    head_sha=pr.head_sha or _sha(number, it),
                    files=parse_unified(self._diffs[number][it]))

    def get_checks(self, number: int) -> list[Check]:
        ci = self._pr(number).ci or {}
        out = []
        for key, name in (("fixture", "ci"), ("bundle_fixture", "bundle validate")):
            if isinstance(ci.get(key), dict):
                ok = ci[key].get("returncode", 1) == 0
                out.append(Check(name=name, kind="ci", state="succeeded" if ok else "failed"))
        return out

    # ---- emulator-only helpers (simulate people and pushes; not protocol writes) ------------
    def push_revision(self, number: int) -> int:
        """Advance the pull request to its next scripted revision and return its id."""
        nxt = self._current[number] + 1
        if nxt not in self._diffs.get(number, {}):
            raise KeyError(f"emulator PR {number} has no scripted revision {nxt}")
        self._current[number] = nxt
        self._prs[number] = self._prs[number].model_copy(update={"head_sha": _sha(number, nxt)})
        return nxt

    def set_thread_status(self, number: int, thread_id: str, status: str) -> None:
        """Settle or reopen a thread as a person would."""
        threads = self._threads[number]
        for i, t in enumerate(threads):
            if t.id == str(thread_id):
                threads[i] = t.model_copy(update={"status": status})
                return
        raise KeyError(f"emulator PR {number} has no thread {thread_id}")

    # ---- gated writes, in memory -----------------------------------------------------------
    def _write(self, operation: str, **args: Any) -> None:
        if operation in self.unsupported:
            raise OperationUnsupported(self.name, operation, "refused by this emulator instance")
        self.calls.append((operation, args))

    def post_comment(self, draft: DraftComment) -> PostedComment:
        self._write("post_comment", draft=draft.model_dump())
        n = draft.pr_number
        self._pr(n)
        threads = self._threads.setdefault(n, [])
        if draft.reply_to_thread:
            idx = next((i for i, t in enumerate(threads) if t.id == str(draft.reply_to_thread)),
                       None)
            if idx is None:
                raise KeyError(f"emulator PR {n} has no thread {draft.reply_to_thread}")
            thread = threads[idx]
            comment = ThreadComment(id=str(len(thread.comments) + 1), author="adra",
                                    body=draft.body, parent_id="1")
            threads[idx] = thread.model_copy(update={"comments": [*thread.comments, comment]})
            thread_id, provider_id = thread.id, comment.id
        else:
            thread_id = provider_id = str(self._next_thread)
            self._next_thread += 1
            threads.append(Thread(id=thread_id, status="active", path=draft.path, line=draft.line,
                                  comments=[ThreadComment(id="1", author="adra", body=draft.body)],
                                  web_url=f"{self._pr(n).url}#thread-{thread_id}"))
        return PostedComment(draft_id=draft.id, run_id=draft.run_id, provider=self.name,
                             pr_number=n, provider_id=provider_id, thread_id=thread_id,
                             web_url=f"{self._pr(n).url}#thread-{thread_id}", posted_at=now_utc())

    def comment_on_pull_request(self, number: int, body: str) -> str:
        """Deprecated 2026-12-17: a :class:`DraftComment` plus :meth:`post_comment`."""
        warnings.warn("comment_on_pull_request is deprecated since 2026-12-17; build a "
                      "DraftComment and call post_comment", DeprecationWarning, stacklevel=2)
        return self.post_comment(DraftComment(id="adhoc", pr_number=number, body=body,
                                              kind="summary")).web_url

    def create_issue(self, title: str, body: str) -> Issue:
        self._write("create_issue", title=title)
        return Issue(number=9001, title=title, url="emulator://issues/9001")

    def vote(self, number: int, vote: str, *, reviewer_id: str | None = None,
             body: str = "") -> Reviewer:
        self._write("vote", number=number, vote=vote, reviewer_id=reviewer_id)
        pr = self._pr(number)
        reviewer = Reviewer(id=reviewer_id or "adra", name=reviewer_id or "adra", vote=vote)
        others = [r for r in pr.reviewers if r.id != reviewer.id]
        self._prs[number] = pr.model_copy(update={"reviewers": [*others, reviewer]})
        return reviewer

    def complete(self, number: int, options: CompletionOptions | None = None) -> CompletionResult:
        self._write("complete", number=number,
                    options=(options or CompletionOptions()).model_dump())
        pr = self._pr(number)
        self._prs[number] = pr.model_copy(update={"status": "completed"})
        return CompletionResult(number=number, status="completed",
                                merge_commit=_sha(number, "merge"), web_url=pr.url)

    def set_auto_complete(self, number: int, enabled: bool = True,
                          options: CompletionOptions | None = None, *,
                          set_by_id: str | None = None) -> PullRequest:
        self._write("set_auto_complete", number=number, enabled=enabled, set_by_id=set_by_id)
        return self.get_pull_request(number)

    def create_pull_request(self, source_branch: str, target_branch: str, title: str,
                            body: str = "", *, draft: bool = False,
                            work_items: tuple[int, ...] = ()) -> PullRequest:
        self._write("create_pull_request", source_branch=source_branch,
                    target_branch=target_branch, title=title, work_items=list(work_items))
        number = self._next_pr
        self._next_pr += 1
        self._prs[number] = PullRequest(
            number=number, title=title, source_branch=source_branch,
            target_branch=target_branch, body=body, is_draft=draft, status="open",
            url=f"emulator://pull/{number}", head_sha=_sha(number, 1),
            base_sha=_sha(number, "base"))
        self._diffs[number] = {1: ""}
        self._current[number] = 1
        self._threads[number] = []
        return self.get_pull_request(number)

    def link_work_item(self, number: int, work_item_id: int) -> WorkItemLink:
        self._write("link_work_item", number=number, work_item_id=work_item_id)
        self._pr(number)
        return WorkItemLink(number=number, work_item_id=work_item_id,
                            web_url=f"emulator://workitems/{work_item_id}")


class EmulatorData:
    """A real, seeded SQLite warehouse implementing ``DataProvider``: read-only (the
    connection refuses writes after seeding), ``run_sql`` raises on a failed statement, and
    ``describe()`` returns the schema the probe planner reads.

    It never leaves the machine, so it takes no ``allow_external`` (a binding's value is
    ignored), and it applies the same SQL read guard as every data connector
    (:func:`adra.connectors.readonly.check_sql`); ``allow_write=True`` in code lifts the
    guard, while the seeded warehouse itself stays query-only. ``allow_write`` must be a
    bool (``ValueError`` otherwise); it and ``dialect`` are read-only."""

    name = "emulator"

    @property
    def dialect(self) -> str:
        """The query dialect the read guard applies (``sql``); read-only."""
        return _DATA_DIALECT

    @property
    def allow_write(self) -> bool:
        """The caller's ``allow_write`` argument, set once at construction; read-only."""
        return self._allow_write

    def __init__(self, *, allow_write: bool = False) -> None:
        self._allow_write = require_flag("allow_write", allow_write)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(":memory:", check_same_thread=False)
        for stmt in SEED_SQL:
            self._conn.execute(stmt)
        self._conn.commit()
        self._conn.execute("PRAGMA query_only = ON")

    def health(self) -> Health:
        return Health(target="emulator:data", status="ok", reason="seeded SQLite warehouse",
                      latency_ms=0.0)

    def run_sql(self, sql: str) -> dict:
        guard(sql, _DATA_DIALECT, allow_write=self._allow_write)
        with self._lock:
            cur = self._conn.execute(sql)
            rows = [list(r) for r in cur.fetchall()]
            cols = [d[0] for d in (cur.description or [])]
        return {"columns": cols, "rows": rows}

    def describe(self) -> dict[str, list[str]]:
        with self._lock:
            tables = [r[0] for r in self._conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]
            return {t: [c[1] for c in self._conn.execute(f'PRAGMA table_info("{t}")')]
                    for t in tables}
