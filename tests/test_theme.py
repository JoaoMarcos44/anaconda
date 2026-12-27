"""The shared terminal renderer: plain output stays byte-identical, rich output is safe and fits."""
from __future__ import annotations

import io
import os
import sys
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import pytest
from prompt_toolkit.utils import get_cwidth

from anaconda_harness import theme


class FakeStream(io.StringIO):
    def __init__(self, tty=True, encoding=None):
        super().__init__()
        self._tty = tty
        self._encoding = encoding

    def isatty(self):
        return self._tty

    @property
    def encoding(self):
        return self._encoding


ATTACK = "repo\x1b[2J\u202eoculto\ud800"
COMMAND_ROWS = (
    ("/ajuda [COMANDO|GRUPO]", "mostrar os comandos disponíveis ou a ajuda de um comando ou grupo"),
    ("/login [entrar|codex [entrar]|claude-code]", "consultar"),
    ("/sair", "encerrar"),
)
SAMPLE = (
    theme.Title("Plano offline", note="3 itens"),
    theme.Field("Repositório", "C:/um/caminho/bem/longo/que/precisa/quebrar/em/varias/linhas"),
    theme.Field("Escopo", "src"),
    theme.Item("primeiro item com texto comprido que quebra na largura"),
    theme.Note("tudo certo", "ok"),
    theme.Note("cuidado com isto", "warn"),
    theme.Note("falhou", "error"),
    theme.Line("+ linha adicionada ao arquivo de exemplo", "diff.add"),
    theme.Commands(COMMAND_ROWS),
    theme.Meter(7, 100, "orçamento"),
)


def rich(width, *, unicode=True, color=False):
    return theme.Mode(rich=True, color=color, unicode=unicode, width=width)


PLAIN = theme.Mode(rich=False, color=False, unicode=True, width=80)


class PlainModeTests(unittest.TestCase):
    def legacy(self, func):
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            func()
        return buffer.getvalue()

    def emitted(self, *blocks):
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            theme.emit(*blocks)
        return buffer.getvalue()

    def test_each_block_matches_the_legacy_print(self):
        cases = [
            (theme.Title("Plano offline"), lambda: print("\nPlano offline")),
            (theme.Title("Cabeçalho", lead=False), lambda: print("Cabeçalho")),
            (theme.Field("Modelo", "gpt"), lambda: print("Modelo: gpt")),
            (theme.Field("chave", "valor", indent="  "), lambda: print("  chave: valor")),
            (theme.Item("item"), lambda: print("  - item")),
            (theme.Note("a\nb", "warn"), lambda: print("a\nb")),
            (theme.Line("@@ -1 +1 @@", "diff.hunk"), lambda: print("@@ -1 +1 @@")),
        ]
        for block, legacy in cases:
            with self.subTest(block=block):
                self.assertEqual(self.emitted(block), self.legacy(legacy))

    def test_command_table_matches_legacy_help_columns(self):
        def legacy():
            for usage, description in COMMAND_ROWS:
                print(f"  {usage:<29} {description}")
        self.assertEqual(self.emitted(theme.Commands(COMMAND_ROWS)), self.legacy(legacy))
        narrow = theme.Commands((("/a", "b"),), column=18)
        self.assertEqual(self.emitted(narrow), f"  {'/a':<18} b\n")

    def test_stacked_commands_unglue_only_overflowing_usages(self):
        text = self.emitted(theme.Commands(COMMAND_ROWS, stack=True))
        self.assertEqual(text, f"  {COMMAND_ROWS[0][0]:<29} {COMMAND_ROWS[0][1]}\n"
                               f"  {COMMAND_ROWS[1][0]}\n  {'':<29} consultar\n  {'/sair':<29} encerrar\n")

    def test_field_tone_and_spans_keep_plain_text(self):
        self.assertEqual(self.emitted(theme.Field("Permitido", "sim", tone="ok")), "Permitido: sim\n")
        spans = theme.Spans((("accent", "id"), ("muted", " · "), ("", ATTACK)))
        self.assertEqual(self.emitted(spans), "id · " + theme.safe_text(ATTACK) + "\n")

    def test_meter_prints_nothing_in_plain_mode(self):
        self.assertEqual(self.emitted(theme.Meter(1, 2, "orçamento")), "")

    def test_stdout_is_resolved_at_call_time(self):
        first, second = io.StringIO(), io.StringIO()
        with redirect_stdout(first):
            theme.emit(theme.Note("um"))
        with redirect_stdout(second):
            theme.emit(theme.Note("dois"))
        self.assertEqual((first.getvalue(), second.getvalue()), ("um\n", "dois\n"))

    def test_explicit_stream_is_used(self):
        stream = io.StringIO()
        with redirect_stdout(io.StringIO()) as out:
            theme.emit(theme.Note("erro"), stream=stream)
        self.assertEqual(stream.getvalue(), "erro\n")
        self.assertEqual(out.getvalue(), "")

    def test_plain_escapes_terminal_controls(self):
        text = theme.render_text([theme.Field("Repo", ATTACK), theme.Note(ATTACK + "\nfim")], PLAIN)
        self.assertNotIn("\x1b", text)
        self.assertNotIn("\u202e", text)
        self.assertIn(r"\u001b[2J\u202eoculto\ud800", text)
        self.assertIn("\nfim", text)


class ModeTests(unittest.TestCase):
    def test_tty_is_rich_and_colored(self):
        with patch.dict(os.environ, {"TERM": "xterm"}):
            m = theme.mode(FakeStream(tty=True))
        self.assertTrue(m.rich and m.color)

    def test_pipe_is_plain(self):
        m = theme.mode(FakeStream(tty=False))
        self.assertFalse(m.rich or m.color)

    def test_default_stream_is_current_stdout(self):
        with patch.object(sys, "stdout", FakeStream(tty=True)), patch.dict(os.environ, {"TERM": "xterm"}):
            self.assertTrue(theme.mode().rich)
        with patch.object(sys, "stdout", FakeStream(tty=False)):
            self.assertFalse(theme.mode().rich)

    def test_dumb_terminal_is_plain(self):
        with patch.dict(os.environ, {"TERM": "dumb"}):
            self.assertFalse(theme.mode(FakeStream(tty=True)).rich)

    def test_force_color_never_enables_rich_on_pipes(self):
        # D1: only a real TTY is rich; FORCE_COLOR into a pipe used to leak ANSI into JSON.
        with patch.dict(os.environ, {"FORCE_COLOR": "1", "TERM": "xterm"}):
            m = theme.mode(FakeStream(tty=False))
        self.assertFalse(m.rich or m.color)

    def test_no_color_keeps_rich_layout_on_a_tty(self):
        with patch.dict(os.environ, {"FORCE_COLOR": "1", "NO_COLOR": "1", "TERM": "xterm"}):
            m = theme.mode(FakeStream(tty=True))
        self.assertTrue(m.rich)
        self.assertFalse(m.color)

    def test_mode_defaults(self):
        self.assertEqual(theme.Mode(rich=True), theme.Mode(True, False, True, theme.MAX_WIDTH))

    def test_width_follows_columns_with_ceiling(self):
        for platform, usable in [("win32", 39), ("linux", 40)]:
            with self.subTest(platform=platform), patch.object(sys, "platform", platform):
                with patch.dict(os.environ, {"COLUMNS": "40"}):
                    self.assertEqual(theme.mode(FakeStream()).width, usable)
                with patch.dict(os.environ, {"COLUMNS": "250"}):
                    self.assertEqual(theme.mode(FakeStream()).width, 100)

    def test_encoding_decides_unicode(self):
        self.assertTrue(theme.mode(FakeStream(encoding="utf-8")).unicode)
        self.assertFalse(theme.mode(FakeStream(encoding="cp1252")).unicode)
        self.assertFalse(theme.mode(FakeStream(encoding="ascii")).unicode)

    def test_glyph_fallbacks(self):
        ascii_mode = rich(80, unicode=False)
        expected = {"bullet": "-", "dot": "|", "rule": "-", "prompt": ">", "ok": "ok", "error": "x",
                    "warn": "!", "ellipsis": "...", "marker": ">", "meter.full": "#", "meter.empty": "."}
        for name, fallback in expected.items():
            self.assertEqual(theme.glyph(name, ascii_mode), fallback)
        self.assertEqual(theme.glyph("bullet", rich(80)), "•")


class RichLayoutTests(unittest.TestCase):
    def test_fields_align_without_colons(self):
        text = theme.render_text([theme.Field("Repositório", "repo"), theme.Field("Escopo", "src")], rich(80))
        self.assertEqual(text, "Repositório  repo\nEscopo       src\n")

    def test_items_notes_and_title(self):
        text = theme.render_text([theme.Title("Plano"), theme.Item("um"), theme.Note("feito", "ok"),
                                  theme.Note("falha", "error")], rich(80))
        self.assertEqual(text, "\n▸ Plano\n  • um\n✓ feito\n✗ falha\n")

    def test_ascii_fallback_has_only_ascii(self):
        text = theme.render_text(SAMPLE, rich(40, unicode=False))
        for glyph in "•·─›✓✗…▸◆█░▕▏":
            self.assertNotIn(glyph, text)
        self.assertIn("  - primeiro", text)
        self.assertIn("ok tudo certo", text)
        self.assertIn("[#", text)

    def test_no_line_exceeds_narrow_widths(self):
        for width in (20, 40, 100):
            for unicode in (True, False):
                with self.subTest(width=width, unicode=unicode):
                    text = theme.render_text(SAMPLE, rich(width, unicode=unicode))
                    for line in text.splitlines():
                        self.assertLessEqual(get_cwidth(line), width, line)

    def test_data_wraps_instead_of_truncating(self):
        path = "C:/um/caminho/bem/longo/que/precisa/quebrar/em/varias/linhas"
        text = theme.render_text([theme.Field("Repositório", path)], rich(30))
        self.assertNotIn("…", text)
        self.assertEqual("".join(line.strip() for line in text.replace("Repositório", "").splitlines()), path)

    def test_command_table_wraps_and_overflows(self):
        text = theme.render_text([theme.Commands(COMMAND_ROWS)], rich(60))
        lines = text.splitlines()
        self.assertTrue(lines[0].startswith("  /ajuda [COMANDO|GRUPO] "))
        desc_x = lines[0].index("mostrar")
        self.assertEqual(desc_x, 2 + 29 + 2)  # column 1 capped at Commands.column
        self.assertEqual(lines[1][:desc_x].strip(), "")  # description continues in column 2
        overflow = lines.index("  /login [entrar|codex [entrar]|claude-code]")
        self.assertEqual(lines[overflow + 1].strip(), "consultar")
        self.assertEqual(lines[overflow + 1].index("consultar"), desc_x)

    def test_compact_table_uses_narrow_columns_only_when_every_hint_fits(self):
        rows = (("/item", "Small"), ("/other", "Read 試験"))
        regular = theme.Commands(rows, indent="")
        compact = theme.Commands(rows, indent="", compact=True)
        self.assertEqual(len(theme.render_text([regular], rich(17)).splitlines()), 4)
        self.assertEqual(theme.render_text([compact], rich(17)).splitlines(), ["/item   Small", "/other  Read 試験"])
        self.assertEqual(len(theme.render_text([compact], rich(16)).splitlines()), 4)
        self.assertEqual(theme.render_text([compact], PLAIN), theme.render_text([regular], PLAIN))

    def test_command_table_stacks_on_narrow_terminal(self):
        lines = theme.render_text([theme.Commands(COMMAND_ROWS)], rich(40)).splitlines()
        self.assertEqual(lines[0], "  /ajuda [COMANDO|GRUPO]")
        self.assertTrue(lines[1].startswith("    mostrar"))

    def test_rich_escapes_terminal_controls_in_every_block(self):
        blocks = [theme.Title(ATTACK, note=ATTACK), theme.Field(ATTACK, ATTACK), theme.Item(ATTACK),
                  theme.Note(ATTACK, "warn"), theme.Line(ATTACK, "diff.del"), theme.Commands(((ATTACK, ATTACK),)),
                  theme.Meter(1, 2, ATTACK)]
        for width in (20, 100):
            fragments = theme.render(blocks, rich(width))
            for style, text in fragments:
                self.assertNotIn("\x1b", text)
                self.assertNotIn("\u202e", text)
                self.assertNotIn("\ud800", text)
                self.assertTrue(style == "" or style.startswith("class:"))

    def test_field_tone_adds_coloured_glyph_or_mutes_value(self):
        fragments = theme.render([theme.Field("Permitido", "sim", tone="ok"),
                                  theme.Field("Modelo", "indisponível", tone="muted")], rich(80))
        self.assertEqual("".join(t for _, t in fragments), "Permitido  ✓ sim\nModelo     indisponível\n")
        self.assertIn(("class:ok", "✓ "), fragments)
        self.assertIn(("class:muted", "indisponível"), fragments)

    def test_spans_wrap_with_hang_and_keep_styles(self):
        parts = (("accent", "injecao"), ("muted", " · "), ("", "palavra " * 12 + ATTACK))
        for width in (20, 40):
            fragments = theme.render([theme.Spans(parts, hang=4)], rich(width))
            text = "".join(t for _, t in fragments)
            lines = text.splitlines()
            self.assertTrue(lines[0].startswith("injecao · "))
            self.assertTrue(all(line.startswith("    ") for line in lines[1:]))
            for line in lines:
                self.assertLessEqual(get_cwidth(line), width)
            self.assertIn(("class:accent", "injecao"), fragments)
            self.assertNotIn("\x1b", text)
            self.assertEqual("".join(text.split()),  # nothing dropped but break spaces
                             "".join(("injecao · " + "palavra " * 12 + theme.safe_text(ATTACK)).split()))

    def test_meter_shows_proportion(self):
        self.assertEqual(theme.render_text([theme.Meter(7, 100, "orçamento")], rich(80)),
                         "  orçamento  ▕█░░░░░░░░░▏ 7%\n")
        self.assertIn("0%", theme.render_text([theme.Meter(5, 0)], rich(80)))


class EmitTests(unittest.TestCase):
    def test_force_color_into_a_pipe_prints_plain_text(self):
        stream = FakeStream(tty=False)
        with patch.dict(os.environ, {"FORCE_COLOR": "1", "TERM": "xterm"}):
            theme.emit(theme.Field("Modelo", "gpt"), theme.Meter(1, 2), stream=stream)
        self.assertEqual(stream.getvalue(), "Modelo: gpt\n")

    def test_no_color_keeps_rich_layout_without_ansi(self):
        stream = FakeStream(tty=True)
        with patch.dict(os.environ, {"TERM": "xterm", "NO_COLOR": "1", "COLUMNS": "80"}):
            theme.emit(theme.Field("Modelo", "gpt"), theme.Item("um"), stream=stream)
        self.assertEqual(stream.getvalue(), "Modelo  gpt\n  • um\n")

    def test_tty_with_ascii_encoding_uses_fallback_glyphs(self):
        stream = FakeStream(tty=True, encoding="cp1252")
        with patch.dict(os.environ, {"TERM": "xterm", "NO_COLOR": "1"}):
            theme.emit(theme.Item("um"), theme.Note("ok", "ok"), stream=stream)
        self.assertEqual(stream.getvalue(), "  - um\nok ok\n")

    def test_dumb_terminal_prints_plain_text(self):
        stream = FakeStream(tty=True)
        with patch.dict(os.environ, {"TERM": "dumb"}):
            theme.emit(theme.Field("Modelo", "gpt"), stream=stream)
        self.assertEqual(stream.getvalue(), "Modelo: gpt\n")


def _luminance(hex_color):
    channels = [int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


class StyleTests(unittest.TestCase):
    def test_style_defines_every_token(self):
        names = {name for name, _ in theme.STYLE.style_rules}
        for token in ("brand", "title", "accent", "label", "muted", "ok", "warn", "error", "info",
                      "diff.add", "diff.del", "diff.hunk", "bottom-toolbar", "completion-menu.completion"):
            self.assertIn(token, names)

    def test_bar_pairs_have_readable_contrast(self):
        for name, spec in theme.BAR_STYLES.items():
            parts = spec.split()
            fg = [p for p in parts if p.startswith("#")]
            bg = [p[3:] for p in parts if p.startswith("bg:#")]
            if not (fg and bg):
                continue
            light, dark = sorted((_luminance(fg[0]), _luminance(bg[0])), reverse=True)
            with self.subTest(name=name):
                self.assertGreaterEqual((light + 0.05) / (dark + 0.05), 4.5)


def _lines_of(blocks, width, **kwargs):
    return theme.render_text(blocks, rich(width, **kwargs)).splitlines()


class SubtitleAlignmentAndMeterTests(unittest.TestCase):
    def test_subtitle_plain_has_no_leading_newline(self):
        self.assertEqual(theme.render_text([theme.Title("Omitidos do contexto", note="2", level=2)], PLAIN),
                         "Omitidos do contexto · 2\n")
        self.assertEqual(theme.render_text([theme.Title("Arquivos", level=2, lead=True)], PLAIN), "Arquivos\n")

    def test_subtitle_rich_has_no_marker_and_muted_note(self):
        blocks = [theme.Field("Modelo", "gpt"), theme.Title("Arquivos selecionados", note="3", level=2),
                  theme.Item("a.py")]
        fragments = theme.render(blocks, rich(80))
        text = "".join(t for _, t in fragments)
        self.assertEqual(text, "Modelo  gpt\n\nArquivos selecionados  3\n  • a.py\n")
        self.assertIn(("class:title", "Arquivos selecionados"), fragments)
        self.assertIn(("class:muted", "  3"), fragments)
        # Right after a title, a subtitle gets no extra blank line.
        self.assertEqual(theme.render_text([theme.Title("Plano"), theme.Title("Sub", level=2)], rich(80)),
                         "\n▸ Plano\nSub\n")

    def test_fields_share_one_column_across_interruptions(self):
        blocks = [theme.Field("ID", "x"), theme.Note("aviso", "warn"), theme.Item("item"),
                  theme.Meter(1, 2), theme.Title("Sub", level=2), theme.Field("Observações", "4"),
                  theme.Title("Outra seção"), theme.Field("A", "1")]
        lines = _lines_of(blocks, 80)
        self.assertEqual(lines[0], "ID           x")
        self.assertIn("Observações  4", lines)
        self.assertEqual(lines[-1], "A  1")  # a level-1 Title starts a new alignment scope

    def test_meter_sits_at_the_value_column_with_tones(self):
        blocks = [theme.Field("Orçamento", "70 de 100 bytes"), theme.Meter(70, 100)]
        lines = _lines_of(blocks, 80)
        self.assertEqual(lines[1].index("▕"), lines[0].index("70"))
        tones = {used: theme.render([theme.Meter(used, 100)], rich(80)) for used in (50, 80, 120)}
        self.assertIn(("class:accent", "█████"), tones[50])
        self.assertIn(("class:warn", "████████"), tones[80])
        self.assertIn(("class:error", "██████████"), tones[120])
        self.assertIn("120%", "".join(t for _, t in tones[120]))

    def test_meter_is_omitted_when_it_cannot_fit(self):
        # The bar "▕█████░░░░░▏ 50%" takes 16 cells.
        self.assertEqual(theme.render([theme.Meter(1, 2, "orçamento")], rich(15)), [])
        self.assertTrue(theme.render_text([theme.Meter(1, 2)], rich(16)).strip())

    def test_state_glyph_stays_with_its_value_on_narrow_widths(self):
        for width in range(8, 31):
            for unicode in (True, False):
                field = theme.Field("Rótulo muito comprido que passa do teto", "valor", tone="ok")
                lines = _lines_of([field], width, unicode=unicode)
                mark = "✓" if unicode else "ok"
                with self.subTest(width=width, unicode=unicode):
                    self.assertFalse(any(line.strip() == mark for line in lines), lines)
                    self.assertTrue(any(line.strip().startswith(mark + " ") for line in lines), lines)


class LineAndCommandTests(unittest.TestCase):
    def test_line_wraps_prose_by_word(self):
        text = "Use /perguntar para fazer a pergunta ao modelo selecionado agora"
        for line in _lines_of([theme.Line(text, "muted")], 20):
            for word in line.split():
                self.assertIn(word, text.split())

    def test_line_keeps_leading_indent_on_continuations(self):
        lines = _lines_of([theme.Line("  chamada um dois tres quatro cinco seis sete")], 20)
        self.assertTrue(all(line.startswith("  ") for line in lines))

    def test_hard_line_keeps_style_and_marks_continuations(self):
        diff = "+    encoding = getattr(sys.stdout, 'encoding', None) or 'utf-8'"
        for unicode, marker in ((True, "┆"), (False, ":")):
            fragments = theme.render([theme.Line(diff, "diff.add", hard=True)], rich(30, unicode=unicode))
            lines = "".join(t for _, t in fragments).splitlines()
            self.assertTrue(lines[0].startswith("+    encoding"))
            self.assertTrue(all(line.startswith(marker) for line in lines[1:]))
            self.assertEqual(lines[0] + "".join(line[1:] for line in lines[1:]), diff)
            self.assertIn(("class:muted", marker), fragments)
            self.assertEqual({s for s, t in fragments if t.strip() and t != marker}, {"class:diff.add"})
            self.assertTrue(all(get_cwidth(line) <= 30 for line in lines))

    def test_fixed_command_column_and_default_description_colour(self):
        rows = (("/sair", "encerrar a sessão"),)
        lines = _lines_of([theme.Commands(rows, column=29, fixed=True)], 80)
        self.assertEqual(lines[0].index("encerrar"), 2 + 29 + 2)
        self.assertEqual(_lines_of([theme.Commands(rows)], 80)[0].index("encerrar"), 2 + 5 + 2)
        fragments = theme.render([theme.Commands((("/ler CAMINHO", "ler um arquivo"),))], rich(80))
        self.assertIn(("class:accent", "/ler"), fragments)
        self.assertIn(("class:muted", " CAMINHO"), fragments)
        self.assertIn(("", "ler um arquivo"), fragments)
        self.assertEqual(theme.render_text([theme.Commands(rows, fixed=True)], PLAIN),
                         theme.render_text([theme.Commands(rows)], PLAIN))

    def test_public_wrap_and_cells(self):
        self.assertEqual(theme.cells("日本a"), 5)
        self.assertEqual(theme.wrap("faça a pergunta", 8), ["faça a", "pergunta"])
        self.assertEqual(theme.wrap("abcdef", 4, hard=True), ["abcd", "ef"])
        self.assertEqual(theme.wrap("a\n\nb", 4), ["a", "", "b"])
        # A path longer than the line breaks after a folder and stays beside its bullet.
        self.assertEqual(theme.wrap("• src/main/java/loja/Pedido.java linha 3", 24), ["• src/main/java/loja/", "Pedido.java linha 3"])
        self.assertEqual(theme.wrap("veja src/main/java/loja/Pedido.java", 24), ["veja", "src/main/java/loja/", "Pedido.java"])
        self.assertEqual(theme.wrap("a/" + "b" * 12, 8), ["a/bbbbbb", "bbbbbb"])
        self.assertEqual(theme.wrap("responsible-disclosure", 16), ["responsible-", "disclosure"])
        self.assertEqual(theme.wrap("responsible-disclosure", 16, hard=True), ["responsible-disc", "losure"])
        self.assertEqual(theme.wrap("a-longword", 8), ["a-longwo", "rd"])
        self.assertEqual(theme.wrap("folder/one-two.txt", 12), ["folder/", "one-two.txt"])


FUZZ = (
    theme.Title("Plano offline com um título comprido", note="12 itens selecionados"),
    theme.Title("Omitidos do contexto", note="2", level=2),
    theme.Field("Repositório", "C:/um/caminho/bem/longo/que/precisa/quebrar"),
    theme.Field("Um rótulo enorme acima do teto de vinte e dois", "valor", tone="warn"),
    theme.Field("ok", "sim", tone="ok"),
    theme.Meter(95, 100, "orçamento usado"),
    theme.Item("item com texto comprido que quebra " + ATTACK),
    theme.Note("cuidado com isto que é longo", "error"),
    theme.Line("+ linha adicionada ao arquivo de exemplo bem longa", "diff.add", hard=True),
    theme.Line("prosa que precisa quebrar por palavra em telas estreitas", "muted"),
    theme.Commands(COMMAND_ROWS, fixed=True),
    theme.Spans((("accent", "id"), ("muted", " · "), ("", "palavra " * 6)), hang=4),
)


class NarrowWidthFuzzTests(unittest.TestCase):
    def test_no_line_exceeds_widths_8_to_30(self):
        for width in range(8, 31):
            for unicode in (True, False):
                with self.subTest(width=width, unicode=unicode):
                    for line in _lines_of(FUZZ, width, unicode=unicode):
                        self.assertLessEqual(get_cwidth(line), width, repr(line))


def test_rich_tty_defaults_to_rich_without_colour(rich_tty, capsys):
    assert theme.mode().rich and not theme.mode().color
    theme.emit(theme.Field("Modelo", "gpt"), theme.Item("um"))
    assert capsys.readouterr().out == "Modelo  gpt\n  • um\n"


@pytest.mark.parametrize("rich_tty", [{"width": 40, "unicode": False}], indirect=True)
def test_rich_tty_indirect_parametrization(rich_tty, capsys):
    assert theme.mode() == theme.Mode(rich=True, color=False, unicode=False, width=40)
    theme.emit(theme.Item("um"))
    assert capsys.readouterr().out == "  - um\n"


def test_rich_tty_colour_writes_ansi_styles_from_our_tokens(rich_tty):
    assert rich_tty(color=True) == theme.Mode(rich=True, color=True, unicode=True, width=80)
    stream = FakeStream(tty=False)
    theme.emit(theme.Note("feito", "ok"), theme.Line("- linha", "diff.del"), theme.Note("x\x1b[2Jy"),
               stream=stream)
    value = stream.getvalue()
    assert "\x1b[" in value and "✓" in value and "- linha" in value
    assert "\x1b[2J" not in value
    assert r"\u001b[2J" in value


def test_coloured_emit_flushes_pending_print_first(rich_tty, monkeypatch):
    from prompt_toolkit.data_structures import Size
    from prompt_toolkit.output.vt100 import Vt100_Output

    events = []

    class Console(io.StringIO):
        def write(self, text):
            events.append(("console", text))
            return len(text)

    class Buffered(FakeStream):
        def flush(self):
            events.append(("flush", ""))

    rich_tty(color=True)
    monkeypatch.setattr(theme, "_color_output",
                        lambda stream, m: Vt100_Output(Console(), lambda: Size(rows=24, columns=80)))
    theme.emit(theme.Note("feito", "ok"), stream=Buffered(tty=True))
    assert events[0] == ("flush", "")
    assert any(kind == "console" for kind, _ in events[1:])


def test_emit_fragments_prints_bare_text_without_colour(rich_tty):
    stream = FakeStream(tty=True)
    theme.emit_fragments([("class:accent", "id"), ("", " texto\n")], stream=stream)
    assert stream.getvalue() == "id texto\n"
    plain = io.StringIO()
    with patch.object(theme, "_is_tty", lambda stream: False):
        theme.emit_fragments([("class:accent", "x\n")], stream=plain)
    assert plain.getvalue() == "x\n"


if __name__ == "__main__":
    unittest.main()
