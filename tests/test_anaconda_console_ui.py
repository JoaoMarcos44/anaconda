"""Exercise the local console without a real terminal or a provider."""
from __future__ import annotations

from contextlib import contextmanager
import io
import os
import sys
import threading
import unittest
from unittest.mock import patch

from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import ColorDepth, DummyOutput
from prompt_toolkit.data_structures import Size
from prompt_toolkit.utils import get_cwidth

from anaconda_harness import console_ui


COMMANDS = {
    "/ajuda": "mostrar ajuda",
    "/auditar": "iniciar auditoria",
    "/escopo": "selecionar escopo",
    "/ler": "ler arquivo",
    "/plano": "planejar",
    "/repo": "selecionar repositório",
    "/sair": "encerrar",
}


class RecordingOutput(DummyOutput):
    def __init__(self, columns=80, rows=24):
        self.columns = columns
        self.rows = rows
        self.text = []
        self.depths = []

    def get_size(self):
        return Size(rows=self.rows, columns=self.columns)

    def write(self, data):
        self.text.append(data)

    def write_raw(self, data):
        self.text.append(data)

    def set_attributes(self, attrs, color_depth):
        self.depths.append(color_depth)


class FakeStream(io.StringIO):
    def __init__(self, tty):
        super().__init__()
        self.tty = tty

    def isatty(self):
        return self.tty


@contextmanager
def console_input(columns=80):
    with create_pipe_input() as input_pipe:
        output = RecordingOutput(columns=columns)
        console = console_ui._ConsoleUI(COMMANDS, input=input_pipe, output=output)
        yield console, input_pipe, output


def completion_texts(completer, text):
    return [item.text for item in completer.get_completions(
        Document(text=text), CompleteEvent(completion_requested=True)
    )]


class ConsoleFactoryTests(unittest.TestCase):
    def test_non_tty_or_dumb_terminal_uses_fallback(self):
        cases = [(False, True, "xterm"), (True, False, "xterm"), (True, True, "dumb")]
        for stdin_tty, stdout_tty, term in cases:
            with self.subTest(stdin=stdin_tty, stdout=stdout_tty, term=term), \
                 patch.object(console_ui.sys, "stdin", FakeStream(stdin_tty)), \
                 patch.object(console_ui.sys, "stdout", FakeStream(stdout_tty)), \
                 patch.dict(os.environ, {"TERM": term}):
                self.assertIsNone(console_ui.interactive_console(COMMANDS))

    def test_tty_creates_console(self):
        with patch.object(console_ui.sys, "stdin", FakeStream(True)), \
             patch.object(console_ui.sys, "stdout", FakeStream(True)), \
             patch.dict(os.environ, {"TERM": "xterm"}), \
             patch.object(console_ui, "_console_input", return_value="entrada") as native, \
             patch.object(console_ui, "_ConsoleUI") as console:
            self.assertIs(console_ui.interactive_console(COMMANDS), console.return_value)
        native.assert_called_once_with()
        console.assert_called_once_with(COMMANDS, input="entrada")

    def test_non_windows_keeps_prompt_toolkit_default_input(self):
        with patch.object(console_ui.sys, "platform", "linux"):
            self.assertIsNone(console_ui._console_input())

    @unittest.skipUnless(sys.platform == "win32", "leitor nativo do console só existe no Windows")
    def test_windows_reads_native_key_records_not_vt_text(self):
        # Windows Terminal/ConPTY may encode keys as win32-input-mode
        # (CSI Vk;Sc;Uc;Kd;Cs;Rc _). prompt_toolkit's VT reader does not decode
        # them, so "a" + Enter showed up as "[65;30;97;1;32;1_[13;28;13;1;32;1_".
        from prompt_toolkit.input.win32 import ConsoleInputReader, Vt100ConsoleInputReader

        with patch("prompt_toolkit.input.win32._is_win_vt100_input_enabled", return_value=True):
            native = console_ui._console_input()
        self.assertIsInstance(native.console_input_reader, ConsoleInputReader)
        self.assertNotIsInstance(native.console_input_reader, Vt100ConsoleInputReader)
        self.assertFalse(native._use_virtual_terminal_input)


class CompletionTests(unittest.TestCase):
    def test_commands_complete_with_or_without_slash(self):
        completer = console_ui._ConsoleCompleter(COMMANDS)
        self.assertEqual(completion_texts(completer, "/aj"), ["/ajuda"])
        self.assertEqual(completion_texts(completer, "AJ"), ["ajuda"])
        self.assertEqual(completion_texts(completer, "texto /aj"), [])

    def test_local_conversation_options_complete(self):
        from anaconda_harness.terminal import completion_commands

        completer = console_ui._ConsoleCompleter(completion_commands())
        self.assertEqual(completion_texts(completer, "/orcamento pre"), ["prever"])
        self.assertEqual(completion_texts(completer, "limpar m"), ["manter"])
        self.assertEqual(completion_texts(completer, "/checkpoint o"), ["objective", "objetivo"])
        self.assertEqual(completion_texts(completer, "/checkpoint cl"), ["clear-objective"])
        self.assertEqual(completion_texts(completer, "/checkpoint sem"), ["sem-objetivo"])
        self.assertEqual(completion_texts(completer, "/orcamento prever x"), [])

    def test_only_inventoried_paths_are_suggested_and_quotes_work(self):
        completer = console_ui._ConsoleCompleter(COMMANDS)
        completer.paths = ("src/main.py", "src pasta/modulo.py", "docs/guia.md")
        with patch("os.scandir", side_effect=AssertionError("acesso ao filesystem")), \
             patch("os.listdir", side_effect=AssertionError("acesso ao filesystem")):
            self.assertEqual(completion_texts(completer, "/escopo src/"), ["src/main.py"])
            self.assertEqual(completion_texts(completer, "/ler docs/"), ["docs/guia.md"])
            self.assertEqual(completion_texts(completer, 'escopo "src p'),
                             ['"src pasta"', '"src pasta/modulo.py"'])
            self.assertEqual(completion_texts(completer, "/escopo privado/"), [])
            self.assertEqual(completion_texts(completer, "/repo src/"), [])
            self.assertEqual(completion_texts(completer, "/ajuda src"), [])

    def test_scope_offers_each_folder_from_safe_indexed_paths_once(self):
        completer = console_ui._ConsoleCompleter(COMMANDS)
        completer.paths = ("src/api/x.py", "src/api/y.py", "src/api/z.py", "src/privado/\x1b[2J.py")

        self.assertEqual(completion_texts(completer, "/escopo src/"),
                         ["src/api", "src/api/x.py", "src/api/y.py", "src/api/z.py"])
        self.assertEqual(completion_texts(completer, "/escopo src/privado"), [])
        self.assertEqual(completion_texts(completer, "/ler src/"),
                         ["src/api/x.py", "src/api/y.py", "src/api/z.py"])

    def test_path_with_terminal_controls_is_not_suggested(self):
        completer = console_ui._ConsoleCompleter(COMMANDS)
        completer.paths = ("src/seguro.py", "src/\x1b[2J", "src/\u202eoculto.py", "src/\ud800.py",
                           "src/a\u2028b.py", "src/a\u2029b.py")
        self.assertEqual(completion_texts(completer, "/escopo src/"), ["src/seguro.py"])


class ConsoleDisplayTests(unittest.TestCase):
    def test_question_toolbar_keeps_the_destination_and_source_state_when_narrow(self):
        cases = (("claude-code", True), ("claude-code", False), ("codex", True), ("codex", False))
        with console_input() as (console, _, output):
            for destination, sources in cases:
                state = "com" if sources else "sem"
                expected = f"{destination} · {state} fontes Git"
                console._destination, console._sources = destination, sources
                for columns in (get_cwidth(expected), 30, 40):
                    for question in ("pergunta livre", "/perguntar o que mudou?"):
                        with self.subTest(destination=destination, sources=sources,
                                          columns=columns, question=question):
                            output.columns = columns
                            console._session.default_buffer.reset(document=Document(question))
                            status = "".join(text for _, text in console._toolbar())
                            self.assertEqual(status.strip(), expected)
                            self.assertLessEqual(get_cwidth(status), columns)

    def test_question_toolbar_does_not_pass_none_to_rsi_shell_action(self):
        with console_input() as (console, _, _), \
             patch.object(console_ui, "rsi_shell_action", wraps=console_ui.rsi_shell_action) as action:
            for question in ("/perguntar o que mudou?", "achados importantes?", "/ask question"):
                console._session.default_buffer.reset(document=Document(question))
                self.assertIn("Pergunta para", "".join(text for _, text in console._toolbar()))
            action.assert_not_called()

    def test_toolbar_distinguishes_questions_from_local_commands_before_enter(self):
        with console_input(columns=80) as (console, _, _):
            console._destination = "claude-code"
            console._sources = True
            for line in ("achados importantes no app.py?", "diagnóstico do erro", "read the next file",
                         "/perguntar /ajuda", "/ask /clear", "anaconda update funciona no Windows?"):
                with self.subTest(line=line):
                    console._session.default_buffer.reset(document=Document(line))
                    status = "".join(text for _, text in console._toolbar())
                    self.assertIn("Pergunta para claude-code", status)
                    self.assertIn("fontes Git ativas", status)
                    self.assertNotIn(line, status)
            for line, action in (("/achados", "/achados"), ("diagnóstico", "/diagnostico"),
                                 ("anaconda update", "/update"), ("/budget preview texto", "/budget")):
                with self.subTest(line=line):
                    console._session.default_buffer.reset(document=Document(line))
                    status = "".join(text for _, text in console._toolbar())
                    self.assertIn(action, status)
                    self.assertNotIn("Pergunta para", status)

    def test_toolbar_points_to_the_shell_for_rsi(self):
        with console_input(columns=80) as (console, _, _):
            for command, expected in (
                ("rsi status", "anaconda rsi status"),
                ("/rsi ciclo", "anaconda rsi ciclo"),
                ("anaconda rsi status", "anaconda rsi status"),
                ("anaconda.exe rsi cycle --preview", "anaconda rsi cycle"),
                ("rsi exemplo --repo .", "anaconda rsi exemplo"),
                ("/rsi validar-casos", "anaconda rsi validar-casos"),
                ("anaconda rsi check-cases", "anaconda rsi check-cases"),
                ("rsi baseline --repo .", "anaconda rsi baseline"),
                ("/rsi base", "anaconda rsi base"),
                ("anaconda rsi evaluate-diff --preview", "anaconda rsi evaluate-diff"),
                ("/rsi avaliar-diff", "anaconda rsi avaliar-diff"),
                ("anaconda-audit rsi ciclo --repo .", "anaconda rsi ciclo"),
                ("ANACONDA-AUDIT.EXE rsi status", "anaconda rsi status"),
            ):
                console._session.default_buffer.reset(document=Document(command))
                toolbar = "".join(text for _, text in console._toolbar())
                self.assertIn(expected, toolbar)
                self.assertIn("terminal", toolbar)
                self.assertNotIn("Pergunta para", toolbar)

    def test_toolbar_shows_source_consent_destination_and_command_usage(self):
        with console_input(columns=90) as (console, pipe, _):
            pipe.send_text("/ajuda\r")
            console.read("repo", ".", "modelo", provider="codex", sources=False, blue=True)
            console._session.default_buffer.reset(document=Document(""))
            status = "".join(text for _, text in console._toolbar())
            self.assertIn("fontes Git desativadas", status)  # Spell out the state.
            self.assertIn("codex · Daybreak Blue", status)  # Show the destination first without a label.
            self.assertIn("Tab completar · /ajuda", status)
            self.assertLessEqual(get_cwidth(status), 90)
            console._session.default_buffer.reset(document=Document("/ler "))
            self.assertIn("/ler CAMINHO", "".join(text for _, text in console._toolbar()))

    def test_welcome_displays_context_and_escapes_terminal_controls(self):
        with console_input() as (console, _, output):
            console.welcome("C:/projeto\x1b[2J\u202e\ud800", "src", "modelo-local")
        text = "".join(output.text)
        for value in ("ANACONDA", "C:/projeto", "src", "modelo-local", "/help", "/skill"):
            self.assertIn(value, text)
        self.assertNotIn("\x1b", text)
        self.assertNotIn("class:accent", text)
        self.assertIn(r"\u001b", text)
        self.assertIn(r"\u202e\ud800", text)

    def test_prompt_adapts_to_narrow_and_resized_output(self):
        with console_input(columns=18) as (console, _, output):
            console._context = ("repositorio/longo", "diretorio/longo", "modelo-longo")
            narrow = "".join(text for _, text in console._message())
            output.columns = 38
            wide = "".join(text for _, text in console._message())
        for message, columns in ((narrow, 18), (wide, 38)):
            for line in message.splitlines():
                self.assertLessEqual(get_cwidth(line), columns - 2)
        self.assertNotEqual(narrow, wide)

    def test_context_is_one_unlabelled_line_with_the_repo_basename(self):
        with console_input(columns=100) as (console, _, _):
            console._context = ("C:/projetos/repo", "src", "modelo")
            message = "".join(text for _, text in console._message())
        self.assertEqual(message, " ◆ repo · src · modelo\n ◢•▼•◣ › ")

    def test_idle_crow_is_still_and_preserves_error_marker(self):
        with console_input(columns=40) as (console, _, _):
            normal = console._message()
            self.assertEqual(normal[-2:], [("class:accent", "◢•▼•◣ "), ("class:prompt", "› ")])
            self.assertEqual(console._message(), normal)
            console.mark_error()
            self.assertEqual(console._message()[-2:],
                             [("class:accent", "◢•▼•◣ "), ("class:warn", "! › ")])
            console.mark_error(False)
            self.assertEqual(console._message(), normal)

    def test_crow_wordmark_fits_cell_width_after_resize(self):
        with console_input(columns=80) as (console, _, output):
            for columns in (8, 10, 11, 12, 13, 14, 18, 40, 80):
                with self.subTest(columns=columns):
                    output.columns = columns
                    lines = "".join(text for _, text in console._wordmark(columns)).splitlines()
                    self.assertTrue(any("ANACONDA" in line for line in lines))
                    self.assertTrue(any("🐦‍⬛" in line for line in lines))
                    self.assertTrue(all(get_cwidth(line) <= columns for line in lines), lines)
                    if columns >= 14:
                        self.assertTrue(lines[0].startswith("🐦‍⬛ ANACONDA"))

    def test_prompt_keeps_an_editing_cell_after_resize_even_on_error(self):
        with console_input(columns=80) as (console, _, output):
            for columns in (8, 9, 10, 11, 18, 38):
                output.columns = columns
                for failed in (False, True):
                    with self.subTest(columns=columns, failed=failed):
                        console.mark_error(failed)
                        line = "".join(text for _, text in console._message()).splitlines()[-1]
                        self.assertLessEqual(get_cwidth(line) + 1, columns - 2)
                        self.assertTrue(line.endswith("! › " if failed else "› "))

    def test_output_encoding_selects_the_crow_and_prompt_fallback(self):
        with console_input() as (console, _, output):
            console._context = ("repo", "src", "model")
            for encoding, unicode, expected in (("utf-8", True, "◢•▼•◣ › "),
                                                ("ascii", False, "('v') > "),
                                                ("cp1252", False, "('v') > "),
                                                ("codec-inexistente", False, "('v') > ")):
                with self.subTest(encoding=encoding), patch.object(output, "encoding", return_value=encoding):
                    self.assertEqual(console._mode().unicode, unicode)
                    line = "".join(text for _, text in console._message())
                    self.assertTrue(line.endswith(expected), line)
                    if encoding in ("ascii", "cp1252"):
                        line.encode(encoding)
                    head = "".join(text for _, text in console._wordmark(80))
                    self.assertIn("🐦‍⬛ ANACONDA" if unicode else "('v') ANACONDA", head)

    def test_placeholder_reserves_the_crow_and_error_marker_cells(self):
        with console_input() as (console, _, output):
            width = get_cwidth("◢•▼•◣ › " + console_ui._PLACEHOLDER) + 4
            output.columns = width
            self.assertEqual(console._placeholder()[0][1], console_ui._PLACEHOLDER)
            output.columns -= 1
            self.assertEqual(console._placeholder()[0][1], console_ui._PLACEHOLDER_SHORT)
            output.columns = width + 1
            console.mark_error()
            self.assertEqual(console._placeholder()[0][1], console_ui._PLACEHOLDER_SHORT)
            output.columns += 1
            self.assertEqual(console._placeholder()[0][1], console_ui._PLACEHOLDER)

    def test_narrow_hints_stay_readable_after_ctrl_c(self):
        with console_input(columns=20) as (console, _, output):
            self.assertEqual(console._placeholder()[0][1], "Ask")
            console._ctrl_c.press(has_text=False)
            self.assertEqual(console._placeholder()[0][1], "Ctrl+D")
            output.columns = 40
            self.assertIn("to exit", console._placeholder()[0][1])

    def test_welcome_keeps_static_crow_visible_after_intro(self):
        with console_input() as (console, _, output), \
             patch.object(console_ui.motion, "intro_allowed", return_value=True), \
             patch.object(console, "_play_intro") as intro:
            console.welcome("repo", ".", "modelo")
        intro.assert_called_once()
        self.assertIn("🐦‍⬛ ANACONDA", "".join(output.text))

    def test_context_keeps_the_repository_cuts_model_then_scope_and_escapes_controls(self):
        # Prefer the repository name when space is limited.
        with console_input(columns=30) as (console, _, _):
            console._context = ("C:/x/repo\x1b[2J", "pasta/muito/longa/do/escopo", "modelo-final")
            first = "".join(text for _, text in console._message()).splitlines()[0]
        self.assertTrue(first.startswith("◆ repo\\u001b[2J · …"))  # Never truncate the brand name.
        self.assertTrue(first.endswith("escopo") and "modelo" not in first)
        self.assertLessEqual(get_cwidth(first), 26)
        self.assertNotIn("\x1b", first)

    def test_no_color_uses_one_bit_output(self):
        with patch.dict(os.environ, {"NO_COLOR": "1"}), console_input() as (console, pipe, output):
            console.welcome("repo", ".", "modelo")
            pipe.send_text("/sair\r")
            self.assertEqual(console.read("repo", ".", "modelo"), "/sair")
        self.assertTrue(output.depths)
        self.assertTrue(all(depth == ColorDepth.DEPTH_1_BIT for depth in output.depths))

    def test_narrow_terminal_draws_input_frame(self):
        with console_input(columns=18) as (console, pipe, output):
            pipe.send_text("/sair\r")
            self.assertEqual(console.read("repo", ".", "modelo"), "/sair")
        text = "".join(output.text)
        for fragment in ("┌", "┐", "└", "┘", "repo", "›"):  # the model is cut before the repository name
            self.assertIn(fragment, text)

    def test_write_keeps_lines_but_escapes_terminal_controls(self):
        with console_input() as (console, _, output):
            console.write("primeira\nsegunda\x1b[2J")
        text = "".join(output.text).replace("\r\n", "\n")
        self.assertIn("primeira\nsegunda", text)
        self.assertIn(r"\u001b", text)
        self.assertNotIn("\x1b", text)


    def test_toolbar_fits_narrow_terminal_and_escapes_typed_text(self):
        with console_input(columns=30) as (console, _, _):
            console._destination = "codex"
            for typed in ("", "/ler ", "/aj", "/zz\x1b[2J", "pergunta livre"):
                console._session.default_buffer.reset(document=Document(typed))
                status = "".join(text for _, text in console._toolbar())
                self.assertLessEqual(get_cwidth(status), 30)
                self.assertNotIn("\x1b", status)

    def test_narrow_toolbar_keeps_tab_and_help_and_drops_status_first(self):
        with console_input(columns=40) as (console, _, _):
            console._destination = "codex"
            console._session.default_buffer.reset(document=Document(""))
            status = "".join(text for _, text in console._toolbar())
        self.assertIn("Tab completar · /ajuda", status)
        self.assertNotIn("…", status)
        self.assertLessEqual(get_cwidth(status), 40)

    def test_welcome_fields_share_the_command_indent(self):
        with console_input(columns=80) as (console, _, output):
            console.welcome("repo", "src", "modelo")
        lines = "".join(output.text).replace("\r\n", "\n").splitlines()
        self.assertIn("  Repository  repo", lines)
        self.assertTrue(any(line.startswith("  /") for line in lines))

    def test_welcome_names_both_engineering_and_defensive_review(self):
        with console_input(columns=80) as (console, _, output):
            console.welcome("repo", ".", "modelo")
        self.assertIn("software engineering and defensive review", "".join(output.text))

    def test_four_welcome_actions_fit_on_four_lines(self):
        for columns in (72, 79, 80):
            for provider in ("codex", "claude-code"):
                with self.subTest(columns=columns, provider=provider), console_input(columns) as (console, _, output):
                    console.welcome("repo", ".", "modelo", provider=provider)
                    lines = "".join(output.text).strip().splitlines()
                    self.assertEqual(len(lines[lines.index("▸ Get started") + 1:]), 4)
                    self.assertIn("Inspect committed code locally", next(line for line in lines if "/analyze" in line))
                    self.assertIn("Choose a review skill", next(line for line in lines if "/skill" in line))

    def test_welcome_shows_version_and_fits_narrow_width(self):
        with patch.object(console_ui, "package_version", return_value="9.8.7"), \
             console_input(columns=40) as (console, _, output):
            console.welcome("C:/um/repositorio/com/caminho/bem/comprido/demais", "src", "modelo-x",
                            provider="claude-code")
        text = "".join(output.text).replace("\r\n", "\n")
        self.assertIn("9.8.7", text)
        self.assertIn("defensive code review", text)
        self.assertIn("/login claude-code", text)
        self.assertIn("claude-code", text)
        for line in text.splitlines():
            self.assertLessEqual(get_cwidth(line), 40)


class ConsoleKeyboardTests(unittest.TestCase):
    def test_crow_is_present_only_in_the_command_prompt(self):
        with console_input() as (console, pipe, output):
            pipe.send_text("pergunta livre\r")
            self.assertEqual(console.read("repo", ".", "modelo"), "pergunta livre")
            self.assertIn("◢•▼•◣", "".join(output.text))
            start = len(output.text)
            pipe.send_text("sim\r")
            self.assertEqual(console.confirm("Confirmar? "), "sim")
            self.assertNotIn("•▼•", "".join(output.text[start:]))
            start = len(output.text)
            console.write("dados")
            self.assertNotIn("•▼•", "".join(output.text[start:]))

    def test_clear_drops_questions_from_input_history(self):
        with console_input() as (console, pipe, _):
            pipe.send_text("pergunta anterior\r")
            self.assertEqual(console.read("repo", ".", "modelo"), "pergunta anterior")
            console.clear_history()
            pipe.send_text("\x1b[A\r")
            self.assertEqual(console.read("repo", ".", "modelo"), "")

    def test_history_is_bounded_and_drops_free_text_and_command_arguments_before_navigation(self):
        with console_input() as (console, _, _):
            history = console._session.history
            for _ in range(80):
                for item in ("ajuda", "pergunta privada", "/perguntar texto", "/ler pasta/privada", "/plano"):
                    history.append_string(item)
            self.assertEqual(len(history.get_strings()), 64)
            # Cycle 5: /ler keeps its path argument; questions and /perguntar stay out.
            self.assertEqual(set(history.get_strings()), {"ajuda", "/plano", "/ler pasta/privada"})
            self.assertEqual(list(history.load_history_strings()), history.get_strings()[::-1])

    def test_arrows_browse_in_memory_history(self):
        with console_input() as (console, pipe, _):
            self.assertEqual(console._session.history.get_strings(), [])
            pipe.send_text("/plano\r")
            self.assertEqual(console.read("repo", ".", "modelo"), "/plano")
            pipe.send_text("/ajuda\r")
            self.assertEqual(console.read("repo", ".", "modelo"), "/ajuda")
            arrows = threading.Timer(0.3, lambda: pipe.send_text("\x1b[A\x1b[A\x1b[B\r"))
            arrows.start()
            try:
                self.assertEqual(console.read("repo", ".", "modelo"), "/ajuda")
            finally:
                arrows.join()

    def test_tab_completes_a_command_in_a_real_prompt(self):
        with console_input() as (console, pipe, _):
            pipe.send_text("/aju\t")
            enter = threading.Timer(0.3, lambda: pipe.send_text("\r"))
            enter.start()
            try:
                self.assertEqual(console.read("repo", ".", "modelo"), "/ajuda")
            finally:
                enter.join()

    def test_tab_uses_only_paths_passed_to_each_read(self):
        with console_input() as (console, pipe, _):
            for path in ("src/primeiro.py", "src/segundo.py"):
                pipe.send_text("/escopo src/\t")
                enter = threading.Timer(0.3, lambda: pipe.send_text("\r"))
                enter.start()
                try:
                    self.assertEqual(console.read("repo", ".", "modelo", paths=(path,)),
                                     f"/escopo {path}")
                finally:
                    enter.join()

    def test_ctrl_c_and_ctrl_d_propagate_to_caller(self):
        for key, exception in (("\x03\x03", KeyboardInterrupt), ("\x04", EOFError)):  # Ctrl+C: 2 toques
            with self.subTest(key=key), console_input() as (console, pipe, _):
                pipe.send_text(key)
                with self.assertRaises(exception):
                    console.read("repo", ".", "modelo")


if __name__ == "__main__":
    unittest.main()
