"""The lines that a question cites go, and not the outline of the file."""
import pytest

from anaconda_harness import line_context
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository

BODY = "import os\n\nLIMITE = 40\nTAXA = 3\n\n\ndef abrir(x):\n    y = x + 11\n    return y\n\n\ndef fechar(x):\n    z = x + 77\n    return z\n\n\nclass Caixa:\n    saldo = 0\n    dono = None\n" + "# fim\n" * 1_500
FILES = {"src/a.py": BODY, "src/b c.py": "x = 1\n" * 30, "web/a.js": "let a = 1;\n" * 30} | {f"m{n}.py": f"def f{n}():\n    return {n}\n" + "# filler\n" * 900 for n in range(30)}


@pytest.mark.parametrize("question, marked", [
    ("o que faz a linha 12 de src/a.py?", "o que faz src/a.py:12-12?"), ("explique as linhas 3 a 9 de src/a.py", "explique src/a.py:3-9"), ("explain lines 3 to 9 of src/a.py", "explain src/a.py:3-9"),
    ("explique src/a.py linha 12", "explique src/a.py:12-12"), ("explique src/a.py, linhas 3-9", "explique src/a.py:3-9"), ("explique src/a.py (linhas 9 a 3)", "explique src/a.py:3-9"),
    ("tem bug nas linhas 3 a 9 do arquivo src/a.py?", "tem bug nas src/a.py:3-9?"), ('explique a linha 2 de "src/b c.py"', 'explique "src/b c.py":2-2'), ("explique a linha 3", "explique a linha 3"),
    ("reescreva em 5 linhas", "reescreva em 5 linhas"), ('File "src/a.py", line 12', 'File "src/a.py", line 12'), ("explique a linha 3 do poema", "explique a linha 3 do poema"), ("", ""),
])
def test_lines_written_in_words(question, marked):
    assert line_context.marked(question) == marked


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    root = tmp_path_factory.mktemp("linhas")
    fixture_repository(root / "repo", FILES, "Linhas")
    return root


def sources(project, question, **settings):
    return Conversation()._prepare(question, ChatSettings(**settings), GitScope(project / "repo", ".", project / "p"))[2].sources


@pytest.mark.parametrize("question, lines", [("o que há na linha 3 de src/a.py?", {3}), ("explique as linhas 3 a 12 de src/a.py", set(range(3, 13))), ("explique src/a.py:3-12", set(range(3, 13))),
                                             ("explique src\\a.py:3-12", set(range(3, 13))), ("explique a linha 18 de src/a.py", {17, 18})])
def test_the_cited_lines_go(project, question, lines):
    found = sources(project, question)
    assert lines <= set(found.lines_by_path[0][1]) and found.paths == ("src/a.py",) and found.size_bytes < 900 and found.notes[0].startswith("linhas citadas na pergunta: src/a.py:")


def test_lines_inside_one_function_bring_the_function(project):
    for question in ("explique as linhas 8 a 9 de src/a.py", "o que faz a linha 8 de src/a.py?"):
        found = sources(project, question)
        assert "def abrir" in found.text and "x + 77" not in found.text and "linhas citadas" not in found.text


def test_lines_of_two_files(project):
    found = sources(project, "compare src/a.py:3-4 e web/a.js:3-4")
    assert found.paths == ("src/a.py", "web/a.js") and "LIMITE" in found.text


def test_a_line_beyond_the_end_says_where_the_file_ends(project):
    with pytest.raises(ValueError, match=r"src/a.py vai até a linha 1519, e a pergunta cita a linha 9000\."):
        sources(project, "o que faz a linha 9000 de src/a.py?")


def test_a_range_beyond_the_budget_says_what_stayed_out(project):
    found = sources(project, "explique as linhas 3 a 400 de src/a.py", budget=3_000)
    assert "as linhas não cabem todas nas fontes" in found.text and {3, 4} <= set(found.lines_by_path[0][1])


def test_a_trace_keeps_its_route(project):
    trace = 'Traceback:\n  File "src/a.py", line 8, in abrir\n    y = x + 11\nTypeError: x'
    assert "linhas citadas" not in sources(project, trace).text and "def abrir" in sources(project, trace).text


def test_a_follow_up_about_a_line(project):
    conversation, scope = Conversation(), GitScope(project / "repo", ".", project / "p")
    first = conversation._prepare("o que faz abrir()?", ChatSettings(), scope)[2].sources
    conversation.approved = True
    conversation.history.append(("o que faz abrir()?", "ok"))
    for question in ("explique a linha 3", "e a linha 8?", "reescreva em 50 linhas"):
        assert conversation._prepare(question, ChatSettings(), scope)[2].sources.text == first.text, question
    assert 700 in conversation._prepare("e a linha 700?", ChatSettings(), scope)[2].sources.lines_by_path[0][1]


@pytest.mark.parametrize("place", ["src/a.py:12:5", "src/a.py:12:5: E501 longa", "src/a.py:12:in fechar", "src/a.py:12.5", "src/a.py:12-13:5", "src/a.py:123456789"])
def test_a_line_with_a_column_never_loses_a_digit(place):
    assert line_context._cited(f"erro em {place}", ("src/a.py",)) == [] == line_context._cited(f"erro ({place})", ("src/a.py",))


@pytest.mark.parametrize("place", ["src/a.py:12:5: TypeError: x", "at fechar (src/a.py:12:5)", "src/a.py:13:9"])
def test_the_error_of_a_compiler_brings_the_function_of_its_line(project, place):
    found = sources(project, f"erro em {place}")
    assert "x + 77" in found.text and "linhas citadas" not in found.text and "import os" not in found.text


@pytest.mark.parametrize("question, cited", [("explique src/a.py:12", (12, None)), ("explique src/a.py:12.", (12, None)), ("src/a.py:12: o que é?", (12, None)), ("src/a.py:12-20, por quê?", (12, 20)), ("`src/a.py`:12-20", (12, 20))])
def test_the_whole_number_is_read(question, cited):
    assert line_context._cited(question, ("src/a.py",)) == [("src/a.py", *cited)]


def test_long_text_is_left_alone():
    for text in ("linha " * 20_000, "a.b" * 30_000, "linhas 1 a " * 10_000):
        assert line_context.marked(text) == text and line_context._cited(text, ()) == []
