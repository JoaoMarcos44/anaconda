"""Only the sources of a completed answer can identify its destination."""
import pytest

from anaconda_harness import apply_answer, clipboard, i18n, terminal
from anaconda_harness.display import Cancelled
from anaconda_harness.experiment_data import fixture_repository
from tests.test_patch_follow_up import Console


PRICE = "web/preco.ts"
FEE = "web/taxa.ts"
ORIGINAL = "export function custo(n: number) { return n + 2; }\n"
FILES = {PRICE: ORIGINAL, FEE: "export const taxa = 3;\n"}
HELPER = "export function dobro(n: number) { return n * 2; }\n"
ANSWER = f"```ts\n{HELPER}```"
CITED = f"Em `{PRICE}`\n{ANSWER}"


@pytest.fixture
def copies(monkeypatch):
    copied = []
    monkeypatch.setattr(clipboard, "copy", lambda text: copied.append(text) or True)
    return copied


def ask(tmp_path, monkeypatch, answer=CITED):
    made = Console(tmp_path, monkeypatch, FILES, [answer])
    made.session.execute(f"/ask Explique {PRICE}")
    assert made.session.chat.context.paths == (PRICE,)
    return made


def test_a_cancelled_question_cannot_redirect_an_insertion(tmp_path, monkeypatch, copies):
    made = ask(tmp_path, monkeypatch, ANSWER)
    session = made.session
    price, fee = session.repo / PRICE, session.repo / FEE
    monkeypatch.setattr(terminal, "_confirm_send", lambda: False)
    with pytest.raises(Cancelled):
        session.execute(f"/ask Explique {FEE}")
    session.execute("/copy 1")
    assert copies == [HELPER]
    assert set(apply_answer.plan(session).files) == {PRICE}
    session.execute("insert this")
    assert price.read_bytes() == (ORIGINAL + "\n" + HELPER).encode()
    assert fee.read_bytes() == FILES[FEE].encode()
    session.execute("undo")
    assert price.read_bytes() == ORIGINAL.encode()
    assert len(made.sent) == 1


def test_moving_the_slice_does_not_hide_a_local_function(tmp_path, monkeypatch, copies):
    made = ask(tmp_path, monkeypatch)
    session = made.session
    target = session.repo / PRICE
    mine = (ORIGINAL + "\n" + HELPER.replace("n * 2", "n + n")).encode()
    target.write_bytes(mine)
    session.execute(f"/fatiar {PRICE}:1")
    session.execute("aplique isso")
    assert target.read_bytes() == mine
    assert not made.typed and not session.applied_code
    session.execute("/copiar 1")
    assert copies == [HELPER] and len(made.sent) == 1


@pytest.mark.parametrize("switch", ["commit", "project"])
def test_a_different_revision_before_preview_stays_local(tmp_path, monkeypatch, copies, capsys, switch):
    made = ask(tmp_path, monkeypatch)
    session = made.session
    original = session.repo
    if switch == "commit":
        original = session.repo.rename(tmp_path / "previous")
        fixture_repository(session.repo, FILES, "Another revision")
    else:
        other = tmp_path / "other"
        fixture_repository(other, FILES, "Base")
        session.execute(f'/repo "{other}"')
    capsys.readouterr()
    with i18n.using("en"):
        session.execute(f"apply code 1 to {PRICE}")
    assert all((root / PRICE).read_bytes() == ORIGINAL.encode() for root in (session.repo, original))
    assert "changed" in capsys.readouterr().out and not made.typed and session.applied_code is None
    session.execute("/copy 1")
    assert copies == [HELPER] and len(made.sent) == 1


def test_a_locally_introduced_name_stays_local_in_a_mixed_project(tmp_path, monkeypatch, copies):
    files = {PRICE: ORIGINAL, "calc.py": "def custo(n):\n    return n + 2\n"}
    made = Console(tmp_path, monkeypatch, files, [ANSWER, "Não alterar."])
    session = made.session
    session.execute(f"/ask Compare {PRICE} e calc.py")
    assert set(session.chat.context.paths) == {PRICE, "calc.py"}
    target = session.repo / PRICE
    mine = (ORIGINAL + "\n" + HELPER.replace("n * 2", "n + n")).encode()
    target.write_bytes(mine)
    session.execute("aplique isso")
    assert len(made.sent) == 1
    assert not made.typed and session.applied_code is None
    assert target.read_bytes() == mine
    session.execute("/copy 1")
    assert copies == [HELPER]


def test_navigation_cancel_and_retry_preserve_the_exact_edited_bytes(tmp_path, monkeypatch, copies):
    made = ask(tmp_path, monkeypatch, ANSWER)
    session = made.session
    target = session.repo / PRICE
    session.execute(f"/read {FEE}:1")
    session.execute(f"/fatiar {PRICE}:1")
    before = ("\ufeff// preço final\r\n" + ORIGINAL.rstrip()).encode()
    target.write_bytes(before)
    with monkeypatch.context() as patch:
        patch.setattr(apply_answer.console_ui, "agreed", lambda _: False)
        with pytest.raises(Cancelled):
            session.execute("insira isso")
    assert target.read_bytes() == before and session.applied_code is None
    session.execute("/copy 1")
    assert copies == [HELPER]
    session.execute("try again")
    assert target.read_bytes() == before + b"\r\n\r\n" + HELPER.rstrip().encode()
    assert (session.repo / FEE).read_bytes() == FILES[FEE].encode()
    session.execute("desfaça")
    assert target.read_bytes() == before
    assert len(made.sent) == len(made.typed) == 1


def test_a_completed_question_rebinds_even_identical_code(tmp_path, monkeypatch):
    made = Console(tmp_path, monkeypatch, FILES, [ANSWER, ANSWER])
    session = made.session
    for path in (PRICE, FEE):
        session.execute(f"/perguntar Explique {path}")
        assert set(apply_answer.plan(session).files) == {path}
    session.execute("apply this")
    assert (session.repo / PRICE).read_bytes() == ORIGINAL.encode()
    assert (session.repo / FEE).read_bytes() == (FILES[FEE] + "\n" + HELPER).encode()
    session.execute("undo")
    assert (session.repo / FEE).read_bytes() == FILES[FEE].encode()
    assert len(made.sent) == 2 and len(made.typed) == 1


def test_a_revision_change_during_comparison_is_refused(tmp_path, monkeypatch):
    from dataclasses import replace
    made = ask(tmp_path, monkeypatch)
    inventory = apply_answer.snapshot.inventory

    def moved(*args, **kwargs):
        index = inventory(*args, **kwargs)
        return replace(index, commit="0" * len(index.commit))

    monkeypatch.setattr(apply_answer.snapshot, "inventory", moved)
    made.session.execute("apply this")
    assert (made.session.repo / PRICE).read_bytes() == ORIGINAL.encode()
    assert not made.typed and len(made.sent) == 1


def test_an_edit_after_preview_stops_the_entire_insertion(tmp_path, monkeypatch, copies, capsys):
    second = HELPER.replace("dobro", "triplo").replace("* 2", "* 3")
    reply = CITED + "\n" + CITED.replace(PRICE, FEE).replace(HELPER, second)
    made = Console(tmp_path, monkeypatch, FILES, [reply])
    session = made.session
    session.execute(f"/ask Compare {PRICE} e {FEE}")
    price, fee = session.repo / PRICE, session.repo / FEE
    mine = (FILES[FEE] + "// revisão local\r\n").encode()
    capsys.readouterr()

    def edit_after_preview(_):
        shown = capsys.readouterr().out
        for name, code in ((PRICE, HELPER), (FEE, second)):
            assert f"+++ b/{name}" in shown and "+" + code.rstrip() in shown
            assert (session.repo / name).read_bytes() == FILES[name].encode()
        fee.write_bytes(mine)
        return True

    monkeypatch.setattr(apply_answer.console_ui, "agreed", edit_after_preview)
    with pytest.raises(ValueError, match="mudou agora há pouco"):
        session.execute("apply this")
    assert price.read_bytes() == ORIGINAL.encode() and fee.read_bytes() == mine
    assert session.applied_code is None and len(made.sent) == 1
    session.execute("/copy 2")
    assert copies == [second]


@pytest.mark.parametrize("command", ["/clear", "/limpar manter 0"])
def test_clearing_the_last_answer_removes_the_insertion(tmp_path, monkeypatch, copies, command):
    made = ask(tmp_path, monkeypatch)
    session = made.session
    session.execute(command)
    assert apply_answer.plan(session, 1, PRICE) is None
    with pytest.raises(ValueError, match="no answer to copy"):
        session.execute("/copy 1")
    assert not copies and not made.typed and len(made.sent) == 1
    assert (session.repo / PRICE).read_bytes() == ORIGINAL.encode()


@pytest.mark.parametrize("missing", [False, True])
def test_an_ambiguous_destination_stays_local_if_one_source_disappears(tmp_path, monkeypatch, copies, missing):
    files = {**FILES, "calc.py": "def custo(n):\n    return n + 2\n"}
    made = Console(tmp_path, monkeypatch, files, [ANSWER, "Outra resposta."])
    session = made.session
    session.execute(f"/ask Compare {PRICE}, {FEE} e calc.py")
    assert set(session.chat.context.paths) == set(files)
    first = session.repo / PRICE
    if missing:
        first = first.rename(tmp_path / "draft.ts")
    session.execute("insert this")
    assert (session.repo / FEE).read_bytes() == FILES[FEE].encode()
    assert first.read_bytes() == ORIGINAL.encode()
    assert not made.typed and len(made.sent) == 1
    session.execute("/copy 1")
    assert copies == [HELPER]


@pytest.mark.parametrize("change", ["removed", "renamed", "unrelated-contents", "empty", "unchanged"])
def test_two_original_declarations_never_become_one_choice_after_a_local_edit(tmp_path, monkeypatch, copies, change):
    files = {PRICE: HELPER, FEE: HELPER, "calc.py": "def total(n):\n    return n * 2\n"}
    made = Console(tmp_path, monkeypatch, files, [ANSWER.replace("* 2", "* 3"), "Outra resposta."])
    session = made.session
    session.execute(f"/ask Compare {PRICE}, {FEE} e calc.py")
    assert set(session.chat.context.paths) == set(files)
    first = session.repo / PRICE
    if change == "removed":
        first.unlink()
    elif change == "renamed":
        first.rename(first.with_name("notas.ts"))
    elif change == "unrelated-contents":
        first.write_bytes(ORIGINAL.encode())
    elif change == "empty":
        first.write_bytes(b"")
    before = {p.name: p.read_bytes() for p in first.parent.iterdir()}
    session.execute("apply this")
    assert {p.name: p.read_bytes() for p in first.parent.iterdir()} == before
    assert not made.typed and len(made.sent) == 1 and session.applied_code is None
    session.execute("apply code 1 to " + FEE)
    assert (session.repo / FEE).read_bytes() == HELPER.replace("* 2", "* 3").encode()
    assert len(made.typed) == len(made.sent) == 1
    session.execute("undo")
    assert {p.name: p.read_bytes() for p in first.parent.iterdir()} == before
