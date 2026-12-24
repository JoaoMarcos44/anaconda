"""A question in any language picks the same source lines, including scripts written without spaces."""
import pytest

from anaconda_harness import terminal
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.question_target import separate_scripts

_PYTHON = "\n\n\n".join(f"def parte_{i}(valor):\n    texto = 'linha {i}' * 3\n    if valor > {i}:\n"
                        f"        texto += 'acima do limite do bloco {i}'\n    return texto, valor + {i}" for i in range(220))
_JAVA = "class Conta {\n int saldo;\n" + "\n".join(
    f" int passo{i}(int v) {{\n  int novo = v + {i};\n  saldo += novo;\n  return saldo;\n }}" for i in range(220)) + "\n}\n"

QUESTIONS = {
    "label and backticks beside a file": (
        "o que faz a função `parte_7` em loja/grande.py?", "what does the function `parte_7` in loja/grande.py do?",
        "¿qué hace la función `parte_7` en loja/grande.py?", "¿qué hace `parte_7` en el archivo loja/grande.py?",
        "que fait la fonction `parte_7` dans loja/grande.py ?", "que fait `parte_7` dans le fichier loja/grande.py ?",
        "was macht die Funktion `parte_7` aus der Datei loja/grande.py?",
        "cosa fa la funzione `parte_7` nel file loja/grande.py?", "что делает функция `parte_7` в loja/grande.py?",
        "co robi funkcja `parte_7` w loja/grande.py?", "loja/grande.pyの`parte_7`関数は何をしますか？",
        "loja/grande.pyの関数`parte_7`は何をしますか？", "loja/grande.py中的`parte_7`函数做什么？",
        "loja/grande.py的函數`parte_7`做什麼？", "loja/grande.py의 `parte_7` 함수는 무엇을 하나요?"),
    "a call and a file": (
        "explique parte_7() em loja/grande.py", "explica parte_7() en loja/grande.py", "loja/grande.pyのparte_7()を説明して",
        "解释loja/grande.py中的parte_7()", "loja/grande.py의 parte_7()을 설명해줘", "อธิบายparte_7()ในloja/grande.py",
        "解释loja/grande.py中的parte_7（）"),
    "a name alone": (
        "o que faz parte_7?", "¿qué hace parte_7?", "que fait parte_7 ?", "was macht parte_7?", "parte_7は何をしますか？",
        "parte_7做什么？", "parte_7은 무엇을 하나요?"),
    "a labelled Java method": (
        "explique o método `Conta.passo7`", "explica el método `Conta.passo7`", "explique la méthode `Conta.passo7`",
        "erkläre die Methode `Conta.passo7`", "объясни метод `Conta.passo7`", "メソッド`Conta.passo7`を説明して",
        "解释方法`Conta.passo7`", "Conta.passo7はsaldoを変えますか？"),
    "a caller and its callee": (
        "por que fechar_caixa em loja/caixa.py chama parte_7()?", "¿por qué fechar_caixa en loja/caixa.py llama a parte_7()?",
        "なぜloja/caixa.pyのfechar_caixaはparte_7()を呼ぶのですか？", "为什么loja/caixa.py中的fechar_caixa调用parte_7()？"),
}


@pytest.fixture(scope="module")
def many_functions(tmp_path_factory):
    root = tmp_path_factory.mktemp("languages")
    fixture_repository(root / "repo", {
        "loja/grande.py": _PYTHON + "\n", "src/Conta.java": _JAVA,
        "loja/caixa.py": "from .grande import parte_7\n\n\ndef fechar_caixa(p):\n    return parte_7(p)\n",
        "docs/メモ2.py": "def total():\n    return 1\n"}, "languages")
    return root


def _selected(root, question):
    session = terminal.Session(repo=root / "repo", data_dir=root / "profile", use_sources=True)
    return session.chat.preview(question, session.chat_settings(), session.chat_source()).lines_by_path


@pytest.mark.parametrize("name", QUESTIONS)
def test_every_language_selects_the_same_lines(many_functions, name):
    first, *others = QUESTIONS[name]
    expected = _selected(many_functions, first)
    assert len(expected) == 1 and expected[0][1]  # one file and some of its lines, not the whole scope
    for question in others:
        assert _selected(many_functions, question) == expected, question


def test_a_file_whose_name_mixes_scripts_is_still_found(many_functions):
    for question in ("explique docs/メモ2.py", "docs/メモ2.pyを説明して", "docs/メモ2.py:2を見て"):
        assert [path for path, _ in _selected(many_functions, question)] == ["docs/メモ2.py"], question


def test_the_model_receives_the_question_as_typed(many_functions, monkeypatch):
    from anaconda_harness import codex

    sent = []
    monkeypatch.setattr(codex, "complete", lambda prompt, *a, **k: sent.append(prompt) or ("ok", None))
    session = terminal.Session(repo=many_functions / "repo", data_dir=many_functions / "profile", use_sources=True)
    question = "为什么loja/caixa.py中的fechar_caixa调用parte_7()？"
    session.chat.ask(question, session.chat_settings(), session.chat_source(), confirm=lambda _: True,
                     data_dir=session.data_dir)
    assert question in sent[0]


@pytest.mark.parametrize("typed,read", [
    ("谁调用了total()？", "谁调用了 total()？"),
    ("loja/precos.py:9は何", "loja/precos.py:9 は何"),
    ("解释./src/a.py", "解释 ./src/a.py"),
    ("C:\\x\\precos.pyの行", "C:\\x\\precos.py の行"),
    ("total（）を呼ぶ", "total()を呼ぶ"),
    # Identifiers and quoted text keep their spelling.
    ("get合計()は", "get合計()は"), ("計算_total()", "計算_total()"), ("合計2回目", "合計2回目"),
    ("`谁total`は", "`谁total`は"), ("メモ.pyを見て", "メモ.pyを見て"),
    ("quem chama total()? ação", "quem chama total()? ação"), ("普通の文章です", "普通の文章です"),
])
def test_scripts_without_spaces_are_separated_from_names(typed, read):
    assert separate_scripts(typed) == read


def test_separating_scripts_is_linear_on_hostile_text():
    import time

    for text in ("総a" * 60_000, "総" * 120_000 + "a", "a.py" * 40_000 + "総", "総" + ":1" * 60_000, "(（）" * 40_000 + "総"):
        started = time.perf_counter()
        separate_scripts(text)
        assert time.perf_counter() - started < 3, text[:10]


@pytest.mark.parametrize("piece", ["a", "a.", "a/", "_a", "a-", "é", "\\", "onde ", "find the ", "arquivo "])
def test_a_long_pasted_word_does_not_hang_the_question(piece):
    """A minified file is one word with hundreds of thousands of characters."""
    import time

    from anaconda_harness.development_intent import detect_intent
    from anaconda_harness.question_target import quote_paths
    text = "explique qual " + piece * (300_000 // len(piece))
    started = time.monotonic()
    detect_intent(text)
    assert quote_paths(text, lambda path: False) == text
    assert time.monotonic() - started < 10  # it took minutes before
