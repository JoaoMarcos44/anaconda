"""Exercise offline diagnostics and scoring without invoking any provider."""

from __future__ import annotations

import importlib.metadata
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from anaconda_harness import local_tools


ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "benchmarks" / "synthetic.json"


class LocalToolsTests(unittest.TestCase):
    def test_doctor_reports_local_versions_and_executables_without_starting_them(self):
        with patch.object(local_tools.claude_code, "installed_path", return_value="example/claude"), \
             patch.object(local_tools, "_git_executable", return_value="example/git"), \
             patch.object(local_tools.codex, "installed_path", return_value="example/codex-native"), \
             patch.object(local_tools.metadata, "version", return_value="0.1.0"), \
             patch("subprocess.run", side_effect=AssertionError("must not run a command")), \
             patch("socket.socket", side_effect=AssertionError("must not use the network")):
            report = local_tools.doctor()

        self.assertEqual(report["python"]["version"], local_tools.platform.python_version())
        self.assertEqual(report["package"]["version"], "0.1.0")
        self.assertEqual(report["executables"]["git"], {"available": True, "path": "example/git"})
        self.assertEqual(report["executables"]["codex"], {
            "available": True, "path": "example/codex-native",
        })
        self.assertEqual(report["executables"]["claude"], {"available": True, "path": "example/claude"})
        self.assertTrue(report["providers"]["claude-code"]["cli_available"])
        json.dumps(report)

    def test_doctor_when_package_is_not_installed(self):
        with patch.object(local_tools.claude_code, "installed_path", return_value=None), \
             patch.object(local_tools.codex, "installed_path", return_value=None), \
             patch.object(local_tools.metadata, "version", side_effect=importlib.metadata.PackageNotFoundError):
            report = local_tools.doctor()
        self.assertIsNone(report["package"]["version"])
        self.assertEqual(report["executables"]["codex"], {"available": False, "path": None})

    def test_doctor_rejects_codex_shim_if_native_executable_is_missing(self):
        with patch.object(local_tools.claude_code, "installed_path", return_value="example/claude"), \
             patch.object(local_tools.codex, "installed_path", return_value=None):
            report = local_tools.doctor()
        self.assertEqual(report["executables"]["codex"], {"available": False, "path": None})

    def test_benchmark_reads_sample_without_model_access(self):
        with patch("subprocess.run", side_effect=AssertionError("must not run a model")), \
             patch("socket.socket", side_effect=AssertionError("must not use the network")):
            report = local_tools.benchmark(EXAMPLE)
        self.assertTrue(report["metadata"]["synthetic"])
        self.assertEqual((report["mode"], report["identity_status"]), ("offline_import", "not_observed"))
        self.assertEqual(report["groups"]["codex_with_harness"], {
            "tp": 1, "fp": 1, "fn": 1, "precision": 0.5, "recall": 0.5,
        })

    def test_benchmark_rejects_missing_cases_and_duplicate_keys(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "input.json"
            path.write_text(json.dumps({
                "cases": {"one": {"expected_findings": []}, "two": {"expected_findings": []}},
                "groups": {"incomplete": {"one": []}},
            }), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "case mismatch"):
                local_tools.benchmark(path)
            path.write_text('{"cases": {}, "cases": {}}', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "duplicate JSON key"):
                local_tools.benchmark(path)

    def test_frozen_corpus_scores_separate_results_and_keeps_labels_out_of_inputs(self):
        inputs = local_tools.benchmark_cases()
        self.assertEqual(inputs["corpus_sha256"], "09decf067210c4862b149632b3185c07b927ca0d7e451e08650fd87fd5804577")
        self.assertTrue(all(set(case) == {"source", "contract"} for case in inputs["cases"].values()))
        answers = {case: [] for case in inputs["cases"]}
        answers.update(intervalo=["limite-final-excluido"], saldo=["alerta-sem-suporte"])
        trial = {"corpus": inputs["corpus"], "corpus_sha256": inputs["corpus_sha256"], "groups": {"A": answers}}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "resultado.json"
            path.write_text(json.dumps(trial), encoding="utf-8-sig")
            report = local_tools.benchmark(path)
            self.assertEqual(report["groups"]["A"], {"tp": 1, "fp": 1, "fn": 2, "precision": 0.5, "recall": 1/3})
            for change in ({"corpus_sha256": "outro"}, {"cases": {}}, {"corpus": "outro"}):
                path.write_text(json.dumps({**trial, **change}), encoding="utf-8")
                with self.assertRaises(ValueError):
                    local_tools.benchmark(path)

    def test_benchmark_enforces_size_limit_in_bytes(self):
        contents = json.dumps({"cases": {"one": {"expected_findings": []}},
                               "groups": {"group": {"one": []}}}).encode("utf-8")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "input.json"
            with patch.object(local_tools, "MAX_BENCHMARK_BYTES", len(contents)):
                path.write_bytes(contents)
                self.assertEqual(local_tools.benchmark(path)["groups"]["group"]["tp"], 0)
                path.write_bytes(contents + b" ")
                with self.assertRaisesRegex(ValueError, "exceeds"):
                    local_tools.benchmark(path)

    def test_benchmark_rejects_growth_after_size_check(self):
        contents = json.dumps({"cases": {"one": {"expected_findings": []}},
                               "groups": {"group": {"one": []}}}).encode("utf-8")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "input.json"
            path.write_bytes(contents)
            real_fdopen = os.fdopen

            def grow_before_read(*args, **kwargs):
                with path.open("ab") as stream:
                    stream.write(b" ")
                return real_fdopen(*args, **kwargs)

            with patch.object(local_tools, "MAX_BENCHMARK_BYTES", len(contents)), \
                 patch.object(local_tools.os, "fdopen", side_effect=grow_before_read), \
                 self.assertRaisesRegex(ValueError, "exceeds"):
                local_tools.benchmark(path)

    def test_benchmark_rejects_directories_and_special_files(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, "regular"):
                local_tools.benchmark(directory)
            with self.assertRaisesRegex(ValueError, "regular"):
                local_tools.benchmark(os.devnull)
            if hasattr(os, "mkfifo"):
                fifo = Path(directory) / "pipe"
                os.mkfifo(fifo)
                with self.assertRaisesRegex(ValueError, "regular"):
                    local_tools.benchmark(fifo)

    def test_benchmark_works_when_only_package_is_available(self):
        with tempfile.TemporaryDirectory() as directory:
            isolated = Path(directory)
            package = isolated / "site" / "anaconda_harness"
            shutil.copytree(ROOT / "anaconda_harness", package, ignore=shutil.ignore_patterns("__pycache__"))
            data = isolated / "data.json"
            shutil.copyfile(EXAMPLE, data)
            code = (
                "import json,sys; sys.path.insert(0,sys.argv[1]); "
                "from anaconda_harness.local_tools import benchmark; "
                "print(json.dumps(benchmark(sys.argv[2])))"
            )
            result = subprocess.run(
                [sys.executable, "-I", "-B", "-c", code, str(package.parent), str(data)],
                cwd=isolated, capture_output=True, text=True, encoding="utf-8", check=False,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["groups"]["claude_without_harness"]["tp"], 1)


if __name__ == "__main__":
    unittest.main()
