"""Hypothesis expansion over bounded, synthetic committed sources."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess

import pytest

from anaconda_harness import snapshot
from anaconda_harness.policy import ScopePolicy, set_policy
from anaconda_harness.slicing import contract_source


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout.decode("ascii").strip()


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for key in tuple(os.environ):
        if key.upper().startswith("GIT_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_TERMINAL_PROMPT", "0")
    path = tmp_path / "repo"
    path.mkdir()
    git(path, "init", "-q")
    git(path, "config", "core.autocrlf", "false")
    return path


def write(repo: Path, path: str, value: str) -> None:
    dest = repo.joinpath(*path.split("/"))
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(value, encoding="utf-8", newline="\n")


def commit(repo: Path) -> str:
    git(repo, "add", "--all")
    git(repo, "-c", "user.name=Synthetic", "-c", "user.email=test@example.invalid",
        "commit", "-qm", "fixture")
    return git(repo, "rev-parse", "HEAD")


def render(files: dict[str, str]) -> str:
    return "Instruções\n" + json.dumps(files, ensure_ascii=False, sort_keys=True)


@pytest.mark.parametrize("definition", [
    "def all(values):\n    return False\n",
    "all = lambda values: False\n",
    "from .rules import validate as all\n",
    "from .rules import *\n",
    "if True:\n    all = lambda values: False\n",
])
def test_module_bindings_take_precedence_over_builtin_names_in_contract_slice(definition):
    source = definition + "\ndef validate_discount(values):\n    return all(values)\n"
    rows, _, external = contract_source(source, "validate_discount", 10_000)
    assert "all" in external
    assert len(rows) == len(source.splitlines())
    sliced, _, names = contract_source(source, "validate_discount", 10_000, include_module=False)
    assert "all" in names
    assert len(sliced) < len(rows)


def test_nested_binding_does_not_hide_a_module_builtin_override():
    source = (
        "def all(values):\n    return False\n"
        "def validate_discount(values):\n"
        "    def local():\n        all = 1\n        return all\n"
        "    return all(values)\n"
    )
    rows, _, external = contract_source(source, "validate_discount", 10_000)
    assert "all" in external
    assert len(rows) == len(source.splitlines())


def test_true_builtins_do_not_become_free_module_names():
    source = "def validate_discount(values):\n    return all(values)\n"
    _, _, external = contract_source(source, "validate_discount", 10_000)
    assert "all" not in external


def test_parameter_shadows_module_override_but_declared_global_remains_external():
    source = (
        "all = False\n"
        "def local_override(all):\n    return all()\n"
        "def use_global():\n    global all\n    all = True\n    return all\n"
    )
    assert "all" not in contract_source(source, "local_override", 10_000)[2]
    assert "all" in contract_source(source, "use_global", 10_000)[2]


@pytest.mark.parametrize(("source", "name"), [
    ("all = lambda values: False\ndef calculate(all=all):\n    return all([1])\n", "all"),
    ("rate = float\ndef calculate(rate: rate):\n    return rate\n", "rate"),
    ("def label(f):\n    return f\n@label\ndef calculate(label):\n    return label\n", "label"),
])
def test_definition_header_uses_module_names_before_parameters_bind(source, name):
    rows, _, external = contract_source(source, "calculate", 10_000)
    assert name in external
    assert len(rows) == len(source.splitlines())


@pytest.mark.parametrize("default", ["lambda value: value + 1", "[value for value in (1, 2)]"])
def test_definition_header_local_expression_names_are_not_module_dependencies(default):
    source = f"value = 99\ndef calculate(value, default={default}):\n    return value\n"
    rows, _, external = contract_source(source, "calculate", 10_000)
    assert "value" not in external
    assert 1 not in rows


@pytest.mark.parametrize("default", ["lambda: value", "[value for value in value]"])
def test_definition_header_nested_expression_retains_actual_module_dependencies(default):
    source = f"value = (1, 2)\ndef calculate(value, default={default}):\n    return value\n"
    rows, _, external = contract_source(source, "calculate", 10_000)
    assert "value" in external
    assert len(rows) == len(source.splitlines())


def fixture_sources(repo):
    write(repo, "src/checkout.py", (
        "from .discount import validate_discount\n"
        "def total(amount, discount):\n"
        "    return amount - discount if validate_discount(discount) else amount\n"
    ))
    write(repo, "src/discount.py", (
        "raise RuntimeError('source must not execute')\n"
        "def validate_discount(value):\n    return 0 <= value <= 20\n"
    ))
    write(repo, "src/unrelated.py", "def unused():\n    return 7\n")
    write(repo, "pricing.json", '{"maximum": 20, "moeda": "real"}\n')
    return commit(repo)


def test_expansion_preserves_targets_imported_definitions_configs_and_exact_budget(repo, tmp_path):
    revision = fixture_sources(repo)
    index = snapshot.inventory(repo, "src", permits=ScopePolicy().includes)
    write(repo, "src/discount.py", "raise RuntimeError('uncommitted content')\n")
    from anaconda_harness.hypothesis import selection_context
    selected, meta = selection_context(repo, index, ["src/checkout.py"], ["pricing.json"],
                                       tmp_path / "profile", 10_000, render)
    assert set(selected) == {"src/checkout.py", "src/discount.py", "pricing.json"}
    assert "def validate_discount" in selected["src/discount.py"]
    assert "uncommitted content" not in selected["src/discount.py"]
    assert meta["commit"] == revision
    assert meta["eligible_count"] == 4
    assert meta["read_count"] == 3
    assert meta["instructions_reserve_bytes"] == len(render({}).encode("utf-8"))
    assert meta["prompt_reserve_bytes"] == len(render(selected).encode("utf-8"))
    assert meta["budget_tokens"] == 10_000
    assert meta["git_blobs"] == {p: git(repo, "rev-parse", f"HEAD:{p}") for p in selected}
    assert meta["digests"] == {p: hashlib.sha256(s.encode("utf-8")).hexdigest()
                               for p, s in selected.items()}
    assert {item["kind"] for item in meta["origins"]} == {"target", "dependency", "config"}
    assert {tuple((item["source"], item["target"], item["line"])) for item in meta["dependencies"]} == {
        ("src/checkout.py", "src/discount.py", 1),
    }
    assert meta["unexamined_count"] == 1


def test_budget_never_discards_targets_and_reports_other_omissions(repo, tmp_path):
    fixture_sources(repo)
    index = snapshot.inventory(repo, "src")
    target = snapshot.read_inventory(index, ["src/checkout.py"]).files
    exact = len(render(target).encode("utf-8"))
    from anaconda_harness.hypothesis import selection_context
    selected, meta = selection_context(repo, index, ["src/checkout.py"], ["pricing.json"],
                                       tmp_path / "profile", exact, render)
    assert selected == target
    assert meta["prompt_reserve_bytes"] == exact
    assert {(entry["path"], entry["reason"]) for entry in meta["omissions"]} >= {
        ("src/discount.py", "budget"), ("pricing.json", "budget"),
    }
    with pytest.raises(ValueError, match="orçamento"):
        selection_context(repo, index, ["src/checkout.py"], [], tmp_path / "profile", exact - 1, render)


def test_composite_inventory_checks_location_policy_and_revision(repo, tmp_path):
    revision = fixture_sources(repo)
    from anaconda_harness.hypothesis import composite_inventory
    index = snapshot.inventory(repo, "src")
    combined, metadata = composite_inventory(repo, index, ["pricing.json"], tmp_path / "profile")
    assert combined.commit == revision and "pricing.json" in combined.entries
    assert metadata["omissions"] == []
    nested = snapshot.inventory(repo / "src", "src")
    with pytest.raises(ValueError):
        composite_inventory(repo / "src", nested, ["pricing.json"], tmp_path / "profile")
    set_policy(tmp_path / "restricted", repo, ["."], ["pricing.json"], False)
    with pytest.raises(ValueError, match="política"):
        composite_inventory(repo, index, ["pricing.json"], tmp_path / "restricted")
    write(repo, "pricing.json", '{"maximum": 10}\n')
    commit(repo)
    with pytest.raises(ValueError, match="commit"):
        composite_inventory(repo, index, ["pricing.json"], tmp_path / "profile")


def test_implicit_target_accepts_extra_configs_and_missing_history_is_reported(repo, tmp_path):
    fixture_sources(repo)
    index = snapshot.inventory(repo, "src")
    from anaconda_harness.hypothesis import composite_inventory, selection_context
    selected, meta = selection_context(repo, index, [], ["pricing.json"], tmp_path / "profile", 10_000, render)
    assert meta["implicit_target"] is True
    assert len(meta["targets"]) == 1
    assert "pricing.json" in selected
    (repo / "pricing.json").unlink()
    git(repo, "add", "--all")
    git(repo, "-c", "user.name=Synthetic", "-c", "user.email=test@example.invalid",
        "commit", "-qm", "remove config")
    current = snapshot.inventory(repo, "src")
    combined, status = composite_inventory(repo, current, ["pricing.json"], tmp_path / "profile", missing_ok=True)
    assert "pricing.json" not in combined.entries
    assert status["omissions"] == [{"kind": "config", "path": "pricing.json", "reason": "unavailable"}]
    set_policy(tmp_path / "restricted", repo, ["."], ["pricing.json"], False)
    with pytest.raises(ValueError, match="política"):
        composite_inventory(repo, current, ["pricing.json"], tmp_path / "restricted", missing_ok=True)


def test_unresolved_and_private_dependencies_are_visible_without_contents(repo, tmp_path):
    write(repo, "src/main.py", "from .helper import value\nfrom .outside import unknown\n")
    write(repo, "src/helper.py", "private_token = 'synthetic-sensitive-value'\nvalue = 1\n")
    commit(repo)
    index = snapshot.inventory(repo, "src")
    from anaconda_harness.hypothesis import selection_context
    selected, meta = selection_context(repo, index, ["src/main.py"], [], tmp_path / "profile", 10_000, render)
    assert set(selected) == {"src/main.py"}
    assert "synthetic-sensitive-value" not in json.dumps([selected, meta])
    assert any(item["reason"] == "privacy" for item in meta["omissions"])
    assert any(item["reason"] == "unresolved_or_outside_scope" for item in meta["omissions"])


def test_policy_change_during_selection_does_not_read_newly_denied_dependencies(repo, tmp_path, monkeypatch):
    fixture_sources(repo)
    index = snapshot.inventory(repo, "src")
    from anaconda_harness import hypothesis
    policies = iter((ScopePolicy(), ScopePolicy(deny=("src/discount.py",))))
    monkeypatch.setattr(hypothesis, "policy_for", lambda *args: next(policies))
    selected, meta = hypothesis.selection_context(repo, index, ["src/checkout.py"], [],
                                                  tmp_path / "profile", 10_000, render)
    assert "src/discount.py" not in selected
    assert meta["skipped"]["policy"] == 1
    assert any(item["reason"] == "unresolved_or_outside_scope" for item in meta["omissions"])


def test_transitive_local_imports_follow_selected_modules(repo, tmp_path):
    write(repo, "src/checkout.py", "from .discount import validate\ndef total(n):\n    return validate(n)\n")
    write(repo, "src/discount.py", "from .limits import maximum\ndef validate(n):\n    return n <= maximum\n")
    write(repo, "src/limits.py", "maximum = 20\n")
    commit(repo)
    index = snapshot.inventory(repo, "src")
    from anaconda_harness.hypothesis import selection_context
    selected, meta = selection_context(repo, index, ["src/checkout.py"], [], tmp_path / "profile", 10_000, render)
    assert set(selected) == {"src/checkout.py", "src/discount.py", "src/limits.py"}
    assert {(edge["source"], edge["target"]) for edge in meta["dependencies"]} == {
        ("src/checkout.py", "src/discount.py"), ("src/discount.py", "src/limits.py"),
    }


def test_edge_limit_keeps_discovered_context_and_reports_omission(repo, tmp_path, monkeypatch):
    write(repo, "src/total.py", "from .fee import get_fee\nfrom .tax import get_tax\ndef total(n):\n    return n + get_fee() + get_tax()\n")
    write(repo, "src/fee.py", "def get_fee():\n    return 2\n")
    write(repo, "src/tax.py", "def get_tax():\n    return 3\n")
    write(repo, "settings.json", '{"currency": "BRL"}\n')
    commit(repo)
    index = snapshot.inventory(repo, "src")
    from anaconda_harness import hypothesis
    monkeypatch.setattr(hypothesis, "MAX_EDGES", 1)
    selected, meta = hypothesis.selection_context(repo, index, ["src/total.py"], ["settings.json"],
                                                  tmp_path / "profile", 10_000, render)
    assert set(selected) == {"src/total.py", "src/fee.py", "settings.json"}
    assert meta["analysis"]["graph_limit_reached"] is True
    assert any(item["reason"] == "edge_limit" for item in meta["omissions"])
    assert meta["prompt_reserve_bytes"] == len(render(selected).encode("utf-8"))


def test_ast_work_limit_keeps_imports_already_examined(repo, tmp_path, monkeypatch):
    write(repo, "src/total.py", "from .fee import FEE\ndef total(amount):\n    return amount + FEE\n")
    write(repo, "src/fee.py", "FEE = 1\n")
    commit(repo)
    index = snapshot.inventory(repo, "src")
    from anaconda_harness import hypothesis
    monkeypatch.setattr(hypothesis, "MAX_AST_NODES", 3)
    selected, meta = hypothesis.selection_context(repo, index, ["src/total.py"], [],
                                                  tmp_path / "profile", 10_000, render)
    assert meta["analysis"]["ast_nodes"] == meta["limits"]["ast_nodes"] == 3
    assert any(item["reason"] == "ast_limit" for item in meta["omissions"])
    assert set(selected) == {"src/total.py", "src/fee.py"}
    assert [(edge["source"], edge["target"]) for edge in meta["dependencies"]] == [("src/total.py", "src/fee.py")]


def test_explicit_targets_must_exist_and_use_the_authorized_policy(repo, tmp_path):
    fixture_sources(repo)
    index = snapshot.inventory(repo, "src")
    from anaconda_harness.hypothesis import selection_context
    with pytest.raises(ValueError):
        selection_context(repo, index, ["src/missing.py"], [], tmp_path / "profile", 10_000, render)
    set_policy(tmp_path / "restricted", repo, ["."], ["src/discount.py"], False)
    with pytest.raises(ValueError, match="política"):
        selection_context(repo, index, ["src/discount.py"], [], tmp_path / "restricted", 10_000, render)


@pytest.mark.parametrize("statement", ["from . import taxa", "from .taxa import calcular"])
@pytest.mark.parametrize("local", [False, True])
def test_relative_import_never_spends_budget_on_another_source_root(repo, tmp_path, statement, local):
    from anaconda_harness.hypothesis import selection_context

    target = "loja/pedido.py"
    files = {target: statement + "\n", "limite.json": '{"máximo": 10}\n'}
    if local:
        files["loja/taxa.py"] = "def calcular(): return 2\n"
    for path, text in files.items():
        write(repo, path, text)
    write(repo, "src/loja/taxa.py", "taxa = 9\n")
    commit(repo)
    budget = len(render(files).encode("utf-8"))
    selected, meta = selection_context(repo, snapshot.inventory(repo, "."), [target], ["limite.json"],
                                       tmp_path / "profile", budget, render)
    assert selected == files
    assert meta["prompt_reserve_bytes"] == budget
    assert meta["read_count"] == len(files)
    assert meta["analysis"]["unresolved_imports"] == int(not local)
    assert meta["analysis"]["ambiguous_imports"] == 0
