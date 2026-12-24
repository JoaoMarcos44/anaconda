"""Explicitly selected documentation remains subject to implementation boundaries."""
from __future__ import annotations

import hashlib
import json
from dataclasses import replace

import pytest

from anaconda_harness import implementation, ledger, patch_ui, snapshot, terminal
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.policy import ScopePolicy
from anaconda_harness.provenance import Reply
from anaconda_harness.sandbox_git import _git


@pytest.fixture
def doc_repo(tmp_path):
    repo = tmp_path / "repo"
    fixture_repository(repo, {
        "src/model.py": "VALUE = 1\n",
        "tests/test_model.py": "def test_model():\n    assert True\n",
        "README.md": "# Root documentation\n",
        "docs/skills.md": "# Committed documentation\n",
        "docs/nested/guide.md": "# Nested documentation\n",
        "docs/other.md": "# Unselected documentation\n",
        "docs/.hidden.md": "# Hidden\n",
        "docs/secret.md": "# Private\n",
        "docs/test_guide.md": "# Existing test\n",
        "docs/large.md": "x" * (snapshot.MAX_FILE_BYTES + 1),
        "docs/binary.md": "# Binary\x00\n",
        "other.md": "# Not a documentation target\n",
    }, "documentation fixture")
    return repo, tmp_path / "profile"


def _doc_diff(path="docs/skills.md"):
    return (f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
            "@@ -1 +1 @@\n-# Committed documentation\n+# Updated documentation\n")


def _test_diff():
    path = "tests/test_docs_new.py"
    return (f"diff --git a/{path} b/{path}\nnew file mode 100644\n--- /dev/null\n+++ b/{path}\n"
            "@@ -0,0 +1,2 @@\n+def test_docs():\n+    assert True\n")


def _reply(diff, files, new_tests=()):
    return json.dumps({"justificativa": "Update documentation", "arquivos_tocados": list(files),
                       "testes_novos": list(new_tests), "riscos": [], "patch": diff})


@pytest.mark.parametrize("path", ["README.md", "docs/skills.md", "docs/nested/guide.md"])
def test_named_document_comes_from_head_only_and_does_not_expand_the_default_inventory(doc_repo, path):
    repo, profile = doc_repo
    original = (repo / path).read_text(encoding="utf-8")
    (repo / path).write_text("# Uncommitted edit\n", encoding="utf-8")

    ordinary = snapshot.inventory(repo, ".")
    assert path not in ordinary.entries
    result = implementation.prepare(repo, ".", profile, "Update documentation",
                                    tests=("tests/test_model.py",), target_paths=("src/model.py", path))

    assert set(result.targets) == {"src/model.py", path}
    assert path in result.inventory and "docs/other.md" not in result.inventory
    assert original.strip() in result.prompt and "Uncommitted edit" not in result.prompt
    assert "Unselected documentation" not in result.prompt
    assert result.mapping == ()


def test_scan_without_named_targets_still_excludes_documentation(doc_repo):
    repo, profile = doc_repo
    result = implementation.prepare(repo, ".", profile, "Update source")
    assert "docs/skills.md" not in result.targets
    assert "docs/skills.md" not in result.inventory
    assert "Committed documentation" not in result.prompt


@pytest.mark.parametrize("path", [
    "other.md", "src/model.md", "docs/.hidden.md", "docs/secret.md", "docs/test_guide.md",
    "docs/missing.md", "docs/../README.md", "docs/large.md", "docs/binary.md", "docs/skills.txt",
])
def test_unavailable_hidden_private_or_out_of_policy_document_is_rejected(doc_repo, path):
    repo, profile = doc_repo
    with pytest.raises(ValueError):
        implementation.prepare(repo, ".", profile, "Update documentation", target_paths=(path,))


def test_document_respects_scope_repository_directory_and_policy(doc_repo, monkeypatch):
    repo, profile = doc_repo
    result = implementation.prepare(repo / "docs", "docs", profile, "Update documentation",
                                    target_paths=("docs/skills.md",))
    assert result.targets == ("docs/skills.md",)
    exact = implementation.prepare(repo, "docs/skills.md", profile, "Update documentation",
                                   target_paths=("docs/skills.md",))
    assert exact.targets == ("docs/skills.md",)
    with pytest.raises(ValueError):
        implementation.prepare(repo, "src", profile, "Update documentation", target_paths=("docs/skills.md",))
    with pytest.raises(ValueError):
        implementation.prepare(repo / "src", "src", profile, "Update documentation", target_paths=("docs/skills.md",))
    monkeypatch.setattr(implementation, "policy_for", lambda *_: ScopePolicy(deny=("docs/skills.md",)))
    with pytest.raises(ValueError):
        implementation.prepare(repo, ".", profile, "Update documentation", target_paths=("docs/skills.md",))


@pytest.mark.parametrize("path", ["README.md", "docs/skills.md", "docs/nested/guide.md"])
def test_document_inventory_is_exact_and_keeps_ordinary_inventory_unchanged(doc_repo, path):
    repo, _ = doc_repo
    assert snapshot.is_document_path(path)
    index = snapshot.inventory_document(repo, path)
    assert set(index.entries) == {path}
    assert path not in snapshot.inventory(repo, ".").entries
    assert snapshot.inventory_document(repo, path, permits=lambda _: False).skipped == {"policy": 1}


@pytest.mark.parametrize("path", ["other.md", "docs/.hidden.md", "docs/secret.md", "docs/../README.md",
                                  "docs/CON.md", "docs/file?.md", "docs/guide.txt", "/README.md"])
def test_document_inventory_refuses_unsafe_names_without_reading(doc_repo, path):
    repo, _ = doc_repo
    assert not snapshot.is_document_path(path)
    with pytest.raises(ValueError):
        snapshot.inventory_document(repo, path)


def test_document_inventory_reports_missing_files_and_rejects_subdirectory_escape(doc_repo):
    repo, _ = doc_repo
    index = snapshot.inventory_document(repo, "docs/missing.md")
    assert not index.entries and index.skipped == {"scope_absent": 1}
    with pytest.raises(ValueError, match="escopo"):
        snapshot.inventory_document(repo / "src", "docs/skills.md")


def test_document_named_directory_does_not_expand_into_its_contents(tmp_path):
    repo = tmp_path / "repo"
    fixture_repository(repo, {"docs/guide.md/child.py": "VALUE = 1\n"}, "directory fixture")
    index = snapshot.inventory_document(repo, "docs/guide.md")
    assert not index.entries


def test_document_is_rejected_if_head_changes_during_selection(doc_repo, monkeypatch):
    repo, profile = doc_repo
    original = snapshot.inventory_document

    def changed(*args, **kwargs):
        return replace(original(*args, **kwargs), commit="0" * 40)

    monkeypatch.setattr(snapshot, "inventory_document", changed)
    with pytest.raises(ValueError, match="commit changed"):
        implementation.prepare(repo, ".", profile, "Update documentation", target_paths=("docs/skills.md",))


def test_git_symlink_document_is_never_read(doc_repo):
    repo, profile = doc_repo
    oid = _git(repo, ["rev-parse", "HEAD:docs/skills.md"])
    assert oid.code == 0
    stage = _git(repo, ["update-index", "--add", "--cacheinfo", "120000", oid.output.strip(), "docs/skills.md"])
    assert stage.code == 0, stage.output
    commit = _git(repo, ["-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                         "-c", "commit.gpgsign=false", "commit", "-qm", "symlink fixture"])
    assert commit.code == 0, commit.output
    index = snapshot.inventory_document(repo, "docs/skills.md")
    assert not index.entries and index.skipped == {"symlink": 1}
    with pytest.raises(ValueError):
        implementation.prepare(repo, ".", profile, "Update documentation", target_paths=("docs/skills.md",))


def test_document_and_source_share_the_same_read_budget(tmp_path):
    repo = tmp_path / "repo"
    fixture_repository(repo, {"src/model.py": "#" * snapshot.MAX_FILE_BYTES,
                              "docs/skills.md": "#" * snapshot.MAX_FILE_BYTES,
                              "README.md": "# Root\n"}, "budget fixture")
    with pytest.raises(ValueError, match="orçamento"):
        implementation.prepare(repo, ".", tmp_path / "profile", "Update documentation",
                               target_paths=("src/model.py", "docs/skills.md", "README.md"))


def test_document_still_passes_through_privacy_validation(doc_repo):
    repo, profile = doc_repo
    # The input is deliberately synthetic and the error must never contain the value.
    fixture_repository_path = repo.parent / "sensitive-repo"
    fixture_repository(fixture_repository_path, {
        "docs/skills.md": 'password = "synthetic-value-password"\n',
    }, "synthetic privacy fixture")
    with pytest.raises(ValueError, match="privacidade") as error:
        implementation.prepare(fixture_repository_path, ".", profile, "Update documentation",
                               target_paths=("docs/skills.md",))
    assert "synthetic-value-password" not in str(error.value)


def test_document_is_existing_for_diff_and_preserves_review_boundary(doc_repo, monkeypatch):
    repo, profile = doc_repo
    prep = implementation.prepare(repo, ".", profile, "Update documentation",
                                  tests=("tests/test_model.py",), target_paths=("docs/skills.md",))
    text = _reply(_doc_diff(), ["docs/skills.md"])
    reasons, _, _, outcomes = implementation._evaluate(prep, text)
    assert not reasons and outcomes["arquivos_novos"] == []
    monkeypatch.setattr(implementation, "send", lambda *_args, **_kwargs: Reply(text, {}, {}))
    monkeypatch.setattr(implementation, "_verify_in_worktree",
                        lambda *_args: pytest.fail("verification must wait for review"))
    result = implementation.implement(prep, provider="codex", model="fixture", blue=False, data_dir=profile)
    assert result.state == "VALIDADO"
    assert ledger.patch_record(profile, result.patch_id)["arquivos"] == ["docs/skills.md"]
    assert (repo / "docs/skills.md").read_text(encoding="utf-8") == "# Committed documentation\n"


def test_implement_command_accepts_source_and_document_targets(doc_repo, monkeypatch):
    repo, profile = doc_repo
    source = ("diff --git a/src/model.py b/src/model.py\n--- a/src/model.py\n+++ b/src/model.py\n"
              "@@ -1 +1 @@\n-VALUE = 1\n+VALUE = 2\n")
    diff = source + _doc_diff()
    calls = []

    def send(prompt, *_args, **_kwargs):
        calls.append(prompt)
        return Reply(_reply(diff, ["src/model.py", "docs/skills.md"]), {}, {})

    monkeypatch.setattr(implementation, "send", send)
    monkeypatch.setattr(patch_ui.console_ui, "ask", lambda _question: "yes")
    session = terminal.Session(repo=repo, scope=".", data_dir=profile)
    session.execute("/implement --target=src/model.py --target=docs/skills.md "
                    "--tests=tests/test_model.py Update the model and documentation")

    assert len(calls) == 1 and "TARGET: src/model.py" in calls[0] and "TARGET: docs/skills.md" in calls[0]
    record, = ledger.patches(profile)
    assert record["estado"] == "VALIDADO" and record["arquivos"] == ["src/model.py", "docs/skills.md"]
    assert (repo / "src/model.py").read_text(encoding="utf-8") == "VALUE = 1\n"
    assert (repo / "docs/skills.md").read_text(encoding="utf-8") == "# Committed documentation\n"


def test_reviewed_document_diff_verifies_and_applies_in_separate_steps(doc_repo, monkeypatch):
    repo, profile = doc_repo
    prep = implementation.prepare(repo, ".", profile, "Update documentation",
                                  tests=("tests/test_model.py",), target_paths=("docs/skills.md",))
    text = _reply(_doc_diff(), ["docs/skills.md"])
    monkeypatch.setattr(implementation, "send", lambda *_args, **_kwargs: Reply(text, {}, {}))
    result = implementation.implement(prep, provider="codex", model="fixture", blue=False, data_dir=profile)
    assert result.state == "VALIDADO"
    assert (repo / "docs/skills.md").read_text(encoding="utf-8") == "# Committed documentation\n"

    reasons, verification = implementation.verify_after_review(profile, repo, result.patch_id, test_only=True)
    assert not reasons and verification["testes"]["codigo"] == 0
    assert (repo / "docs/skills.md").read_text(encoding="utf-8") == "# Committed documentation\n"
    implementation.apply(profile, repo, result.patch_id)
    assert (repo / "docs/skills.md").read_text(encoding="utf-8") == "# Updated documentation\n"


def test_unselected_document_cannot_be_added_or_modified_in_diff(doc_repo):
    repo, profile = doc_repo
    prep = implementation.prepare(repo, ".", profile, "Update documentation",
                                  tests=("tests/test_model.py",), target_paths=("docs/skills.md",))
    modified = _doc_diff("docs/other.md")
    created = ("diff --git a/docs/other.md b/docs/other.md\nnew file mode 100644\n"
               "--- /dev/null\n+++ b/docs/other.md\n@@ -0,0 +1 @@\n+# New\n")
    for diff in (modified, created):
        assert implementation._evaluate(prep, _reply(diff, ["docs/other.md"]))[0]


def test_repair_reuses_named_document_and_original_test(doc_repo):
    repo, profile = doc_repo
    commit = snapshot.inventory(repo, ".").commit
    diff = _doc_diff() + _test_diff()
    outcomes = {"diff": diff, "motivos": [], "uso": {}, "testes_solicitados": ["tests/test_model.py"],
                "arquivos_novos": ["tests/test_docs_new.py"]}
    pid = ledger.record_patch(profile, commit_base=commit, request_sha256=hashlib.sha256(b"request").hexdigest())
    ledger.transition_patch(profile, pid, "VALIDADO", diff_sha256=hashlib.sha256(diff.encode()).hexdigest(),
                            files=["docs/skills.md", "tests/test_docs_new.py"], outcomes=outcomes)
    failure = {"codigo": 1, "saida": "FAILED", "tempo": 0.1, "estourou_prazo": False}
    outcomes.update(testes_base=failure, testes=failure)
    ledger.transition_patch(profile, pid, "REJEITADO", outcomes=outcomes, reason="Failed")

    prep = implementation.prepare(repo, ".", profile, "Fix documentation", repair_id=pid)
    assert prep.targets == ("docs/skills.md",)
    assert prep.repair.new_tests == ("tests/test_docs_new.py",)
    reasons, repaired, _, metadata = implementation._evaluate(prep, _reply(_doc_diff(), ["docs/skills.md"]))
    assert not reasons and repaired == diff
    assert metadata["arquivos_novos"] == ["tests/test_docs_new.py"]
