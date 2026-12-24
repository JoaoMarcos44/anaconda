"""Markdown answers on a rich terminal keep every word and drop only the markers they draw."""
import re
import time

import pytest

from anaconda_harness import theme
from anaconda_harness.answer_ui import answer_blocks, citation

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


def test_without_colour_the_markers_stay():
    answer = "# Título\n**forte** e `código`\n```python\nx = 1\n```"
    text = shown(answer, PLAIN)
    for marker in ("# Título", "**forte**", "`código`", "```python"):
        assert marker in text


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


def test_an_unclosed_fence_keeps_the_rest_as_code():
    lines = shown("```\n**a**\n# b").splitlines()
    assert lines == ["    **a**", "    # b"]


def test_a_diff_block_has_diff_colours():
    found = styles("```diff\n@@ -1 +1 @@\n-velho\n+novo\n igual\n```")
    assert (found["-velho"], found["+novo"], found["igual"]) == ("class:diff.del", "class:diff.add", "")


def test_tables_align_and_keep_escaped_bars_and_missing_cells():
    lines = shown("| Caso | Valor |\n|---|:-:|\n| a \\| b | `x` |\n| só um |\nfim").splitlines()
    assert [line.rstrip() for line in lines] == ["  Caso   Valor", "  ─────  ─────", "  a | b  x", "  só um", "  fim"]


def test_a_table_wider_than_the_terminal_stays_as_typed():
    answer = f"| {'a' * 40} | {'b' * 40} |\n|---|---|\n| 1 | 2 |"
    assert re.sub(r"\s+", "", shown(answer)) == re.sub(r"\s+", "", answer)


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
                   "-" * 60_000 + "|\n" + "-" * 60_000 + "|", " " * 60_000 + "x", "```\n" * 3000, "| \\" * 20_000 + "\n|-|-|"):
        started = time.perf_counter()
        answer_blocks(answer, COLOUR)
        assert time.perf_counter() - started < 3, answer[:12]


def test_the_first_citation_is_found_anywhere():
    assert citation("sem nada\nveja `src/a.py:12` e b.py:3") == "src/a.py:12"
    assert citation("nada") is None
