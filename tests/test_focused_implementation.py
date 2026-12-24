"""Focused patch preparation and explicitly authorized new modules."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from anaconda_harness import implementation, ledger, patch_prompt, snapshot
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.policy import ScopePolicy


@pytest.fixture
def focused_repo(tmp_path):
    repo = tmp_path / "repo"
    fixture_repository(repo, {
        "pkg/target.py": "from .helper import answer\n\ndef call():\n    return answer()\n",
        "pkg/helper.py": "def answer():\n    return 'NEIGHBOR_IMPLEMENTATION'\n",
        "pkg/unrelated.py": "VALUE = 'UNRELATED_SOURCE'\n",
        "pkg/tests/test_target.py": "def test_old():\n    assert True\n",
        "pkg/tests/helper.py": "def helper():\n    pass\n",
        "benchmarks/metric.py": "MINIMUM = 3\n",
        "outside/other.py": "VALUE = 'OUTSIDE_SOURCE'\n",
    }, "focused fixture")
    return repo, tmp_path / "profile"


def _reply(diff):
    return json.dumps({"justificativa": "Implementa o pedido.", "arquivos_tocados": ["pkg/newmod.py"],
                       "testes_novos": ["pkg/tests/test_newmod.py"], "riscos": [], "patch": diff})


NEW_MODULE = ("diff --git a/pkg/newmod.py b/pkg/newmod.py\nnew file mode 100644\n"
              "--- /dev/null\n+++ b/pkg/newmod.py\n@@ -0,0 +1,2 @@\n+def value():\n+    return 42\n")
NEW_TEST = ("diff --git a/pkg/tests/test_newmod.py b/pkg/tests/test_newmod.py\nnew file mode 100644\n"
            "--- /dev/null\n+++ b/pkg/tests/test_newmod.py\n@@ -0,0 +1,3 @@\n+from pkg.newmod import value\n"
            "+def test_value():\n+    assert value() == 42\n")


def test_focused_prepare_only_sends_targets_and_read_only_signatures(focused_repo):
    repo, profile = focused_repo
    result = implementation.prepare(repo, "pkg", profile, "Atualize call", target_paths=("pkg/target.py",))
    assert result.targets == ("pkg/target.py",)
    assert result.neighbors == ("pkg/helper.py",)
    assert "def answer(" in result.prompt
    assert "NEIGHBOR_IMPLEMENTATION" not in result.prompt
    assert "UNRELATED_SOURCE" not in result.prompt
    assert "OUTSIDE_SOURCE" not in result.prompt
    assert result.mapping == ()
    assert "pkg/unrelated.py" not in result.prompt
    assert "pkg/tests/test_target.py" not in result.prompt
    assert result.suggested_tests == ("pkg/tests/test_target.py",)
    assert "pkg/unrelated.py" in result.inventory
    assert "outside/other.py" not in result.prompt
    assert result.new_files == ()


def test_read_only_neighbor_and_unrelated_source_cannot_be_edited(focused_repo):
    repo, profile = focused_repo
    result = implementation.prepare(repo, "pkg", profile, "Mude o retorno", target_paths=("pkg/target.py",))
    for path in ("pkg/helper.py", "pkg/unrelated.py"):
        diff = (f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
                "@@ -1 +1 @@\n-VALUE = 1\n+VALUE = 2\n")
        reasons, *_ = implementation._evaluate(result, _reply(diff + NEW_TEST))
        assert f"arquivo fora dos alvos do pedido: {path}" in reasons


def test_only_usable_paths_are_suggested_as_pytest_arguments(tmp_path):
    repo = tmp_path / "repo"
    fixture_repository(repo, {"src/model.py": "def run(): pass\n",
                              "tests/test_model.py": "def test_run(): pass\n",
                              "pasta com espaço/test_model.py": "def test_run(): pass\n"}, "local")
    result = implementation.prepare(repo, ".", tmp_path / "profile", "Revisar", target_paths=("src/model.py",))
    assert result.suggested_tests == ("tests/test_model.py",)
    assert implementation._test_targets(result.suggested_tests) == result.suggested_tests


@pytest.mark.parametrize("target", ["pkg/missing.py", "outside/other.py", "pkg/../outside/other.py"])
def test_focused_target_must_be_in_scope_without_fallback(focused_repo, target):
    repo, profile = focused_repo
    with pytest.raises(ValueError):
        implementation.prepare(repo, "pkg", profile, "Atualize", target_paths=(target,))


@pytest.mark.parametrize("target", ["pkg/tests/test_target.py", "pkg/tests/helper.py", "benchmarks/metric.py"])
def test_explicitly_editable_files_must_not_be_protected_or_tests(focused_repo, target, monkeypatch):
    repo, profile = focused_repo
    monkeypatch.setattr(implementation, "read_inventory", lambda *_: pytest.fail("não deve ler o alvo bloqueado"))
    with pytest.raises(ValueError, match="alvo|protegido"):
        implementation.prepare(repo, ".", profile, "Atualize", target_paths=(target,))


def test_focused_target_must_actually_be_read(focused_repo, monkeypatch):
    repo, profile = focused_repo
    monkeypatch.setattr(implementation, "read_inventory", lambda *_args, **_kwargs: SimpleNamespace(files={}))
    with pytest.raises(ValueError):
        implementation.prepare(repo, "pkg", profile, "Atualize", target_paths=("pkg/target.py",))


def test_focused_reads_share_one_budget(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    fixture_repository(repo, {
        "pkg/one.py": "from . import dep\n" + "#" * 40000,
        "pkg/two.py": "VALUE = 1\n" + "#" * 40000,
        "pkg/dep.py": "def helper():\n    return 1\n" + "#" * 30000,
    }, "budget fixture")
    real_read, observed = implementation.read_inventory, []

    def capture(index, paths, **kwargs):
        observed.extend(index.entries[path].size for path in paths)
        return real_read(index, paths, **kwargs)

    monkeypatch.setattr(implementation, "read_inventory", capture)
    result = implementation.prepare(repo, "pkg", tmp_path / "profile", "Atualize",
                                    target_paths=("pkg/one.py", "pkg/two.py"))
    assert result.targets == ("pkg/one.py", "pkg/two.py")
    assert len(observed) <= snapshot.MAX_FILES
    assert sum(observed) <= snapshot.MAX_TOTAL_BYTES
    assert "pkg/dep.py" not in result.neighbors


def test_new_only_sends_no_source_and_requires_explicit_permission(focused_repo):
    repo, profile = focused_repo
    result = implementation.prepare(repo, "pkg", profile, "Crie módulo", new_files=("pkg/newmod.py",))
    assert result.targets == ()
    assert result.new_files == ("pkg/newmod.py",)
    assert result.neighbors == ()
    assert "pkg/newmod.py" in result.prompt
    assert "Only tests may be created" not in result.prompt
    assert "create all authorized new modules" in result.prompt
    assert "new file mode 100644" in result.prompt and "--- /dev/null" in result.prompt
    assert "test_*.py" in result.prompt
    assert "RED" in result.prompt and "GREEN" in result.prompt
    assert "UNRELATED_SOURCE" not in result.prompt
    assert "NEIGHBOR_IMPLEMENTATION" not in result.prompt
    assert "from .helper import answer" not in result.prompt
    with pytest.raises(ValueError):
        patch_prompt.build_request("pedido", {}, {}, "", True)


@pytest.mark.parametrize("path", [
    "new.py", "pkg/target.py", "pkg/tests/test_other.py", "pkg/test_new.py", "pkg/.private/new.py",
    "pkg/../outside/new.py", "pkg/new.txt", "outside/new.py", "pkg/absent/new.py", "pkg/conftest.py",
    "pkg/new-name.py", "pkg/new.py/child.py", "benchmarks/new.py", "C:/outside/new.py",
    "pkg/TEST_new.py", "pkg/novo_TEST.py", "pkg/TARGET.py", "pkg/COM1.py",
])
def test_new_module_rejects_unsafe_or_unavailable_path(focused_repo, path):
    repo, profile = focused_repo
    with pytest.raises(ValueError):
        implementation.prepare(repo, "pkg", profile, "Crie módulo", new_files=(path,))


def test_new_module_rejects_worktree_collision(focused_repo):
    repo, profile = focused_repo
    (repo / "pkg" / "newmod.py").write_text("untracked", encoding="utf-8")
    with pytest.raises(ValueError):
        implementation.prepare(repo, "pkg", profile, "Crie módulo", new_files=("pkg/newmod.py",))


def test_new_module_rejects_deleted_file_still_present_in_head(focused_repo):
    repo, profile = focused_repo
    (repo / "pkg" / "target.py").unlink()
    with pytest.raises(ValueError, match="existe|colide"):
        implementation.prepare(repo, "pkg", profile, "Crie módulo", new_files=("pkg/target.py",))


def test_new_module_cannot_be_its_own_test_even_with_path_variants(focused_repo):
    repo, profile = focused_repo
    with pytest.raises(ValueError, match="pytest"):
        implementation.prepare(repo, "pkg", profile, "Crie módulo", new_files=("pkg/newmod.py",),
                               tests=("pkg/./NEWMOD.py::test_value",))


def test_new_module_must_be_in_diff_and_accompanied_by_new_test(focused_repo):
    repo, profile = focused_repo
    result = implementation.prepare(repo, "pkg", profile, "Crie módulo", new_files=("pkg/newmod.py",),
                                    tests=("pkg/tests/test_target.py",))
    assert implementation._evaluate(result, _reply(NEW_TEST))[0]
    assert implementation._evaluate(result, _reply(NEW_MODULE))[0]
    assert not implementation._evaluate(result, _reply(NEW_MODULE + NEW_TEST))[0]


def test_diff_paths_with_space_b_are_preserved_for_red():
    module_path = "pacote b/pkg/newmod.py"
    test_path = "pacote b/test_newmod.py"
    module = NEW_MODULE.replace("pkg/newmod.py", module_path)
    test = NEW_TEST.replace("pkg/tests/test_newmod.py", test_path)
    diff = module + test
    validation = implementation.validate_patch(diff, {"pacote b/pkg/__init__.py"}, ScopePolicy())
    assert validation.accepted, validation.reasons
    assert validation.files == (module_path, test_path)
    assert implementation._diff_files(diff) == [module_path, test_path]
    assert implementation._blocks_of(diff, [test_path]) == test


def test_rejected_attempt_keeps_the_requested_new_module_in_patch_history(focused_repo, monkeypatch):
    repo, profile = focused_repo
    result = implementation.prepare(repo, "pkg", profile, "Crie módulo", new_files=("pkg/newmod.py",))
    reply = implementation.Reply(_reply(NEW_MODULE), {}, {})
    monkeypatch.setattr(implementation, "send", lambda *_: reply)
    patch = implementation.implement(result, provider="codex", model="fixture", blue=False, data_dir=profile)
    assert patch.state == "REJEITADO"
    record = ledger.patch_record(profile, patch.patch_id)
    assert record["arquivos"] == ["pkg/newmod.py"]
    assert not (repo / "pkg/newmod.py").exists()


def test_new_module_never_runs_as_pytest_target_and_test_still_runs_red_when_requested(monkeypatch):
    calls = []
    monkeypatch.setattr(implementation, "_red_on_base",
                        lambda _root, _commit, _diff, paths: (calls.append(("red", paths)) or ([], {})))
    monkeypatch.setattr(implementation, "_green_on_candidate",
                        lambda _root, _commit, _diff, paths, new: (calls.append(("green", paths, new)) or ([], {})))
    reasons, _ = implementation._verify_in_worktree(None, "commit", ("pkg/tests/test_newmod.py",), "diff",
                                                     ["pkg/newmod.py", "pkg/tests/test_newmod.py"])
    assert not reasons
    assert calls == [("red", ["pkg/tests/test_newmod.py"]), ("green", ["pkg/tests/test_newmod.py"], ("pkg/tests/test_newmod.py",))]


def test_preview_under_denied_policy_cannot_send(focused_repo, monkeypatch):
    repo, profile = focused_repo
    monkeypatch.setattr(implementation, "policy_for", lambda *_: ScopePolicy(allow_send=False))
    monkeypatch.setattr(implementation, "send", lambda *_: pytest.fail("provider send must remain blocked"))
    with pytest.raises(ValueError):
        implementation.prepare(repo, "pkg", profile, "Atualize", target_paths=("pkg/target.py",))
    result = implementation.prepare(repo, "pkg", profile, "Atualize", target_paths=("pkg/target.py",), preview=True)
    with pytest.raises(ValueError):
        implementation.implement(result, provider="claude-code", model="claude-sonnet-4-6", blue=False,
                                 data_dir=profile)


def test_preview_is_never_sendable_even_when_the_policy_allows_it(focused_repo, monkeypatch):
    repo, profile = focused_repo
    result = implementation.prepare(repo, "pkg", profile, "Crie módulo", new_files=("pkg/newmod.py",),
                                    preview=True)
    monkeypatch.setattr(implementation, "send", lambda *_: pytest.fail("prévia enviada ao provedor"))
    with pytest.raises(ValueError, match="prévia"):
        implementation.implement(result, provider="codex", model="fixture", blue=False, data_dir=profile)
    assert not profile.exists()
