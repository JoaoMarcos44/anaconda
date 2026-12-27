"""A draft must survive a local insertion even after the sources of the next question change."""
import pytest

from anaconda_harness import apply_answer, clipboard, i18n, terminal
from anaconda_harness.display import Cancelled
from tests.test_patch_follow_up import Console


PRICE = "web/preco.ts"
FEE = "web/taxa.ts"
DRAFT = "web/meu rascunho.ts"
FILES = {PRICE: "export const valor = 9;\n", FEE: "export const taxa = 3;\n",
         "calc.py": "def custo(n):\n    return n + 2\n"}
HELPER = "export function dobro(n: number) { return n * 2; }\n"
LOCAL = HELPER.replace("n * 2", "n + n")
BLOCK = f"```typescript\n{HELPER}```"


@pytest.fixture
def copies(monkeypatch):
    copied = []
    monkeypatch.setattr(clipboard, "copy", lambda text: copied.append(text) or True)
    return copied


def mixed(tmp_path, monkeypatch, answer=BLOCK, files=FILES):
    made = Console(tmp_path, monkeypatch, files, [answer, "Outra resposta."])
    session = made.session
    session.execute(f"/perguntar Compare {PRICE} e calc.py")
    assert set(session.chat.context.paths) == {PRICE, "calc.py"}
    session.execute("/compactar manter 0")
    assert not session.chat.history and session.chat.excerpts
    return made


@pytest.mark.parametrize("destination", ["cited", "explicit", "mixed", "retry"])
def test_an_untracked_function_is_not_a_replacement_target(tmp_path, monkeypatch, copies, capsys, destination):
    code = HELPER
    if destination == "mixed":
        code += "export function triplo(n: number) { return n * 3; }\n"
    reference = DRAFT if destination == "cited" else PRICE
    answer = f"Em `{reference}:2`\n```ts\n{code}```"
    made = mixed(tmp_path, monkeypatch, answer)
    session = made.session
    session.execute("/context off")
    draft = session.repo / DRAFT
    command = "aplique isso" if destination == "cited" else f'apply code 1 to "{DRAFT}"'
    if destination == "retry":
        draft.write_bytes(b"// draft\n")
        with monkeypatch.context() as patch:
            patch.setattr(apply_answer.console_ui, "agreed", lambda _: False)
            with pytest.raises(Cancelled):
                session.execute(command)
        assert draft.read_bytes() == b"// draft\n"
        command = "try again"
    mine = ("// cálculo local\r\n" + LOCAL.rstrip()).encode("utf-8-sig")
    draft.write_bytes(mine)
    capsys.readouterr()
    with i18n.using("en"):
        session.execute(command)
    assert draft.read_bytes() == mine and (session.repo / PRICE).read_bytes() == FILES[PRICE].encode()
    assert not made.typed and len(made.sent) == 1 and session.applied_code is None
    assert "couldn't compare" in capsys.readouterr().out
    session.execute("/copiar 1")
    assert copies == [code]


def test_a_pure_insertion_into_an_explicit_draft_can_be_cancelled_retried_and_undone(tmp_path, monkeypatch, copies):
    made = mixed(tmp_path, monkeypatch, f"Em `{PRICE}`\n{BLOCK}")
    session = made.session
    draft = session.repo / DRAFT
    before = "// projeto local\r\nexport const quantidade = 3;".encode("utf-8-sig")
    draft.write_bytes(before)
    with monkeypatch.context() as patch:
        patch.setattr(terminal, "_confirm_send", lambda: False)
        with pytest.raises(Cancelled):
            session.execute(f"/ask Explique {FEE}")
        patch.setattr(apply_answer.console_ui, "agreed", lambda _: False)
        with pytest.raises(Cancelled):
            session.execute(f'aplique o código 1 em "{DRAFT}"')
    assert draft.read_bytes() == before and session.applied_code is None
    session.execute("/copy 1")
    assert copies == [HELPER]
    session.execute("try again")
    assert draft.read_bytes() == before + b"\r\n\r\n" + HELPER.rstrip().encode()
    session.execute("undo")
    assert draft.read_bytes() == before and len(made.sent) == len(made.typed) == 1
    assert all((session.repo / name).read_bytes() == text.encode() for name, text in FILES.items())


@pytest.mark.parametrize("answer, command", [
    (BLOCK[:-3], "insert this"),
    ("```typescript\nconsole.log(valor)\n```", "aplique isso"),
    (BLOCK, f"apply code 9 to {PRICE}"),
    (BLOCK, "aplique o código 0"),
], ids=["open-fence", "expression", "missing-number", "zero"])
def test_an_unusable_block_stays_local_in_a_mixed_project(tmp_path, monkeypatch, copies, capsys, answer, command):
    made = mixed(tmp_path, monkeypatch, answer)
    session = made.session
    capsys.readouterr()
    with i18n.using("pt"):
        session.execute(command)
    assert len(made.sent) == 1 and not made.typed and session.applied_code is None
    expected = "1 bloco de código" if answer == BLOCK else "função inteira"
    assert expected in " ".join(capsys.readouterr().out.split())
    assert all((session.repo / name).read_bytes() == text.encode() for name, text in FILES.items())
    session.execute("/copy")
    assert copies == [answer]


@pytest.mark.parametrize("initial", ["class Loja {\n}\n", "class Loja {\n}\nclass Caixa {\n}\n"],
                         ids=["renamed", "previously-ambiguous"])
def test_a_bare_method_cannot_gain_a_different_class_after_a_local_edit(tmp_path, monkeypatch, copies, initial):
    method = "dobro(n: number) { return n * 2; }\n"
    made = mixed(tmp_path, monkeypatch, f"Em `{PRICE}`\n```ts\n{method}```", {**FILES, PRICE: initial})
    session = made.session
    mine = b"class Caixa {\n}\n"
    path = session.repo / PRICE
    path.write_bytes(mine)
    session.execute("apply this")
    assert path.read_bytes() == mine and not made.typed and len(made.sent) == 1
    session.execute("/copy 1")
    assert copies == [method]


@pytest.mark.parametrize("answer, target", [(BLOCK, "calc.py"), ("```python\ndef dobro(n):\n    return n * 2\n```", PRICE)],
                         ids=["typescript-in-python", "python-in-typescript"])
def test_an_explicit_language_mismatch_never_starts_a_patch(tmp_path, monkeypatch, copies, capsys, answer, target):
    made = mixed(tmp_path, monkeypatch, answer)
    session = made.session
    capsys.readouterr()
    with i18n.using("en"):
        session.execute(f"apply code 1 to {target}")
    assert len(made.sent) == 1 and not made.typed and session.applied_code is None
    assert "different languages" in capsys.readouterr().out
    assert all((session.repo / name).read_bytes() == text.encode() for name, text in FILES.items())
    session.execute("/copy")
    assert copies == [answer]


def test_a_qualified_method_survives_an_unrelated_local_edit(tmp_path, monkeypatch, copies):
    owner = "class Loja {\n  taxa = 1;\n}\n"
    second = "class Caixa {\n}\n"
    code = "class Loja {\n  dobro(n: number) { return n * 2; }\n}\n"
    made = mixed(tmp_path, monkeypatch, f"```ts\n{code}```", {**FILES, PRICE: owner + second})
    session = made.session
    target = session.repo / PRICE
    before = owner.replace("= 1", "= 5")
    target.write_bytes(before.encode())
    with i18n.using("pt"):
        session.execute("insira isso")
    assert target.read_bytes() == before.replace("}\n", "\n  dobro(n: number) { return n * 2; }\n}\n").encode()
    session.execute("undo")
    assert target.read_bytes() == before.encode() and len(made.typed) == len(made.sent) == 1


def test_compaction_and_cancelled_question_keep_the_complete_second_block(tmp_path, monkeypatch, copies):
    reply = ("\n".join(["Para comparação e revisão do cálculo."] * 15) + "\n"
             "```python\ndef outro():\n    return 3\n```\n"
             f"Em `{PRICE}#L1`\n{BLOCK}\n" + "\n".join(["Fim do exemplo."] * 12))
    made = mixed(tmp_path, monkeypatch, reply)
    session = made.session
    assert HELPER not in "".join(session.chat.excerpts)
    with monkeypatch.context() as patch:
        patch.setattr(terminal, "_confirm_send", lambda: False)
        with pytest.raises(Cancelled):
            session.execute(f"/ask Explique {FEE}")
    session.execute("/copy 2")
    assert copies == [HELPER]
    session.execute("apply code 2")
    assert (session.repo / PRICE).read_bytes() == (FILES[PRICE] + "\n" + HELPER).encode()
    assert (session.repo / FEE).read_bytes() == FILES[FEE].encode()
    session.execute("undo")
    assert len(made.typed) == len(made.sent) == 1
    assert all((session.repo / name).read_bytes() == text.encode() for name, text in FILES.items())


def test_a_new_answer_without_sources_does_not_inherit_a_previous_destination(tmp_path, monkeypatch, copies):
    made = Console(tmp_path, monkeypatch, FILES, [BLOCK, BLOCK.replace("* 2", "* 4")])
    session = made.session
    session.execute(f"/ask Compare {PRICE} e calc.py")
    session.execute("/contexto off")
    session.execute("/ask Mostre o cálculo atualizado.")
    assert not session.chat.context and apply_answer.plan(session) is None
    session.execute("/copy 1")
    assert copies == [HELPER.replace("* 2", "* 4")]
    session.execute(f"apply code 1 to {FEE}")
    assert (session.repo / FEE).read_bytes() == (FILES[FEE] + "\n" + copies[0]).encode()
    assert (session.repo / PRICE).read_bytes() == FILES[PRICE].encode()
    session.execute("desfaça")
    assert len(made.typed) == 1 and len(made.sent) == 2
    assert all((session.repo / name).read_bytes() == text.encode() for name, text in FILES.items())
