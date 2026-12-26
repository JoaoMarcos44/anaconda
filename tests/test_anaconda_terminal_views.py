"""Exercise the local terminal views without calling a provider."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from anaconda_harness import providers
from anaconda_harness import repository_actions
from anaconda_harness import cli, terminal, theme
from anaconda_harness.experiment_data import fixture_repository


class TerminalLocalViewsTests(unittest.TestCase):
    def run_session(self, commands, results):
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch("builtins.input", side_effect=commands), \
             patch.object(repository_actions, "run", side_effect=results) as run, \
             patch.object(providers.codex, "review", side_effect=AssertionError("unexpected provider")), \
             redirect_stdout(stdout), redirect_stderr(stderr):
            code = terminal.session()
        return code, stdout.getvalue(), stderr.getvalue(), run.call_args_list

    def test_commands_use_selected_repository_and_scope_and_show_local_results(self):
        with tempfile.TemporaryDirectory(prefix="terminal-views-", dir=Path.cwd()) as folder:
            repository = Path(folder) / "repo com espacos"
            fixture_repository(repository, {"src/modulo/a.py": "a = 1\n"}, "fixture")
            index = {
                "commit": "abc123", "scope": "src/modulo", "eligible_count": 2,
                "files": [{"path": "src/modulo/a.py", "bytes": 37, "oid": "abcdef"}],
                "skipped": {"file_limit": 1},
            }
            privacy = {
                "commit": "abc123", "scope": "src/modulo",
                "selected": ["src/modulo/a.py"],
                "flags": [{"path": "src/modulo/a.py", "line": 7, "rule": "secret_pattern"}],
                "allowed_to_send": False,
            }
            policy = {
                "repository": str(repository),
                "policy": {"allow": ["src/**"], "deny": ["src/private/**"],
                           "allow_send": False, "configured": True},
            }
            commands = [f'/repo "{repository}"', "/escopo src\\modulo", "/ajuda",
                        "/indexar", "/privacidade", "/politica", "/sair"]
            code, output, error, calls = self.run_session(commands, [index, privacy, policy])

        self.assertEqual(code, 0, error)
        self.assertEqual(error, "")
        common = {"repo": repository.resolve(), "scope": "src/modulo", "profile": Path.cwd() / ".anaconda",
                  "authorized": True}
        self.assertEqual([item.args[0] for item in calls], [
            repository_actions.RepositoryRequest(action="index", **common),
            repository_actions.RepositoryRequest(action="privacy", provider="codex", model=cli.DEFAULT_MODEL, budget=32000,
                                                 **common),
            repository_actions.RepositoryRequest(action="policy", **common)])
        for command in ("/indexar", "/privacidade", "/politica"):
            self.assertIn(command, output)
        for value in ("abc123", "src/modulo/a.py", "37", "skipped due to the file count limit: 1",
                      "secret_pattern", "7", "src/**", "src/private/**"):
            self.assertIn(value, output)
        self.assertIn("Eligible files: 2", output)
        self.assertNotIn("abcdef", output)  # the Git object ID stays in the JSON, not on screen
        self.assertIn("Envio bloqueado: possível segredo.", output)
        self.assertIn("Configurada: sim", output)

    def test_index_shows_languages_and_exclusions_in_english(self):
        index = {
            "commit": "0123456789abcdef", "scope": "src", "eligible_count": 3,
            "languages": {"Python": 2, "Java": 1},
            "files": [{"path": "src/a.py", "bytes": 37}, {"path": "src/A.java", "bytes": 42}],
            "skipped": {"file_limit": 1, "hidden": 2, "unrecognized": 3},
        }
        output = io.StringIO()
        with redirect_stdout(output):
            terminal._show_index(index)
        text = output.getvalue()

        for value in ("Local index", "Commit: 0123456789ab", "Scope: src", "Eligible files: 3",
                      "Languages by filename: Python (2), Java (1)", "src/a.py (37 bytes)",
                      "src/A.java (42 bytes)", "Excluded: ", "skipped due to the file count limit: 1",
                      "hidden files: 2", "skipped for another reason: 3"):
            self.assertIn(value, text)
        for value in ("Índice local", "Escopo", "Arquivos elegíveis", "Linguagens por nome de arquivo", "Omissões"):
            self.assertNotIn(value, text)

    def test_index_without_exclusions_and_with_narrow_terminal_shows_first_60(self):
        index = {
            "commit": "abc123", "scope": ".", "eligible_count": 61,
            "files": [{"path": f"file-{number:02}.py", "bytes": number} for number in range(61)],
            "skipped": {},
        }
        output = io.StringIO()
        with patch.object(theme, "mode", return_value=theme.Mode(rich=True, width=40)), redirect_stdout(output):
            terminal._show_index(index)
        text = output.getvalue()

        self.assertIn("Local index", text)
        self.assertRegex(text, r"Eligible\s+61")
        self.assertIn("file-59.py", text)
        self.assertNotIn("file-60.py", text)
        self.assertIn("first 60", text)
        self.assertIn("/read", text)
        self.assertIn("Excluded", text)
        self.assertIn("no files", text)
        self.assertNotIn("Languages by filename", text)

    def test_local_views_escape_control_characters_and_omit_raw_content(self):
        hostile = "path\x1b[2J\x9b2J\nnext\r\x7f"
        index = {
            "commit": hostile, "scope": hostile, "eligible_count": 1,
            "files": [{"path": hostile, "bytes": 2, "oid": hostile,
                       "content": "RAW_INDEX_CONTENT"}],
            "languages": {hostile: 1}, "skipped": {hostile: 1}, "raw": "RAW_INDEX_CONTENT",
        }
        privacy = {
            "commit": hostile, "scope": hostile, "selected": [hostile],
            "flags": [{"path": hostile, "line": 1, "rule": hostile,
                       "excerpt": "RAW_PRIVACY_CONTENT"}],
            "allowed_to_send": True, "raw": "RAW_PRIVACY_CONTENT",
        }
        policy = {
            "repository": hostile,
            "policy": {"allow": [hostile], "deny": [hostile], "allow_send": True,
                       "configured": False, "raw": "RAW_POLICY_CONTENT"},
        }
        code, output, error, calls = self.run_session(
            ["/indexar", "/privacidade", "/politica", "/sair"],
            [index, privacy, policy],
        )

        self.assertEqual(code, 0, error)
        self.assertEqual(len(calls), 3)
        self.assertNotIn("\x1b", output)
        self.assertNotIn("\x9b", output)
        self.assertNotIn("\r", output)
        self.assertNotIn("\x7f", output)
        self.assertIn(r"path\u001b[2J\u009b2J\u000anext\u000d\u007f", output)
        for content in ("RAW_INDEX_CONTENT", "RAW_PRIVACY_CONTENT", "RAW_POLICY_CONTENT"):
            self.assertNotIn(content, output)
        self.assertIn("Permitido enviar: sim", output)
        self.assertIn("Configurada: não", output)

    def test_invalid_arguments_and_a_refused_index_do_not_stop_the_session(self):
        policy = {"repository": "repo", "policy": {"allow": [], "deny": [],
                                                      "allow_send": False, "configured": False}}
        code, output, error, calls = self.run_session(
            ["/indexar extra", "/privacidade extra", "/politica extra",
             "/indexar", "/politica", "/sair"],
            [ValueError("Escopo recusado."), policy],
        )
        self.assertEqual(code, 0, error)
        self.assertEqual(len(calls), 2)
        self.assertIn("Escopo recusado.", output)
        self.assertEqual(output.count("Use /index without a path."), 1)
        self.assertIn("Use /privacy [--from-line=N].", output)
        self.assertIn("/policy takes no arguments", output)
        self.assertIn("Configurada: não", output)


if __name__ == "__main__":
    unittest.main()


def test_a_large_index_shows_folders(monkeypatch, capsys):
    monkeypatch.setattr(theme, "mode", lambda *args: theme.Mode(rich=True, width=100))
    paths = [f"src/api/v{n % 3}/a{n}.py" for n in range(90)] + [f"src/web/b{n}.js" for n in range(40)] + ["setup.py"]
    index = {"commit": "abc123", "scope": ".", "eligible_count": len(paths), "skipped": {},
             "files": [{"path": path, "bytes": 1} for path in paths]}
    terminal._show_index(index)
    out = capsys.readouterr().out
    for line in ("src/web/  40 files", "src/api/v0/  30 files", "./  1 file"):
        assert line in out
    assert "a59.py" not in out and "/scope FOLDER" in out
    terminal._show_index({**index, "scope": "src/api", "files": index["files"][:90]})
    assert "src/api/v2/  30 files" in capsys.readouterr().out
    monkeypatch.setattr(theme, "mode", lambda *args: theme.Mode(rich=False, width=100))
    terminal._show_index(index)
    assert "first 60" in capsys.readouterr().out
