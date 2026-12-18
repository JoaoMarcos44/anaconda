"""Local multi-turn regressions with committed sources and an in-memory transport."""
import json
import sys
from unittest.mock import Mock

import pytest

from anaconda_harness.conversation import ChatSettings, Conversation, GitScope, Prompt
from anaconda_harness.experiment_data import fixture_repository


@pytest.fixture
def session(tmp_path, monkeypatch):
    source = ("def total_pedido():\n    return 17\n\n"
              "def saldo_conta():\n    return 23\n" + "# linha alheia\n" * 300)
    return _session(tmp_path, monkeypatch, {"src/a.py": source, "src/b.py": "x = 1\n"})


def _session(tmp_path, monkeypatch, files):
    repo = tmp_path / "repo"
    fixture_repository(repo, files, "session")
    sent = []

    def submit(prompt, settings, **kwargs):
        sent.append(prompt.text)
        return "Resposta local.", None, {}

    monkeypatch.setattr(Prompt, "submit", submit)
    chat, scope, confirm = Conversation(), GitScope(repo, "src", tmp_path / "profile"), Mock(return_value=True)

    def ask(question, **settings):
        result = chat.ask(question, ChatSettings(**settings), scope, confirm=confirm)
        assert result["prompt_bytes"] == len(sent[-1].encode())
        return result

    return chat, ask, confirm, sent


@pytest.mark.parametrize("first, second", [
    ("Erro em src/a.py:2", "Erro em src/a.py:5"),
    ('File "src/a.py", line 2', 'File "src/a.py", line 5'),
    (r'File "src\a.py", line 2', r'File "src\a.py", line 5'),
    (r"Erro em src\a.py:2:4", r"Erro em src\a.py:5:4"),
    ("Confira total_pedido agora", "Confira saldo_conta agora"),
    ("Confira total_pedido() em src/a.py", "Confira saldo_conta agora"),
])
def test_switching_evidence_requires_new_consent(session, first, second):
    chat, ask, confirm, sent = session
    ask(first)
    assert "return 17" in sent[-1] and "return 23" not in sent[-1]
    ask(second)
    assert "return 23" in sent[-1] and "return 17" not in sent[-1]
    assert confirm.call_count == chat.builds == 2
    assert len(chat.history) == 1 and chat.last_history_window == (0, 0)
    ask(second)
    ask("E agora?")
    assert confirm.call_count == 2 and chat.hits == 2
    assert len(chat.history) == 3 and "return 23" in sent[-1]


def test_implicit_target_replaces_broad_selection_but_unknown_word_does_not(session):
    chat, ask, confirm, sent = session
    broad = ask("Explique o projeto")
    focused = ask("Confira saldo_conta agora")
    assert focused["selected"] == ["src/a.py"]
    assert focused["prompt_bytes"] < broad["prompt_bytes"]
    assert "linha alheia" not in sent[-1]
    ask("E se campo_ausente for nulo?")
    assert confirm.call_count == 2 and chat.hits == 1
    assert "Confira saldo_conta agora" in sent[-1]


def test_literal_file_after_trace_is_not_the_trace_excerpt(session):
    chat, ask, confirm, sent = session
    ask("Erro em src/a.py:2")
    ask("Veja src/a.py")
    assert "return 17" in sent[-1] and "return 23" in sent[-1]
    assert confirm.call_count == 2


def test_changed_line_with_same_evidence_keeps_history_and_consent(session, monkeypatch):
    chat, ask, confirm, sent = session
    ask("Erro em src/a.py:1")
    ask("E agora?")
    ask("Erro em src/a.py:2")
    assert chat.builds == confirm.call_count == 1
    assert len(chat.history) == 3 and "Erro em src/a.py:1" in sent[-1]
    rebuild = Mock(side_effect=AssertionError("unchanged frame should reuse the selection"))
    monkeypatch.setattr("anaconda_harness.conversation._build_context", rebuild)
    ask("E depois?")
    ask("Ainda em src/a.py:2")
    assert chat.last_history_window == (4, 4)


@pytest.mark.parametrize("alias", [
    "Erro em a.py:2", 'File "/checkout/src/a.py", line 2',
    r'File ".\src\a.py", line 2', r'Erro em "src\a.py:2:4"',
])
def test_equivalent_trace_paths_preserve_history_and_consent(session, alias):
    chat, ask, confirm, sent = session
    ask("Erro em src/a.py:2")
    approved = chat.context
    ask("E agora?")
    ask(alias)
    assert chat.context is approved and chat.last_history_window == (2, 2)
    assert "Erro em src/a.py:2" in sent[-1]
    assert confirm.call_count == chat.builds == 1

    confirm.return_value = False
    with pytest.raises(ValueError, match="Cancelado"):
        ask("Erro em src/a.py:5")
    assert "return 23" in confirm.call_args.args[0].text
    assert len(sent) == 3 and not chat.approved and not chat.history


@pytest.mark.parametrize("prefix", ["Erro em a.py:", "total() em a.py:", r'File "src\a.py", line '])
def test_invalid_frame_cannot_keep_approval_for_the_previous_path(session, prefix):
    limit = sys.get_int_max_str_digits()
    if not limit or limit + 1 + len(prefix) > ChatSettings().budget:
        pytest.skip("Python accepts every line number that fits in the question budget")
    chat, ask, confirm, sent = session
    ask("Erro em src/a.py:2")
    with pytest.raises(ValueError, match="Referência de linha inválida"):
        ask(prefix + "9" * (limit + 1))
    assert chat.context is None and not chat.approved and not chat.history
    confirm.return_value = False
    with pytest.raises(ValueError, match="Cancelado"):
        ask("E agora?")
    assert len(sent) == 1 and confirm.call_count == 2


def test_ambiguous_trace_basename_does_not_reuse_consent(tmp_path, monkeypatch):
    source = "def total():\n    return 17\n" + "# filler\n" * 100
    files = {"src/a.py": source, "src/sub/a.py": source}
    chat, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    ask("Erro em src/a.py:2")
    confirm.return_value = False
    with pytest.raises(ValueError, match="Cancelado"):
        ask("Erro em a.py:2")
    assert set(confirm.call_args.args[0].paths) == set(files)
    assert len(sent) == 1 and not chat.approved and not chat.history


@pytest.mark.parametrize("second", ["Veja src/a.py", "Erro em src/a.py:300", "Erro em a.py:300"])
def test_failed_trace_switch_invalidates_old_selection(session, second):
    chat, ask, confirm, sent = session
    first = ask("Erro em src/a.py:2", budget=3600)
    assert "return 17" in sent[-1]
    with pytest.raises(ValueError, match="excede o orçamento"):
        ask(second, budget=3600)
    assert len(sent) == confirm.call_count == 1
    assert chat.context is None and not chat.approved and not chat.history
    assert chat.last_prompt_bytes == first["prompt_bytes"]

    # Only the small file fits the general selection. Declining it must block delivery.
    confirm.return_value = False
    with pytest.raises(ValueError, match="Cancelado"):
        ask("E agora?", budget=3600)
    assert confirm.call_count == 2 and confirm.call_args.args[0].paths == ("src/b.py",)
    assert len(sent) == 1


def test_trace_after_literal_file_narrows_sources(session):
    chat, ask, confirm, sent = session
    ask("Veja src/a.py")
    ask("Erro em src/a.py:5")
    assert "return 23" in sent[-1] and "return 17" not in sent[-1]
    assert chat.builds == confirm.call_count == 2


def test_windows_literal_with_line_number_still_means_the_whole_file(session):
    _, ask, confirm, sent = session
    ask(r'File "src\a.py", line 5')
    assert "return 23" in sent[-1] and "return 17" not in sent[-1]
    ask(r"Veja src\a.py:5")
    assert "return 17" in sent[-1] and "return 23" in sent[-1]
    assert confirm.call_count == 2


@pytest.mark.parametrize("second", ["Erro em src/a.py:5", "Confira saldo_conta agora"])
def test_declining_new_selection_does_not_send_or_reuse_approval(session, second):
    chat, ask, confirm, sent = session
    ask("Erro em src/a.py:2")
    confirm.return_value = False
    with pytest.raises(ValueError, match="Cancelado"):
        ask(second)
    assert len(sent) == 1 and not chat.approved and not chat.history
    assert "return 23" in confirm.call_args.args[0].text
    confirm.return_value = True
    ask(second)
    assert confirm.call_count == 3 and len(sent) == 2
    assert "return 17" not in sent[-1]


def test_unresolved_follow_up_keeps_explicit_selection(session, monkeypatch):
    chat, ask, confirm, sent = session
    ask("Confira total_pedido() em src/a.py")
    ask("E se campo_ausente for nulo?")
    rebuild = Mock(side_effect=AssertionError("repeating the target alone should reuse the selection"))
    monkeypatch.setattr("anaconda_harness.conversation._build_context", rebuild)
    ask("E total_pedido()?")
    assert chat.builds == confirm.call_count == 1
    assert "return 17" in sent[-1] and "return 23" not in sent[-1]
    assert len(chat.history) == 3


@pytest.mark.parametrize("same_file", [False, True])
@pytest.mark.parametrize("path", ["", " em src/a.py"])
def test_unknown_name_keeps_approved_caller_for_repeated_target(tmp_path, monkeypatch, same_file, path):
    files = {"src/a.py": "def total(): return 17\n" + "# unrelated\n" * 100}
    callers = "def emitir_nota(): return total() + 2\ndef fechar_caixa(): return total() + 3\n"
    if same_file:
        files["src/a.py"] += callers
    else:
        files["src/b.py"] = "from .a import total\n" + callers
    chat, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    first = "Confira total() em src/a.py para emitir_nota"
    ask(first)
    approved = chat.context
    ask(f"E total(){path} se campo_ausente for nulo?")
    assert chat.context is approved and confirm.call_count == 1
    assert first in sent[-1] and "total() + 2" in sent[-1]
    assert chat.last_history_window == (1, 1)

    ask(f"E total(){path} para fechar_caixa?")
    assert confirm.call_count == 2 and len(chat.history) == 1
    assert "total() + 3" in sent[-1] and "total() + 2" not in sent[-1]


def test_unknown_name_cannot_keep_a_caller_beyond_the_prompt_budget(tmp_path, monkeypatch):
    files = {
        "src/a.py": "def total(): return 17\n",
        "src/b.py": "from .a import total\ndef emitir_nota(): return total() + 2\n",
    }
    chat, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    first = "Confira total() em src/a.py para emitir_nota"
    result = ask(first, budget=2400)
    assert result["selected"] == ["src/a.py", "src/b.py"]
    question = "E total() se campo_ausente for nulo? "
    # Leave one byte less than the approved selection requires.
    padding = 2400 - result["prompt_bytes"] + len(first.encode()) - len(question.encode()) + 1
    assert ask(question + "x" * padding, budget=2400)["selected"] == ["src/a.py"]
    assert confirm.call_count == 2 and len(chat.history) == 1
    assert "emitir_nota" not in sent[-1]


@pytest.mark.parametrize("slack", [-1, 0, 1])
def test_general_question_reserves_serialized_bytes_before_selecting_files(tmp_path, monkeypatch, slack):
    repo = tmp_path / "repo"
    files = {"src/a.py": "x = 1\n", "src/b.py": "y = 2\n"}
    fixture_repository(repo, files, "budget")
    question = 'Explique a "ação" 🌱\n' * 20
    message = json.dumps({"role": "user", "content": question}, ensure_ascii=False, separators=(",", ":"))
    sources = 'Fontes Git em JSON\n{"src/a.py":"x = 1\\n"}'
    expected = "\n".join([ChatSettings().instructions, sources, message])
    settings = ChatSettings(budget=len(expected.encode()) + slack)
    chat, scope = Conversation(), GitScope(repo, "src", tmp_path / "profile")
    confirm = Mock(return_value=True)
    sent = []

    def submit(prompt, settings, **kwargs):
        sent.append(prompt.text)
        return "OK", None, {}

    monkeypatch.setattr(Prompt, "submit", submit)

    if slack < 0:
        with pytest.raises(ValueError, match="orcamento|orçamento"):
            chat.ask(question, settings, scope, confirm=confirm)
        assert not sent and not chat.history and not chat.approved and chat.context is None
        confirm.assert_not_called()
        return

    result = chat.ask(question, settings, scope, confirm=confirm)
    assert result["selected"] == ["src/a.py"]
    assert result["prompt_bytes"] == len(expected.encode())
    assert sent == [expected]
    confirm.assert_called_once_with(chat.context)
    assert chat.context.text == sources


def test_long_follow_up_can_reuse_a_subset_of_approved_whole_files(tmp_path, monkeypatch):
    files = {"src/a.py": "x = 1\n", "src/b.py": "# comentário\n" * 13}
    chat, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    question = 'E se a "ação" 🌱 se repetir?\n' * 20
    sources = 'Fontes Git em JSON\n{"src/a.py":"x = 1\\n"}'
    message = json.dumps({"role": "user", "content": question}, ensure_ascii=False, separators=(",", ":"))
    expected = "\n".join([ChatSettings().instructions, sources, message])
    budget = len(expected.encode("utf-8"))

    assert ask("Explique o projeto", budget=budget)["selected"] == ["src/a.py", "src/b.py"]
    assert ask(question, budget=budget)["selected"] == ["src/a.py"]
    assert sent[-1] == expected and chat.last_history_window == (0, 1)
    assert ask("E agora?", budget=budget)["selected"] == ["src/a.py", "src/b.py"]
    assert confirm.call_count == chat.builds == 1 and chat.hits == 2


@pytest.mark.parametrize("repeat_path", [True, False])
def test_repeated_target_refreshes_named_callers(tmp_path, monkeypatch, repeat_path):
    files = {
        "src/a.py": "def total():\n    return 17\n" + "# unrelated\n" * 100,
        "src/other.py": "def total():\n    return 99\n",
        "src/b.py": "from .a import total\n\ndef emitir_nota():\n    return total() + 2\n",
        "src/c.py": "from .a import total\n\ndef fechar_caixa():\n    return total() + 3\n",
    }
    chat, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    assert ask("Confira total() em src/a.py")["selected"] == ["src/a.py"]
    target = "total() em src/a.py" if repeat_path else "total()"
    assert ask(f"Explique {target} para emitir_nota")["selected"] == ["src/a.py", "src/b.py"]
    assert "total() + 2" in sent[-1] and "return 99" not in sent[-1]
    assert ask(f"Explique {target} para fechar_caixa")["selected"] == ["src/a.py", "src/c.py"]
    assert "total() + 3" in sent[-1] and "emitir_nota" not in sent[-1]
    assert "return 17" in sent[-1] and "return 99" not in sent[-1]
    assert chat.builds == confirm.call_count == 3 and len(chat.history) == 1
    ask(f"E {target} para fechar_caixa?")
    ask("E agora?")
    assert chat.hits == 2 and confirm.call_count == 3 and len(chat.history) == 3

    confirm.return_value = False
    with pytest.raises(ValueError, match="Cancelado"):
        ask(f"E {target} para emitir_nota?")
    assert confirm.call_args.args[0].paths == ("src/a.py", "src/b.py")
    assert len(sent) == 5 and not chat.approved

    confirm.return_value = True
    assert ask("E total() em src/a.py se campo_ausente for nulo?")["selected"] == ["src/a.py"]
    assert confirm.call_count == 5 and "emitir_nota" not in sent[-1]


@pytest.mark.parametrize("caller", [
    "def total(): return 99\ndef emitir_nota(): return total() + 2\n",
    "def emitir_nota(): return total() + 2\nclass total: pass\n",
    "total = lambda: 99\ndef emitir_nota(): return total() + 2\n",
    "if ativo:\n    total = outro\ndef emitir_nota(): return total()\n",
    "from .other import total\ndef emitir_nota():\n    return total()\n",
    "def emitir_nota():\n    from .other import total\n    return total()\n",
    "def emitir_nota():\n    return [total() for total in itens]\n",
    "from other import total\ndef emitir_nota():\n    return total()\n",
    "def emitir_nota(total):\n    return total()\n",
    "def emitir_nota():\n    return 'total()'\n",
    "def emitir_nota():\n    return 3  # total()\n",
    "def emitir_nota():\n    def interno():\n        return total()\n    return interno\n",
])
def test_python_named_caller_excludes_unrelated_calls(tmp_path, monkeypatch, caller):
    files = {
        "src/a.py": "def total():\n    return 17\n",
        "src/other.py": "def total():\n    return 99\n",
        "src/b.py": caller,
    }
    chat, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    ask("Confira total() em src/a.py")
    result = ask("E total() para emitir_nota?")
    assert result["selected"] == ["src/a.py"]
    assert "def emitir_nota" not in sent[-1]
    assert confirm.call_count == chat.builds == 1 and len(chat.history) == 2


@pytest.mark.parametrize("caller, lines", [
    ("def total(): return 99\ndef emitir_nota():\n    from .a import total\n    return total() + 2\n", (2, 4)),
    ("from .a import total\ndef emitir_nota(): return total() + 2\n", (2,)),
    ("from a import total\ndef emitir_nota(): return total() + 2\n", (2,)),
    ("def emitir_nota():\n    from .a import total\n    return total() + 2\n", (1, 3)),
])
def test_python_caller_requires_confirmation(tmp_path, monkeypatch, caller, lines):
    files = {
        "src/a.py": "def total():\n    return 17\n",
        "src/b.py": caller,
    }
    chat, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    ask("Confira total() em src/a.py")
    result = ask("E total() para emitir_nota?")
    assert result["selected"] == ["src/a.py", "src/b.py"]
    assert "return total() + 2" in sent[-1]
    assert dict(chat.context.lines_by_path)["src/b.py"] == lines
    assert confirm.call_count == 2 and len(chat.history) == 1


@pytest.mark.parametrize("caller, rows", [
    ("from .a import total as somar\ndef emitir_nota(): return somar()", (1, 2)),
    ("def emitir_nota():\n    from .a import total as somar\n    return somar()", (1, 2, 3)),
    ("def emitir_nota():\n    from .a import (\n        total,\n        total as\n"
     "        somar,\n    )\n    return somar()", (1, 2, 4, 5, 6, 7)),
    ("def emitir_nota(): return somar()\nfrom .a import total as somar", (1, 2)),
    ("def emitir_nota():\n    return somar()\n    from .a import total as somar", ()),
    ("def emitir_nota(): somar(); from .a import total as somar", ()),
    ("from . import a as calc\ndef emitir_nota(): return calc.total()", (1, 2)),
    ("import src.a as calc\ndef emitir_nota(): return calc.total()", (1, 2)),
    ("from . import other as calc\ndef emitir_nota(): return calc.total()", ()),
    ("import src.other as calc\ndef emitir_nota(): return calc.total()", ()),
    ("from .other import total as somar\ndef emitir_nota(): return somar()", ()),
    ("from .a import total as somar\ndef emitir_nota(somar): return somar()", ()),
    ("from .a import total as somar\nsomar = outra\ndef emitir_nota(): return somar()", ()),
    ("from . import a as calc\ndef emitir_nota(calc): return calc.total()", ()),
])
def test_python_caller_aliases_follow_the_approved_target(tmp_path, monkeypatch, caller, rows):
    files = {
        "src/a.py": "def total(): return 17\n",
        "src/other.py": "def total(): return 99\n",
        "src/b.py": caller + "\n",
    }
    chat, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    ask("Confira total() em src/a.py")
    result = ask("E total() para emitir_nota?")
    if rows:
        assert result["selected"] == ["src/a.py", "src/b.py"]
        assert dict(confirm.call_args.args[0].lines_by_path)["src/b.py"] == rows
        assert next(line for line in caller.splitlines() if "import" in line) in sent[-1]
        assert "def emitir_nota" in sent[-1]
        assert confirm.call_count == 2 and len(chat.history) == 1
    else:
        assert result["selected"] == ["src/a.py"]
        assert "def emitir_nota" not in sent[-1]
        assert confirm.call_count == 1 and len(chat.history) == 2


@pytest.mark.parametrize("module_function, target, caller, unrelated, expected", [
    (True, "total()", "fechar_caixa", "emitir_nota", "calc.total()"),
    (True, "método `Conta.total`", "emitir_nota", "fechar_caixa", "Caixa.total()"),
    (False, "total()", "emitir_nota", "fechar_caixa", "Caixa.total()"),
])
def test_python_caller_distinguishes_module_function_from_method(
    tmp_path, monkeypatch, module_function, target, caller, unrelated, expected
):
    files = {
        "src/a.py": (("def total(): return 17\n" if module_function else "")
                     + "class Conta:\n    @staticmethod\n    def total(): return 99\n" + "# filler\n" * 100),
        "src/b.py": ("from . import a as calc\nfrom .a import Conta as Caixa\n"
                     "def emitir_nota(): return Caixa.total()\n"
                     "def fechar_caixa(): return calc.total()\n"),
    }
    chat, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    question = f"Confira {target} em src/a.py"
    ask(question)
    assert ask(f"{question} para {unrelated}")["selected"] == ["src/a.py"]
    assert confirm.call_count == 1 and len(chat.history) == 2
    assert ask(f"{question} para {caller}")["selected"] == ["src/a.py", "src/b.py"]
    assert f"return {expected}" in sent[-1] and unrelated not in sent[-1]
    assert confirm.call_count == 2 and len(chat.history) == 1


@pytest.mark.parametrize("target, call", [
    ("total()", "Caixa.total()"),
    ("método `Conta.total`", "total()"),
])
def test_python_method_needs_an_unambiguous_owner_and_receiver(tmp_path, monkeypatch, target, call):
    files = {
        "src/a.py": ("class Conta:\n    @staticmethod\n    def total(): return 17\n"
                     "class Outra:\n    @staticmethod\n    def total(): return 99\n"),
        "src/b.py": f"from .a import Conta as Caixa\ndef emitir_nota(): return {call}\n",
    }
    _, ask, _, _ = _session(tmp_path, monkeypatch, files)
    assert ask(f"Confira {target} em src/a.py para emitir_nota")["selected"] == ["src/a.py"]


@pytest.mark.parametrize("target", ["total()", "método `Conta.total`"])
def test_homonymous_calls_check_the_local_class_before_sending_rows(tmp_path, monkeypatch, target):
    files = {
        "src/a.py": ("def total(): return 17\n"
                     "class Conta:\n    def total(self): return 99\n"
                     "    def conferir_saldo(self): return self.total()\n"
                     "class Outra:\n    def total(self): return 55\n"
                     "    def checar_valor(self): return self.total()\n" + "# filler\n" * 100),
        "src/b.py": "def emitir_nota(obj): return obj.total()\n",
    }
    chat, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    question = f"Confira {target} em src/a.py"
    ask(question)
    approved = chat.context
    for caller in ("emitir_nota", "checar_valor"):
        ask(f"{question} para {caller}")
        assert chat.context is approved and confirm.call_count == 1
    ask(f"{question} para conferir_saldo")
    method = target != "total()"
    assert ("def conferir_saldo" in sent[-1]) == method
    assert confirm.call_count == (2 if method else 1)


@pytest.mark.parametrize("method, valid", [
    ("def conferir_saldo(conta, /): return conta.total()", True),
    ("def conferir_saldo(calculo): return calculo.total()", True),
    ("@classmethod\n    def conferir_saldo(tipo): return tipo.total()", True),
    ("def conferir_saldo(self): return [self for self in self.total()]", True),
    ("def conferir_saldo(self, itens): return [self.total() for self in itens]", False),
    ("def conferir_saldo(self):\n        self = Outra()\n        return self.total()", False),
    ("def conferir_saldo(conta, self): return self.total()", False),
    ("@staticmethod\n    def conferir_saldo(self): return self.total()", False),
])
def test_homonymous_method_must_use_the_original_receiver(tmp_path, monkeypatch, method, valid):
    files = {
        "src/a.py": ("from . import calculo\nclass Conta:\n    @classmethod\n    def total(cls): return [17]\n"
                     f"    {method}\n"
                     "class Outra:\n    def total(self): return [99]\n" + "# filler\n" * 100),
        "src/calculo.py": "def total(): return [23]\n",
    }
    chat, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    question = "Confira método `Conta.total` em src/a.py"
    ask(question)
    ask(f"{question} para conferir_saldo")
    assert ("def conferir_saldo" in sent[-1]) == valid
    assert "return [23]" not in sent[-1]
    assert confirm.call_count == (2 if valid else 1)
    assert len(chat.history) == (1 if valid else 2)


@pytest.mark.parametrize("owner", ["Conta", "Outra"])
@pytest.mark.parametrize("receiver", ["Caixa", "Caixa()"])
def test_python_caller_uses_imported_class_method(tmp_path, monkeypatch, owner, receiver):
    files = {
        "src/a.py": ("class Conta:\n    @staticmethod\n    def total():\n        return 17\n"
                     "class Outra:\n    @staticmethod\n    def total():\n        return 99\n"),
        "src/b.py": f"from .a import {owner} as Caixa\ndef emitir_nota(): return {receiver}.total()\n",
    }
    chat, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    result = ask("Confira método `Conta.total` em src/a.py para emitir_nota")
    assert result["selected"] == (["src/a.py", "src/b.py"] if owner == "Conta" else ["src/a.py"])
    assert (f"{receiver}.total()" in sent[-1]) == (owner == "Conta")
    assert confirm.call_count == 1


@pytest.mark.parametrize("caller, expected", [
    ("from . import a as calc\ndef emitir_nota(): return calc.Conta.total()", True),
    ("from . import a as total\ndef emitir_nota(): return total.Conta.total()", True),
    ("def emitir_nota():\n    import src.a as calc\n    return calc.Conta().total()", True),
    ("from . import a as calc\ndef emitir_nota(): return calc.Outra.total()", False),
    ("from . import other as calc\ndef emitir_nota(): return calc.Conta().total()", False),
    ("from . import a as calc\ndef emitir_nota(calc): return calc.Conta.total()", False),
])
@pytest.mark.parametrize("homonym", [True, False])
def test_method_through_imported_module_checks_class_and_path(tmp_path, monkeypatch, caller, expected, homonym):
    other = "    @staticmethod\n    def total(): return 99\n" if homonym else "    total = staticmethod(lambda: 99)\n"
    files = {
        "src/a.py": "class Conta:\n    @staticmethod\n    def total(): return 17\nclass Outra:\n" + other,
        "src/other.py": "class Conta:\n" + other,
        "src/b.py": caller + "\n",
    }
    chat, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    question = "Confira método `Conta.total` em src/a.py"
    ask(question)
    approved = chat.context
    result = ask(f"{question} para emitir_nota")
    if expected:
        assert result["selected"] == ["src/a.py", "src/b.py"]
        assert all(line in sent[-1] for line in caller.splitlines())
        assert confirm.call_count == 2 and len(chat.history) == 1
    else:
        assert chat.context is approved and "emitir_nota" not in chat.context.text
        assert confirm.call_count == 1 and len(chat.history) == 2


@pytest.mark.parametrize("name", ["total_pedido", "totalPedido"])
@pytest.mark.parametrize("repeat_path", [True, False])
def test_explicit_path_disambiguates_target_when_looking_up_callers(tmp_path, monkeypatch, name, repeat_path):
    files = {
        "src/a.py": f"def {name}(): return 17\n",
        "src/other.py": f"def {name}(): return 99\n",
        "src/b.py": f"from .a import {name}\ndef emitir_nota(): return {name}() + 2\n",
    }
    chat, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    ask(f"Confira {name}() em src/a.py")
    path = " em src/a.py" if repeat_path else ""
    question = f"Explique {name}(){path} para emitir_nota"
    assert ask(question)["selected"] == ["src/a.py", "src/b.py"]
    assert f"return {name}() + 2" in sent[-1] and "return 99" not in sent[-1]
    assert confirm.call_count == 2 and len(chat.history) == 1
    ask(question)
    assert confirm.call_count == 2 and chat.hits == 1


def test_explicit_target_alone_does_not_scan_for_callers(session, monkeypatch):
    _, ask, _, _ = session
    scan = Mock(side_effect=AssertionError("no additional symbol was named"))
    monkeypatch.setattr("anaconda_harness.context_callers._read_all", scan)
    assert ask("Confira total_pedido() em src/a.py")["selected"] == ["src/a.py"]
    scan.assert_not_called()


@pytest.mark.parametrize("caller", [
    "def emitir_nota(): return total_pedido()\n",
    "def emitir_nota(obj): return obj.total_pedido()\n",
    "from .other import total_pedido\ndef emitir_nota(): return total_pedido()\n",
])
def test_homonymous_targets_need_evidence_linking_the_caller(tmp_path, monkeypatch, caller):
    files = {
        "src/a.py": "def total_pedido(): return 17\n",
        "src/other.py": "def total_pedido(): return 99\n",
        "src/b.py": caller,
    }
    chat, ask, confirm, _ = _session(tmp_path, monkeypatch, files)
    ask("Confira total_pedido() em src/a.py")
    assert ask("E total_pedido() para emitir_nota?")["selected"] == ["src/a.py"]
    assert confirm.call_count == 1 and len(chat.history) == 2


def test_python_named_caller_accepts_utf8_bom(tmp_path, monkeypatch):
    files = {
        "src/a.py": "\ufeffdef total_pedido(): return 17\n",
        "src/b.py": "\ufefffrom .a import total_pedido as somar\ndef emitir_nota(): return somar()\n",
    }
    _, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    assert ask("Confira total_pedido() em src/a.py para emitir_nota")["selected"] == ["src/a.py", "src/b.py"]
    assert "return somar()" in sent[-1]
    assert dict(confirm.call_args.args[0].lines_by_path)["src/b.py"] == (1, 2)


@pytest.mark.parametrize("call, proven", [
    ("total()", False), ("outra.total()", False), ("Caixa.total()", True), ("calc.Conta.total()", True),
])
def test_named_caller_of_class_method_requires_the_right_receiver(tmp_path, monkeypatch, call, proven):
    files = {
        "src/a.py": "class Conta:\n    @staticmethod\n    def total(): return 17\n",
        "src/b.py": "from .a import Conta as Caixa\nfrom . import a as calc\ndef emitir_nota(outra): return " + call + "\n",
    }
    _, ask, _, sent = _session(tmp_path, monkeypatch, files)
    result = ask("Confira método `Conta.total` em src/a.py para emitir_nota")
    assert result["selected"] == (["src/a.py", "src/b.py"] if proven else ["src/a.py"])
    assert ("def emitir_nota" in sent[-1]) == proven


@pytest.mark.parametrize("caller", [
    "from .a import total_pedido as somar\ndef emitir_nota(): return somar()\n",
    "from . import a as calc\ndef emitir_nota(): return calc.total_pedido()\n",
])
def test_python_named_caller_excludes_rebound_target(tmp_path, monkeypatch, caller):
    files = {
        "src/a.py": "def total_pedido(): return 17\n\ntotal_pedido = outra_funcao\n",
        "src/b.py": caller,
    }
    _, ask, _, sent = _session(tmp_path, monkeypatch, files)
    assert ask("Confira total_pedido() em src/a.py para emitir_nota")["selected"] == ["src/a.py"]
    assert "def emitir_nota" not in sent[-1]


@pytest.mark.parametrize("repeat_path", [True, False])
def test_python_caller_can_have_the_same_method_name_as_the_target(tmp_path, monkeypatch, repeat_path):
    files = {
        "src/a.py": "class Conta:\n    @staticmethod\n    def total(): return 17\n",
        "src/b.py": "from .a import Conta as Origem\nclass Caixa:\n    def total(self): return Origem.total() + 2\n",
    }
    _, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    assert ask("Confira método `Conta.total` em src/a.py")["selected"] == ["src/a.py"]
    reference = " em src/a.py" if repeat_path else ""
    result = ask(f"Explique método `Conta.total`{reference} para Caixa.total")
    assert result["selected"] == ["src/a.py", "src/b.py"]
    assert "return Origem.total() + 2" in sent[-1]
    assert confirm.call_count == 2


@pytest.mark.parametrize("target, statement, start, end", [
    ("total()", "from .a import total", "total(", ")"),
    ("método `Conta.total`", "from .a import Conta as Caixa", "Caixa(", ").total()"),
    ("método `Conta.total`", "from .a import Conta as Caixa", "Caixa(", ").total(\n"
     "        taxa=1,\n        dia=2,\n        mes=3,\n        ano=2026,\n        ajuste=4,\n    )"),
])
def test_long_python_call_keeps_the_callee_and_tail_within_six_rows(
    tmp_path, monkeypatch, target, statement, start, end
):
    options = "".join(f"        opcao_{i}={i},\n" for i in range(1, 8))
    files = {
        "src/a.py": ("def total(**options): return options['valor']\n"
                     "class Conta:\n    def __init__(self, **options): self.options = options\n"
                     "    def total(self, **kwargs): return self.options['valor']\n" + "# filler\n" * 100),
        "src/b.py": (f"{statement}\n\ndef emitir_nota():\n    return {start}\n"
                     f"{options}        valor=42,\n    {end}\n"),
    }
    chat, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    question = f"Confira {target} em src/a.py"
    ask(question, budget=2400)
    ask(f"{question} para emitir_nota", budget=2400)
    rows = dict(confirm.call_args.args[0].lines_by_path)["src/b.py"]
    assert len([n for n in rows if n >= 4]) <= 6
    assert f"return {start}" in sent[-1] and "opcao_5" not in sent[-1]
    assert ("ajuste=4" if "ajuste" in end else "valor=42") in sent[-1]
    if start == "Caixa(":
        assert ").total(" in sent[-1] and statement in sent[-1]
    assert confirm.call_count == 2 and len(chat.history) == 1


@pytest.mark.parametrize("last", ["2", "'á'", "'\u200b'"])
def test_long_call_fits_the_original_numbered_window(tmp_path, monkeypatch, last):
    question = "Confira total() em src/a.py para emitir_nota"
    prefix = "from .a import total\n\ndef emitir_nota():\n    return total(\n" + "        1,\n" * 4
    # The closing ')' costs the same as the comma on line 9 of the longer call.
    files = {"src/a.py": "def total(*items): return len(items)\n", "src/b.py": prefix + "        1)\n"}
    short = tmp_path / "short"
    short.mkdir()
    _, ask, _, _ = _session(short, monkeypatch, files)
    baseline = ask(question)
    assert baseline["selected"] == ["src/a.py", "src/b.py"]

    files["src/b.py"] = prefix + "        1,\n" * 3 + f"        {last},\n    )\n"
    _, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    result = ask(question, budget=baseline["prompt_bytes"])
    assert result["selected"] == baseline["selected"]
    assert result["prompt_bytes"] <= baseline["prompt_bytes"]
    rows = dict(confirm.call_args.args[0].lines_by_path)["src/b.py"]
    assert {4, 12, 13} <= set(rows)
    assert "return total(" in sent[-1] and "13|    )" in sent[-1]


def test_long_last_argument_does_not_displace_the_caller(tmp_path, monkeypatch):
    literal = "á" * 400
    files = {
        "src/a.py": "def total(*args): return len(args)\n",
        "src/b.py": ("from .a import total\ndef emitir_nota():\n    return total(\n"
                     + "        1,\n" * 7 + f"        '{literal}',\n    )\n"),
    }
    _, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    result = ask("Confira total() em src/a.py para emitir_nota", budget=2400)
    assert result["selected"] == ["src/a.py", "src/b.py"]
    assert "return total(" in sent[-1] and literal not in sent[-1]
    assert 12 in dict(confirm.call_args.args[0].lines_by_path)["src/b.py"]


@pytest.mark.parametrize("budget", [2400, 16000])
def test_caller_import_keeps_only_the_used_alias_across_turns(tmp_path, monkeypatch, budget):
    names = [f"codigo_auxiliar_{i:03}" for i in range(100)]
    files = {
        "src/a.py": "def total(): return 17\n" + "".join(f"{name} = 0\n" for name in names),
        "src/b.py": ("from .a import (\n" + "".join(f"    {name},\n" for name in names)
                     + "    total as somar,\n    total as calcular,\n)\n\n"
                       "def emitir_nota():\n    return somar() + 2\n\n"
                       "def fechar_caixa():\n    return calcular() + 9\n"),
    }
    chat, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    ask("Confira total() em src/a.py", budget=budget)
    for caller, alias, rows in [
        ("emitir_nota", "somar", (1, 102, 104, 106, 107)),
        ("fechar_caixa", "calcular", (1, 103, 104, 109, 110)),
    ]:
        result = ask(f"E total() para {caller}?", budget=budget)
        assert result["selected"] == ["src/a.py", "src/b.py"]
        assert dict(confirm.call_args.args[0].lines_by_path)["src/b.py"] == rows
        assert f"total as {alias}" in sent[-1] and f"return {alias}()" in sent[-1]
        assert "codigo_auxiliar" not in sent[-1] and len(chat.history) == 1
    assert confirm.call_count == 3


@pytest.mark.parametrize("budget", [2400, 32000])
@pytest.mark.parametrize("position", ["import", "signature", "after"])
def test_caller_comments_do_not_displace_code(tmp_path, monkeypatch, position, budget):
    comments = "    # anotação sobre outro cálculo\n" * 100
    source = ("from .a import (\n" + (comments if position == "import" else "")
              + "    total as somar,\n)\n\nasync def emitir_nota(\n    itens,\n):\n"
              + (comments if position == "signature" else "") + "    valor = somar(itens)\n"
              + ("    # " + "anotação " * 300 + "\n" if position == "after" else "") + "    return valor\n")
    files = {"src/a.py": "def total(itens): return sum(itens)\n", "src/b.py": source}
    _, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    result = ask("Confira total() em src/a.py para emitir_nota", budget=budget)
    assert result["selected"] == ["src/a.py", "src/b.py"]
    rows = dict(confirm.call_args.args[0].lines_by_path)["src/b.py"]
    assert rows == tuple(n for n, text in enumerate(source.splitlines(), 1) if text and "#" not in text)
    assert "anotação" not in sent[-1]
    assert "total as somar" in sent[-1] and "valor = somar(itens)" in sent[-1] and "return valor" in sent[-1]


def test_python_caller_keeps_literal_hashes_and_inline_comments(tmp_path, monkeypatch):
    source = ('\ufefffrom .a import total as calcular\r\n'
              'def emitir_nota():\r\n    # fora\r\n    return calcular("""loja\r\n'
              '# conteúdo do texto\r\nfim""")  # unidade\r\n')
    _, ask, confirm, sent = _session(tmp_path, monkeypatch, {
        "src/a.py": "def total(itens): return len(itens)\n", "src/b.py": source,
    })
    ask("Confira total() em src/a.py para emitir_nota")
    assert dict(confirm.call_args.args[0].lines_by_path)["src/b.py"] == (1, 2, 4, 5, 6)
    assert "# conteúdo do texto" in sent[-1] and "# unidade" in sent[-1] and "# fora" not in sent[-1]


def test_trace_caller_comments_do_not_displace_frame(tmp_path, monkeypatch):
    source = "def emitir_nota():\n" + "    # fora\n" * 180 + "    return total()\n"
    _, ask, confirm, sent = _session(tmp_path, monkeypatch, {
        "src/a.py": "def total():\n    return 17\n", "src/b.py": source,
    })
    ask('File "src/b.py", line 182, in emitir_nota\nFile "src/a.py", line 2, in total', budget=2400)
    assert dict(confirm.call_args.args[0].lines_by_path)["src/b.py"] == (1, 182)
    assert "182|    return total()" in sent[-1] and "# fora" not in sent[-1]


@pytest.mark.parametrize("large_first", [True, False])
def test_oversized_caller_does_not_displace_another_caller(tmp_path, monkeypatch, large_first):
    files = {
        "src/a.py": "def total(itens): return len(itens)\n",
        "src/b.py": "from .a import total\ndef emitir_nota(): return total('" + "x" * 900 + "')\n",
        "src/c.py": "from .a import total\ndef fechar_caixa(): return total('dia')\n",
    }
    _, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    names = "emitir_nota e fechar_caixa" if large_first else "fechar_caixa e emitir_nota"
    result = ask(f"Confira total() em src/a.py para {names}", budget=2400)
    assert result["selected"] == ["src/a.py", "src/c.py"]
    assert dict(confirm.call_args.args[0].lines_by_path)["src/c.py"] == (2,)
    assert "total('dia')" in sent[-1] and "xxx" not in sent[-1]


def test_growing_question_drops_only_the_last_caller(tmp_path, monkeypatch):
    files = {
        "src/a.py": "def total(): return 17\n",
        "src/b.py": "from .a import total\ndef emitir_nota(): return total() + 2\n",
        "src/c.py": "from .a import total\ndef fechar_caixa(): return total() + 9\n",
    }
    chat, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    first = "Confira total() em src/a.py para emitir_nota e fechar_caixa"
    full = ask(first, budget=2700)
    assert full["selected"] == list(files)
    approved = chat.context
    # The full set is one byte too large. The first caller alone still fits.
    padding = 2700 - full["prompt_bytes"] + len(first.encode()) + 1
    result = ask("x" * padding, budget=2700)
    assert result["selected"] == ["src/a.py", "src/b.py"]
    assert "total() + 2" in sent[-1] and "total() + 9" not in sent[-1]
    assert chat.context is approved and confirm.call_count == 1
    assert ask("E agora?", budget=2700)["selected"] == list(files)


@pytest.mark.parametrize("target, expression", [
    ("total()", "loja.preco.total()"),
    ("método `Conta.total`", "loja.preco.Conta.total()"),
    ("método `Conta.total`", "loja.preco.Conta().total()"),
])
@pytest.mark.parametrize("local", [False, True])
def test_dotted_import_keeps_the_right_origin_with_the_call(tmp_path, monkeypatch, target, expression, local):
    imports = "import loja.preco\nimport loja.outro\n"
    source = ("def emitir_nota():\n    " + imports.replace("\n", "\n    ") if local
              else imports + "def emitir_nota():\n    ")
    definitions = ("def total(): return 17\nclass Conta:\n    @staticmethod\n    def total(): return 23\n"
                   + "# fora\n" * 60)
    files = {
        "src/loja/preco.py": definitions,
        "src/loja/outro.py": definitions.replace("17", "98").replace("23", "99"),
        "src/venda.py": source + f"return {expression}\n",
    }
    _, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    result = ask(f"Confira {target} em src/loja/preco.py para emitir_nota", budget=2400)
    assert result["selected"] == ["src/loja/preco.py", "src/venda.py"]
    assert "import loja.preco" in sent[-1] and "import loja.outro" not in sent[-1]
    assert f"return {expression}" in sent[-1]
    assert len(dict(confirm.call_args.args[0].lines_by_path)["src/venda.py"]) == 3


@pytest.mark.parametrize("code", [
    "def emitir_nota(loja): return loja.preco.total()\n",
    "def emitir_nota(): return loja.total()\n",
    "def emitir_nota(): return loja.outro.total()\n",
    "def emitir_nota(): return [loja.preco.total() for loja in itens]\n",
    "def emitir_nota():\n    import loja.outro\n    return loja.preco.total()\n",
    "def emitir_nota():\n    return loja.preco.total()\n    import loja.preco\n",
    "def emitir_nota():\n    loja.preco = outra\n    return loja.preco.total()\n",
    "loja.preco = outra\ndef emitir_nota(): return loja.preco.total()\n",
    "loja.preco.total = outra\ndef emitir_nota(): return loja.preco.total()\n",
    "def emitir_nota():\n    loja.preco.total = outra\n    return loja.preco.total()\n",
])
def test_unproven_dotted_import_never_adds_a_caller(tmp_path, monkeypatch, code):
    files = {
        "src/loja/preco.py": "def total(): return 17\n",
        "src/loja/outro.py": "def total(): return 99\n",
        "src/venda.py": "import loja.preco\n" + code,
    }
    _, ask, _, _ = _session(tmp_path, monkeypatch, files)
    result = ask("Confira total() em src/loja/preco.py para emitir_nota")
    assert result["selected"] == ["src/loja/preco.py"]


@pytest.mark.parametrize("statement", ["loja.preco.Conta.total = outra", "loja.preco.Conta = Outra"])
def test_dotted_class_caller_rejects_replaced_members(tmp_path, monkeypatch, statement):
    files = {
        "src/loja/preco.py": "class Conta:\n    def total(self): return 17\n",
        "src/venda.py": f"import loja.preco\n{statement}\ndef emitir_nota(): return loja.preco.Conta().total()\n",
    }
    _, ask, _, _ = _session(tmp_path, monkeypatch, files)
    result = ask("Confira método `Conta.total` em src/loja/preco.py para emitir_nota")
    assert result["selected"] == ["src/loja/preco.py"]


@pytest.mark.parametrize("literal", ["x" * 2300, "字" * 900, "🍏" * 650], ids=["ascii", "cjk", "emoji"])
@pytest.mark.parametrize("used", [False, True], ids=["unrelated", "referenced"])
def test_oversized_neighbor_cannot_displace_the_call_or_its_result(tmp_path, monkeypatch, literal, used):
    suffix = " + len(message)" if used else ""
    caller = ("from .a import total as fee\ndef checkout():\n    amount = fee()\n"
              f"    message = '{literal}'\n    return amount{suffix}\n")
    files = {"src/a.py": "def total(): return 17\n", "src/b.py": caller}
    _, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    question = "Explain total() in src/a.py for `checkout`"
    assert ask(question, budget=2400)["selected"] == list(files)
    assert dict(confirm.call_args.args[0].lines_by_path)["src/b.py"] == (1, 2, 3, 5)
    assert "amount = fee()" in sent[-1] and "…\n5|    return amount" in sent[-1]
    assert literal not in sent[-1]
    assert ask(question, budget=16000)["selected"] == list(files)
    assert (literal in sent[-1]) is used


def test_caller_literal_reduction_preserves_the_call_and_other_statements_on_the_line(tmp_path, monkeypatch):
    literal = "字" * 900
    caller = ("from .a import total\ndef checkout():\n"
              f"    message = '{literal}'; amount = total()\n    return amount\n")
    files = {"src/a.py": "def total(): return 17\n", "src/b.py": caller}
    _, ask, _, sent = _session(tmp_path, monkeypatch, files)
    question = "Explain total() in src/a.py for `checkout`"
    assert ask(question, budget=2400)["selected"] == ["src/a.py"]
    assert "def checkout" not in sent[-1]
    assert ask(question, budget=16000)["selected"] == list(files)
    assert literal in sent[-1] and "amount = total()" in sent[-1]


def test_compact_caller_is_used_before_dropping_the_approved_import_or_call(tmp_path, monkeypatch):
    literal = "🍏" * 650
    caller = ("from src import price\ndef checkout():\n    amount = price()\n"
              f"    unit = '{literal}'\n    return amount, unit\n")
    files = {"src/a.py": "def total(): return 17\n", "src/b.py": caller,
             "src/__init__.py": "from .a import total as price\n"}
    chat, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    question = "Explain total() in src/a.py for `checkout`"
    first = ask(question, budget=6000)
    assert set(first["selected"]) == set(files) and literal in sent[-1]
    approved = chat.context
    padding = 6000 - first["prompt_bytes"] + len(question.encode()) + 1
    assert set(ask("x" * padding, budget=6000)["selected"]) == set(files)
    assert "amount = price()" in sent[-1] and "import total as price" in sent[-1]
    assert literal not in sent[-1] and "return amount, unit" in sent[-1]
    assert set(ask("Why?", budget=6000)["selected"]) == set(files)
    assert literal in sent[-1] and chat.context is approved and confirm.call_count == 1


def test_compact_caller_respects_the_actual_size_of_the_surrounding_code(tmp_path, monkeypatch):
    literal = "Δ" * 320
    caller = ("from .a import total\ndef checkout():\n    amount = total()\n"
              f"    label = '{literal}'\n    return amount, label\n")
    files = {"src/a.py": "def total(): return 17\n", "src/b.py": caller}
    _, ask, _, sent = _session(tmp_path, monkeypatch, files)
    assert ask("Explain total() in src/a.py for `checkout`", budget=2300)["selected"] == list(files)
    assert "amount = total()" in sent[-1] and "return amount, label" in sent[-1]
    assert literal not in sent[-1]


@pytest.mark.parametrize("header, assignment, result", [
    ("global label", "label = '{value}'", "return amount"),
    ("", "label = '{value}'", "return amount, locals()"),
    ("", "label = '''{value}\nsecond line'''", "return amount"),
    ("", "label = '{value}'  # price units", "return amount"),
    ("", "label = '{value}'; report(amount)", "return amount"),
])
def test_compact_caller_does_not_hide_shared_state_or_partial_statements(tmp_path, monkeypatch,
                                                                         header, assignment, result):
    value = "🍏" * 220
    caller = ("from .a import total\ndef checkout():\n    " + header + "\n    amount = total()\n    "
              + assignment.format(value=value) + "\n    " + result + "\n")
    files = {"src/a.py": "def total(): return 17\n", "src/b.py": caller}
    _, ask, _, sent = _session(tmp_path, monkeypatch, files)
    assert ask("Explain total() in src/a.py for `checkout`", budget=4500)["selected"] == list(files)
    assert value in sent[-1]


@pytest.mark.parametrize("order", ["`checkout` and `invoice`", "`invoice` and `checkout`"])
def test_budget_growth_never_trades_a_named_caller_for_an_optional_literal(tmp_path, monkeypatch, order):
    label = "行" * 300
    files = {
        "src/a.py": "def total(): return 17\n",
        "src/b.py": ("from .a import total as fee\ndef checkout():\n    value = fee()\n"
                     f"    label = '{label}'\n    return value, label\n"),
        "src/c.py": "from src import price\ndef invoice(): return price() * 2\n",
        "src/__init__.py": "from .a import total as price\n",
    }
    chat, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    question = f"Explain total() in src/a.py for {order}"
    assert set(ask(question, budget=2500)["selected"]) == set(files)
    assert label not in sent[-1]
    full = ask(question, budget=4400)
    assert set(full["selected"]) == set(files) and label in sent[-1]
    approved = chat.context
    padding = 4400 - full["prompt_bytes"] + len(question.encode()) + 1
    assert set(ask("x" * padding, budget=4400)["selected"]) == set(files)
    assert label not in sent[-1] and "price() * 2" in sent[-1] and "total as price" in sent[-1]
    assert "value = fee()" in sent[-1] and "return value, label" in sent[-1]
    assert set(ask("Why?", budget=4400)["selected"]) == set(files)
    assert label in sent[-1] and chat.context is approved
    assert set(ask(question, budget=full["prompt_bytes"] - 1)["selected"]) == set(files)
    assert label not in sent[-1]
    assert dict(confirm.call_args.args[0].lines_by_path)["src/b.py"] == (1, 2, 3, 5)


@pytest.mark.parametrize("statement, used, restore", [
    ("label: bytes = b'{text}'", False, False),
    ("label: str = '{text}'", True, True),
    ("label = '''start\n{text}\nend'''", False, True),
    ("label = (\n        '{text}'\n        'end'\n    )", True, True),
])
def test_complete_literal_fallback_retains_the_call_and_returns_only_whole_statements(
        tmp_path, monkeypatch, statement, used, restore):
    text = "k7q" * 420 if "bytes" in statement else "京都" * 225
    caller = ("from .a import total as fee\ndef checkout():\n    amount = fee()\n    "
              + statement.format(text=text) + "\n    return amount" + (", label" if used else "") + "\n")
    files = {"src/a.py": "def total(): return 17\n", "src/b.py": "\ufeff" + caller.replace("\n", "\r\n")}
    _, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    question = "Explain total() in src/a.py for `checkout`"
    assert ask(question, budget=2400)["selected"] == list(files)
    last = len(caller.splitlines())
    assert dict(confirm.call_args.args[0].lines_by_path)["src/b.py"] == (1, 2, 3, last)
    assert text not in sent[-1] and "amount = fee()" in sent[-1] and "return amount" in sent[-1]
    assert ask(question, budget=5400)["selected"] == list(files)
    assert (text in sent[-1]) is restore
    rows = dict(confirm.call_args.args[0].lines_by_path)["src/b.py"]
    assert rows == (tuple(range(1, last + 1)) if restore else (1, 2, 3, last))


@pytest.mark.parametrize("statement", [
    "label = '''start\n{text}'''; report(amount)",
    "label = (\n        '{text}'  # currency\n    )",
    "record.label: str = '{text}'",
    "label: str = f'{text}{{amount}}'",
])
def test_caller_never_compacts_side_effects_or_inline_notes(tmp_path, monkeypatch, statement):
    text = "京都" * 225
    caller = ("from .a import total\ndef checkout(record):\n    amount = total()\n    "
              + statement.format(text=text) + "\n    return amount\n")
    files = {"src/a.py": "def total(): return 17\n", "src/b.py": caller}
    _, ask, _, sent = _session(tmp_path, monkeypatch, files)
    question = "Explain total() in src/a.py for `checkout`"
    assert ask(question, budget=2400)["selected"] == ["src/a.py"]
    assert ask(question, budget=5400)["selected"] == list(files)
    assert text in sent[-1]


def test_switching_the_function_before_a_quoted_caller_needs_new_evidence(tmp_path, monkeypatch):
    filler = "# unrelated\n" * 350
    files = {
        "src/pricing.py": "def total(): return 17\n\ndef subtotal(): return 42\n" + filler,
        "src/front.py": ("from .pricing import total as cost, subtotal as net\n"
                         "def checkout(): return cost(), net()\n"),
    }
    chat, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    for i, (target, value) in enumerate((("total", 17), ("subtotal", 42)), 1):
        reply = ask(f"Explain {target}() for `checkout` in src/pricing.py", budget=2600)
        assert set(reply["selected"]) == set(files)
        assert f"return {value}" in sent[-1] and "unrelated" not in sent[-1]
        assert len(chat.history) == 1 and confirm.call_count == i
    assert "return 17" not in sent[-1]


def test_cited_file_keeps_its_own_quoted_definition_ahead_of_another_call(tmp_path, monkeypatch):
    files = {
        "src/front.py": ("def checkout(): return 20\n\ndef total(): return 99\n" + "# unrelated\n" * 350),
        "src/pricing.py": "def total(): return 17\n",
    }
    _, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    assert ask("Explain total() for `checkout` in src/front.py")["selected"] == ["src/front.py"]
    assert "return 20" in sent[-1] and "return 99" not in sent[-1]
    ask("Explain checkout() and total() in src/front.py")
    assert "return 20" in sent[-1] and "return 99" in sent[-1]
    assert confirm.call_count == 2


def test_repeating_a_caller_question_can_add_a_second_proven_caller(tmp_path, monkeypatch):
    files = {
        "src/calc.py": "def total(): return 17\n",
        "src/front.py": "from .calc import total\ndef checkout(): return total()\n",
        "src/accounts.py": "from .calc import total\ndef invoice(): return total()\n",
    }
    _, ask, confirm, _ = _session(tmp_path, monkeypatch, files)
    question = "Explain total() for `checkout` in src/calc.py"
    assert set(ask(question)["selected"]) == {"src/calc.py", "src/front.py"}
    assert set(ask(question + " and `invoice`")["selected"]) == set(files)
    assert confirm.call_count == 2


def test_reordering_a_quoted_caller_keeps_the_same_approved_turns(tmp_path, monkeypatch):
    files = {"src/calc.py": "def total(): return 17\n",
             "src/front.py": "from .calc import total as price\ndef checkout(): return price()\n"}
    chat, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    first = "Explain total() in src/calc.py for `checkout`"
    second = "Confira total() para `checkout` em src/calc.py"
    ask(first, budget=3200)
    approved = chat.context
    scope = GitScope(tmp_path / "repo", "src", tmp_path / "profile")
    view = chat.preview(second, ChatSettings(budget=3200), scope)
    assert chat.context is approved and len(chat.history) == 1
    assert view.turns == 1 and view.lines_by_path == approved.lines_by_path
    assert ask(second, budget=3200)["prompt_bytes"] == view.prompt_bytes
    assert first in sent[-1] and chat.last_history_window == (1, 1)
    ask(first, budget=3200)
    assert second in sent[-1] and chat.last_history_window == (2, 2)
    assert confirm.call_count == 1 and chat.context is approved


def test_reordering_and_changing_the_caller_requires_new_confirmation(tmp_path, monkeypatch):
    files = {"src/calc.py": "def total(): return 17\n",
             "src/front.py": "from .calc import total\ndef checkout(): return total()\n",
             "src/back.py": "from .calc import total\ndef invoice(): return total()\n"}
    chat, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    ask("Explain total() in src/calc.py for `checkout`")
    confirm.return_value = False
    with pytest.raises(ValueError, match="Cancelado"):
        ask("Explain total() for `invoice` in src/calc.py")
    assert "src/back.py" in confirm.call_args.args[0].paths
    assert len(sent) == 1 and not chat.history and not chat.approved


def test_reordering_can_change_the_definition_in_the_cited_file(tmp_path, monkeypatch):
    code = "def total(): return 17\n\ndef checkout(): return 23\n" + "# unrelated\n" * 350
    chat, ask, confirm, sent = _session(tmp_path, monkeypatch, {"src/calc.py": code})
    ask("Explain total() in src/calc.py for `checkout`", budget=3000)
    ask("Explain total() for `checkout` in src/calc.py", budget=3000)
    assert "return 17" in sent[0] and "return 17" not in sent[1] and "return 23" in sent[1]
    assert confirm.call_count == 2 and chat.last_history_window == (0, 0)


@pytest.mark.parametrize("literal", [
    "'''## Invoice\n{text}\nEnd'''",
    "'''Invoice\n\n{text}\nEnd'''",
    "(\n        'shop#invoice'\n        '{text}'\n    )",
])
def test_multiline_content_does_not_hide_a_real_call(tmp_path, monkeypatch, literal):
    content = "京都" * 225
    label = literal.format(text=content)
    source = ("from .a import total as fee\ndef checkout():\n    amount = fee()\n"
              f"    title: str = {label}\n    return amount, title\n")
    files = {"src/a.py": "def total(): return 17\n", "src/b.py": "\ufeff" + source.replace("\n", "\r\n")}
    _, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    question = "Explain total() in src/a.py for `checkout`"
    last = len(source.splitlines())
    assert ask(question, budget=2400)["selected"] == list(files)
    assert dict(confirm.call_args.args[0].lines_by_path)["src/b.py"] == (1, 2, 3, last)
    assert "amount = fee()" in sent[-1] and "return amount, title" in sent[-1] and content not in sent[-1]
    assert ask(question, budget=5400)["selected"] == list(files)
    assert dict(confirm.call_args.args[0].lines_by_path)["src/b.py"] == tuple(range(1, last + 1))
    assert content in sent[-1]


@pytest.mark.parametrize("height", [5, 6, 18])
def test_caller_window_keeps_the_return_instead_of_an_oversized_literal(tmp_path, monkeypatch, height):
    literal = "'''heading\n" + "語" * 460 + "\n" + "another line\n" * (height - 3) + "end'''"
    caller = ("from .a import total as fee\ndef checkout():\n    amount = fee()\n"
              f"    title = {literal}\n    return amount, title\n")
    files = {"src/a.py": "def total(): return 17\n", "src/b.py": caller}
    _, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    question = "Explain total() in src/a.py for `checkout`"
    for budget in (2400, 5400):
        reply = ask(question, budget=budget)
        assert reply["selected"] == list(files)
        assert dict(confirm.call_args.args[0].lines_by_path)["src/b.py"] == (1, 2, 3, height + 4)
        assert "return amount, title" in sent[-1] and "heading" not in sent[-1]
    assert ask(question, budget=reply["prompt_bytes"] - 1)["selected"] == list(files)
    assert dict(confirm.call_args.args[0].lines_by_path)["src/b.py"] == (1, 2, 3)


@pytest.mark.parametrize("result", [
    "return amount, '" + "x" * 1000 + "'",
    "return amount; unrelated()",
    "return 90",
    "return [amount for amount in title]",
], ids=["large-return", "shared-line", "unrelated", "shadowed"])
def test_caller_window_does_not_pull_in_unrelated_or_oversized_returns(tmp_path, monkeypatch, result):
    literal = "'''heading\n" + "語" * 460 + "\nsecond\nthird\nend'''"
    caller = ("from .a import total as fee\ndef checkout():\n    amount = fee()\n"
              f"    title = {literal}\n    {result}\n")
    files = {"src/a.py": "def total(): return 17\n", "src/b.py": caller}
    _, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    assert ask("Explain total() in src/a.py for `checkout`", budget=2400)["selected"] == list(files)
    assert dict(confirm.call_args.args[0].lines_by_path)["src/b.py"] == (1, 2, 3)
    assert "amount = fee()" in sent[-1] and result not in sent[-1]


@pytest.mark.parametrize("used", [True, False])
def test_multiple_labels_cannot_displace_call_import_and_return(tmp_path, monkeypatch, used):
    title = "カレンダー" * 5
    unit = "🍐🌱" * 9
    result = "return amount, title, unit" if used else "return amount"
    caller = ("from .a import total as fee\ndef checkout():\n    amount = fee()\n"
              f"    title = '{title}'\n    unit: str = '{unit}'\n    {result}\n")
    files = {"src/a.py": "def total(): return 17\n", "src/b.py": caller}
    _, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    question = "Explain total() in src/a.py for `checkout`"
    assert set(ask(question, budget=2200)["selected"]) == set(files)
    assert "amount = fee()" in sent[-1] and result in sent[-1]
    assert dict(confirm.call_args.args[0].lines_by_path)["src/b.py"] == (1, 2, 3, 6)
    assert set(ask(question, budget=4800)["selected"]) == set(files)
    assert (title in sent[-1]) is used and (unit in sent[-1]) is used
    assert "amount = fee()" in sent[-1] and result in sent[-1]


@pytest.mark.parametrize("statement, result", [
    ("unit = '{first}'", "return amount, locals()"),
    ("unit = '{first}'  # unit of account", "return amount"),
    ("item.unit = '{first}'", "return amount"),
    ("unit = '{first}'", "return amount, unit"),
])
def test_combined_label_cost_preserves_referenced_values_and_notes(tmp_path, monkeypatch, statement, result):
    first, second = "京都" * 12, "冬至" * 12
    caller = ("from .a import total as fee\ndef checkout(item):\n    amount = fee()\n"
              f"    {statement.format(first=first)}\n    title = '{second}'\n    {result}\n")
    files = {"src/a.py": "def total(): return 17\n", "src/b.py": caller}
    _, ask, _, sent = _session(tmp_path, monkeypatch, files)
    assert set(ask("Explain total() in src/a.py for `checkout`", budget=4800)["selected"]) == set(files)
    assert first in sent[-1] and result in sent[-1]
    if "locals" in result:
        assert second in sent[-1]


@pytest.mark.parametrize("target", ["total() in src/a.py", "`total`"])
def test_named_local_literal_can_be_inspected_when_it_fits(tmp_path, monkeypatch, target):
    value = "紙の領収書" * 60
    caller = ("from .a import total as fee\ndef checkout():\n    amount = fee()\n"
              f"    receipt_title = '{value}'\n    return amount\n")
    files = {"src/a.py": "def total(): return 17\n", "src/b.py": caller}
    _, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    question = f"Explain {target} for `checkout`"
    assert set(ask(question, budget=4800)["selected"]) == set(files)
    assert value not in sent[-1]
    assert set(ask(question + " and its `receipt_title`", budget=4800)["selected"]) == set(files)
    assert value in sent[-1] and "return amount" in sent[-1]
    assert confirm.call_count == 2
