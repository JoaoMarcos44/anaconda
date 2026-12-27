"""Checkpoint data is local, literal and independent of the next chat's approval."""
import shutil
from uuid import uuid4

import pytest

from anaconda_harness import cli, console_ui, i18n, investigations, ledger, prompt_privacy, session_state, source_offer
from anaconda_harness import repository_discovery, snapshot
from anaconda_harness.console_history import CommandHistory
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.terminal import Session
from .discovery_support import discovery_root as discovery_root


@pytest.fixture
def session(tmp_path):
    root = tmp_path / "project"
    fixture_repository(root, {"src/loja.py": "def total():\n    return 10\n" + "# item\n" * 80}, "Sintético")
    return Session(repo=root, data_dir=tmp_path / "profile")


@pytest.mark.parametrize("command", [
    "/checkpoint objetivo privado {}", "/checkpoint objetivo /privado {}", "/checkpoint objective private {}",
    "/checkpoint objective /private {}", "checkpoint objective Prívate {}", "/checkpoint objetivo /PRIVADO%20{}",
    '/checkpoint "objetivo privado {}"', '/checkpoint objective "/private {}"',
    '/checkpoint objective "  private {}"', '/checkpoint objetivo "  /privado {}"',
])
def test_pasted_private_command_never_replaces_goal_or_survives_for_retry(session, command, capsys, monkeypatch):
    session.execute("/checkpoint objetivo Conferir a soma")
    store = ledger._store(session.data_dir)
    before = store.path.read_bytes()
    marker = uuid4().hex
    line = command.format(marker)
    monkeypatch.setattr(session, "ask", lambda *a, **kw: pytest.fail("unexpected conversation"))
    with pytest.raises(prompt_privacy.SensitivePrompt):
        session.execute(line)
    assert session.failed_line == ""
    history = CommandHistory()
    history.append_string(line)
    assert not history.bring_back(line) and not history.get_strings()
    assert store.path.read_bytes() == before
    session.execute("/resume")
    output = capsys.readouterr()
    assert "Conferir a soma" in output.out and marker not in output.out + output.err
    for path in session.data_dir.rglob("*"):
        if path.is_file():
            assert all(marker.encode(encoding) not in path.read_bytes()
                       for encoding in ("utf-8", "utf-16-le", "utf-16-be"))


@pytest.mark.parametrize("alias", ["private", "privado", "/private", "/privado", '"private', '"  /privado'])
def test_private_command_in_an_old_goal_is_omitted_then_forgotten(session, alias, capsys):
    session.execute("/checkpoint objetivo Conferir a soma")
    store = ledger._store(session.data_dir)
    marker = uuid4().hex
    text = f"{alias} {marker}" + ('"' if alias.startswith('"') else "")
    with pytest.raises(ValueError, match="objetivo local"):
        session_state.checkpoint(session.data_dir, session.repo, ".", "modelo", 5000, objective=text)
    with store.connect() as conn, store.transaction(conn):
        conn.execute("UPDATE anaconda_session_state SET objective=?", (text,))
    before = store.path.read_bytes()
    session.execute("/resume")
    assert marker not in capsys.readouterr().out
    assert store.path.read_bytes() == before
    assert "objective" not in session_state.resume(session.data_dir, session.repo)
    session.execute("/checkpoint")
    with store.connect() as conn:
        assert conn.execute("SELECT objective FROM anaconda_session_state").fetchone()[0] is None


@pytest.mark.parametrize("goal", ["Como controlar o acesso privado?", "Compare private static com protected.",
                                 "Review private/store.py", "Conferir privado/contas.py", "Use /private"])
def test_ordinary_goals_and_questions_still_work(session, goal, capsys, monkeypatch):
    session.execute("/checkpoint objetivo " + goal)
    session.execute("/retomar")
    assert goal in capsys.readouterr().out
    calls = []
    monkeypatch.setattr(session, "ask", lambda text, **kw: calls.append(text))
    session.execute("/ask " + goal)
    assert calls == [goal]


@pytest.mark.parametrize("lang,goal,action,hint", [
    ("pt", "Use /read src/loja.py.", "Use /search total.", "Acrescente --console ao comando retomar"),
    ("en", "Use /ler src/loja.py.", "Use /buscar total.", "Add --console to the resume command"),
])
def test_resume_localizes_hints_without_rewriting_the_goal_or_next_action(session, lang, goal, action, hint, capsys):
    case = investigations.create(session.data_dir, session.repo, ".", authorized=True,
                                 hypothesis=goal, contract="Preservar os valores.")
    investigations.update(session.data_dir, session.repo, case["id"], {
        "type": "set", "fields": {"next_action": action},
    }, request_id="action")
    session.execute("/case " + case["id"])
    session.execute("/read src/loja.py")
    session.execute("/checkpoint objective " + goal)
    capsys.readouterr()
    with i18n.using(lang):
        assert cli.main(["resume", "--repo", str(session.repo), "--ledger-dir", str(session.data_dir)]) == 0
    result = capsys.readouterr().out
    assert result.count(goal) == 2 and action in result
    assert hint in result
    assert "src/loja.py  ·" not in result and "return 10" not in result


@pytest.mark.parametrize("declined", [False, True])
def test_explicit_context_off_still_suppresses_source_offers_after_restart(session, declined, monkeypatch):
    monkeypatch.setattr(console_ui, "interactive_terminal", lambda: True)
    if declined:
        session.execute("/context off")
    session.execute("/checkpoint")
    current = Session(repo=session.repo, data_dir=session.data_dir)
    current.chat.approved = True
    current.execute("/resume")
    assert not current.use_sources and not current.chat.approved
    assert (source_offer.offered(current, "Explique total()") is None) == declined
    current.execute("/clear")
    assert source_offer.offered(current, "Explique total()") is not None


@pytest.mark.parametrize("query", ["item", "inexistente"])
def test_a_new_search_cannot_leave_old_reading_for_more_or_the_next_checkpoint(session, query, capsys):
    session.execute("/read src/loja.py")
    assert session.page["next_line"] == 61
    session.execute("/search " + query)
    if query == "item":
        assert session.search_page is not None
    session.execute("/checkpoint")
    session.execute("/resume")
    capsys.readouterr()
    session.execute("/more")
    result = capsys.readouterr().out
    assert "Nenhuma página seguinte" in result and "src/loja.py" not in result


def test_reading_in_another_checkout_of_the_same_commit_stays_local_to_it(session, discovery_root, capsys):
    nearby = discovery_root / "other"
    shutil.copytree(session.repo, nearby)
    assert repository_discovery.is_repository(nearby)
    assert snapshot.repository_context(nearby) == (nearby.resolve(), "repo")
    session.read_page("src/loja.py", location=nearby)
    assert session.page["location"] == nearby
    assert session.repo != nearby and not session.use_sources
    session.execute("/checkpoint objetivo Conferir o escopo")
    session.execute("/resume")
    assert "Conferir o escopo" in capsys.readouterr().out
    session.execute("/more")
    result = capsys.readouterr().out
    assert "Nenhuma página seguinte" in result and "src/loja.py" not in result


@pytest.mark.parametrize("parent", ["AppData", ".hidden", "node_modules"])
def test_rejected_checkout_cannot_replace_a_local_page(session, discovery_root, capsys, parent):
    blocked = discovery_root / parent / "other"
    shutil.copytree(session.repo, blocked)
    assert snapshot.repository_context(blocked) == (blocked.resolve(), "repo")
    assert repository_discovery.is_repository(session.repo)
    assert not repository_discovery.is_repository(blocked)
    session.read_page("src/loja.py")
    previous = dict(session.page)
    capsys.readouterr()
    with pytest.raises(ValueError, match="checkout is no longer available"):
        session.read_page("src/loja.py", location=blocked)
    assert session.page == previous and session.repo != blocked and not session.use_sources
    assert not capsys.readouterr().out


@pytest.mark.parametrize("invalid", [None, "off", 1])
def test_invalid_source_offer_choice_cannot_replace_an_existing_checkpoint(session, invalid):
    session.execute("/context off")
    session.execute("/checkpoint")
    before = ledger._store(session.data_dir).path.read_bytes()
    with pytest.raises(ValueError, match="sources_declined"):
        session_state.checkpoint(session.data_dir, session.repo, ".", "model", 1234, sources_declined=invalid)
    assert ledger._store(session.data_dir).path.read_bytes() == before


def test_invalid_stored_offer_choice_cannot_start_a_new_conversation(session):
    session.execute("/context off")
    session.execute("/checkpoint")
    with ledger._store(session.data_dir).connect() as db:
        db.execute("UPDATE anaconda_session_state SET sources_declined=4")
    session.chat.history = [("Primeira", "Resposta")]
    session.chat.approved = True
    with pytest.raises(ValueError, match="sources_declined"):
        session.execute("/resume")
    assert session.chat.history == [("Primeira", "Resposta")] and session.chat.approved


@pytest.mark.parametrize("action", ["objetivo", "objective"])
@pytest.mark.parametrize("alias", ["privado", "/private"])
def test_cli_rejects_private_commands_inside_objectives(session, action, alias, capsys):
    session.execute("/checkpoint objetivo Conferir o valor")
    path = ledger._store(session.data_dir).path
    before = path.read_bytes()
    marker = uuid4().hex
    for args in ([action, alias, marker], [action, f"{alias} {marker}"], [f"{action} {alias} {marker}"]):
        assert cli.main(["--repo", str(session.repo), "--ledger-dir", str(session.data_dir),
                         "checkpoint", *args]) == 1
        output = capsys.readouterr()
        assert marker not in output.out + output.err
        assert path.read_bytes() == before


@pytest.mark.parametrize("alias", [r"C:\Program Files\Git\private", "c:/Program Files/Git/PRÍVADO"])
def test_git_bash_private_commands_cannot_become_objectives(session, alias, capsys, monkeypatch):
    session.execute("/checkpoint objetivo Conferir o valor")
    path = ledger._store(session.data_dir).path
    before = path.read_bytes()
    marker = uuid4().hex
    monkeypatch.setenv("MSYSTEM", "MINGW64")
    monkeypatch.setenv("EXEPATH", r"C:\Program Files\Git\bin")
    monkeypatch.setattr(Session, "ask", lambda *a, **kw: pytest.fail("unexpected conversation"))
    for args in (["checkpoint", "objective", alias, marker],
                 [r"C:\Program Files\Git\checkpoint", "objetivo", f"{alias} {marker}"]):
        code = cli.main(["--repo", str(session.repo), "--ledger-dir", str(session.data_dir), *args])
        assert code == 1
        output = capsys.readouterr()
        assert marker not in output.out + output.err
        assert path.read_bytes() == before
    with pytest.raises(prompt_privacy.SensitivePrompt):
        session.execute(f"/checkpoint objetivo {alias} {marker}")
    assert session.failed_line == "" and path.read_bytes() == before


@pytest.mark.parametrize("msys,goal", [
    (True, r"D:\Arquivo\Git\private tem o cálculo"), (True, r"C:\Program Files\Git\private\total.py"),
    (False, r"C:\Program Files\Git\private tem o cálculo"),
])
def test_windows_paths_in_objectives_are_literal_outside_command_conversion(session, msys, goal, monkeypatch):
    monkeypatch.setenv("MSYSTEM", "MINGW64" if msys else "")
    monkeypatch.setenv("EXEPATH", r"C:\Program Files\Git")
    assert cli.main(["--repo", str(session.repo), "--ledger-dir", str(session.data_dir),
                     "checkpoint", "objective", goal]) == 0
    assert session_state.resume(session.data_dir, session.repo)["objective"] == goal
