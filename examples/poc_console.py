"""Run the ANACONDA CLI and TUI against a temporary Git fixture without a model."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from anaconda_harness import claude, cli, codex, terminal
from anaconda_harness.commands import COMMANDS
from anaconda_harness.console_ui import _ConsoleUI
from anaconda_harness.experiment_data import fixture_repository


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def main():
    with (TemporaryDirectory(prefix="anaconda-poc-") as tmp,
          patch.object(codex, "complete", side_effect=AssertionError("Chamada inesperada ao Codex")) as codex_call,
          patch.object(claude, "complete", side_effect=AssertionError("Chamada inesperada ao Claude")) as claude_call):
        repo = Path(tmp) / "repo"
        fixture_repository(repo, {"src/total.py": "def total(a, b):\n    return a + b\n"}, "PoC do console")
        options = ["--repo", str(repo), "--ledger-dir", str(Path(tmp) / "perfil")]
        cases = [
            (["/ajuda", "ler"], 0, "/ler CAMINHO"),
            (["/ler", "src/total.py"], 0, "return a + b"),
            (["/ajuad"], 1, "Comando desconhecido"),
        ]
        for args, expected_code, expected_text in cases:
            out, err = StringIO(), StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = cli.main([*args, *options])
            check(code == expected_code, f"{args[0]} devolveu código {code}")
            stream = out if code == 0 else err
            check(expected_text in stream.getvalue(), f"Saída inesperada para {args[0]}")
            print(f"CLI  anaconda {' '.join(args)}  →  {expected_text}  (saída {code})")

        commands = ["/ajuda ler", "/ler src/total.py", "/ajuad", "/daybreak status", "/sair"]
        with create_pipe_input() as keyboard:
            ui = _ConsoleUI({name: desc for name, (_, desc) in COMMANDS.items()}, input=keyboard, output=DummyOutput())
            read_prompt = ui.read
            keys = iter(commands)

            def read(*args, **kwargs):
                keyboard.send_text(next(keys) + "\r")
                return read_prompt(*args, **kwargs)

            transcript = StringIO()
            with (patch.object(terminal, "interactive_console", return_value=ui),
                  patch.object(ui, "read", side_effect=read), redirect_stdout(transcript)):
                check(cli.main(["--console", *options]) == 0, "A TUI encerrou com erro")
        for expected in ("/ler CAMINHO", "return a + b", "Comando desconhecido", "Programa solicitado: padrão", "Até logo!"):
            check(expected in transcript.getvalue(), f"A TUI não exibiu {expected!r}")
        print("TUI  " + " → ".join(commands))
        calls = codex_call.call_count + claude_call.call_count
        check(calls == 0, "Um comando local tentou usar um provedor")
        print(f"Chamadas aos provedores: {calls}")


if __name__ == "__main__":
    main()
