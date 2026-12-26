"""Local speech about saved patches must select one review or stop before running anything."""
from hashlib import sha256
from unittest.mock import patch
from uuid import UUID

import pytest

from anaconda_harness import i18n, implementation, ledger, ledger_patches, patch_ui
from anaconda_harness.display import Cancelled
from tests.test_patch_follow_up import Console
from tests.test_patch_ui import git


_FILES = {"one.py": "n = 1\n", "two.py": "n = 1\n", "tests/test_n.py": "from one import n\n\ndef test_n():\n    assert n == 2\n"}
_PREFIX = "aabbccdd"


@pytest.fixture
def console(tmp_path, monkeypatch):
    shell = Console(tmp_path, monkeypatch, _FILES, ["A model should never get this line."])
    monkeypatch.setattr(patch_ui, "_interactive", lambda: True)
    return shell


def _save(console, path, digits, *, commit=None):
    session = console.session
    diff = (f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
            "@@ -1 +1 @@\n-n = 1\n+n = 2\n")
    with patch.object(ledger_patches, "uuid4", return_value=UUID(hex=digits)):
        pid = ledger.record_patch(session.data_dir, commit_base=commit or implementation._head(session.repo),
                                  request_sha256="b" * 64, files=[path], diff_sha256=sha256(diff.encode()).hexdigest())
    ledger.transition_patch(session.data_dir, pid, "VALIDADO",
                            outcomes={"diff": diff, "testes_solicitados": ["tests/test_n.py"], "arquivos_novos": []})
    return pid


def _unchanged(console, before):
    assert ledger.patches(console.session.data_dir) == before
    assert not console.sent
    assert not git(console.session.repo, "status", "--porcelain", "--untracked-files=all")
    for path, text in _FILES.items():
        assert (console.session.repo / path).read_text(encoding="utf-8") == text


def _answers(monkeypatch, *answers):
    queued, questions = iter(answers), []

    def ask(question):
        questions.append(i18n.tr(question))
        return next(queued)

    monkeypatch.setattr(patch_ui.console_ui, "ask", ask)
    return questions


@pytest.mark.parametrize("language, line", [
    ("pt", "mostre o patch {}"), ("en", "could you show me the patch {}?"),
    ("pt", "mostre o diff do patch {}"), ("en", "show the diff of patch {}"),
])
def test_inspect_a_named_patch_despite_a_newer_collision(console, capsys, language, line):
    first = _save(console, "one.py", _PREFIX + "f" * 24)
    second = _save(console, "two.py", _PREFIX + "0" * 24)
    before = ledger.patches(console.session.data_dir)
    with i18n.using(language):
        console.session.execute(line.format(first))
    output = capsys.readouterr().out
    _unchanged(console, before)
    assert not console.typed and first in output and second not in output
    assert "a/one.py" in output and "a/two.py" not in output


@pytest.mark.parametrize("line", ["pode testar o patch {}?", "apply patch {}", "discard patch {}", "mostre o patch {}"])
def test_ambiguous_short_reference_never_selects_the_newest(console, line):
    _save(console, "one.py", _PREFIX + "f" * 24)
    _save(console, "two.py", _PREFIX + "0" * 24)
    before = ledger.patches(console.session.data_dir)
    with pytest.raises(ValueError, match="ambíguo"):
        console.session.execute(line.format(_PREFIX))
    assert not console.typed
    _unchanged(console, before)


@pytest.mark.parametrize("language, line", [
    ("pt", "descarte o patch {}"), ("en", "discard the patch {}"),
])
def test_natural_discard_gives_only_the_matching_command(console, capsys, language, line):
    first = _save(console, "one.py", _PREFIX + "f" * 24)
    second = _save(console, "two.py", _PREFIX + "0" * 24)
    before = ledger.patches(console.session.data_dir)
    with i18n.using(language):
        console.session.execute(line.format(first))
    output = capsys.readouterr().out
    _unchanged(console, before)
    command = "/discard" if language == "en" else "/descartar"
    assert f"{command} {first}" in output and second not in output
    assert "newest" not in output and "mais recente" not in output


@pytest.mark.parametrize("line", [
    "aplique todos os patches", "test both patches", "discard all patches", "show the patches",
    "aplique o patch ffffffff ou 00000000", "test patch ffffffff and patch 00000000",
])
def test_plural_requests_list_choices_without_starting_one(console, capsys, line):
    first = _save(console, "one.py", "f" * 32)
    second = _save(console, "two.py", "0" * 32)
    before = ledger.patches(console.session.data_dir)
    console.session.execute(line)
    output = capsys.readouterr().out
    _unchanged(console, before)
    assert not console.typed and first in output and second in output


@pytest.mark.parametrize("line", ["teste o último patch", "apply the latest patch"])
@pytest.mark.parametrize("answers", [("",), ("yes", "")])
def test_cancelling_either_prompt_leaves_the_current_commit_and_history_alone(
        console, monkeypatch, capsys, line, answers):
    monkeypatch.setattr(ledger_patches, "_now", lambda: "2026-02-03T12:00:00+00:00")
    _save(console, "one.py", "f" * 32)
    selected = _save(console, "two.py", "0" * 32)
    _save(console, "one.py", "a" * 32, commit="1" * 40)
    before = ledger.patches(console.session.data_dir)
    questions = _answers(monkeypatch, *answers)
    monkeypatch.setattr(implementation, "verify_after_review", lambda *a, **kw: pytest.fail("ran tests"))
    with pytest.raises(Cancelled):
        console.session.execute(line)
    output = capsys.readouterr().out
    _unchanged(console, before)
    assert len(questions) == len(answers) and selected in output and "a/one.py" not in output


@pytest.mark.parametrize("line", ["/test", "/aplicar", "test the last patch", "aplique o último patch"])
@pytest.mark.parametrize("wrong_full", [False, True])
def test_ambiguous_confirmation_cannot_authorize_a_review(console, monkeypatch, line, wrong_full):
    older = _save(console, "one.py", _PREFIX + "f" * 24)
    _save(console, "two.py", _PREFIX + "0" * 24)
    before = ledger.patches(console.session.data_dir)
    questions = _answers(monkeypatch, "yes", older if wrong_full else _PREFIX)
    monkeypatch.setattr(implementation, "verify_after_review", lambda *a, **kw: pytest.fail("ran tests"))
    with pytest.raises(ValueError, match="full patch ID"):
        console.session.execute(line)
    _unchanged(console, before)
    assert len(questions) == 2 and "full patch ID" in questions[1]


@pytest.mark.parametrize("language, line", [("pt", "aplique o patch {}"), ("en", "apply the patch {}")])
def test_full_confirmation_applies_only_the_selected_older_patch(console, monkeypatch, line, language):
    first = _save(console, "one.py", _PREFIX + "f" * 24)
    other = _save(console, "two.py", _PREFIX + "0" * 24)
    before = ledger.patch_record(console.session.data_dir, other)
    questions = _answers(monkeypatch, "sim", first)
    runs = []

    def verify(_data, _repo, pid):
        runs.append(pid)
        return [], {}

    monkeypatch.setattr(implementation, "verify_after_review", verify)
    with i18n.using(language):
        console.session.execute(line.format(first))
    assert runs == [first] and not console.sent and len(questions) == 2
    assert ("ID completo" if language == "pt" else "full patch ID") in questions[1]
    assert ledger.patch_record(console.session.data_dir, first)["estado"] == "APLICADO"
    assert ledger.patch_record(console.session.data_dir, other) == before
    assert (console.session.repo / "one.py").read_text(encoding="utf-8") == "n = 2\n"
    assert (console.session.repo / "two.py").read_text(encoding="utf-8") == _FILES["two.py"]


@pytest.mark.parametrize("line", ["desfaça o último patch", "undo the last patch"])
def test_last_applied_means_application_order_not_proposal_order(console, capsys, monkeypatch, line):
    first = _save(console, "one.py", "f" * 32)
    other = _save(console, "two.py", "0" * 32)
    times = iter(["2026-02-03T12:00:00+00:00", "2026-02-03T12:01:00+00:00"])
    monkeypatch.setattr(ledger_patches, "_now", lambda: next(times))
    for pid in (other, first):
        ledger.transition_patch(console.session.data_dir, pid, "APLICADO")
    before = ledger.patches(console.session.data_dir)
    console.session.execute(line)
    output = capsys.readouterr().out
    _unchanged(console, before)
    assert implementation.short_id(first) in output and implementation.short_id(other) not in output


@pytest.mark.parametrize("line", ["o último patch", "qual foi o último patch?", "the latest patch", "what was the last patch?"])
def test_latest_proposal_can_be_inspected_even_if_it_is_closed(console, capsys, line):
    _save(console, "one.py", "f" * 32)
    latest = _save(console, "two.py", "0" * 32)
    ledger.transition_patch(console.session.data_dir, latest, "DESCARTADO")
    before = ledger.patches(console.session.data_dir)
    console.session.execute(line)
    output = capsys.readouterr().out
    _unchanged(console, before)
    assert latest in output and "a/two.py" in output and "a/one.py" not in output


@pytest.mark.parametrize("line", ["show {}", "mostre o patch {}", "show the latest patch"])
def test_the_shell_can_inspect_a_saved_patch_locally(console, capsys, line):
    from anaconda_harness import cli

    first = _save(console, "one.py", "f" * 32)
    before = ledger.patches(console.session.data_dir)
    args = ["--ledger-dir", str(console.session.data_dir), "--repo", str(console.session.repo)]
    assert cli.main([*args, *line.format(first).split()]) == 0
    assert first in capsys.readouterr().out
    _unchanged(console, before)


def test_collision_appearing_while_the_prompt_is_open_stops_review(console, monkeypatch):
    _save(console, "one.py", _PREFIX + "f" * 24)
    before = []

    def answer(question):
        if "short patch ID" in question:
            _save(console, "two.py", _PREFIX + "0" * 24)
            before.extend(ledger.patches(console.session.data_dir))
            return _PREFIX
        return "yes"

    monkeypatch.setattr(patch_ui.console_ui, "ask", answer)
    monkeypatch.setattr(implementation, "verify_after_review", lambda *a, **kw: pytest.fail("ran tests"))
    with pytest.raises(ValueError, match="ambíguo"):
        console.session.execute("test the latest patch")
    _unchanged(console, before)


def test_reviewing_a_specific_short_id_never_substitutes_a_newer_patch(console, monkeypatch, capsys):
    older = _save(console, "one.py", "f" * 32)
    newer = _save(console, "two.py", "0" * 32)
    before = ledger.patch_record(console.session.data_dir, newer)
    questions = _answers(monkeypatch, "yes", implementation.short_id(older))
    console.session.execute(f"test the patch {implementation.short_id(older)}")
    record = ledger.patch_record(console.session.data_dir, older)
    assert record["estado"] == "VALIDADO" and record["desfechos"]["ultima_verificacao"]["candidato"] == 0
    assert len(questions) == 2 and not console.sent and older in capsys.readouterr().out
    assert ledger.patch_record(console.session.data_dir, newer) == before
    assert (console.session.repo / "one.py").read_text(encoding="utf-8") == _FILES["one.py"]


def test_a_bare_portuguese_command_still_discards_just_the_specified_patch(console):
    first = _save(console, "one.py", _PREFIX + "f" * 24)
    second = _save(console, "two.py", _PREFIX + "0" * 24)
    before = ledger.patch_record(console.session.data_dir, second)
    console.session.execute(f"descartar {first}")
    assert ledger.patch_record(console.session.data_dir, first)["estado"] == "DESCARTADO"
    assert ledger.patch_record(console.session.data_dir, second) == before and not console.sent


@pytest.mark.parametrize("line", ["testar o {}", "apply the patch {}", "teste o patch {}"])
def test_named_patch_for_another_commit_never_falls_back_to_a_pending_review(console, line):
    old = _save(console, "one.py", "f" * 32, commit="a" * 40)
    _save(console, "two.py", "0" * 32)
    before = ledger.patches(console.session.data_dir)
    with pytest.raises(ValueError, match="HEAD changed"):
        console.session.execute(line.format(old))
    assert not console.typed
    _unchanged(console, before)


@pytest.mark.parametrize("line", ["mostre o patch 01234567", "test patch fffffff", "apply patch patch_unknown"])
def test_unknown_or_incomplete_id_cannot_turn_into_a_chat_or_an_implicit_review(console, line):
    _save(console, "one.py", "f" * 32)
    before = ledger.patches(console.session.data_dir)
    with pytest.raises(ValueError, match="/patches"):
        console.session.execute(line)
    assert not console.typed
    _unchanged(console, before)


@pytest.mark.parametrize("line, state", [
    ("desfaça o último patch", "APLICADO"),
    ("undo the last patch", "APLICADO"),
    ("teste o patch", "VALIDADO"),
    ("apply the patch", "VALIDADO"),
    ("descarte o patch", "VALIDADO"),
])
def test_damaged_history_is_not_reported_as_empty_or_sent_to_a_provider(console, capsys, line, state):
    profile = console.session.data_dir
    pid = _save(console, "one.py", "a" * 32)
    if state == "APLICADO":
        ledger.transition_patch(profile, pid, state)
    store = ledger_patches._store(profile)
    with store.connect() as conn, store.transaction(conn):
        conn.execute("UPDATE anaconda_patches SET transicoes='[]' WHERE id=?", (pid,))

    with pytest.raises(ValueError, match="integridade"):
        console.session.execute(line)

    assert "Nenhum patch" not in capsys.readouterr().out
    assert not console.typed and not console.sent
    assert not git(console.session.repo, "status", "--porcelain", "--untracked-files=all")
    with store.connect() as conn:
        row = conn.execute("SELECT estado, transicoes FROM anaconda_patches WHERE id=?", (pid,)).fetchone()
        assert tuple(row) == (state, "[]")
