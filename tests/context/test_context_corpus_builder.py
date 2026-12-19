"""Spec 2: the synthetic corpus and its seeded builder with a ``--check``."""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from collections import Counter

import pytest
from _helpers import REPO_ROOT

BUILDER = REPO_ROOT / "scripts" / "build_context_corpus.py"
CORPUS = REPO_ROOT / "adra" / "data" / "context_corpus"
FILES = ("rules.jsonl", "tasks.jsonl", "manifest.json")


def _builder():
    spec = importlib.util.spec_from_file_location("build_context_corpus", BUILDER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # Dataclasses with postponed annotations resolve their module through sys.modules.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def corpus():
    from adra.context import load_corpus

    return load_corpus()


def test_builder_is_deterministic_and_matches_the_committed_files(tmp_path):
    builder = _builder()
    first, second = tmp_path / "a", tmp_path / "b"
    assert builder.main(["--out", str(first)]) == 0
    assert builder.main(["--out", str(second)]) == 0
    for name in FILES:
        assert (first / name).read_bytes() == (second / name).read_bytes(), name
        assert (first / name).read_bytes() == (CORPUS / name).read_bytes(), name
    assert builder.main(["--check"]) == 0


def test_check_fails_when_a_file_drifts(tmp_path):
    builder = _builder()
    out = tmp_path / "c"
    assert builder.main(["--out", str(out)]) == 0
    tasks = out / "tasks.jsonl"
    tasks.write_text(tasks.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    assert builder.main(["--check", "--out", str(out)]) == 1
    (out / "manifest.json").unlink()
    assert builder.main(["--check", "--out", str(out)]) == 1


def test_a_different_seed_changes_the_corpus(tmp_path):
    builder = _builder()
    out = tmp_path / "d"
    assert builder.main(["--out", str(out), "--seed", "99"]) == 0
    assert (out / "tasks.jsonl").read_bytes() != (CORPUS / "tasks.jsonl").read_bytes()


def test_rule_counts_cover_every_source_kind_and_scope_dimension(corpus):
    from adra.context import SCOPE_DIMENSIONS, SOURCE_KINDS

    assert len(corpus.rules) >= 300
    kinds = Counter(r.source_kind for r in corpus.rules)
    assert set(kinds) == set(SOURCE_KINDS), kinds
    for dimension in SCOPE_DIMENSIONS:
        assert any(getattr(r.scope, dimension) for r in corpus.rules), dimension
    assert sum(r.pinned for r in corpus.rules) >= 10
    assert any(r.incident_id for r in corpus.rules)
    assert len({r.id for r in corpus.rules}) == len(corpus.rules)


def test_task_counts_cover_every_reason_class_and_case(corpus):
    from adra.context import REASON_CLASSES

    assert len(corpus.tasks) >= 600
    reasons = Counter(a.reason for t in corpus.tasks for a in t.applicable)
    assert set(reasons) == set(REASON_CLASSES), reasons
    tags = Counter(tag for t in corpus.tasks for tag in t.tags)
    for tag in ("lexical_mismatch", "bilingual", "typo", "near_duplicate_distractor",
                "scope_hidden"):
        assert tags[tag] >= 20, (tag, tags[tag])
    groups = Counter(t.incident_group for t in corpus.tasks if t.incident_group)
    assert len(groups) >= 10
    assert all(count >= 2 for count in groups.values())
    assert len({t.id for t in corpus.tasks}) == len(corpus.tasks)


def test_lexical_mismatch_tasks_share_no_content_token_with_their_rule(corpus):
    from adra.context.retrieval import tokenize

    by_id = corpus.rule_index()
    checked = 0
    for task in corpus.tasks:
        if "lexical_mismatch" not in task.tags:
            continue
        words = set(tokenize(task.query.task))
        for item in task.applicable:
            if item.reason != "semantic_trigger":
                continue
            unit = by_id[item.rule_id]
            rule_words = set(tokenize(" ".join((unit.title, *unit.heading_trail, unit.body))))
            assert not words & rule_words, (task.id, unit.id, sorted(words & rule_words))
            checked += 1
    assert checked >= 20


def test_distractors_are_near_duplicates_and_never_applicable(corpus):
    from adra.context.retrieval import tokenize

    by_id = corpus.rule_index()
    checked = 0
    for task in corpus.tasks:
        if not task.distractors:
            continue
        applicable = {a.rule_id for a in task.applicable}
        for distractor in task.distractors:
            assert distractor not in applicable
            words = set(tokenize(by_id[distractor].body))
            best = max(len(words & set(tokenize(by_id[a].body))) / len(words | set(
                tokenize(by_id[a].body))) for a in applicable)
            assert best >= 0.5, (task.id, distractor, best)
            checked += 1
    assert checked >= 20


def test_bilingual_and_typo_tasks_look_the_part(corpus):
    spanish = re.compile(r"[\u00e1\u00e9\u00ed\u00f3\u00fa\u00f1]|\b(el|la|los|las|del|para|"
                         r"antes|revisa|corre|ejecuci)", re.IGNORECASE)
    bilingual = [t for t in corpus.tasks if "bilingual" in t.tags]
    assert all(spanish.search(t.query.task) for t in bilingual)
    assert any(re.search(r"[\u00e1\u00e9\u00ed\u00f3\u00fa\u00f1]", t.query.task)
               for t in bilingual)


def test_hidden_scope_tasks_omit_a_scope_field(corpus):
    hidden = [t for t in corpus.tasks if "scope_hidden" in t.tags]
    for task in hidden:
        q = task.query
        assert None in (q.workspace, q.repository, q.task_type, q.environment) \
            or not q.action_classes


def test_incident_groups_never_mix_with_their_rule_before_it_exists(corpus):
    by_id = corpus.rule_index()
    for task in corpus.tasks:
        for item in task.applicable:
            assert by_id[item.rule_id].created <= task.timestamp


def test_manifest_counts_and_split_cutoff(corpus):
    manifest = corpus.manifest
    assert manifest.seed == 17
    assert manifest.counts.rules == len(corpus.rules)
    assert manifest.counts.tasks == len(corpus.tasks)
    assert manifest.split_cutoff is not None
    before = [t for t in corpus.tasks if t.timestamp < manifest.split_cutoff]
    assert 0.4 < len(before) / len(corpus.tasks) < 0.85


def test_corpus_files_hold_no_machine_path_or_foreign_domain():
    for name in FILES:
        text = (CORPUS / name).read_text(encoding="utf-8")
        # A drive letter stands alone; "https://" is a URL scheme, checked below.
        assert not re.search(r"(?<![A-Za-z])[A-Za-z]:[\\/]", text), name
        for domain in re.findall(r"@([A-Za-z0-9.-]+\.[a-z]{2,})", text):
            assert domain == "example.org", (name, domain)
        for host in re.findall(r"https?://([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*)", text):
            assert host.endswith("example.org"), (name, host)


def test_corpus_readme_states_limits():
    readme = (CORPUS / "README.md").read_text(encoding="utf-8")
    assert "can show" in readme and "cannot show" in readme
    manifest = json.loads((CORPUS / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["generator"] == "scripts/build_context_corpus.py"
