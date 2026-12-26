"""Answers to nothing and copied IDs are explained instead of reaching the model as questions."""
from uuid import UUID

import pytest

from anaconda_harness import codex, implementation, ledger_patches, patch_ui, terminal
from anaconda_harness.i18n import tr
from tests.test_recent_changes import Repo


@pytest.fixture
def console(tmp_path, monkeypatch):
    repo, sent = Repo(tmp_path / "repo"), []
    repo.commit({"calc.py": "def soma(a, b):\n    return a - b\n", "tests/test_base.py": "def test_x():\n    assert True\n"})

    def complete(prompt, model, *args, execution=None, **kwargs):
        sent.append(prompt)
        if execution is not None:
            execution.update(requested_model=model, observed_models=[], identity_status="not_reported", provider_calls=1)
        return "resposta", {"input_tokens": 1, "output_tokens": 1}

    monkeypatch.setattr(codex, "complete", complete)
    monkeypatch.setattr(terminal, "client_present", lambda provider: True)
    return terminal.Session(repo=repo.path, data_dir=repo.profile), repo, sent


@pytest.mark.parametrize("line", ["sim", "Sim.", "yes", "não", "ok", "n"])
def test_an_answer_without_a_question_is_not_sent(console, capsys, line):
    session, _, sent = console
    session.execute(line)
    assert not sent and "No confirmation is pending." in capsys.readouterr().out


def test_the_same_word_answers_the_model_in_a_conversation(console):
    session, _, sent = console
    session.execute("oi, tudo bem?")
    session.execute("sim")
    assert len(sent) == 2


@pytest.mark.parametrize("line, expected", [
    ("audit_1a2b3c4d…", "/report audit_1a2b3c4d"), ("chat_1a2b3c4d", "/attempts chat_1a2b3c4d"),
    ("attempt_1a2b3c4d...", "/attempts attempt_1a2b3c4d"),
])
def test_a_copied_id_names_its_command(console, capsys, line, expected):
    session, _, sent = console
    session.execute(line)
    assert not sent and expected in capsys.readouterr().out


@pytest.mark.parametrize("line", ["deadbeef", "12345678", "patch_deadbeef", "finding_deadbeef", "o que é deadbeef?"])
def test_an_unknown_id_is_an_ordinary_question(console, line):
    session, _, sent = console
    session.execute(line)
    assert len(sent) == 1


def records(monkeypatch, repo, *items):
    head = implementation._head(repo.path)
    for digits, state, current in reversed(items):
        with monkeypatch.context() as m:
            m.setattr(ledger_patches, "uuid4", lambda: UUID(hex=digits * 8 + "0" * 24))
            pid = ledger_patches.record_patch(repo.profile, commit_base=head if current else "0" * 40, request_sha256="d" * 64)
        if state == "APLICADO":
            ledger_patches.transition_patch(repo.profile, pid, "VALIDADO")
        ledger_patches.transition_patch(repo.profile, pid, state)


def test_a_command_without_an_id_uses_the_newest_patch_that_waits(console, monkeypatch, capsys):
    session, repo, _ = console
    records(monkeypatch, repo, ("a", "REJEITADO", True), ("b", "VALIDADO", False), ("c", "VALIDADO", True), ("d", "VALIDADO", True))
    used = []
    monkeypatch.setattr(patch_ui, "_apply", lambda session, arg, test_only=False: used.append((arg[:14], test_only)))
    session.execute("/testar")
    session.execute("/aplicar")
    assert used == [("patch_cccccccc", True), ("patch_cccccccc", False)]
    assert capsys.readouterr().out.count("Using the newest patch (cccccccc)") == 2
    monkeypatch.setattr(implementation, "discard", lambda *args: pytest.fail("descartar exige o ID"))
    with pytest.raises(ValueError, match="Use /discard cccccccc"):
        session.execute("/descartar")
    session.one_shot = True
    with pytest.raises(ValueError, match="Use anaconda test PATCH_ID"):
        session.execute("/testar")


def test_without_a_waiting_patch_the_error_says_so(console, monkeypatch):
    session, repo, _ = console
    records(monkeypatch, repo, ("b", "VALIDADO", False), ("a", "APLICADO", True))
    for command in ("/testar", "/aplicar", "/descartar"):
        with pytest.raises(ValueError, match="No patch is waiting"):
            session.execute(command)


@pytest.mark.parametrize("order", ["descarte o patch", "discard the patch"])
def test_discard_in_plain_words_only_shows_the_id(console, monkeypatch, capsys, order):
    session, repo, sent = console
    records(monkeypatch, repo, ("a", "VALIDADO", False), ("b", "VALIDADO", True))
    session.execute(order)
    assert "Use /discard bbbbbbbb" in capsys.readouterr().out and not sent
    assert [p["estado"] for p in ledger_patches.patches(repo.profile)] == ["VALIDADO", "VALIDADO"]
    session.execute("/discard bbbbbbbb")
    assert [p["estado"] for p in ledger_patches.patches(repo.profile)] == ["VALIDADO", "DESCARTADO"]


def test_without_any_patch_the_error_shows_the_command(console):
    with pytest.raises(ValueError, match="Use /test PATCH_ID"):
        console[0].execute("/testar")


def test_the_short_id_of_a_patch_is_explained_in_portuguese(console, monkeypatch, capsys):
    session, repo, sent = console
    records(monkeypatch, repo, ("c", "VALIDADO", True))
    monkeypatch.setenv("ANACONDA_LANG", "pt")
    session.execute("cccccccc")
    out = capsys.readouterr().out
    assert "cccccccc é um patch. Use /patches cccccccc para ver, /testar cccccccc ou /aplicar cccccccc." in out and not sent
    assert tr("Use /discard cccccccc to discard the newest patch.") == "Use /descartar cccccccc para descartar o patch mais recente."


@pytest.mark.parametrize("content", [b"", b"not a database", b"SQLite format 3\x00" + b"\xff" * 4096])
def test_a_damaged_history_does_not_block_a_question(console, content):
    session, repo, sent = console
    repo.profile.mkdir(parents=True, exist_ok=True)
    (repo.profile / "review-ledger.sqlite3").write_bytes(content)
    from anaconda_harness import stray_input
    assert not stray_input.explained(session, "deadbeef") and not sent
