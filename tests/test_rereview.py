"""I-16: re-review. A re-review takes a prior run of the same pull request from the run
store and puts every finding in exactly one bucket: resolved, still open or new. Matching
uses the rubric id, the file and a content fingerprint, never the line number alone."""

from __future__ import annotations

import pytest
from _helpers import events_of, make_settings

from adra.rereview import compare, fingerprint


def _f(rubric_id, location, message="m", severity="major", evidence="", fp=None):
    out = {"severity": severity, "category": "c", "rubric_id": rubric_id, "message": message,
           "location": location, "evidence": evidence, "source": "t"}
    if fp is not None:
        out["fingerprint"] = fp
    return out


def _diff(path: str, lines: list[str]) -> str:
    return f"+++ b/{path}\n" + "".join(f"+{ln}\n" for ln in lines)


def test_fingerprint_ignores_the_line_number_and_whitespace() -> None:
    a = fingerprint("swallowed_error", "src/a.py", "    except Exception:  ")
    b = fingerprint("swallowed_error", "src/a.py", "except   Exception:")
    assert a == b and len(a) == 16
    assert a != fingerprint("swallowed_error", "src/a.py", "except ValueError:")
    assert a != fingerprint("swallowed_error", "src/b.py", "except Exception:")
    assert a != fingerprint("other_item", "src/a.py", "except Exception:")


def test_a_moved_finding_with_the_same_content_is_still_open() -> None:
    prior_diff = _diff("src/a.py", ["x = 1", "except Exception:"])
    current_diff = _diff("src/a.py", ["x = 1", "y = 2", "z = 3", "except Exception:"])
    review = compare([_f("swallowed_error", "src/a.py:2")], [_f("swallowed_error", "src/a.py:4")],
                     pr_number=1, prior_run_id="r0", prior_diff=prior_diff,
                     current_diff=current_diff)
    assert [e.rubric_id for e in review.still_open] == ["swallowed_error"]
    entry = review.still_open[0]
    assert entry.location == "src/a.py:4" and entry.prior_location == "src/a.py:2"
    assert not review.resolved and not review.new


def test_the_same_line_number_with_other_content_is_not_a_match() -> None:
    prior_diff = _diff("src/a.py", ["x = 1", "except Exception:"])
    current_diff = _diff("src/a.py", ["x = 1", "except KeyError:  # different statement"])
    review = compare([_f("swallowed_error", "src/a.py:2")], [_f("swallowed_error", "src/a.py:2")],
                     pr_number=1, prior_run_id="r0", prior_diff=prior_diff,
                     current_diff=current_diff)
    assert [e.prior_location for e in review.resolved] == ["src/a.py:2"]
    assert "content changed" in review.resolved[0].reason
    assert [e.location for e in review.new] == ["src/a.py:2"]
    assert not review.still_open


def test_a_finding_in_a_deleted_file_is_resolved_with_that_reason() -> None:
    prior_diff = _diff("src/a.py", ["except Exception:"])
    review = compare([_f("swallowed_error", "src/a.py:1")], [], pr_number=1, prior_run_id="r0",
                     prior_diff=prior_diff, current_diff="", deleted_paths=["src/a.py"])
    assert review.resolved[0].reason.startswith("file deleted")


def test_a_settled_thread_resolves_a_finding_that_no_longer_fires() -> None:
    from adra.connectors.base import Thread

    prior_diff = _diff("src/a.py", ["except Exception:"])
    current_diff = _diff("src/a.py", ["except Exception:"])
    prior = [_f("swallowed_error", "src/a.py:1")]
    prior_fp = compare(prior, [], pr_number=1, prior_run_id="r0", prior_diff=prior_diff,
                       current_diff=current_diff).still_open[0].fingerprint
    review = compare(prior, [], pr_number=1, prior_run_id="r0", prior_diff=prior_diff,
                     current_diff=current_diff,
                     threads=[Thread(id="9", status="fixed")], thread_of={prior_fp: "9"})
    assert review.resolved[0].thread_id == "9" and review.resolved[0].thread_status == "fixed"
    assert "thread" in review.resolved[0].reason


def test_a_finding_that_still_fires_on_a_human_closed_thread_is_still_open_and_flagged() -> None:
    from adra.connectors.base import Thread

    diff = _diff("src/a.py", ["except Exception:"])
    prior = [_f("swallowed_error", "src/a.py:1")]
    fp = compare(prior, [], pr_number=1, prior_run_id="r0", prior_diff=diff,
                 current_diff=diff).still_open[0].fingerprint
    review = compare(prior, [_f("swallowed_error", "src/a.py:1")], pr_number=1,
                     prior_run_id="r0", prior_diff=diff, current_diff=diff,
                     threads=[Thread(id="9", status="wont-fix")], thread_of={fp: "9"})
    entry = review.still_open[0]
    assert entry.human_closed and entry.thread_status == "wont-fix"


def test_unchanged_content_that_is_not_raised_again_stays_open() -> None:
    diff = _diff("src/a.py", ["except Exception:"])
    review = compare([_f("swallowed_error", "src/a.py:1")], [], pr_number=1, prior_run_id="r0",
                     prior_diff=diff, current_diff=diff)
    assert review.still_open and "unchanged" in review.still_open[0].reason


def test_every_prior_finding_lands_in_exactly_one_bucket() -> None:
    prior_diff = _diff("src/a.py", ["except Exception:", "print(1)", "datetime.now()"])
    current_diff = _diff("src/a.py", ["except Exception:", "datetime.now(tz=UTC)"])
    prior = [_f("swallowed_error", "src/a.py:1"), _f("swallowed_error", "src/a.py:1"),
             _f("debug_print", "src/a.py:2", severity="minor"),
             _f("timezone_naive_datetime", "src/a.py:3"),
             _f("contract_drift", "", message="the job output widens")]
    current = [_f("swallowed_error", "src/a.py:1"), _f("schedule_change", "src/a.py:2")]
    review = compare(prior, current, pr_number=1, prior_run_id="r0", prior_diff=prior_diff,
                     current_diff=current_diff)
    assert review.prior_count == 5 == len(review.resolved) + len(review.still_open)
    assert {e.rubric_id for e in review.new} == {"schedule_change"}


def test_a_finding_without_a_location_matches_on_its_normalized_message() -> None:
    prior = [_f("contract_drift", "", message="The job output widens at line 12")]
    current = [_f("contract_drift", "", message="the job output widens at line 40")]
    review = compare(prior, current, pr_number=1, prior_run_id="r0")
    assert len(review.still_open) == 1 and not review.new and not review.resolved


def test_without_a_prior_run_every_finding_is_new() -> None:
    review = compare([], [_f("swallowed_error", "src/a.py:1")], pr_number=1, prior_run_id="r0")
    assert review.prior_count == 0 and len(review.new) == 1


def test_a_stored_fingerprint_is_used_as_recorded() -> None:
    review = compare([_f("swallowed_error", "src/a.py:1", fp="abcdabcdabcdabcd")],
                     [_f("swallowed_error", "src/a.py:7", fp="abcdabcdabcdabcd")],
                     pr_number=1, prior_run_id="r0")
    assert review.still_open[0].fingerprint == "abcdabcdabcdabcd"


# --- end to end on the emulator --------------------------------------------------------------

def _first_and_rereview(tmp_path, skill: str):
    from adra.connectors.emulator import EmulatorRepo
    from adra.run import PullRequestSource, run_skill

    settings = make_settings(tmp_path, repo_path=tmp_path)
    repo = EmulatorRepo()
    first = run_skill(skill, settings=settings, source=PullRequestSource(number=101,
                                                                          provider=repo))
    repo.push_revision(101)
    again = run_skill(skill, settings=settings,
                      source=PullRequestSource(number=101, provider=repo,
                                               re_review_of=first.run_id))
    return first, again


def test_code_review_re_review_on_the_emulator_buckets_and_reports(tmp_path) -> None:
    first, again = _first_and_rereview(tmp_path, "code_review")
    assert again.status in ("accepted", "escalated"), again.error
    decided = events_of(again, "run.decided")[0].payload
    review = decided.re_review
    assert review.prior_run_id == first.run_id and review.pr_number == 101
    assert "language_leak" in {e.rubric_id for e in review.resolved}
    assert "test_discoverability" in {e.rubric_id for e in review.still_open}
    assert "timezone_naive_datetime" in {e.rubric_id for e in review.new}
    prior_findings = events_of(first, "run.decided")[0].payload.findings
    assert review.prior_count == len(prior_findings) > 0
    assert all(f.fingerprint for f in prior_findings)
    text = again.artifacts["review.md"]
    for heading in ("## Re-review", "### Resolved", "### Still open", "### New"):
        assert heading in text, heading
    assert first.run_id in text


def test_pr_eval_re_review_carries_the_buckets(tmp_path) -> None:
    first, again = _first_and_rereview(tmp_path, "pr_eval")
    review = events_of(again, "run.decided")[0].payload.re_review
    assert review is not None and review.prior_run_id == first.run_id
    assert "## Re-review" in again.artifacts["pr_verdict.md"]


def test_a_re_review_through_the_intake_key(tmp_path) -> None:
    from adra.connectors.emulator import EmulatorRepo
    from adra.run import PullRequestSource, run_skill

    settings = make_settings(tmp_path)
    repo = EmulatorRepo()
    first = run_skill("code_review", settings=settings,
                      source=PullRequestSource(number=101, provider=repo))
    again = run_skill("code_review", {"re_review_of": first.run_id}, settings=settings,
                      source=PullRequestSource(number=101, provider=repo))
    review = events_of(again, "run.decided")[0].payload.re_review
    assert review.prior_count == len(review.still_open) and not review.resolved


def test_a_re_review_of_another_pull_request_or_an_unknown_run_is_refused(tmp_path) -> None:
    from adra.connectors.emulator import EmulatorRepo
    from adra.run import PullRequestSource, run_skill, start_run_sync

    settings = make_settings(tmp_path)
    first = run_skill("code_review", settings=settings,
                      source=PullRequestSource(number=103, provider=EmulatorRepo()))
    with pytest.raises(ValueError, match="pull request 103"):
        start_run_sync("code_review", settings=settings, start=False,
                       source=PullRequestSource(number=101, provider=EmulatorRepo(),
                                                re_review_of=first.run_id))
    with pytest.raises(ValueError, match="no-such-run"):
        start_run_sync("code_review", settings=settings, start=False,
                       source=PullRequestSource(number=101, provider=EmulatorRepo(),
                                                re_review_of="no-such-run"))


def test_a_re_review_reads_the_threads_the_prior_drafts_were_posted_to(tmp_path) -> None:
    from adra.connectors.emulator import EmulatorRepo
    from adra.run import PullRequestSource, RunStore, run_skill

    settings = make_settings(tmp_path)
    repo = EmulatorRepo()
    first = run_skill("code_review", settings=settings,
                      source=PullRequestSource(number=101, provider=repo))
    store = RunStore(tmp_path / "runs")
    leak = next(d for d in store.drafts(first.run_id) if d.rubric_id == "test_discoverability")
    posted = store.post_comment(first.run_id, leak.id, repo)
    repo.set_thread_status(101, posted.thread_id, "closed")
    repo.push_revision(101)
    again = run_skill("code_review", settings=settings,
                      source=PullRequestSource(number=101, provider=repo,
                                               re_review_of=first.run_id))
    review = events_of(again, "run.decided")[0].payload.re_review
    entry = next(e for e in review.still_open if e.rubric_id == "test_discoverability")
    assert entry.thread_id == posted.thread_id and entry.human_closed
