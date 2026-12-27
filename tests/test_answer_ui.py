"""Markdown answers on a rich terminal keep every word and drop only the markers they draw."""
import re
import time

import pytest

from anaconda_harness import answer_ui, theme
from anaconda_harness.answer_ui import answer_blocks, citation, codes

COLOUR = theme.Mode(rich=True, color=True, width=60)
PLAIN = theme.Mode(rich=True, color=False, width=60)


def shown(answer, mode=COLOUR):
    return theme.render_text(answer_blocks(answer, mode), mode)


def styles(answer, mode=COLOUR):
    return {text.strip(): style for style, text in theme.render(answer_blocks(answer, mode), mode) if text.strip()}


def test_emphasis_code_and_citations_are_drawn_without_their_markers():
    found = styles("A função `total` usa um **padrão mutável** em src/a.py:4 e `src/b.py:9`.")
    assert found["total"] == found["src/a.py:4"] == found["src/b.py:9"] == "class:accent"
    assert found["padrão mutável"] == "class:title"
    assert "`" not in shown("`total`") and "**" not in shown("**x**")


def test_unclosed_strong_markers_still_allow_citations_and_other_inline_styles():
    prefix = "**a " * 120
    assert answer_ui._inline(prefix + "mod.py:42", COLOUR) == [("", prefix), ("accent", "mod.py:42")]
    for markup, part in (("**ok**", ("title", "ok")), ("*ok*", ("emphasis", "ok")),
                         ("`ok`", ("accent", "ok")), ("[ok](https://example.org)", ("", "ok"))):
        assert part in answer_ui._inline(markup + " " + prefix, COLOUR)


def test_without_colour_the_markers_stay():
    answer = "# Título\n**forte** e `código`\n```python\nx = 1\n```"
    text = shown(answer, PLAIN)
    for marker in ("# Título", "**forte**", "`código`", "```python"):
        assert marker in text


@pytest.mark.parametrize("width", [24, 60])
@pytest.mark.parametrize("language,command", [("en", "/copy"), ("pt", "/copiar")])
def test_no_color_chat_keeps_copy_numbers_and_literal_fences(monkeypatch, language, command, width):
    from anaconda_harness import i18n, terminal_chat

    mode = theme.Mode(rich=True, color=False, unicode=False, width=width)
    monkeypatch.setattr(theme, "mode", lambda: mode)
    answer = "First\n```python\nvalue = 2\n```\nSecond\n~~~\n  plain text\n~~~"
    with i18n.using(language):
        blocks = terminal_chat._answer_blocks({"answer": answer}, "codex", "demo", first=False)
        text = theme.render_text(blocks, mode)
    assert text.count(command + " 1") == text.count(command + " 2") == 1
    assert text.index(command + " 1") < text.index("value = 2") < text.index(command + " 2") < text.index("plain text")
    assert "```python" in text and text.count("```") == text.count("~~~") == 2
    assert all(theme.cells(line) <= width and "\x1b" not in line for line in text.splitlines())
    assert codes(answer) == ["value = 2\n", "  plain text\n"]


@pytest.mark.parametrize("answer", [
    "a*b*c", "2 ** 3 ** 2", "__init__ e _nome_", "** solto", "`aberto", "a ``b` c", "x | y", "#semespaço", "####### sete",
    "-sem espaço", "1.sem espaço", "***", "---", "* ", "| só uma linha |"])
def test_text_that_is_not_markdown_is_unchanged(answer):
    assert re.sub(r"\s+", " ", shown(answer)).strip() == re.sub(r"\s+", " ", answer).strip()


def test_lists_keep_their_order_and_wrap_under_their_text():
    text = shown("1. primeiro item com bastante texto para quebrar a linha no terminal estreito\n   - interno\n10) dez")
    first, second, *_ = text.splitlines()
    assert first.startswith("  1. primeiro") and second.startswith("     ") and not second.startswith("      ")
    assert "     • interno" in text and "  10) dez" in text


def test_code_blocks_keep_indentation_and_nested_fences():
    answer = "- veja:\n  ```python\n  def f():\n      return 1\n  ```\n````md\n```js\n1\n```\n````\nfim **x**"
    lines = shown(answer).splitlines()
    assert "    def f():" in lines and "        return 1" in lines  # the list indentation is not part of the code
    assert "    ```js" in lines and "    ```" in lines
    assert lines[-1] == "  fim x"


@pytest.mark.parametrize("marker", ["```", "~~~"])
@pytest.mark.parametrize(("quote", "indent", "literal_indent", "ending"), [
    ("", "", "    ", "\n"),
    ("", "  ", "     ", "\r\n"),
    ("", "", "\t", "\r\n"),
    ("> ", "  ", "\t\t", "\r\n"),
    ("> ", "\t", "\t", "\n"),
])
def test_indented_fence_is_literal_in_display_copy_and_proposal(marker, quote, indent, literal_indent, ending, monkeypatch):
    from types import SimpleNamespace
    from anaconda_harness import apply_answer, terminal_chat

    rows = ["export function render() { /*", literal_indent + marker, "    hello",
            literal_indent + marker, "  */", '  return "ok";', "}"]
    answer = ending.join([quote + "- src/view.ts:", quote + indent + marker + "ts",
                          *(quote + indent + row for row in rows), quote + indent + marker])
    expected = "\n".join(rows) + "\n"
    assert codes(answer) == [expected]
    assert apply_answer._blocks(answer, complete=True) == [(".ts", expected, "src/view.ts")]

    for mode in (COLOUR, PLAIN):
        output = theme.render_text(answer_blocks(answer, mode, copy_command="/copy"), mode)
        assert output.count("/copy 1") == 1 and "/copy 2" not in output
        assert output.count(marker) >= 2 and "hello" in output

    copied = []
    monkeypatch.setattr(terminal_chat.clipboard, "copy", lambda text: copied.append(text) or True)
    terminal_chat.copy_answer(SimpleNamespace(last_answer=answer), "1")
    assert copied == [expected]


@pytest.mark.parametrize("marker", ["```", "~~~"])
@pytest.mark.parametrize("extra", range(4))
@pytest.mark.parametrize(("quote", "indent"), [("", ""), ("", "  "), ("> ", "\t")])
def test_fence_closes_at_up_to_three_columns_beyond_its_margin(marker, extra, quote, indent):
    answer = "\n".join([
        quote + indent + marker + "js", quote + indent + "const x = 1;",
        quote + indent + " " * extra + marker, "~~~py", "print(2)", "~~~",
    ])
    assert codes(answer) == ["const x = 1;\n", "print(2)\n"]


@pytest.mark.parametrize("marker", ["```", "~~~"])
@pytest.mark.parametrize(("indent", "closer"), [("  ", ""), ("\t", " ")])
def test_a_closing_fence_can_have_less_indentation_than_its_opening(marker, indent, closer):
    answer = "\n".join([indent + marker + "js", indent + "const x = 1;", closer + marker])
    assert codes(answer) == ["const x = 1;\n"]


def test_an_unclosed_fence_keeps_the_rest_as_code():
    lines = shown("```\n**a**\n# b").splitlines()
    assert lines == ["    **a**", "    # b"]


def test_a_diff_block_has_diff_colours():
    found = styles("```diff\n@@ -1 +1 @@\n-velho\n+novo\n igual\n```")
    assert (found["-velho"], found["+novo"], found["igual"]) == ("class:diff.del", "class:diff.add", "")


def test_tables_align_and_keep_escaped_bars_and_missing_cells():
    lines = shown("| Caso | Valor |\n|---|:-:|\n| a \\| b | `x` |\n| só um |\nfim").splitlines()
    assert [line.rstrip() for line in lines] == ["  Caso   Valor", "  ─────  ─────", "  a | b  x", "  só um", "  fim"]


def test_a_table_wider_than_the_terminal_wraps_inside_its_columns():
    lines = shown("| Arquivo | Problema | Linha |\n|---|---|--:|\n| src/loja.py | aceita desconto acima de cem e devolve um valor negativo | 12 |\n| b.py | nada | 3 |").splitlines()
    assert [line.rstrip() for line in lines] == [
        "  Arquivo      Problema                                Linha", "  ───────────  ──────────────────────────────────────  ─────", "  src/loja.py  aceita desconto acima de cem e devolve     12",
        "               um valor negativo", "", "  b.py         nada                                        3"]


@pytest.mark.parametrize("line, cells", [("| a | b |", ["a", "b"]), ("a | b", ["a", "b"]), ("| a | |", ["a", ""]), ("| a |  | c |", ["a", "", "c"]), ("||a||", ["", "a", ""]), ("| \\| |", ["|"]), ("| x \\|", ["x |"]), ("|", [""])])
def test_the_cells_of_a_row(line, cells):
    assert answer_ui._row(line) == cells


def test_a_table_becomes_a_list_in_a_narrow_terminal():
    narrow = theme.Mode(rich=True, color=True, width=30)
    lines = shown("| Arquivo | Problema | Linha |\n|---|---|---|\n| src/loja.py | aceita desconto acima de cem | 12 |\n| b.py | | 3 |", narrow).splitlines()
    assert lines == ["  Arquivo", "  src/loja.py", "    Problema: aceita desconto", "      acima de cem", "    Linha: 12", "", "  b.py", "    Linha: 3"]


def test_every_word_of_a_wide_table_stays():
    answer = f"| {'a' * 40} | {'b' * 40} |\n|---|---|\n| um<br>dois | `x` |"
    text = re.sub(r"\s+", "", shown(answer))
    assert text.count("a") == 40 and text.count("b") == 40 and "umdois" in text and "x" in text
    assert "|" in shown(answer, PLAIN) or "um" in shown(answer, PLAIN)


def test_numbers_align_to_the_right_when_the_table_says_so():
    lines = shown("| n | v |\n|--:|---|\n| 5 | a |\n| 1234 | b |").splitlines()
    assert lines[0] == "     n  v" and lines[2] == "     5  a" and lines[3] == "  1234  b"


def test_a_quote_keeps_its_bar_on_every_line():
    lines = shown("> uma citação comprida que passa da largura do terminal e continua\n> fim\n>> dentro").splitlines()
    assert len(lines) == 4 and all(line.startswith("  │ ") for line in lines) and lines[-1] == "  │ │ dentro"
    assert shown("> a", PLAIN).strip() == "> a"


@pytest.mark.parametrize("mode,bar", [(COLOUR, "│ "), (PLAIN, "> ")])
def test_quoted_code_keeps_its_margin_and_number_without_formatting_the_source(mode, bar):
    answer = ("Intro\r\n> > ~~~python\r\n>> if ready:\r\n> > \tprint('**literal**')\r\n"
              ">> ~~~\r\nThen\r\n```go\r\nfunc done() {}\r\n```")
    text = theme.render_text(answer_blocks(answer, mode, copy_command="/copy"), mode)
    assert text.count("/copy 1") == text.count("/copy 2") == 1
    assert bar * 2 + "  if ready:" in text and "print('**literal**')" in text
    assert codes(answer) == ["if ready:\n\tprint('**literal**')\n", "func done() {}\n"]
    if not mode.color:
        assert "> > ~~~python" in text and "> > ~~~\n" in text


def test_a_quote_can_end_before_its_fence_without_swallowing_the_next_proposal():
    from anaconda_harness import apply_answer

    answer = "> src/old.go\n> ```go\n> func old() {}\nUse src/new.ts\n~~~ts\nconst x = 1\n~~~"
    assert codes(answer) == ["func old() {}\n", "const x = 1\n"]
    assert apply_answer._blocks(answer, complete=True) == [
        (".go", "", "src/old.go"), (".ts", "const x = 1\n", "src/new.ts"),
    ]
    assert "  Use src/new.ts" in shown(answer).splitlines()


def test_quote_markers_inside_code_and_shorter_fences_are_literal():
    answer = "> ````md\n> > quoted\n> ```\n>\n> ````\n~~~sh\n> output.txt\n~~~"
    assert codes(answer) == ["> quoted\n```\n\n", "> output.txt\n"]


def test_emphasis_and_links():
    assert styles("um *termo* novo")["termo"] == "class:emphasis" and shown("um *termo* novo").strip() == "um termo novo"
    assert shown("[a doc](https://x.dev/y)").strip() == "a doc (https://x.dev/y)" and shown("[https://x.dev](https://x.dev)").strip() == "https://x.dev"
    for text in ("a*b*c", "2 * 3 * 4", "src/*.py e *.js", "[x](javascript:alert(1))", "[x](y)", "![img](https://x.dev/a.png)", "f[i](https://x.dev)", "\\*a\\*"):
        assert shown(text).strip() == text


def test_each_code_block_has_its_number():
    answer = "a\n```go\nfunc A() {\n\treturn 1\n}\n```\n- b\n  ```\n  x\n    y\n  ```\n```diff\n-a\n```\n```py\nsem fim"
    text = theme.render_text(answer_blocks(answer, COLOUR, copy_command="/copiar"), COLOUR)
    assert [line.strip() for line in text.splitlines() if "/copiar" in line] == ["go  /copiar 1", "/copiar 2", "diff  /copiar 3", "py  /copiar 4"]
    assert codes(answer) == ["func A() {\n\treturn 1\n}\n", "x\n  y\n", "-a\n", "sem fim\n"] and codes("nada") == [] and codes("```\n```") == [""]
    assert codes("\t```\n\tx\n\t\ty\n\t```") == ["x\n\ty\n"]
    assert codes("  ```\n\tx\n  ```") == ["  x\n"]


@pytest.mark.parametrize("indent,whitespace,expected", [
    ("  ", "\t", "  "), (" ", "\t", "   "), ("   ", " \t", " "),
    ("  ", "  \t", "\t"), ("  ", "\t\t", "  \t"), ("\t", "\t\t", "\t"),
])
def test_display_and_copy_agree_when_a_tab_crosses_the_list_indent(indent, whitespace, expected):
    answer = f"1. Try this\r\n{indent}```python\r\n{indent}if ready:\r\n{whitespace}run()\r\n{indent}```"
    block, = codes(answer)
    assert block == f"if ready:\n{expected}run()\n"
    compile(block, "<copied Python>", "exec")
    for mode in (COLOUR, PLAIN):
        lines = shown(answer, mode).splitlines()
        assert "    " + expected.expandtabs(4) + "run()" in lines


def test_tab_indented_blocks_use_the_same_language_and_number_for_a_proposal():
    from anaconda_harness import apply_answer

    answer = "One src/a.go\n\t~~~go\n\tfunc main() {}\n\t~~~\nTwo src/b.ts\n```ts\nconst x = 1\n```"
    assert codes(answer) == ["func main() {}\n", "const x = 1\n"]
    assert apply_answer._blocks(answer, complete=True) == [
        (".go", "func main() {}\n", "src/a.go"),
        (".ts", "const x = 1\n", "src/b.ts"),
    ]


def test_repeated_cells_share_wraps_only_for_the_same_style_width_and_table(monkeypatch):
    calls = []
    lines = theme._lines

    def count(parts, width, cont):
        calls.append((tuple(parts), width))
        return lines(parts, width, cont)

    monkeypatch.setattr(theme, "_lines", count)
    text = "word " * 6
    header, body = [("title", text)], [("", text)]
    grid = [[header, header], [body, body], [body, body]]
    for _ in range(2):
        calls.clear()
        answer_ui._wrapped(grid, [12, 18], COLOUR, ())
        assert calls == [(tuple(cell), width) for cell in (header, body) for width in (12, 18)]


def test_a_code_block_ends_a_table():
    lines = shown("| a |\n|---|\n| b |\n```x|y\nz\n```").splitlines()
    assert [line.strip() for line in lines] == ["a", "─", "b", "x|y", "z"]


def test_wide_characters_count_their_cells():
    lines = shown("| 名前 | x |\n|---|---|\n| ab | y |").splitlines()
    assert lines[0].index("x") + 2 == lines[2].index("y")  # two characters of two cells each


def test_controls_stay_escaped_and_no_word_is_lost():
    answer = "ok \x1b[31mvermelho\x1b[0m\n| a\x07 | b |\n|---|---|\n| \u202ec | d |\n```\n\x1b]0;t\x07\n```"
    text = shown(answer)
    assert "\x1b" not in text and "\x07" not in text and "\u202e" not in text
    assert text.count("\\u001b") == 3 and "\\u202e" in text


@pytest.mark.parametrize("width", [8, 12, 20, 33])
def test_every_line_fits_a_narrow_terminal(width):
    mode = theme.Mode(rich=True, color=True, width=width)
    answer = ("# Um título bem comprido\n1. item com `codigo_muito_comprido_sem_quebra`\n| a | b |\n|---|---|\n| 1 | 2 |\n"
              "```py\nlinha_de_codigo_muito_comprida = 1\n```\n名前がとても長い行です")
    for line in shown(answer, mode).splitlines():
        assert theme.cells(line) <= width, line


def test_hostile_answers_render_in_linear_time():
    for answer in ("`" * 100_000, "**" * 50_000, ("`a" * 990 + "\n") * 50, ("**a " * 490 + "\n") * 50, "|" * 100_000 + "\n|-|",
                   "|a" * 900 + "\n" + "|-" * 900 + "|\n" + ("|b" * 900 + "\n") * 60, "- " * 50_000, "#" * 100_000,
                   "-" * 60_000 + "|\n" + "-" * 60_000 + "|", " " * 60_000 + "x", "```\n" * 3000, ("[a](https://x" * 180 + "\n") * 40, ("*a " * 600 + "\n") * 40, ("[" * 1900 + "\n") * 40, "> " * 50_000, "| a |\n|---|\n" + ("| " + "b " * 900 + "|\n") * 150, "| \\" * 20_000 + "\n|-|-|"):
        started = time.perf_counter()
        answer_blocks(answer, COLOUR, copy_command="/copiar")
        codes(answer)
        assert time.perf_counter() - started < 3, answer[:12]


def test_the_first_citation_is_found_anywhere():
    assert citation("sem nada\nveja `src/a.py:12` e b.py:3") == "src/a.py:12"
    assert citation("nada") is None
