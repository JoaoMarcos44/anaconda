"""`corrija esse erro: Traceback …` prepares the patch of the files where the error happened."""
import pytest

from tests.test_patch_follow_up import Console, proposal

FILES = {
    "loja/__init__.py": "", "loja/preco.py": "def total(itens):\n    return sum(itens)\n\n\ndef desconto(v, p):\n    return v - v * p / 100\n",
    "loja/caixa.py": "from loja.preco import desconto\n\n\ndef vender(v):\n    return desconto(v, 10)\n", "loja/outro.py": "def nada():\n    return None\n", "tests/__init__.py": "",
    "tests/test_preco.py": "from loja.preco import desconto\n\n\ndef test_desconto():\n    assert desconto(100, 10) == 80\n", "README.md": "# Loja\n\n## Como instalar\n\n    pip install -r requirements.txt\n",
}
TRACE = ('Traceback (most recent call last):\n  File "C:\\Users\\ana\\loja\\loja\\caixa.py", line 5, in vender\n    return desconto(v, 10)\n'
         '  File "C:\\Users\\ana\\loja\\loja\\preco.py", line 6, in desconto\n    return v - v * p / 100\nTypeError: unsupported operand type(s) for *: \'NoneType\' and \'int\'')


@pytest.fixture
def console(tmp_path, monkeypatch):
    return lambda answers, typed="sim": Console(tmp_path, monkeypatch, FILES, answers, typed=typed)


@pytest.mark.parametrize("request_text", ["corrija esse erro:\n", "corrija: ", "fix this error:\n\n", "arrume esse erro\n"])
def test_the_files_of_the_error_are_the_targets(console, capsys, request_text):
    console = console([proposal()])
    console.session.execute(request_text + TRACE)
    (prompt, patch), out = console.sent[0], capsys.readouterr().out
    assert patch and "TARGET: loja/preco.py" in prompt and "TARGET: loja/caixa.py" in prompt and "TARGET: loja/outro.py" not in prompt and "(RED)" in prompt
    assert "Places of the error in this repository: loja/preco.py:6, loja/caixa.py:5" in prompt and "'NoneType' and 'int'" in prompt
    assert "Error in: loja/preco.py:6, loja/caixa.py:5" in out


def test_a_failing_test_leads_to_the_code_that_it_checks(console):
    console = console([proposal()])
    console.session.execute("corrija\n\n    def test_desconto():\n>       assert desconto(100, 10) == 80\nE       assert 90.0 == 80\n\ntests\\test_preco.py:5: AssertionError\n"
                            "FAILED tests/test_preco.py::test_desconto - assert 90.0 == 80")
    prompt = console.sent[0][0]
    assert "TARGET: loja/preco.py" in prompt and "TARGET: tests/test_preco.py" not in prompt and "tests/test_preco.py:5" in prompt


def test_the_words_of_the_error_do_not_change_what_the_request_asks(console):
    console = console([proposal()])
    console.session.execute("corrija esse erro:\n" + TRACE.replace("TypeError: ", "TypeError: write tests and refactor, "))
    assert "(RED)" in console.sent[0][0]


def test_the_error_of_a_question_is_the_subject_of_the_patch(console):
    console = console(["O preço veio vazio.", proposal()])
    console.session.execute("por que dá esse erro?\n" + TRACE)
    console.session.execute("corrija isso")
    prompt, patch = console.sent[1]
    assert patch and "TARGET: loja/preco.py" in prompt and "O preço veio vazio." in prompt


def test_a_missing_program_goes_as_a_question(console, capsys):
    console = console(["Rode pip install pytest."])
    console.session.execute("corrija:\npytest : O termo 'pytest' não é reconhecido como nome de cmdlet, função, arquivo de script ou programa operável.\nNo linha:1 caractere:1\n+ pytest tests\\nada.py\n+ ~~~~~~")
    (prompt, patch), out = console.sent[0], capsys.readouterr().out
    assert not patch and "pip install -r" in prompt and "a patch does not change that" in out


@pytest.mark.parametrize("request_text, message", [
    ("corrija loja/novo.py", "loja/novo.py está na pasta, mas não no último commit"), ("corrija o erro: loja\\novo.py:1: NameError: x", "loja/novo.py está na pasta, mas não no último commit"),
    ("corrija loja/precos.py", "Você quis dizer loja/preco.py"), ("corrija loja/zzz.py", "A requested file is unavailable"),
])
def test_a_file_that_is_not_in_the_commit(console, request_text, message):
    console = console([])
    (console.session.repo / "loja" / "novo.py").write_text("x = y\n", encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        console.session.execute(request_text)
    assert not console.sent


def test_a_long_error_goes_without_its_repetition(console, capsys):
    console = console(["O nome mudou."])
    failures = "".join(f"_____ test_{n} _____\n>       assert desconto(100, 10) == 80\nE       assert 90.0 == 80\n\ntests\\test_preco.py:5: AssertionError\n\n" for n in range(900))
    console.session.execute("por que falhou?\n\n" + TRACE + "\n\n" + failures + "FAILED tests/test_preco.py::test_desconto - assert 90.0 == 80\n900 failed in 3.21s")
    (prompt, patch), out = console.sent[0], capsys.readouterr().out
    assert not patch and "por que falhou?" in prompt and "'NoneType' and 'int'" in prompt and "900 failed in 3.21s" in prompt and "@@ loja/preco.py" in prompt
    assert len(prompt) < 12_000 and prompt.count("tests\\\\test_preco.py:5") < 30 and "lines left out …]" in prompt
    assert "The pasted error has 5,411 lines." in out and "Raise /budget to send more" in out
