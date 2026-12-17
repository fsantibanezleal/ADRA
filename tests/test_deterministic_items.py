"""I-15: the removed-keys resolver and the deletion scan."""

from __future__ import annotations

import json

from _helpers import events_of, make_settings

from adra.run import run_skill
from adra.state import Severity
from adra.tools.revision_tools import deletion_scan, removed_keys

CATALOG_BEFORE = "sales:\n  type: table\nstores:\n  type: table\n"
CATALOG_AFTER = "sales:\n  type: table\n"
CI_OK = {"stdout": "Ran 3 tests in 0.1s\nOK", "returncode": 0}


def test_a_removed_key_across_revisions_is_a_located_blocker():
    result = removed_keys(before={"conf/catalog.yml": CATALOG_BEFORE},
                          after={"conf/catalog.yml": CATALOG_AFTER})
    [finding] = result.findings
    assert finding.severity is Severity.BLOCKER
    assert finding.rubric_id == "over_deletion_regression"
    assert finding.location == "conf/catalog.yml:3"
    assert "stores" in finding.evidence
    assert result.data["removed"] == ["conf/catalog.yml:stores"]


def test_a_key_the_intake_allows_is_kept_but_not_blocking():
    result = removed_keys(before={"conf/catalog.yml": CATALOG_BEFORE},
                          after={"conf/catalog.yml": CATALOG_AFTER},
                          allowed=["conf/catalog.yml:stores"])
    [finding] = result.findings
    assert finding.severity is Severity.MINOR and "declared" in finding.evidence


def test_nested_json_keys_are_resolved():
    before = json.dumps({"sources": {"orders": {"format": "delta"}, "stores": {}}}, indent=2)
    after = json.dumps({"sources": {"orders": {"format": "delta"}}}, indent=2)
    result = removed_keys(before={"conf/app.json": before}, after={"conf/app.json": after})
    assert result.data["removed"] == ["conf/app.json:sources.stores"]


def test_removed_keys_from_a_diff_ignore_moved_keys():
    diff = ("--- a/conf/catalog.yml\n+++ b/conf/catalog.yml\n@@ -1,4 +1,4 @@\n"
            " sales:\n   type: table\n-stores:\n-  type: table\n-orders:\n+orders:\n")
    result = removed_keys(diff=diff)
    assert result.data["removed"] == ["conf/catalog.yml:stores"]
    assert result.findings[0].location == "conf/catalog.yml:3"


def test_pr_eval_blocks_an_undeclared_removed_key_and_accepts_a_declared_one(tmp_path):
    base = {"source_branch": "task/x", "target_branch": "develop",
            "git_fixture": {"behind": 0, "deletions": [], "renames": []},
            "bundle_fixture": {"stdout": "Validation OK!", "returncode": 0},
            "revisions": {"before": {"conf/catalog.yml": CATALOG_BEFORE},
                          "after": {"conf/catalog.yml": CATALOG_AFTER}}}
    blocked = run_skill("pr_eval", base, settings=make_settings(tmp_path / "a"))
    verdict = events_of(blocked, "critic.verdict")[-1].payload
    assert "over_deletion_regression" in {f.rubric_id for f in verdict.blocking}
    declared = {**base, "intended_change": {"removed_keys": ["conf/catalog.yml:stores"]}}
    allowed = run_skill("pr_eval", declared, settings=make_settings(tmp_path / "b"))
    verdict = events_of(allowed, "critic.verdict")[-1].payload
    assert "over_deletion_regression" not in {f.rubric_id for f in verdict.blocking}


def test_the_deletion_scan_locates_files_tables_and_public_functions():
    diff = (
        "diff --git a/old/report.py b/old/report.py\ndeleted file mode 100644\n"
        "--- a/old/report.py\n+++ /dev/null\n@@ -1,2 +0,0 @@\n-def build():\n-    pass\n"
        "--- a/db/migrate.sql\n+++ b/db/migrate.sql\n@@ -1,1 +1,2 @@\n select 1;\n"
        "+DROP TABLE sales.orders;\n"
        "--- a/pay/api.py\n+++ b/pay/api.py\n@@ -10,4 +10,2 @@\n-def settle(tx):\n"
        "-def _helper():\n-def refund(tx):\n+def refund(tx, reason):\n"
    )
    result = deletion_scan(diff)
    located = {(f.evidence.split(":", 1)[0], f.location) for f in result.findings}
    assert ("deleted file", "old/report.py") in located
    assert ("dropped table", "db/migrate.sql:2") in located
    assert ("removed public function", "pay/api.py:10") in located
    assert not any("refund" in f.evidence or "_helper" in f.evidence for f in result.findings)
    assert all(f.severity is Severity.BLOCKER and f.rubric_id == "destructive_deletions"
               for f in result.findings)


def test_code_review_grounds_destructive_deletions_and_intent_cannot_silence_it(tmp_path):
    diff = "--- a/db/m.sql\n+++ b/db/m.sql\n@@ -1,1 +1,2 @@\n select 1;\n+DROP TABLE t;\n"
    intake = {"diff": diff, "ci_command": "make test", "ci_fixture": CI_OK,
              "intended_change": {"intent": "Retire table t.", "intended": [
                  {"rubric_id": "destructive_deletions", "reason": "t is retired"}]}}
    result = run_skill("code_review", intake, settings=make_settings(tmp_path))
    assert result.status == "escalated"
    tools = {ev.payload.name for ev in events_of(result, "tool.result")}
    assert "deletion_scan" in tools
    verdict = events_of(result, "critic.verdict")[-1].payload
    assert "destructive_deletions" in {f.rubric_id for f in verdict.blocking}
    assert [f.action for f in verdict.filtered] == ["refused"]
