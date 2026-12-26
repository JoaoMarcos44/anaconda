"""Keep literal Git names and the active scope visible throughout prompt selection."""
from dataclasses import replace
import json
from pathlib import PureWindowsPath
from unittest.mock import Mock

import pytest

from anaconda_harness import hypothesis, implementation, providers, reader, retrieval, session_state, snapshot, terminal
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.display import human_error
from anaconda_harness.experiment_data import fixture_repository

from .git_tree_support import fixture_with_git_path


@pytest.fixture
def client(monkeypatch):
    send = Mock(return_value=("Resposta sintética.", {"cached_input_tokens": 0}))
    monkeypatch.setattr(providers.codex, "complete", send)
    return send


@pytest.mark.parametrize(("written", "committed", "other"), [
    ("Straße.py", "strasse.py", "trasse.py"),
    ("STRASSE.PY", "straße.py", "trasse.py"),
    ("STRASSE.PY", "strasse.py", "trasse.py"),
    ("trasse.py", "trasse.py", "strasse.py"),
    (r"LOJA DE DADOS\Straße.py", "loja de dados/strasse.py", "oja de dados/strasse.py"),
])
def test_case_folding_never_shortens_a_cited_git_name(tmp_path, client, written, committed, other):
    repo = tmp_path / "repo"
    path = "src/" + committed
    fixture_repository(repo, {path: "intended_source = 121\n", "src/" + other: "wrong_suffix = 313\n",
                              "elsewhere/" + committed: "outside_scope = 411\n"}, "Paths")
    scope = GitScope(repo, "src", tmp_path / "profile")
    confirm = Mock(return_value=True)
    answer = Conversation().ask(f'Explique "{written}"', ChatSettings(), scope, confirm=confirm)
    client.assert_called_once()
    confirm.assert_called_once()
    prompt = client.call_args.args[0]
    assert "wrong_suffix" not in prompt and "outside_scope" not in prompt
    assert "intended_source = 121" in prompt
    assert confirm.call_args.args[0].paths == (path,)
    assert answer["selected"] == [path]


def test_switching_git_scope_requires_reapproval_and_resets_sources_and_history(tmp_path, client):
    repo = tmp_path / "repo"
    fixture_repository(repo, {"src/app.py": "first_only = 41\n", "src-old/app.py": "second_only = 52\n"}, "Scope")
    scope = GitScope(repo, "src", tmp_path / "profile")
    chat, settings, confirm = Conversation(), ChatSettings(), Mock(return_value=True)
    chat.ask("Explique app.py em detalhes", settings, scope, confirm=confirm)
    next_scope = replace(scope, scope="src-old")
    chat.ask("Explique app.py novamente", settings, next_scope, confirm=confirm)
    assert [call.args[0].paths for call in confirm.call_args_list] == [("src/app.py",), ("src-old/app.py",)]
    first, second = (call.args[0] for call in client.call_args_list)
    assert "first_only = 41" in first and "second_only" not in first
    assert "second_only = 52" in second and "first_only" not in second
    assert "em detalhes" not in second and "Resposta sintética." not in second
    with pytest.raises(ValueError, match="fora do escopo"):
        chat.ask(r"Explique src\app.py", settings, next_scope, confirm=confirm)
    assert client.call_count == confirm.call_count == 2


def test_colliding_case_folds_require_an_exact_spelling_before_sending(tmp_path, client):
    repo = tmp_path / "repo"
    fixture_repository(repo, {"src/first/ss.py": "first_path = 21\n", "src/second/Ss.py": "second_path = 23\n",
                              "src/s.py": "shorter_path = 25\n"}, "Case collision")
    scope = GitScope(repo, "src", tmp_path / "profile")
    chat, settings, confirm = Conversation(), ChatSettings(), Mock(return_value=True)
    with pytest.raises(ValueError):
        chat.ask('Explique "ß.PY"', settings, scope, confirm=confirm)
    confirm.assert_not_called()
    client.assert_not_called()
    for name, path in (("ss.py", "src/first/ss.py"), ("Ss.py", "src/second/Ss.py")):
        answer = chat.ask(f'Explique "{name}"', settings, scope, confirm=confirm)
        assert answer["selected"] == [path]
        assert confirm.call_args.args[0].paths == (path,)
    first, second = (call.args[0] for call in client.call_args_list)
    assert "first_path = 21" in first and "second_path" not in first
    assert "second_path = 23" in second and "first_path" not in second
    assert all("shorter_path" not in prompt for prompt in (first, second))


@pytest.fixture
def blobs_read(monkeypatch):
    original, requested = snapshot._run, set()

    def record(repo, args, env, deadline, data=None):
        if args == ["cat-file", "--batch"]:
            requested.update(data.decode("ascii").splitlines())
        return original(repo, args, env, deadline, data)

    monkeypatch.setattr(snapshot, "_run", record)
    return requested


METHOD = "import math\nclass Caixa:\n    def fechar(self): return 42\ndef usar(c): return c.fechar()\n"
LARGE = "# " + "x" * snapshot.MAX_FILE_BYTES + "\n"


@pytest.mark.parametrize("query", ["fechar", "defs:Caixa::fechar", "imports:math", "callers:fechar", "callers:Caixa.fechar"])
def test_every_search_route_excludes_hidden_paths_before_requesting_blobs(tmp_path, blobs_read, query):
    repo = tmp_path / "repo"
    visible, invisible = "src/caixa.py", "src/cai\u200bxa.py"
    sensitive = "src/ghp_" + "a1B2" * 9 + ".py"
    fixture_repository(repo, {visible: METHOD, invisible: METHOD.replace("c.fechar()", "c.fechar() + 71231"),
                              sensitive: METHOD.replace("c.fechar()", "c.fechar() + 99911")}, "Search")
    index = snapshot.inventory(repo, "src")
    assert set(index.entries) == {visible, invisible, sensitive}
    report = retrieval.search_index(index, query)
    encoded = json.dumps(report, ensure_ascii=False)
    assert invisible not in encoded and sensitive not in encoded
    assert "71231" not in encoded and "99911" not in encoded
    assert blobs_read == {index.entries[visible].oid}
    assert report["coverage"]["privacy_path"] == 2
    assert report["coverage"]["read_files"] == report["coverage"]["searchable_files"] == 1
    if query.startswith("callers:"):
        assert [row["path"] for row in report["uses"]["definitions"]] == [visible]
        assert [(row["path"], row["line"]) for row in report["uses"]["places"]] == [(visible, 4)]
    else:
        assert {row["path"] for row in report["results"]} == {visible}


@pytest.mark.parametrize("query", ["fechar", "defs:Caixa::fechar", "imports:math", "callers:Caixa.fechar"])
def test_a_hidden_path_is_not_admitted_as_an_explicit_oversized_scope(tmp_path, blobs_read, query):
    repo, path = tmp_path / "repo", "src/cai\u200bxa.py"
    fixture_repository(repo, {path: METHOD + LARGE}, "Hidden scope")
    index = snapshot.inventory(repo, path)
    assert set(index.oversized) == {path}
    report = retrieval.search_index(index, query)
    assert report["scope"] == "[caminho oculto]"
    assert report["results"] == [] and "uses" not in report
    assert path not in json.dumps(report, ensure_ascii=False)
    assert report["coverage"]["read_files"] == report["coverage"]["searchable_files"] == 0
    assert not blobs_read


def test_qualified_callers_honor_the_requested_language_and_batch(tmp_path, blobs_read):
    repo, visible, other = tmp_path / "repo", "src/caixa.py", "src/large.py"
    fixture_repository(repo, {visible: METHOD, other: "def atuar(c): return c.fechar()\n" + LARGE,
                              "src/web.js": "function site(c) { return c.fechar() }\n"}, "Batch")
    index = snapshot.inventory(repo, "src").for_languages(("Python",))
    batch = index.for_batch(1)
    assert set(batch.entries) == {visible} and set(index.oversized) == {other}
    report = retrieval.search_index(batch, "callers:Caixa.fechar")
    assert [(row["path"], row["line"]) for row in report["uses"]["places"]] == [(visible, 4)]
    assert blobs_read == {batch.entries[visible].oid}
    assert report["coverage"]["source_batch"] == batch.source_batch
    assert report["coverage"]["language_filter"] == ["Python"]
    full = retrieval.search_index(index, "callers:Caixa.fechar")
    assert [(row["path"], row["line"]) for row in full["uses"]["places"]] == [(visible, 4), (other, 1)]
    assert blobs_read == {batch.entries[visible].oid, index.oversized[other].oid}


@pytest.mark.parametrize("outside_capture", [False, True])
def test_method_hints_do_not_copy_names_from_content_rejected_by_privacy(tmp_path, outside_capture):
    repo = tmp_path / "repo"
    token = "ghp_" + "a1B2" * 9
    private = f"class {token}:\n    def fechar(self): return 7\n"
    if outside_capture:
        private += "# " + "x" * snapshot.MAX_EXCERPT_FILE_BYTES + "\n"
    fixture_repository(repo, {"src/shop.py": METHOD, "src/other.py": private}, "Method hints")
    index = snapshot.inventory(repo, "src")
    assert ("src/other.py" in index.oversized) is outside_capture
    report = retrieval.search_index(index, "defs:fechar")
    assert report["results"] == []
    for view in (report, retrieval.search_locations(report)):
        assert token not in json.dumps(view)
        assert view["coverage"]["qualified_methods"] == ["Caixa::fechar"]
        assert view["coverage"]["withheld_files"] == 1


@pytest.fixture
def case_insensitive_subdir(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    fixture_with_git_path(repo, {"src/unit.py": "inside_only = 41\n"}, "Case-sensitive Git paths",
                          "SRC/unit.py", "outside_only = 53\n")
    # Simulate Windows comparisons for the host directory. The Git tree really has both spellings.
    relative_to = type(repo).is_relative_to
    location = (repo / "src").resolve()

    def windows_comparison(path, other):
        if other == location:
            return PureWindowsPath(path).is_relative_to(PureWindowsPath(other))
        return relative_to(path, other)

    monkeypatch.setattr(type(repo), "is_relative_to", windows_comparison)
    return GitScope(location, "src", tmp_path / "profile")


@pytest.mark.parametrize("outside", ["SRC", "SRC/unit.py"])
def test_only_the_literal_git_subdirectory_can_reach_the_client(case_insensitive_subdir, client, outside):
    scope = case_insensitive_subdir
    chat, settings, confirm = Conversation(), ChatSettings(), Mock(return_value=True)

    def checked(prompt, *args, **kwargs):
        assert "outside_only" not in prompt
        return client.return_value

    client.side_effect = checked
    chat.ask("Explique unit.py", settings, scope, confirm=confirm)
    assert confirm.call_args.args[0].paths == ("src/unit.py",)
    assert "inside_only = 41" in client.call_args.args[0] and "outside_only" not in client.call_args.args[0]
    with pytest.raises(ValueError, match="ultrapassa o diretório"):
        chat.ask("Explique unit.py", settings, replace(scope, scope=outside), confirm=confirm)
    assert confirm.call_count == client.call_count == 1


def test_search_inventory_also_enforces_the_literal_git_subdirectory(case_insensitive_subdir, blobs_read):
    scope = case_insensitive_subdir
    both = snapshot.inventory(scope.location.parent, ".")
    assert set(both.entries) == {"src/unit.py", "SRC/unit.py"}
    with pytest.raises(ValueError, match="ultrapassa o diretório"):
        snapshot.inventory(scope.location, "SRC")
    assert not blobs_read
    allowed = snapshot.inventory(scope.location, "src")
    assert [row["path"] for row in retrieval.search_index(allowed, "inside_only")["results"]] == ["src/unit.py"]
    assert blobs_read == {both.entries["src/unit.py"].oid}


def test_both_literal_git_subdirectories_are_available_from_the_root(case_insensitive_subdir, client):
    scope = case_insensitive_subdir
    root = replace(scope, location=scope.location.parent)
    for name in ("SRC", "src"):
        result = Conversation().ask("Explique unit.py", ChatSettings(), replace(root, scope=name), confirm=lambda _: True)
        assert result["selected"] == [name + "/unit.py"]
    upper, lower = (call.args[0] for call in client.call_args_list)
    assert "outside_only = 53" in upper and "inside_only" not in upper
    assert "inside_only = 41" in lower and "outside_only" not in lower


def test_uppercase_directory_on_disk_can_send_its_own_git_sources(tmp_path, client):
    repo, directory = tmp_path / "repo", "Projeto/Loja de Dados"
    filename = directory + "/Módulo.py"
    fixture_repository(repo, {filename: "selected_module = 72\n", "other/app.py": "outside_module = 59\n"}, "Mixed case")
    scope = GitScope(repo / directory, directory, tmp_path / "profile")
    result = Conversation().ask('Explique "Módulo.py"', ChatSettings(), scope, confirm=lambda _: True)
    assert result["selected"] == [filename]
    client.assert_called_once()
    assert "selected_module = 72" in client.call_args.args[0] and "outside_module" not in client.call_args.args[0]


def test_reader_checks_literal_git_directory_before_file_lookup(case_insensitive_subdir, monkeypatch):
    scope = case_insensitive_subdir
    lookup = Mock(wraps=reader._literal_blob)
    monkeypatch.setattr(reader, "_literal_blob", lookup)
    with pytest.raises(ValueError, match="indisponível"):
        reader.read_source(scope.location, "SRC", "SRC/unit.py", scope.profile)
    lookup.assert_not_called()
    assert reader.read_source(scope.location, "src", "src/unit.py", scope.profile)["lines"] == ["inside_only = 41"]
    lookup.assert_called_once()


def test_console_cannot_switch_to_the_other_case_of_the_git_directory(case_insensitive_subdir):
    scope = case_insensitive_subdir
    session = terminal.Session(repo=scope.location, scope="src", data_dir=scope.profile, use_sources=True)
    session.page = {"path": "src/unit.py", "next_line": 2}
    with pytest.raises(ValueError, match="ultrapassa o diretório"):
        session.execute_command("/escopo", "SRC")
    assert session.scope == "src" and session.page == {"path": "src/unit.py", "next_line": 2}
    assert session.checked_scope("src/unit.py") == "src/unit.py"


def test_checkpoint_cannot_restore_or_store_a_sibling_git_directory(case_insensitive_subdir):
    scope = case_insensitive_subdir
    settings = ChatSettings()
    root = scope.location.parent
    session_state.checkpoint(scope.profile, root, "SRC", settings.model, settings.budget)
    with pytest.raises(ValueError, match="scope exceeds"):
        session_state.resume(scope.profile, scope.location)
    session_state.checkpoint(scope.profile, scope.location, "src", settings.model, settings.budget)
    with pytest.raises(ValueError, match="scope exceeds"):
        session_state.checkpoint(scope.profile, scope.location, "SRC", settings.model, settings.budget)
    assert session_state.resume(scope.profile, scope.location)["scope"] == "src"


def test_source_selection_rechecks_prepared_inventory_against_literal_directory(case_insensitive_subdir, blobs_read):
    scope = case_insensitive_subdir
    broader = snapshot.inventory(scope.location.parent, "SRC")
    with pytest.raises(ValueError, match="inventário está fora"):
        hypothesis.selection_context(scope.location, broader, ["SRC/unit.py"], [], scope.profile, 32000, json.dumps)
    assert not blobs_read
    allowed = snapshot.inventory(scope.location.parent, "src")
    files, _ = hypothesis.selection_context(scope.location, allowed, ["src/unit.py"], [], scope.profile, 32000, json.dumps)
    assert files == {"src/unit.py": "inside_only = 41\n"}


def test_patch_prompt_keeps_sibling_paths_in_the_local_collision_index_only(case_insensitive_subdir):
    scope = case_insensitive_subdir
    plan = implementation.prepare(scope.location, "src", scope.profile, "Ajuste o cálculo", preview=True)
    assert plan.inventory == {"SRC/unit.py", "src/unit.py"}
    assert plan.targets == ("src/unit.py",)
    assert "SRC/unit.py" not in plan.prompt and "outside_only" not in plan.prompt
    assert plan.mapping == ("src/unit.py",)
    assert "src/unit.py" in plan.prompt and "inside_only = 41" in plan.prompt


def test_patch_validation_rejects_new_tests_in_a_sibling_directory(case_insensitive_subdir):
    scope = case_insensitive_subdir
    plan = implementation.prepare(scope.location, "src", scope.profile, "Ajuste o cálculo", preview=True)
    inside = implementation.Validation(True, (), ("src/test_unit.py",), 1, 0, "b" * 64)
    outside = replace(inside, files=("SRC/test_unit.py",))
    assert implementation._scope_reasons(inside, plan) == []
    assert implementation._scope_reasons(outside, plan) == ["arquivo fora do diretório autorizado: SRC/test_unit.py"]


def test_reused_composite_inventory_cannot_carry_a_root_config_into_a_narrower_directory(tmp_path, blobs_read, monkeypatch):
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    files = {"src/shop.py": "price = 42\n", "pricing.json": '{"other_price": 57}\n'}
    fixture_repository(repo, files, "A config beside the selected directory")
    base = snapshot.inventory(repo, "src")
    combined, _ = hypothesis.composite_inventory(repo, base, ["pricing.json"], profile)
    assert combined.scope == "src" and set(combined.entries) == set(files)
    with pytest.raises(ValueError, match="inventário está fora") as error:
        hypothesis.selection_context(repo / "src", combined, ["pricing.json"], [], profile, 32000, json.dumps)
    assert not blobs_read
    for language, expected in (
        ("pt", "O inventário está fora do diretório autorizado do repositório."),
        ("en", "The inventory is outside the authorized folder of the repository."),
    ):
        monkeypatch.setenv("ANACONDA_LANG", language)
        for console in (False, True):
            assert human_error(str(error.value), console=console) == expected
    selected, _ = hypothesis.selection_context(repo, base, ["src/shop.py"], ["pricing.json"], profile, 32000, json.dumps)
    assert selected == files
    assert blobs_read == {entry.oid for entry in combined.entries.values()}
