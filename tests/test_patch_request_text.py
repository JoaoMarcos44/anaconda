"""Preserve patch request text and CLI test targets before consent."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

import pytest

from anaconda_harness import implementation, patch_ui
from anaconda_harness.experiment_data import fixture_repository


@pytest.mark.parametrize(("argument", "tests", "expected_request"), [
    ('  Corrija  a soma\n  preserve "a  b"\tno resultado.  ', (),
     '  Corrija  a soma\n  preserve "a  b"\tno resultado.  '),
    ('--testes=tests/test_a.py Corrija  a soma\n  preserve "a  b".  ',
     ("tests/test_a.py",), 'Corrija  a soma\n  preserve "a  b".  '),
    ('--tests=tests/test_a.py\t--testes=tests/test_b.py,tests/test_c.py  primeira\n\tsegunda',
     ("tests/test_a.py", "tests/test_b.py", "tests/test_c.py"), ' primeira\n\tsegunda'),
])
def test_split_tests_keeps_request_text(argument, tests, expected_request):
    assert patch_ui._split_tests(argument) == (tests, expected_request)


@pytest.mark.parametrize("argument", ["", "  \n", "--testes=tests/test_a.py  ",
                                      "--tests=tests/test_a.py --testes=tests/test_b.py"])
def test_split_tests_requires_request_text(argument):
    with pytest.raises(ValueError, match="Use /implementar"):
        patch_ui._split_tests(argument)


@pytest.mark.parametrize("flags", [
    ("--testes", "tests/test_a.py", "--tests", "tests/test_b.py"),
    ("--tests", "tests/test_a.py,tests/test_b.py"),
])
def test_console_initial_patch_preview_uses_cli_test_targets(tmp_path: Path, flags: tuple[str, ...]):
    repo = tmp_path / "repo"
    fixture_repository(repo, {"source.py": "value = 1\n"}, "fixture")
    profile = tmp_path / "profile"
    command = [sys.executable, "-B", "-m", "anaconda_harness", "--console", "--repo", str(repo),
               "--scope", ".", "--ledger-dir", str(profile), *flags,
               "implementar", "Corrigir a soma"]

    result = subprocess.run(command, cwd=repo, input="\n", text=True, encoding="utf-8",
                            capture_output=True, timeout=60, env=os.environ.copy())

    assert result.returncode == 1, result.stdout + result.stderr
    assert "tests/test_a.py, tests/test_b.py" in result.stdout
    assert "Enviar este pedido de patch?" in result.stdout
    assert "Cancelado. Nada foi enviado." in result.stderr
    assert not profile.exists()
    assert subprocess.check_output(["git", "-C", str(repo), "status", "--porcelain"],
                                   text=True, env=os.environ.copy()).strip() == ""


def test_console_rejects_whitespace_inside_cli_test_target(tmp_path: Path):
    repo = tmp_path / "repo"
    fixture_repository(repo, {"source.py": "value = 1\n"}, "fixture")
    profile = tmp_path / "profile"
    command = [sys.executable, "-B", "-m", "anaconda_harness", "--console", "--repo", str(repo),
               "--scope", ".", "--ledger-dir", str(profile), "--tests",
               "tests/test_a.py --testes=tests/test_b.py", "implementar", "Corrigir a soma"]

    result = subprocess.run(command, cwd=repo, input="\n", text=True, encoding="utf-8",
                            capture_output=True, timeout=60, env=os.environ.copy())

    assert result.returncode == 1, result.stdout + result.stderr
    assert "Alvo de teste inválido" in result.stderr
    assert "Enviar este pedido de patch?" not in result.stdout
    assert not profile.exists()


@pytest.mark.parametrize("request_text", ['"erro" ao somar', '"erro" ao somar  "zero"', "'x' vale  2"])
def test_console_sends_quoted_phrases_to_the_patch_preview_unchanged(tmp_path, request_text):
    repo = tmp_path / "loja"
    fixture_repository(repo, {"soma.py": "total = 1\n"}, "loja")
    profile = tmp_path / "perfil"
    expected = implementation.prepare(repo, ".", profile, request_text)
    result = subprocess.run(
        [sys.executable, "-B", "-m", "anaconda_harness", "--console", "--repo", str(repo),
         "--ledger-dir", str(profile)], cwd=repo, input=f"/implementar {request_text}\n\n/sair\n",
        text=True, encoding="utf-8", capture_output=True, timeout=40, check=True,
    )
    assert f"Prompt: {expected.bytes} bytes UTF-8" in result.stdout
    assert "Cancelado. Nada foi enviado." in result.stdout
    assert not profile.exists()


@pytest.mark.parametrize("options", [[], ["--repo", "."], ["--scope", "src"]])
def test_authorized_initial_patch_requires_an_explicit_repository_and_scope(tmp_path, options):
    # An unborn branch cannot supply any files, even if the preflight were to fail.
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True, timeout=15)
    result = subprocess.run(
        [sys.executable, "-B", "-m", "anaconda_harness", "--console", "--authorized",
         *options, "implementar", "Documente a soma."], cwd=tmp_path,
        input="", text=True, encoding="utf-8", capture_output=True, timeout=30,
    )
    assert result.returncode == 1
    assert "--repo" in result.stderr and "--scope" in result.stderr
    assert not (tmp_path / ".anaconda").exists()


@pytest.mark.parametrize("target", ["", ",", "tests/a.py,", "tests/a.py,,tests/b.py"])
def test_an_empty_test_target_cannot_fall_back_to_other_tests(target):
    with pytest.raises(ValueError, match="Alvo de teste inválido"):
        patch_ui._split_tests(f"--testes={target} Corrija a soma")
