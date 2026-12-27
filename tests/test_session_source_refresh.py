"""A menu, a search result and a follow-up reading must refer to the same permitted Git sources."""
import subprocess

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document
from prompt_toolkit.input import DummyInput
from prompt_toolkit.output import DummyOutput

from anaconda_harness import console_ui, git_cache, path_completion, policy, snapshot, terminal
from anaconda_harness.experiment_data import fixture_repository


def git(repo, *args):
    return subprocess.run(
        [snapshot._git_executable(repo), "-C", str(repo), "-c", "user.name=Fixture",
         "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false", *args],
        env=snapshot._environment(), capture_output=True, text=True, encoding="utf-8", check=True, timeout=30,
    ).stdout.strip()


FIRST = "src/antigo/imposto.py"
SECOND = "src/atual/imposto.py"
CALLER = "src/consulta.py"
HIDDEN = "src/interno/base.py"
PUBLIC = "src/web.js"


def caller(module, name):
    return f"from src.{module}.imposto import total\n\ndef {name}():\n    return total()\n"


@pytest.fixture
def shop(tmp_path):
    repo = tmp_path / "shop"
    fixture_repository(repo, {
        FIRST: "def total():\n    return 17\n" + "# parcela\n" * 120,
        CALLER: caller("antigo", "calcular_antes"),
        PUBLIC: "export const preço = 12;\n",
        HIDDEN: "def detalhe():\n    return 888\n",
        "src2/outro.py": "def total():\n    return 999\n",
    }, "Primeiro")
    profile = tmp_path / "perfil"
    policy.set_policy(profile, repo, ["src"], ["src/interno"], False)
    return terminal.Session(repo=repo, scope="src", data_dir=profile)


def rename(shop):
    # The target changes its path but keeps its blob. The caller keeps its path and changes its definition.
    git(shop.repo, "mv", "src/antigo", "src/atual")
    (shop.repo / CALLER).write_text(caller("atual", "calcular_agora"), encoding="utf-8", newline="\n")
    git(shop.repo, "commit", "-qam", "Segundo")
    (shop.repo / CALLER).write_text("def rascunho(): pass\n", encoding="utf-8")
    return git(shop.repo, "rev-parse", "HEAD")


@pytest.mark.parametrize("filtered", [False, True])
def test_commit_and_filter_are_checked_even_without_reliable_git_timestamps(shop, filtered, monkeypatch):
    # Linked worktrees and recent commits cannot use Git's timestamp shortcut.
    monkeypatch.setattr(git_cache, "head_state", lambda *args, **kwargs: None)
    if filtered:
        shop.execute("/index --language=Python --batch=1")
        assert path_completion.kept(shop) == (FIRST, CALLER)
    assert path_completion.load(shop) == (FIRST, CALLER, PUBLIC)
    assert path_completion.kept(shop) == ((FIRST, CALLER) if filtered else (FIRST, CALLER, PUBLIC))
    before = git(shop.repo, "rev-parse", "HEAD")
    after = rename(shop)
    assert before != after
    assert path_completion.kept(shop) == ()
    assert path_completion.load(shop) == (SECOND, CALLER, PUBLIC)
    assert path_completion.function_names(shop, CALLER) == ("calcular_agora",)
    assert path_completion.function_names(shop, FIRST) == ()
    git(shop.repo, "checkout", "-q", "--detach", "-f", before)
    assert path_completion.load(shop) == (FIRST, CALLER, PUBLIC)
    assert path_completion.function_names(shop, CALLER) == ("calcular_antes",)


@pytest.mark.parametrize("filtered", [False, True])
def test_the_index_can_invalidate_a_local_policy_without_changing_head(shop, filtered):
    shop.data_dir = shop.repo / ".anaconda"
    policy.set_policy(shop.data_dir, shop.repo, ["src"], ["src/interno"], False)
    if filtered:
        shop.execute("/indexar --linguagem=Python")
    else:
        assert path_completion.load(shop) == (FIRST, CALLER, PUBLIC)
    assert path_completion.kept(shop) == ((FIRST, CALLER) if filtered else (FIRST, CALLER, PUBLIC))
    git(shop.repo, "add", "-f", "--", ".anaconda")
    with pytest.raises(ValueError, match="tracked ledger"):
        policy.policy_for(shop.data_dir, shop.repo)
    assert path_completion.kept(shop) == ()
    assert path_completion.load(shop) == ()
    assert path_completion.function_names(shop, CALLER) == ()
    git(shop.repo, "rm", "-q", "-r", "--cached", "--", ".anaconda")
    assert path_completion.load(shop) == (FIRST, CALLER, PUBLIC)


def test_a_second_tab_on_the_same_input_line_sees_a_new_revision_and_policy(shop, monkeypatch):
    ui = console_ui._ConsoleUI(terminal.completion_commands(), input=DummyInput(), output=DummyOutput())
    monkeypatch.setattr(terminal, "interactive_console", lambda commands: ui)
    monkeypatch.setattr(ui, "welcome", lambda *args, **kwargs: None)
    event = CompleteEvent(completion_requested=True)

    def complete(line):
        return [item.text for item in ui._completer.get_completions(Document(line), event)]

    def prompt(**kwargs):
        assert complete("/read src/") == [FIRST, CALLER]
        assert complete("/ler src/consulta.py:cal") == ["calcular_antes"]
        rename(shop)
        assert complete("/ler src/consulta.py:cal") == ["calcular_agora"]
        assert complete("/read src/") == [SECOND, CALLER, PUBLIC]
        assert complete("explique src/a") == [SECOND]
        policy.set_policy(shop.data_dir, shop.repo, ["src"], [CALLER], False)
        assert complete("/buscar defs:total@src/") == [SECOND, HIDDEN, PUBLIC]
        assert complete("/ler src/consulta.py:cal") == []
        assert complete("/read src/interno/base.py:det") == ["detalhe"]
        return "/exit"

    monkeypatch.setattr(ui._session, "prompt", prompt)
    assert terminal.session(repo=shop.repo, scope="src", data_dir=shop.data_dir, keep_open=True,
                            command=("/indexar", "--linguagem=Python")) == 0


def test_a_cached_shorthand_tracks_the_renamed_file_and_old_reading_stops(shop, capsys):
    shop.execute("/ler imposto.py:2")
    assert FIRST in capsys.readouterr().out
    after = rename(shop)
    shop.execute("/mais")
    stopped = capsys.readouterr().out
    assert "commit mudou" in stopped and "parcela" not in stopped and shop.page is None
    shop.execute("/read imposto.py:2")
    output = capsys.readouterr().out
    assert SECOND in output and FIRST not in output and after[:12] in output and "return 17" in output
    shop.execute("/more")
    assert SECOND in capsys.readouterr().out


def test_search_references_follow_the_path_even_when_the_blob_and_file_count_match(shop, monkeypatch):
    read, actual = [], snapshot._read_blobs

    def observe(repo, rows, env, deadline):
        read.extend(path for path, _, _ in rows)
        yield from actual(repo, rows, env, deadline)

    monkeypatch.setattr(snapshot, "_read_blobs", observe)

    def reference(commit, path):
        report = shop.repository_action("search", query="callers:total")
        assert report["commit"] == commit and report["coverage"]["eligible_files"] == 3
        hit, = report["results"]
        assert (hit["path"], hit["start_line"], hit["snippet"]) == (CALLER, 4, "    return total()")
        assert hit["relations"] == [{"kind": "calls", "source_path": CALLER, "source_line": 4,
                                     "target_path": path, "target_line": 1}]
        assert shop.repository_action("search", query="callers:total") == report
        assert set(read) == {path, CALLER, PUBLIC}
        definition, = shop.repository_action("search", query="defs:total")["results"]
        assert (definition["path"], definition["start_line"]) == (path, 1)
        assert set(read) == {path, CALLER, PUBLIC}
        read.clear()
        return definition["oid"]

    oid = reference(git(shop.repo, "rev-parse", "HEAD"), FIRST)
    assert reference(rename(shop), SECOND) == oid
    policy.set_policy(shop.data_dir, shop.repo, ["src"], [SECOND], False)
    assert shop.repository_action("search", query="callers:total")["results"] == []
    result = shop.repository_action("search", query="defs:detalhe")
    assert result["coverage"]["eligible_files"] == 3
    assert [(row["path"], row["start_line"]) for row in result["results"]] == [(HIDDEN, 1)]
    assert set(read) == {HIDDEN, CALLER, PUBLIC}


def test_resume_recovers_the_saved_cursor_only_on_its_original_commit(shop, capsys):
    first = git(shop.repo, "rev-parse", "HEAD")
    shop.execute("/read imposto.py")
    shop.execute("/checkpoint")
    shop.execute("/search parcela")
    assert shop.search_page == ("parcela", 2, first)
    capsys.readouterr()
    rename(shop)
    shop.execute("/more")
    stopped = capsys.readouterr().out
    assert "commit changed" in stopped and "parcela" not in stopped and shop.search_page is None
    shop.execute("/retomar")
    resumed = capsys.readouterr().out
    assert "HEAD mudou" in resumed and FIRST not in resumed and shop.page is None
    assert path_completion.load(shop) == (SECOND, CALLER, PUBLIC)
    git(shop.repo, "checkout", "-q", "--detach", "-f", first)
    shop.execute("/resume")
    assert shop.page == {"path": FIRST, "commit": first, "next_line": 61}
    shop.execute("/mais")
    output = capsys.readouterr().out
    assert FIRST in output and "61 │ # parcela" in output and SECOND not in output


def test_first_tab_in_an_authorized_subdirectory_never_offers_its_parent(shop, monkeypatch):
    ui = console_ui._ConsoleUI(terminal.completion_commands(), input=DummyInput(), output=DummyOutput())
    monkeypatch.setattr(terminal, "interactive_console", lambda commands: ui)
    monkeypatch.setattr(ui, "welcome", lambda *args, **kwargs: None)

    def prompt(**kwargs):
        event = CompleteEvent(completion_requested=True)
        paths = ui._completer.get_completions(Document("/scope src"), event)
        assert [item.text for item in paths] == ["src/antigo", FIRST]
        return "/exit"

    monkeypatch.setattr(ui._session, "prompt", prompt)
    assert terminal.session(repo=shop.repo / "src/antigo", data_dir=shop.data_dir) == 0


@pytest.mark.parametrize("change", ["policy", "commit"])
def test_changes_while_collecting_a_menu_do_not_publish_the_old_list(shop, change, monkeypatch):
    original = snapshot.inventory

    def switched(*args, **kwargs):
        index = original(*args, **kwargs)
        if change == "policy":
            policy.set_policy(shop.data_dir, shop.repo, ["src"], [FIRST], False)
        else:
            rename(shop)
        return index

    with monkeypatch.context() as switch:
        switch.setattr(snapshot, "inventory", switched)
        assert path_completion.load(shop) == ()
    expected = (CALLER, HIDDEN, PUBLIC) if change == "policy" else (SECOND, CALLER, PUBLIC)
    assert path_completion.load(shop) == expected


@pytest.mark.parametrize("change", ["policy", "commit"])
def test_a_change_while_reading_function_names_does_not_publish_the_old_declarations(shop, change, monkeypatch):
    original = snapshot.read_inventory
    assert path_completion.load(shop) == (FIRST, CALLER, PUBLIC)

    def switched(*args, **kwargs):
        found = original(*args, **kwargs)
        if change == "policy":
            policy.set_policy(shop.data_dir, shop.repo, ["src"], [CALLER], False)
        else:
            rename(shop)
        return found

    with monkeypatch.context() as switch:
        switch.setattr(snapshot, "read_inventory", switched)
        assert path_completion.function_names(shop, CALLER) == ()
    expected = () if change == "policy" else ("calcular_agora",)
    assert path_completion.function_names(shop, CALLER) == expected


def replace_caller(shop):
    """The Git names, source byte count and number of declarations stay identical."""
    before = git(shop.repo, "rev-parse", "HEAD:" + CALLER)
    paths = git(shop.repo, "ls-tree", "-r", "--name-only", "HEAD")
    (shop.repo / CALLER).write_text(caller("antigo", "calcular_agora"), encoding="utf-8", newline="\n")
    git(shop.repo, "commit", "-qam", "Mesmo caminho")
    after = git(shop.repo, "rev-parse", "HEAD:" + CALLER)
    assert after != before and git(shop.repo, "cat-file", "-s", before) == git(shop.repo, "cat-file", "-s", after)
    assert paths == git(shop.repo, "ls-tree", "-r", "--name-only", "HEAD")


@pytest.mark.parametrize("change", ["blob", "policy"])
@pytest.mark.parametrize("recheck_paths", [False, True])
def test_another_menu_refreshing_the_session_cannot_keep_old_function_names(shop, change, recheck_paths):
    first, second = path_completion.Menu(shop), path_completion.Menu(shop)
    assert first.paths() == second.paths() == (FIRST, CALLER, PUBLIC)
    assert first.names(CALLER) == second.names(CALLER) == ("calcular_antes",)
    if change == "blob":
        replace_caller(shop)
        expected_paths, expected_names = (FIRST, CALLER, PUBLIC), ("calcular_agora",)
    else:
        policy.set_policy(shop.data_dir, shop.repo, ["src"], [CALLER], False)
        expected_paths, expected_names = (FIRST, HIDDEN, PUBLIC), ()
    assert second.paths() == expected_paths
    assert second.names(CALLER) == expected_names
    if recheck_paths:
        assert first.paths() == expected_paths
    assert first.names(CALLER) == expected_names


@pytest.mark.parametrize("change", ["blob", "policy", "rename"])
def test_tab_cancels_an_open_list_if_the_source_changed(shop, change, monkeypatch):
    from types import SimpleNamespace

    from prompt_toolkit.buffer import Buffer, CompletionState
    from prompt_toolkit.keys import Keys

    ui = console_ui._ConsoleUI(terminal.completion_commands(), input=DummyInput(), output=DummyOutput())

    def prompt(**kwargs):
        original = Document("/read src/")
        buffer = Buffer(document=original, completer=ui._completer)
        choices = list(buffer.completer.get_completions(original, CompleteEvent(completion_requested=True)))
        assert [item.text for item in choices] == [FIRST, CALLER, PUBLIC]
        buffer.complete_state = CompletionState(original, choices)
        # The model and skill picker has its own Tab handler, inactive for Git paths.
        bindings = ui._session.key_bindings.get_bindings_for_keys((Keys.ControlI,))
        tab, = (binding for binding in bindings if binding.filter())
        event = SimpleNamespace(current_buffer=buffer)
        tab.handler(event)
        assert buffer.text == "/read " + FIRST
        if change == "blob":
            replace_caller(shop)
        elif change == "rename":
            rename(shop)
        else:
            policy.set_policy(shop.data_dir, shop.repo, ["src"], [CALLER], False)
        tab.handler(event)
        assert buffer.complete_state is None and buffer.document == original
        return "/exit"

    monkeypatch.setattr(ui._session, "prompt", prompt)
    assert ui.read(shop.repo, shop.scope, shop.model, menu=path_completion.Menu(shop)) == "/exit"


def test_an_unfiltered_index_keeps_unambiguous_case_completion_after_a_rename(shop):
    shop.execute("/index")
    assert path_completion.function_names(shop, "SRC/ANTIGO/IMPOSTO.PY") == ("total",)
    rename(shop)
    assert path_completion.function_names(shop, "SRC/ANTIGO/IMPOSTO.PY") == ()
    assert path_completion.function_names(shop, "SRC/ATUAL/IMPOSTO.PY") == ("total",)


def test_changed_language_filter_also_invalidates_function_names_of_a_live_menu(shop):
    shop.execute("/index --language=Python")
    menu = path_completion.Menu(shop)
    assert menu.paths() == (FIRST, CALLER)
    assert menu.names(CALLER) == ("calcular_antes",)
    shop.execute("/index --language=JavaScript")
    assert menu.paths() == (PUBLIC,)
    assert menu.names(CALLER) == ()


def test_language_tab_tracks_filter_commit_and_policy_in_one_menu(shop):
    shop.execute("/index --language=Python")
    ui = console_ui._ConsoleUI(terminal.completion_commands(), input=DummyInput(), output=DummyOutput())
    completer = ui._completer
    completer.menu = path_completion.Menu(shop)
    completer.paths = completer.menu.paths()
    event = CompleteEvent(completion_requested=True)

    def languages():
        return [item.text for item in completer.get_completions(Document("/search --language="), event)]

    assert languages() == ["Python"]
    shop.execute("/index --language=JavaScript")
    assert languages() == ["JavaScript"]
    shop.execute("/index")
    assert languages() == ["JavaScript", "Python"]

    # Rename the same blob without changing the number of files.
    web = "src/web.ts"
    git(shop.repo, "mv", PUBLIC, web)
    git(shop.repo, "commit", "-qm", "Rename source")
    assert completer.stale_paths()
    assert languages() == ["Python", "TypeScript"]
    assert not completer.stale_paths()

    # Replace an allowed file with a previously hidden one at the same HEAD.
    policy.set_policy(shop.data_dir, shop.repo, ["src"], [web], False)
    assert completer.stale_paths()
    assert languages() == ["Python"]
    assert not completer.stale_paths()
