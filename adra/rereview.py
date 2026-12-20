"""Re-review (improvement I-16): compare a run's findings with a prior run of the same pull
request and put every finding in exactly one bucket.

Matching is by **rubric id, file and a content fingerprint**, never by line number alone:
the fingerprint of a finding located at ``path:line`` hashes the rubric id, the path and the
normalized text of the added line at that location (so a finding that moves with its code
still matches, and one at the same line number over different code does not); a finding
without a line hashes the rubric id, the path and its normalized message and evidence
(digits removed). Matching is one to one, in order.

Buckets, for each prior finding:

- a current finding matches it: **still open** (``human_closed`` when the thread it was
  posted to was settled by a person while it still fires);
- no match and its file was deleted: **resolved** (file deleted);
- no match and its thread is settled: **resolved** (thread settled);
- no match and the content at its location changed: **resolved** (no longer fires);
- no match and the content is unchanged: **still open** (not raised again over the same
  code, so it is not counted as fixed).

Current findings that match no prior one are **new**. ``prior_count`` always equals
``len(resolved) + len(still_open)``: no prior finding is dropped.
"""

from __future__ import annotations

import functools
import hashlib
import json
import operator
import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from adra.connectors.base import SETTLED_THREAD_STATUSES, BucketEntry, DraftComment, ReReview
from adra.tools.diff_lines import added_lines, parse_unified

_LOC = re.compile(r"^(?P<path>.+?):(?P<line>\d+)$")
_SPACE = re.compile(r"\s+")
_DIGITS = re.compile(r"\d+")


def _norm(text: str) -> str:
    return _SPACE.sub(" ", str(text or "")).strip()


def fingerprint(rubric_id: str, path: str, text: str) -> str:
    """The 16-hex content fingerprint of a finding (rubric id, path, normalized text)."""
    raw = f"{rubric_id}\x1f{path}\x1f{_norm(text)}"
    return hashlib.sha256(raw.encode("utf-8", "surrogatepass")).hexdigest()[:16]


def _as_dict(f: Any) -> dict[str, Any]:
    if isinstance(f, Mapping):
        return dict(f)
    if hasattr(f, "model_dump"):
        return f.model_dump()
    if hasattr(f, "to_dict"):
        return f.to_dict()
    raise TypeError(f"not a finding: {type(f).__name__}")


def split_location(location: str) -> tuple[str, int | None]:
    """``path:line`` as ``(path, line)``; a location without a line as ``(path, None)``."""
    m = _LOC.match(location or "")
    if m:
        return m.group("path"), int(m.group("line"))
    return (location or ""), None


def _lines_by_path(diff: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for path, _, text in added_lines(diff):
        out.setdefault(path, []).append(_norm(text))
    return out


def finding_fingerprint(finding: Any, diff: str = "", *,
                        _cache: dict[tuple[str, int], str] | None = None) -> str:
    """The fingerprint of one finding against the diff it was raised on (a stored
    ``fingerprint`` is used as recorded)."""
    f = _as_dict(finding)
    if f.get("fingerprint"):
        return str(f["fingerprint"])
    rid = str(f.get("rubric_id") or f.get("category") or "")
    path, line = split_location(str(f.get("location") or ""))
    texts = _cache if _cache is not None else {(p, n): t for p, n, t in added_lines(diff)}
    if path and line is not None and (path, line) in texts:
        return fingerprint(rid, path, texts[(path, line)])
    content = f"{f.get('message', '')} | {f.get('evidence', '')}".lower()
    return fingerprint(rid, path, _DIGITS.sub("#", content))


def _content_unchanged(f: dict[str, Any], prior_diff: str, current_diff: str) -> bool:
    path, line = split_location(str(f.get("location") or ""))
    prior, current = _lines_by_path(prior_diff), _lines_by_path(current_diff)
    if path and line is not None:
        text = {(p, n): t for p, n, t in added_lines(prior_diff)}.get((path, line))
        if text is not None:
            return _norm(text) in current.get(path, [])
    if path:
        return path in current and sorted(prior.get(path, [])) == sorted(current[path])
    return sorted(functools.reduce(operator.iadd, prior.values(), [])) == sorted(functools.reduce(operator.iadd, current.values(), []))


def compare(prior: Sequence[Any], current: Sequence[Any], *, pr_number: int,
            prior_run_id: str, prior_diff: str = "", current_diff: str = "",
            deleted_paths: Iterable[str] = (), threads: Iterable[Any] = (),
            thread_of: Mapping[str, str] | None = None) -> ReReview:
    """Bucket ``prior`` and ``current`` findings (see the module docstring)."""
    deleted = {p.lstrip("/") for p in deleted_paths}
    deleted |= {f.path for f in parse_unified(current_diff) if f.change_type == "delete"}
    status_of = {str(t.id): t.status for t in threads}
    thread_of = dict(thread_of or {})
    prior_texts = {(p, n): t for p, n, t in added_lines(prior_diff)}
    current_texts = {(p, n): t for p, n, t in added_lines(current_diff)}
    prior_rows = [(_as_dict(f), finding_fingerprint(f, _cache=prior_texts)) for f in prior]
    current_rows = [(_as_dict(f), finding_fingerprint(f, _cache=current_texts))
                    for f in current]
    used: set[int] = set()
    resolved: list[BucketEntry] = []
    still_open: list[BucketEntry] = []

    for f, fp in prior_rows:
        rid = str(f.get("rubric_id") or f.get("category") or "")
        thread_id = thread_of.get(fp)
        status = status_of.get(thread_id) if thread_id else None
        settled = status in SETTLED_THREAD_STATUSES
        match = next((i for i, (c, cfp) in enumerate(current_rows)
                      if i not in used and cfp == fp
                      and str(c.get("rubric_id") or c.get("category") or "") == rid), None)
        base = {"rubric_id": rid, "severity": f.get("severity", "major"),
                "message": str(f.get("message", "")), "prior_location": str(f.get("location") or ""),
                "fingerprint": fp, "thread_id": thread_id, "thread_status": status}
        if match is not None:
            used.add(match)
            reason = "the same finding fires again (rubric id, file and content fingerprint match)"
            if settled:
                reason += f"; its thread was settled ({status}) while the finding still fires"
            still_open.append(BucketEntry(**base, location=str(current_rows[match][0].get(
                "location") or ""), reason=reason, human_closed=settled))
            continue
        path, _ = split_location(base["prior_location"])
        if path and path in deleted:
            resolved.append(BucketEntry(**base, reason=f"file deleted in the current revision "
                                                       f"({path})"))
        elif settled:
            resolved.append(BucketEntry(**base, reason=f"no longer raised and its thread is "
                                                       f"{status}"))
        elif not _content_unchanged(f, prior_diff, current_diff):
            resolved.append(BucketEntry(**base, reason="the rubric item no longer fires at this "
                                                       "location and its content changed"))
        else:
            still_open.append(BucketEntry(**base, reason="content unchanged; the finding was "
                                                         "not raised again, so it stays open"))

    new = [BucketEntry(rubric_id=str(c.get("rubric_id") or c.get("category") or ""),
                       severity=c.get("severity", "major"), message=str(c.get("message", "")),
                       location=str(c.get("location") or ""), fingerprint=cfp,
                       reason="no prior finding matches (rubric id, file and content)")
           for i, (c, cfp) in enumerate(current_rows) if i not in used]
    return ReReview(pr_number=pr_number, prior_run_id=prior_run_id, prior_count=len(prior_rows),
                    resolved=resolved, still_open=still_open, new=new)


# --- what a prior run left behind ------------------------------------------------------------


def prior_of(store: Any, run_id: str) -> dict[str, Any]:
    """The prior run's pull request, findings, diff, drafts and posted thread ids.

    Findings come from ``run.decided.findings`` (adra-run 1.2.0); for an older record, from
    the last critic verdict and the tool findings. Raises ``KeyError`` for an unknown run.
    """
    events = store.open(run_id).snapshot()
    started = next((ev for ev in events if ev.type == "run.started"), None)
    decided = next((ev for ev in events if ev.type == "run.decided"), None)
    if started is None or decided is None:
        raise KeyError(f"run {run_id!r} has no decision to re-review against")
    source = started.payload.source or {}
    try:
        intake = json.loads(started.payload.intake.text)
    except (ValueError, TypeError):
        intake = {}
    findings: list[dict[str, Any]] = [f.model_dump() for f in decided.payload.findings]
    if not findings:
        verdicts = [ev for ev in events if ev.type == "critic.verdict"]
        rows = []
        if verdicts:
            rows += [f.model_dump() for f in verdicts[-1].payload.blocking]
            rows += [f.model_dump() for f in verdicts[-1].payload.advisories]
        for ev in events:
            if ev.type == "tool.result":
                rows += [f.model_dump() for f in ev.payload.findings]
        seen: set[tuple] = set()
        for f in rows:
            key = (f.get("rubric_id"), f.get("location"), f.get("message"))
            if key not in seen:
                seen.add(key)
                findings.append(f)
    drafts = list(decided.payload.drafts)
    posts = store.posts(run_id)
    by_draft = {d.id: d for d in drafts}
    thread_of = {by_draft[p.draft_id].fingerprint: p.thread_id for p in posts
                 if p.draft_id in by_draft and p.thread_id and by_draft[p.draft_id].fingerprint}
    return {"run_id": run_id, "skill": started.payload.skill, "source": source,
            "number": source.get("number"), "provider": source.get("provider"),
            "findings": findings, "diff": str(intake.get("diff") or ""), "drafts": drafts,
            "thread_of": thread_of}


# --- drafts a run proposes (never posts) -----------------------------------------------------


def _draft_body(f: dict[str, Any]) -> str:
    body = f"**{f.get('severity', '')}** `{f.get('rubric_id') or f.get('category', '')}`: " \
           f"{f.get('message', '')}"
    if f.get("location"):
        body += f"\n\nLocation: `{f['location']}`"
    if f.get("evidence"):
        body += f"\n\nEvidence: {f['evidence']}"
    if f.get("impact"):
        body += f"\n\nImpact: {f['impact']}"
    return body


def build_drafts(findings: Sequence[Any], *, run_id: str, pr_number: int, diff: str,
                 summary: str, re_review: ReReview | None = None) -> list[DraftComment]:
    """Draft comments for a review: one per finding (anchored at ``path:line`` when the
    line is an added line of the diff), plus one summary. In a re-review, a still-open
    finding with a thread gets a reply on that thread, and a resolved finding with an
    unsettled thread gets a reply saying why it is resolved."""
    texts = {(p, n): t for p, n, t in added_lines(diff)}
    replies: dict[str, BucketEntry] = {}
    if re_review is not None:
        replies = {e.fingerprint: e for e in re_review.still_open if e.thread_id}
    drafts: list[DraftComment] = []
    for f in findings:
        d = _as_dict(f)
        fp = finding_fingerprint(d, _cache=texts)
        path, line = split_location(str(d.get("location") or ""))
        anchored = bool(path and line is not None and (path, line) in texts)
        entry = replies.get(fp)
        drafts.append(DraftComment(
            id=f"d{len(drafts) + 1:02d}", run_id=run_id, pr_number=pr_number,
            body=("Still open: " if entry else "") + _draft_body(d),
            path=path if anchored and entry is None else None,
            line=line if anchored and entry is None else None,
            reply_to_thread=entry.thread_id if entry else None,
            rubric_id=str(d.get("rubric_id") or ""), severity=d.get("severity"),
            kind="reply" if entry else "finding", fingerprint=fp))
    if re_review is not None:
        for e in re_review.resolved:
            if e.thread_id and e.thread_status not in SETTLED_THREAD_STATUSES:
                drafts.append(DraftComment(
                    id=f"d{len(drafts) + 1:02d}", run_id=run_id, pr_number=pr_number,
                    body=f"Resolved: `{e.rubric_id}` ({e.reason}).", reply_to_thread=e.thread_id,
                    rubric_id=e.rubric_id, severity=e.severity, kind="reply",
                    fingerprint=e.fingerprint))
    drafts.append(DraftComment(id=f"d{len(drafts) + 1:02d}", run_id=run_id,
                               pr_number=pr_number, body=summary, kind="summary"))
    return drafts


def render_section(review: ReReview) -> str:
    """The report's re-review section: the prior run and the three bucket tables."""
    lines = ["## Re-review", "",
             (f"Against run `{review.prior_run_id}` of pull request {review.pr_number}: "
             f"{review.prior_count} prior finding(s); {len(review.resolved)} resolved, "
             f"{len(review.still_open)} still open, {len(review.new)} new."), ""]
    for title, rows in (("Resolved", review.resolved), ("Still open", review.still_open),
                        ("New", review.new)):
        lines += [f"### {title}", ""]
        if not rows:
            lines += ["None.", ""]
            continue
        lines += ["| Severity | Rubric id | Location | Prior location | Thread | Reason |",
                  "|---|---|---|---|---|---|"]
        for e in rows:
            thread = (f"{e.thread_id} ({e.thread_status})" if e.thread_id else "")
            if e.human_closed:
                thread += " closed by a person"
            cells = [e.severity, e.rubric_id, e.location, e.prior_location, thread, e.reason]
            lines.append("| " + " | ".join(_SPACE.sub(" ", str(c)).replace("|", "\\|")
                                           for c in cells) + " |")
        lines.append("")
    return "\n".join(lines)


__all__ = ["build_drafts", "compare", "finding_fingerprint", "fingerprint", "prior_of",
           "render_section", "split_location"]
