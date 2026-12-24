"""Exercise console workflows against isolated Git repositories without a model."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from contextlib import nullcontext
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from anaconda_harness import repository_actions
from anaconda_harness import cli
from anaconda_harness.provenance import Reply


class ConsoleFlowsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="console-flows-", dir=Path.cwd())
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        previous = Path.cwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, previous)
        git_env = patch.dict(os.environ, {"GIT_CONFIG_NOSYSTEM": "1",
                                          "GIT_CONFIG_GLOBAL": os.devnull,
                                          "GIT_TERMINAL_PROMPT": "0"})
        git_env.start()
        self.addCleanup(git_env.stop)

    def repository(self, name, files):
        repo = self.root / name
        repo.mkdir()

        def git(*args):
            subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)

        git("init", "-q")
        git("config", "core.autocrlf", "false")
        for path, text in files.items():
            dest = repo.joinpath(*path.split("/"))
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(text, encoding="utf-8", newline="\n")
        git("add", ".")
        git("-c", "user.name=Synthetic Fixture", "-c", "user.email=test@example.invalid",
            "-c", "commit.gpgsign=false", "-c", "core.hooksPath=", "commit", "-qm", "fixture")
        return repo

    def session(self, commands, reviewer=None, *, args=()):
        stdout, stderr = io.StringIO(), io.StringIO()
        positions = []
        sequence = iter(commands)

        def read_input(_prompt):
            positions.append(stdout.tell())
            try:
                return next(sequence)
            except StopIteration:
                raise EOFError from None

        def no_provider(*_args, **_kwargs):
            raise AssertionError("unexpected model call")

        capability = patch("anaconda_harness.codex.require_identity_transport") if reviewer else nullcontext()
        with capability, patch("builtins.input", side_effect=read_input), \
             patch.object(repository_actions.codex, "review", side_effect=reviewer or no_provider), \
             redirect_stdout(stdout), redirect_stderr(stderr):
            code = cli.main(list(args))
        output = stdout.getvalue()
        positions.append(len(output))
        fragments = [output[positions[i]:positions[i + 1]] for i in range(len(positions) - 1)]
        return code, output, stderr.getvalue(), fragments

    def test_help_lists_local_reader_budget_and_checkpoint_commands(self):
        code, output, error, _ = self.session(["/ajuda", "/sair"])
        self.assertEqual(code, 0, error)
        self.assertRegex(output, r"(?m)^\s*/?ler(?:\s|$)")
        for command in ("/mais", "/orcamento", "/checkpoint", "/retomar", "/daybreak"):
            self.assertIn(command, output)

    def test_read_pages_committed_content_and_clear_page_on_repo_or_scope_change(self):
        first_text = "R1_LINE_001\tcolumn\u202eend\n" + "".join(
            f"R1_LINE_{number:03d}\n" for number in range(2, 126)
        )
        second_text = "".join(f"R2_LINE_{number:03d}\n" for number in range(1, 126))
        first = self.repository("repo um", {"src/long.py": first_text})
        second = self.repository("repo dois", {"src/long.py": second_text})
        (first / "src" / "long.py").write_text("uncommitted worktree\n", encoding="utf-8")
        commands = [f'/repo "{first}"', "/escopo src", "ler src/long.py",
                    "/mais", "/mais", "ler src/long.py", f'/repo "{second}"',
                    "/mais", "ler src/long.py", "/escopo .", "/mais", "/sair"]
        code, output, error, pages = self.session(commands)

        self.assertEqual(code, 0, error)
        self.assertEqual(error, "")
        for page, start, finish in ((pages[2], 1, 60), (pages[3], 61, 120),
                                    (pages[4], 121, 125)):
            found = re.findall(r"(?m)^\s*(\d+)\b[^\n]*R1_LINE_(\d{3})", page)
            self.assertEqual([(int(line), int(content)) for line, content in found],
                             [(number, number) for number in range(start, finish + 1)])
        self.assertNotIn("R1_LINE_061", pages[2])
        self.assertNotIn("R1_LINE_121", pages[3])
        self.assertIn(r"R1_LINE_001 column\u202eend", pages[2])  # Round 7 keeps tabs readable and escapes control characters.
        self.assertNotIn("\u202e", output)
        self.assertNotIn("uncommitted worktree", output)
        self.assertNotIn("R1_LINE_", pages[7])
        self.assertIn("R2_LINE_001", pages[8])
        self.assertNotIn("R1_LINE_", pages[8])
        self.assertNotIn("R2_LINE_", pages[10])

    def test_read_withholds_sensitive_file_and_does_not_replay_it(self):
        source = "ordinary first line\n" * 70 + "password = 'synthetic-private-value'\n"
        repo = self.repository("private fixture", {"src/sample.py": source})
        code, output, error, _ = self.session(
            [f'/repo "{repo}"', "/escopo src", "ler src/sample.py", "/mais", "/sair"]
        )
        self.assertEqual(code, 0, error)
        self.assertNotIn("synthetic-private-value", output + error)
        self.assertNotIn("ordinary first line", output + error)
        self.assertRegex((output + error).lower(), r"privacidade|sens[ií]vel|sensitive_assignment")

    def test_budget_is_applied_to_plan_and_invalid_input_preserves_it(self):
        repo = self.repository("budget fixture", {"src/a.py": "value = 1\n"})
        commands = [f'/repo "{repo}"', "/escopo src", "/orcamento 8192", "/plano",
                    "/orcamento invalido", "/plano", "/orcamento", "/sair"]
        code, _, error, pages = self.session(commands)
        self.assertEqual(code, 0, error)
        for page in (pages[3], pages[5]):
            self.assertIn("Plano", page)
            self.assertIn("8192", page)
            self.assertIn("src/a.py", page)
        self.assertIn("8192", pages[6])

    def test_checkpoints_restore_each_repository_across_sessions(self):
        first = self.repository("checkpoint um", {"src/a.py": "value = 1\n", "other.py": "value = 2\n"})
        second = self.repository("checkpoint dois", {"src/b.py": "value = 3\n", "other.py": "value = 4\n"})
        save = [f'/repo "{first}"', "/escopo src", "/modelo saved-model", "/orcamento 8192",
                "/daybreak on", "/checkpoint", f'/repo "{second}"', "/daybreak off", "/escopo .", "/modelo other-model",
                "/orcamento 12288", "/checkpoint", "/sair"]
        code, _, error, _ = self.session(save)
        self.assertEqual(code, 0, error)

        restore = [f'/repo "{first}"', "/retomar", "/plano", "/orcamento",
                   f'/repo "{second}"', "/retomar", "/plano", "/orcamento", "/sair"]
        code, _, error, pages = self.session(restore)
        self.assertEqual(code, 0, error)
        self.assertIn("saved-model", pages[2])
        self.assertIn("Daybreak Blue", pages[2])
        self.assertIn("src/a.py", pages[2])
        self.assertNotIn("other.py", pages[2])
        self.assertIn("8192", pages[3])
        self.assertIn("other-model", pages[6])
        self.assertIn("padrão", pages[6].lower())
        self.assertIn("src/b.py", pages[6])
        self.assertIn("other.py", pages[6])
        self.assertIn("12288", pages[7])

    def test_daybreak_selection_and_confirmation(self):
        repo = self.repository("daybreak", {"src/a.py": "value = 1\n"})
        requests = []

        def review(_files, model, blue, *, skill):
            self.assertIsNone(skill)
            requests.append((model, blue))
            return Reply(json.dumps({"summary": "synthetic review", "findings": [], "limitations": []}), None, {"reported_model": model})

        commands = [f'/repo "{repo}"', "/daybreak status", "/daybreak on", "/daybreak invalido",
                    "/modelo fixture-model", "/daybreak status", "/plano", "/auditar", "não",
                    "/auditar", "sim", "/daybreak off", "/daybreak status", "/auditar", "sim", "/sair"]
        code, _, error, pages = self.session(commands, review)
        self.assertEqual(code, 0, error)
        self.assertEqual(error, "")
        self.assertIn("/daybreak", pages[3])
        self.assertNotEqual(pages[1], pages[5])
        self.assertEqual(pages[1], pages[12])
        for page in (pages[5], pages[6], pages[7], pages[9]):
            self.assertIn("Daybreak Blue", page)
        self.assertIn("Cancelled. Nothing was sent.", pages[8])
        self.assertEqual(requests, [("fixture-model", True), ("fixture-model", False)])

    def test_previous_coverage_does_not_cross_repositories_with_identical_blobs(self):
        files = {f"src/a{number:02d}.py": f"value = {number}\n" for number in range(33)}
        first = self.repository("coverage um", files)
        second = self.repository("coverage dois", files)
        submissions = []

        def fake_review(selected, _model, _blue, *, skill):
            self.assertIsNone(skill)
            submissions.append(set(selected))
            return Reply(json.dumps({"summary": "synthetic review", "findings": [], "limitations": []}), None, {"reported_model": _model})

        commands = [f'/repo "{first}"', "/escopo src", "/auditar", "sim", "/plano",
                    f'/repo "{second}"', "/plano", "/sair"]
        code, _, error, pages = self.session(commands, fake_review)
        self.assertEqual(code, 0, error)
        self.assertEqual(len(submissions), 1)
        self.assertEqual(len(submissions[0]), 32)
        omitted = (set(files) - submissions[0]).pop()
        self.assertIn(omitted, pages[4])
        self.assertNotIn(omitted, pages[6])
        for path in submissions[0]:
            self.assertIn(path, pages[6])

    def test_claude_checkpoint_decisions_and_export_in_custom_profile(self):
        repo = self.repository("triagem", {"src/a.py": "valor = 1\n"})
        other = self.repository("outro", {"src/a.py": "valor = 1\n"})
        args = ["--console", "--ledger-dir", str(self.root / "meu perfil")]
        answer = {"summary": "Valor constante.", "limitations": [], "findings": [
            {"path": "src/a.py", "line": 1, "quote": "valor = 1", "observation": "O valor é fixo.",
             "recommendation": "Conferir o contrato."}]}
        with patch.object(repository_actions.claude_code, "review", return_value=Reply(json.dumps(answer), None, {"reported_model": "fixture"})) as provider:
            code, output, error, _ = self.session([
                f"/repo {repo}", "/daybreak", "/provedor claude-code", "/daybreak on", "/modelo fixture",
                "/skill evidence-review", "/plano", "/auditar", "sim", "/findings", "/checkpoint", "/sair",
            ], args=args)
        self.assertEqual((code, error), (0, ""))
        provider.assert_called_once_with({"src/a.py": "valor = 1\n"}, "fixture", skill="evidence-review", authorized=True)
        self.assertIn("Daybreak Blue exige o provedor Codex", output)
        finding_id = re.search(r"finding_[0-9a-f]{64}", output).group()
        audit_id = re.search(r"audit_[0-9a-f]{32}", output).group()
        with patch.object(repository_actions.claude_code, "review", side_effect=AssertionError("unexpected API call")):
            code, output, error, _ = self.session([
                f"/repo {repo}", "/retomar", "/provedor", f"/estado {finding_id}",
                f"/decidir {finding_id} UNDER_REVIEW Conferindo o contrato.",
                f"/decidir {finding_id} SUPPORTED Conferido pelo mantenedor.", "/exportar", "/comparar",
                f"/repo {other}", f"/decidir {finding_id} HUMAN_VERIFIED Nota de outro repositório.",
                f"/repo {repo}", f"/estado {finding_id}", "/sair",
            ], args=args)
        self.assertEqual((code, error), (0, ""))
        self.assertIn("Claude Code (local CLI)", output)
        self.assertIn("evidence-review", output)
        self.assertIn("same_line", output)
        self.assertIn("outro repositório", output)
        self.assertNotIn("Nota de outro repositório", output)
        report = (self.root / f"anaconda-{audit_id}.md").read_text(encoding="utf-8")
        self.assertIn("SUPPORTED", report)
        self.assertIn("Conferido pelo mantenedor", report)
        code, output, error, _ = self.session([f"/repo {repo}", "/retomar", "/exportar",
                                              f'/exportar {audit_id} "segunda via.md"', "/sair"], args=args)
        self.assertEqual((code, error), (0, ""))
        self.assertIn("O arquivo já existe", output)
        self.assertEqual((self.root / "segunda via.md").read_text(encoding="utf-8"), report)
        self.assertFalse((self.root / ".anaconda").exists())


if __name__ == "__main__":
    unittest.main()
