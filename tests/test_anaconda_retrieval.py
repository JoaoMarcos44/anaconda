"""Offline search over synthetic, committed Git sources."""

from __future__ import annotations

from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from anaconda_harness import snapshot


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    ).stdout.decode("ascii").strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    directory = tmp_path / "repo"
    directory.mkdir()
    git(directory, "init", "-q")
    git(directory, "config", "core.autocrlf", "false")
    git(directory, "config", "core.hooksPath", os.devnull)
    git(directory, "config", "commit.gpgsign", "false")
    return directory


def write(repo: Path, name: str, contents: str | bytes) -> None:
    path = repo.joinpath(*name.split("/"))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(contents.encode("utf-8") if isinstance(contents, str) else contents)


def commit(repo: Path) -> str:
    git(repo, "add", "--all")
    git(repo, "-c", "user.name=Synthetic", "-c", "user.email=test@example.invalid",
        "commit", "-qm", "fixture")
    return git(repo, "rev-parse", "HEAD")


def search(repo: Path, query: str, scope: str = ".", **kwargs) -> dict:
    from anaconda_harness.retrieval import search_index
    return search_index(snapshot.inventory(repo, scope, **kwargs), query)


def test_imported_alias_reaches_definition_with_git_and_edge_provenance(repo):
    write(repo, "src/billing.py", "from .wallet import settle as finish\n\ndef charge_order(value):\n    return finish(value)\n")
    write(repo, "src/wallet.py", "def settle(value):\n    return value\n")
    revision = commit(repo)
    write(repo, "src/wallet.py", "uncommitted modification\n")

    result = search(repo, "charge_order", "src")
    assert result == search(repo, "charge_order", "src")
    assert result["mode"] == "offline_hybrid_search"
    assert (result["commit"], result["scope"]) == (revision, "src")
    target = next(item for item in result["results"] if item["path"] == "src/wallet.py")
    assert (target["start_line"], target["end_line"]) == (1, 1)
    assert target["oid"] == git(repo, "rev-parse", "HEAD:src/wallet.py")
    assert target["snippet"] == "def settle(value):"
    assert target["signals"]["lexical"] == 0
    assert target["signals"]["structural"] > 0
    assert target["relations"] == [{
        "kind": "calls", "source_path": "src/billing.py", "source_line": 4,
        "target_path": "src/wallet.py", "target_line": 1,
    }]
    assert result["coverage"]["python_parsed"] == 2


def test_local_and_module_alias_calls_resolve_but_shadowed_names_do_not(repo):
    write(repo, "src/main.py", (
        "from . import helper as mod\n"
        "def local_helper():\n    return 1\n"
        "def route_request():\n    local_helper()\n    mod.answer()\n"
        "def shadow_request(mod):\n    return mod.answer()\n"
    ))
    write(repo, "src/helper.py", "def answer():\n    return 42\n")
    commit(repo)
    result = search(repo, "route_request", "src")
    found = {(r["path"], r["start_line"]) for r in result["results"] if r["signals"]["structural"]}
    assert found == {("src/main.py", 2), ("src/helper.py", 1)}
    shadowed = search(repo, "shadow_request", "src")
    assert any(r["path"] == "src/main.py" and r["start_line"] == 7 for r in shadowed["results"])
    assert all(rel["source_line"] != 8 for row in shadowed["results"] for rel in row["relations"])


@pytest.mark.parametrize("import_line, call", [
    ("from .helper import complete as invoke", "invoke()"),
    ("from . import helper as mod", "mod.complete()"),
], ids=["imported-function", "module-alias"])
@pytest.mark.parametrize("additional_binding, unambiguous", [
    ("other = None\n", True),
    ("complete = None\n", False),
    ("complete: object = None\n", False),
    ("del complete\n", False),
    ("class complete:\n    pass\n", False),
    ("import unknown as complete\n", False),
    ("from unknown import complete\n", False),
    ("if enabled:\n    complete = None\n", False),
    ("from unknown import *\n", False),
    ("complete: object\n", True),
    ("if enabled:\n    complete: object\n", True),
    ("values = [complete for complete in ()]\n", True),
    ("values = {complete for complete in ()}\n", True),
    ("values = {complete: complete for complete in ()}\n", True),
    ("values = (complete for complete in ())\n", True),
    ("values = [(complete := None) for item in ()]\n", False),
    ("values = {item for item in () if (complete := None)}\n", False),
    ("values = {(complete := None) for item in ()}\n", False),
    ("values = {item: (complete := None) for item in ()}\n", False),
    ("values = ((complete := None) for item in ())\n", False),
], ids=["control", "assignment", "annotation", "deletion", "class", "import",
        "from-import", "conditional", "wildcard", "annotation-without-value",
        "conditional-annotation", "list-comprehension", "set-comprehension",
        "dict-comprehension", "generator-expression", "list-walrus", "filter-walrus",
        "set-walrus", "dict-walrus", "generator-walrus"])
def test_cross_module_call_requires_unambiguous_target_binding(
    repo, import_line, call, additional_binding, unambiguous,
):
    write(repo, "src/main.py", f"{import_line}\n\ndef route_needle():\n    return {call}\n")
    write(repo, "src/helper.py", "def complete():\n    return True\n" + additional_binding)
    commit(repo)

    result = search(repo, "route_needle", "src")
    relations = [relation for row in result["results"] for relation in row["relations"]]
    expected = [{
        "kind": "calls", "source_path": "src/main.py", "source_line": 4,
        "target_path": "src/helper.py", "target_line": 1,
    }] if unambiguous else []
    assert relations == expected
    assert result["coverage"]["examined_calls"] == 1
    assert result["coverage"]["unresolved_calls"] == int(not unambiguous)
    targets = [row for row in result["results"] if row["path"] == "src/helper.py"]
    assert len(targets) == int(unambiguous)
    if targets:
        target = targets[0]
        assert (target["start_line"], target["end_line"]) == (1, 1)
        assert target["snippet"] == "def complete():"
        assert target["oid"] == git(repo, "rev-parse", "HEAD:src/helper.py")
        assert target["signals"] == {"lexical": 0, "structural": 1}


@pytest.mark.parametrize("import_line, call, bound", [
    ("from .helper import complete as invoke", "invoke()", "invoke"),
    ("from . import helper as mod", "mod.complete()", "mod"),
], ids=["imported-function", "module-alias"])
@pytest.mark.parametrize("value", ["", " = None"], ids=["annotation-only", "assigned-value"])
def test_annotation_of_imported_alias_only_shadows_when_assigned(repo, import_line, call, bound, value):
    write(repo, "src/main.py", f"{import_line}\n{bound}: object{value}\n\ndef route_needle():\n    return {call}\n")
    write(repo, "src/helper.py", "def complete():\n    return True\n")
    commit(repo)
    result = search(repo, "route_needle", "src")
    relations = [relation for row in result["results"] for relation in row["relations"]]
    assert relations == ([] if value else [{
        "kind": "calls", "source_path": "src/main.py", "source_line": 5,
        "target_path": "src/helper.py", "target_line": 1,
    }])
    assert result["coverage"]["unresolved_calls"] == int(bool(value))
    for target in (row for row in result["results"] if row["relations"]):
        assert target["oid"] == git(repo, "rev-parse", "HEAD:src/helper.py")
        assert target["snippet"] == "def complete():"


def test_annotation_without_value_is_still_a_function_local_binding(repo):
    write(repo, "src/main.py", (
        "def complete():\n    return True\n"
        "def route_needle():\n    complete: object\n    return complete()\n"
    ))
    commit(repo)
    result = search(repo, "route_needle", "src")
    assert not any(row["relations"] for row in result["results"])
    assert result["coverage"]["examined_calls"] == result["coverage"]["unresolved_calls"] == 1


@pytest.mark.parametrize("import_line, call, bound", [
    ("from .helper import complete as invoke", "invoke()", "invoke"),
    ("from . import helper as mod", "mod.complete()", "mod"),
], ids=["imported-function", "module-alias"])
@pytest.mark.parametrize("body, confirmed_lines, unresolved", [
    ("return CALL", [1], 0),
    ("values = [BOUND for BOUND in items]\nreturn CALL", [2], 0),
    ("CALL\nvalues = [BOUND for BOUND in items]", [1], 0),
    ("return [CALL for BOUND in items]", [], 1),
    ("return [BOUND for BOUND in CALL]", [1], 0),
    ("return [item for BOUND in items for item in CALL]", [], 1),
    ("return [BOUND for BOUND in items if CALL]", [], 1),
    ("return [item for item in items if CALL]", [1], 0),
    ("return [item for other in items for item in CALL]", [1], 0),
    ("values = {BOUND for BOUND in items}\nreturn CALL", [2], 0),
    ("values = {BOUND: BOUND for BOUND in items}\nreturn CALL", [2], 0),
    ("values = (BOUND for BOUND in items)\nreturn CALL", [2], 0),
    ("return {CALL: item for BOUND in items}", [], 1),
    ("return (BOUND for BOUND in CALL)", [1], 0),
    ("BOUND = None\nreturn CALL", [], 1),
    ("BOUND: object\nreturn CALL", [], 1),
    ("for BOUND in items:\n    pass\nreturn CALL", [], 1),
    ("values = [(BOUND := item) for item in items]\nreturn CALL", [], 1),
    ("values = [item for item in items if (BOUND := item)]\nreturn CALL", [], 1),
    ("CALL\nvalues = [(BOUND := item) for item in items]", [], 1),
    ("values = [item for BOUND in items for item in other]\nreturn CALL", [2], 0),
    ("values = [item for BOUND, item in items]\nreturn CALL", [2], 0),
    ("values = [item for item, *BOUND in items]\nreturn CALL", [2], 0),
    ("return [[CALL for item in other] for BOUND in items]", [], 1),
    ("return [[item for item in CALL] for BOUND in items]", [], 1),
    ("return [[BOUND for BOUND in CALL] for item in items]", [1], 0),
    ("return [item for item in CALL for BOUND in other]", [1], 0),
    ("return [item for item in items if CALL for BOUND in other]", [], 1),
    ("values = [[BOUND for BOUND in items] for item in other]\nreturn CALL", [2], 0),
    ("values = [lambda: CALL for BOUND in items]\nreturn CALL", [2], 0),
    ("return [item for BOUND in [CALL for item in items] for item in other]", [1], 0),
    ("return [item for BOUND in [CALL for BOUND in items] for item in other]", [], 1),
], ids=[
    "direct", "list-after", "call-before", "body-shadowed", "first-iterable",
    "later-iterable-shadowed", "filter-shadowed", "filter-imported", "later-iterable-imported",
    "set-after", "dict-after", "generator-after", "dict-key-shadowed", "generator-first-iterable",
    "assignment", "local-annotation", "regular-loop", "walrus-body", "walrus-filter", "walrus-before",
    "two-generators-after", "unpacking-after", "starred-after", "nested-shadowed",
    "nested-first-iterable-shadowed", "nested-own-first-iterable", "future-target-first-iterable",
    "future-target-filter-shadowed", "nested-after", "lambda-opaque", "nested-external-iterable",
    "nested-external-iterable-shadowed",
])
def test_comprehension_targets_only_shadow_calls_in_their_own_scope(
    repo, import_line, call, bound, body, confirmed_lines, unresolved,
):
    body = body.replace("BOUND", bound).replace("CALL", call)
    source = f"{import_line}\n\ndef route_needle(items, other):\n"
    source += "".join(f"    {line}\n" for line in body.splitlines())
    write(repo, "src/main.py", source)
    write(repo, "src/helper.py", "def complete():\n    return True\n")
    revision = commit(repo)

    result = search(repo, "route_needle", "src")
    relations = [relation for row in result["results"] for relation in row["relations"]]
    assert relations == [{
        "kind": "calls", "source_path": "src/main.py", "source_line": 3 + number,
        "target_path": "src/helper.py", "target_line": 1,
    } for number in confirmed_lines]
    assert result["coverage"]["examined_calls"] == len(confirmed_lines) + unresolved
    assert result["coverage"]["unresolved_calls"] == unresolved
    assert result["coverage"]["relations"] == len(confirmed_lines)
    assert result["commit"] == revision
    for row in result["results"]:
        lines = source.splitlines() if row["path"] == "src/main.py" else ["def complete():", "    return True"]
        assert row["snippet"] == lines[row["start_line"] - 1]
        assert row["oid"] == git(repo, "rev-parse", f"HEAD:{row['path']}")


def test_nested_functions_and_definition_time_calls_do_not_create_edges(repo):
    write(repo, "src/main.py", (
        "def helper():\n    return 1\n"
        "def outer(value=helper()):\n"
        "    def nested_needle():\n        return helper()\n"
        "    return value\n"
    ))
    commit(repo)
    for query in ("outer", "nested_needle"):
        result = search(repo, query, "src")
        assert not any(row["signals"]["structural"] for row in result["results"])


def test_exception_and_pattern_bindings_shadow_module_functions(repo):
    write(repo, "src/main.py", (
        "def helper():\n    return 1\n"
        "def recover_needle():\n"
        "    try:\n        pass\n"
        "    except Exception as helper:\n        pass\n"
        "    return helper()\n"
        "def match_needle(value):\n"
        "    match value:\n"
        "        case {'key': helper}:\n            pass\n"
        "    return helper()\n"
    ))
    commit(repo)
    for query in ("recover_needle", "match_needle"):
        result = search(repo, query, "src")
        assert not any(row["signals"]["structural"] for row in result["results"])


def test_ast_and_relation_limits_report_actual_work(repo, monkeypatch):
    write(repo, "src/main.py", (
        "def first():\n    pass\n"
        "def second():\n    pass\n"
        "def search_needle():\n    first()\n    second()\n"
    ))
    commit(repo)
    from anaconda_harness import retrieval
    monkeypatch.setattr(retrieval, "MAX_AST_NODES", 1)
    ast_limited = search(repo, "search_needle", "src")
    assert ast_limited["coverage"]["python_ast_limit"] == 1
    assert ast_limited["coverage"]["python_parsed"] == 0
    assert ast_limited["results"]
    monkeypatch.setattr(retrieval, "MAX_AST_NODES", 20_000)
    monkeypatch.setattr(retrieval, "MAX_RELATIONS", 1)
    relation_limited = search(repo, "search_needle", "src")
    assert relation_limited["coverage"]["relations"] == 1
    assert relation_limited["coverage"]["relations_limit_reached"] is True
    assert relation_limited["coverage"]["examined_calls"] == 1


def test_python_is_never_executed_and_explicit_config_is_searchable(repo):
    write(repo, "src/code.py", "raise RuntimeError('must not execute')\n# comet keyword\n")
    write(repo, "src/settings.json", '{"theme": "comet"}\n')
    commit(repo)
    source = search(repo, "comet", "src")
    config = search(repo, "comet", "src/settings.json", include_config=True)
    assert source["results"][0]["path"] == "src/code.py"
    assert config["results"][0]["path"] == "src/settings.json"


def test_policy_filtered_inventory_and_privacy_withhold_content_and_paths(repo, monkeypatch):
    token = "ghp_" + "Ab1Cd2Ef3Gh4Ij5Kl6Mn7Op8"
    hidden_path = f"src/{token}.py"
    write(repo, "src/good.py", "def public_operation():\n    return 1\n")
    write(repo, "src/denied.py", "def public_operation():\n    return 2\n")
    write(repo, "src/sensitive.py", "private_token = 'synthetic-sensitive-value'\n# public_operation\n")
    write(repo, hidden_path, "# public_operation\n")
    write(repo, "src/invisible\u200bname.py", "# public_operation\n")
    commit(repo)
    hidden_oid = git(repo, "rev-parse", f"HEAD:{hidden_path}").encode("ascii")
    index = snapshot.inventory(repo, "src", permits=lambda path: path != "src/denied.py")
    original = snapshot._run

    def check_blob_reads(repo_path, args, env, deadline, data=None):
        if args == ["cat-file", "--batch"]:
            assert hidden_oid not in (data or b"")
        return original(repo_path, args, env, deadline, data)

    monkeypatch.setattr(snapshot, "_run", check_blob_reads)
    from anaconda_harness.retrieval import search_index
    result = search_index(index, "public_operation")
    output = json.dumps(result, ensure_ascii=False)
    assert "src/good.py" in output
    assert "src/denied.py" not in output
    assert "src/sensitive.py" not in output
    assert "synthetic-sensitive-value" not in output
    assert token not in output
    assert "invisible" not in output
    assert result["coverage"]["withheld_files"] == 1
    assert result["coverage"]["privacy_path"] == 2
    assert result["coverage"]["skipped"]["policy"] == 1


def test_excessively_long_git_paths_are_counted_and_not_read(repo):
    write(repo, "src/code.py", "# needle\n")
    commit(repo)
    index = snapshot.inventory(repo, "src")
    excessive = "src/" + "a" * 4097 + ".py"
    index = replace(index, entries={**index.entries, excessive: index.entries["src/code.py"]})
    from anaconda_harness.retrieval import search_index
    result = search_index(index, "needle")
    assert result["coverage"]["path_limit"] == 1
    assert result["coverage"]["read_files"] == 1
    assert excessive not in json.dumps(result)


def test_non_python_syntax_errors_and_limits_are_honestly_counted(repo):
    write(repo, "src/a.py", "def broken(:\n    pass  # needle\n")
    write(repo, "src/b.js", "// needle\n")
    write(repo, "src/c.py", b"\0needle")
    write(repo, "src/d.py", "x" * (snapshot.MAX_FILE_BYTES + 1))
    for number in range(35):
        write(repo, f"src/z{number:02}.py", "# needle\n")
    commit(repo)
    result = search(repo, "needle", "src")
    coverage = result["coverage"]
    assert coverage["python_syntax_errors"] == 1
    assert coverage["skipped"]["binary"] == 1
    # A text search reads the whole scope, also the files above the limit of a capture.
    assert coverage["skipped"] == {"binary": 1}
    assert coverage["eligible_files"] == 39 and coverage["read_files"] == 38
    assert coverage["unread_files"] == 0 and coverage["candidate_results"] == 37
    assert coverage["returned_results"] == len(result["results"])
    assert coverage["omitted_results"] == coverage["candidate_results"] - len(result["results"])
    assert len(result["results"]) <= result["limits"]["results"]
    assert any(r["path"] == "src/b.js" for r in result["results"])


@pytest.mark.parametrize("query", ["", "   ", "a" * 513, "!@#$"])
def test_invalid_queries_fail_before_reading_blobs(repo, monkeypatch, query):
    write(repo, "src/code.py", "# hello\n")
    commit(repo)
    index = snapshot.inventory(repo, "src")
    monkeypatch.setattr(snapshot, "read_inventory", lambda *args: pytest.fail("unexpected blob read"))
    from anaconda_harness.retrieval import search_index
    with pytest.raises(ValueError):
        search_index(index, query)


def test_synthetic_judgments_compare_against_lexical_baseline(repo):
    cases = [
        ("charge_order", "settle", "wallet"),
        ("deliver_parcel", "route", "dispatch"),
        ("authorize_access", "permit", "permissions"),
    ]
    for query, target, module in cases:
        write(repo, f"src/{query}.py", f"from .{module} import {target}\n\ndef {query}():\n    return {target}()\n")
        write(repo, f"src/{module}.py", f"def {target}():\n    return True\n")
    commit(repo)

    hybrid_hits = lexical_hits = 0
    for query, _, module in cases:
        result = search(repo, f"Como {query} funciona?", "src")
        assert result["coverage"]["omitted_results"] == 0
        relevant = f"src/{module}.py"
        hybrid_hits += int(any(row["path"] == relevant for row in result["results"]))
        baseline = [row for row in result["results"] if row["signals"]["lexical"] > 0]
        lexical_hits += int(any(row["path"] == relevant for row in baseline))
    assert (hybrid_hits, lexical_hits, len(cases)) == (3, 0, 3)

@pytest.mark.parametrize("import_line, call", [
    ("from .cores import tingir as Tom", "Tom(valor)"),
    ("from . import cores as Tom", "Tom.tingir(valor)"),
], ids=["imported-function", "module-alias"])
@pytest.mark.parametrize("kind", ["def", "async def"], ids=["sync", "async"])
@pytest.mark.parametrize("type_parameters, confirmed", [
    ("[Tom]", False), ("", True), ("[Outro]", True), ("[*Tom]", False), ("[**Tom]", False),
], ids=["type-var", "ordinary", "other-type-var", "type-var-tuple", "param-spec"])
def test_type_parameters_shadow_only_their_own_module_alias(repo, import_line, call, kind, type_parameters, confirmed):
    if type_parameters and sys.version_info[:2] == (3, 11):
        pytest.skip("PEP 695 requires the Python 3.12 parser")
    source = f"{import_line}\n\n{kind} montar_saida{type_parameters}(valor):\n    return {call}\n"
    write(repo, "src/paleta.py", source)
    write(repo, "src/cores.py", "def tingir(valor):\n    return str(valor)\n")
    revision = commit(repo)

    result = search(repo, "montar_saida", "src")
    relations = [relation for row in result["results"] for relation in row["relations"]]
    assert relations == ([{
        "kind": "calls", "source_path": "src/paleta.py", "source_line": 4,
        "target_path": "src/cores.py", "target_line": 1,
    }] if confirmed else [])
    assert result["coverage"]["python_parsed"] == 2
    assert result["coverage"]["examined_calls"] == 1
    assert result["coverage"]["unresolved_calls"] == int(not confirmed)
    assert result["coverage"]["relations"] == int(confirmed)
    assert result["commit"] == revision
    for row in result["results"]:
        lines = source.splitlines() if row["path"] == "src/paleta.py" else ["def tingir(valor):", "    return str(valor)"]
        assert row["snippet"] == lines[row["start_line"] - 1]
        assert row["oid"] == git(repo, "rev-parse", f"HEAD:{row['path']}")


@pytest.mark.parametrize("import_line, call", [
    ("from ..helper import complete as invoke", "invoke()"),
    ("from .. import helper as mod", "mod.complete()"),
])
@pytest.mark.parametrize("local", [False, True])
def test_relative_search_ignores_alias_from_another_source_root(repo, import_line, call, local):
    source = "shop/api/main.py"
    write(repo, source, f"{import_line}\n\ndef route_needle():\n    return {call}\n")
    write(repo, "src/shop/helper.py", "def complete():\n    return 99\n")
    if local:
        write(repo, "shop/helper.py", "def complete():\n    return 2\n")
    commit(repo)

    result = search(repo, "route_needle")
    relations = [edge for row in result["results"] for edge in row["relations"]]
    assert relations == ([{"kind": "calls", "source_path": source, "source_line": 4,
                           "target_path": "shop/helper.py", "target_line": 1}] if local else [])
    assert result["coverage"]["unresolved_calls"] == int(not local)
    assert all(row["path"] != "src/shop/helper.py" for row in result["results"])


@pytest.mark.parametrize("local", [False, True])
def test_absolute_search_keeps_source_root_alias_only_when_unique(repo, local):
    write(repo, "shop/api/main.py", "from shop.helper import complete\ndef route_needle(): return complete()\n")
    write(repo, "src/shop/helper.py", "def complete(): return 99\n")
    if local:
        write(repo, "shop/helper.py", "def complete(): return 2\n")
    commit(repo)

    result = search(repo, "route_needle")
    paths = [edge["target_path"] for row in result["results"] for edge in row["relations"]]
    assert paths == ([] if local else ["src/shop/helper.py"])
    assert result["coverage"]["unresolved_calls"] == int(local)


def test_search_does_not_assume_a_child_of_an_ambiguous_import(repo):
    write(repo, "main.py", "from shop import helper\ndef route_needle(): return helper.complete()\n")
    write(repo, "shop.py", "helper = None\n")
    write(repo, "shop/__init__.py", "")
    write(repo, "shop/helper.py", "def complete(): return 1\n")
    commit(repo)

    result = search(repo, "route_needle")
    assert result["coverage"]["unresolved_calls"] == 1
    assert not any(row["relations"] for row in result["results"])


@pytest.mark.parametrize("imports, body, targets", [
    ("import shop.core.price", "return shop.core.price.complete()", ["src/shop/core/price.py"]),
    ("import shop.core.price", "return shop.complete()", []),
    ("import shop.core.price", "return shop.other.price.complete()", []),
    ("import shop.core.price as calc", "return calc.complete()", ["src/shop/core/price.py"]),
    ("import shop.core.price as calc", "return shop.core.price.complete()", []),
    ("import shop.core.price as calc", "return calc.price.complete()", []),
    ("import shop.core.price\nimport shop.other.price",
     "return shop.other.price.complete() + shop.core.price.complete()",
     ["src/shop/core/price.py", "src/shop/other/price.py"]),
    ("import shop.core.price\nshop = None", "return shop.core.price.complete()", []),
    ("import shop.core.price\nshop.core = None", "return shop.core.price.complete()", []),
    ("import shop.core.price\nshop.core.price = None", "return shop.core.price.complete()", []),
    ("import shop.core.price\nshop.core.price.complete = other", "return shop.core.price.complete()", []),
    ("import shop.core.price", "shop.core.price.complete = other\n    return shop.core.price.complete()", []),
    ("import shop.core.price\nshop.core.price.tax = 3", "return shop.core.price.complete()", ["src/shop/core/price.py"]),
    ("import shop\nimport shop.core.price", "return shop.core.price.complete()", ["src/shop/core/price.py"]),
    ("import shop.core.price", "shop = None\n    return shop.core.price.complete()", []),
    ("import shop.core.price", "return [shop.core.price.complete() for shop in itens]", []),
    ("import shop.core.price", "return [shop for shop in shop.core.price.complete()]", ["src/shop/core/price.py"]),
    ("import shop.core.price\nfrom x import *", "return shop.core.price.complete()", []),
    ("import shop.core.price\nfrom x import shop", "return shop.core.price.complete()", []),
])
def test_dotted_module_calls_require_the_exact_unshadowed_import(repo, imports, body, targets):
    write(repo, "src/main.py", f"{imports}\n\ndef route_needle():\n    {body}\n")
    write(repo, "src/shop/__init__.py", "")
    write(repo, "src/shop/core/price.py", "def complete(): return 1\n")
    write(repo, "src/shop/other/price.py", "def complete(): return 2\n")
    commit(repo)
    result = search(repo, "route_needle", "src")
    relations = [edge for hit in result["results"] for edge in hit["relations"]]
    assert sorted(edge["target_path"] for edge in relations) == targets
    assert result["coverage"]["unresolved_calls"] == body.count("complete()") - len(targets)


def test_dotted_module_rejects_an_ambiguous_package(repo):
    write(repo, "main.py", "import shop.helper\ndef route_needle(): return shop.helper.complete()\n")
    write(repo, "shop.py", "helper = None\n")
    write(repo, "shop/__init__.py", "")
    write(repo, "shop/helper.py", "def complete(): return 1\n")
    commit(repo)
    result = search(repo, "route_needle")
    assert result["coverage"]["unresolved_calls"] == 1
    assert not any(row["relations"] for row in result["results"])


@pytest.mark.parametrize("body, confirmed_lines", [
    ("from .helper import complete as f\n    return f()", [4]),
    ("import src.helper as f\n    return f.complete()", [4]),
    ("import src.helper\n    return src.helper.complete()", [4]),
    ("from . import helper as f\n    return f.complete()", [4]),
    ("from .helper import complete as f; return f()", [3]),
    ("f(); from .helper import complete as f; return f()", [3]),
    ("f(); from .helper import complete as f", []),
    ("return f()\n    from .helper import complete as f", []),
    ("from .other import complete as f\n    return f()", []),
    ("from .helper import complete as f\n    f = other\n    return f()", []),
    ("from . import helper as f\n    f.complete = other\n    return f.complete()", []),
    ("from .helper import complete as f\n    return [f() for f in items]", []),
    ("from .helper import complete as f\n    return [v for f in f()]", [4]),
    ("if enabled:\n        from .helper import complete as f\n    return f()", []),
    ("import src.other\n    return src.helper.complete()", []),
    ("def nested():\n        from .helper import complete as f\n        return f()\n    return nested", []),
])
def test_local_imports_must_precede_the_call_and_keep_the_binding(repo, body, confirmed_lines):
    write(repo, "src/main.py", f"import src.helper\nasync def route_needle():\n    {body}\n")
    write(repo, "src/helper.py", "def complete(): return 42\n")
    commit(repo)
    report = search(repo, "route_needle", "src")
    assert [rel for row in report["results"] for rel in row["relations"]] == [
        {"kind": "calls", "source_path": "src/main.py", "source_line": line,
         "target_path": "src/helper.py", "target_line": 1} for line in confirmed_lines
    ]
    assert report["coverage"]["unresolved_calls"] == report["coverage"]["examined_calls"] - len(confirmed_lines)


@pytest.mark.parametrize("import_line, expression", [
    ("from shop.core.helper import complete", "complete()"),
    ("from shop.core import helper", "helper.complete()"),
    ("import shop.core.helper", "shop.core.helper.complete()"),
])
@pytest.mark.parametrize("collision", ["shop.py", "shop/core.py", None])
def test_from_import_checks_the_whole_package(repo, import_line, expression, collision):
    write(repo, "main.py", f"{import_line}\ndef route_needle(): return {expression}\n")
    write(repo, "shop/core/helper.py", "def complete(): return 42\n")
    if collision:
        write(repo, collision, "value = 42\n")
    commit(repo)
    report = search(repo, "route_needle")
    assert report["coverage"]["relations"] == int(collision is None)
    assert report["coverage"]["unresolved_calls"] == int(collision is not None)


def test_session_reuses_search_analysis_without_reusing_query_results(repo, tmp_path, monkeypatch):
    from anaconda_harness import retrieval, terminal

    write(repo, "src/fees.py", "def total(): return 17\n")
    write(repo, "src/cart.py", "from .fees import total as fee\ndef checkout(): return fee()\n")
    commit(repo)
    queries = ("calls:checkout", "callers:total", "checkout", "total", "missing", "calls:checkout")
    gold = {query: search(repo, query, "src") for query in queries}
    parsed = []
    real_parse = retrieval.parse_source

    def record(source):
        parsed.append(source)
        return real_parse(source)

    monkeypatch.setattr(retrieval, "parse_source", record)
    session = terminal.Session(repo=repo, scope="src", data_dir=tmp_path / "ledger")

    def query_console(query):
        return session.repository_action("search", query=query)

    for query in queries:
        result = query_console(query)
        assert result == gold[query]
        result["results"].clear()
    assert len(parsed) == 2
    session.execute("/limpar")
    assert query_console(queries[0]) == gold[queries[0]] and len(parsed) == 4
    write(repo, "src/cart.py", "def checkout(): return 3\n")
    commit(repo)
    assert not query_console("callers:total")["results"]


def test_search_reuse_does_not_keep_imports_from_a_newly_withheld_file(repo, tmp_path, monkeypatch):
    from anaconda_harness import retrieval, terminal

    write(repo, "src/fees.py", "def total(): return 17\n")
    write(repo, "src/cart.py", "from .fees import total as fee\ndef checkout(): return fee()\n")
    commit(repo)
    session = terminal.Session(repo=repo, scope="src", data_dir=tmp_path / "ledger")
    initial = session.repository_action("search", query="callers:total")
    assert initial["coverage"]["relations"] == 1
    with monkeypatch.context() as changed:
        changed.setattr(retrieval, "privacy_flags", lambda files: ["fixture"] if "src/fees.py" in files else [])
        assert session.repository_action("search", query="callers:total") == search(repo, "callers:total", "src")
        assert not session.repository_action("search", query="callers:total")["results"]
    assert session.repository_action("search", query="callers:total") == initial


def test_search_reuses_only_the_still_visible_subset(repo, tmp_path, monkeypatch):
    from anaconda_harness import retrieval, terminal

    write(repo, "src/fees.py", "def total(): return 17\n")
    write(repo, "src/extra.py", "def extra_total(): return 22\n")
    commit(repo)
    session = terminal.Session(repo=repo, scope="src", data_dir=tmp_path / "ledger")
    checked, parsed = [], []
    real_parse = retrieval.parse_source

    def record(source):
        parsed.append(source)
        return real_parse(source)

    def privacy(files):
        path, = files
        checked.append(path)
        return ["fixture"] if path == "src/extra.py" else []

    monkeypatch.setattr(retrieval, "parse_source", record)
    monkeypatch.setattr(retrieval, "privacy_flags", privacy)
    for _ in range(3):
        rows = session.repository_action("search", query="total")["results"]
        assert rows and all(r["path"] == "src/fees.py" for r in rows)
    assert checked == ["src/extra.py", "src/fees.py"] * 3
    assert parsed == ["def total(): return 17\n"]
