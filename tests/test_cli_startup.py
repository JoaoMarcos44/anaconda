"""Exercise installed entry points and module startup without provider access."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tomllib

import pytest


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["scripts"]

_RUN = """\
import importlib
import importlib.metadata
import runpy
import sys

root, entry, version, track_import, *args = sys.argv[1:]
sys.path.insert(0, root)
if version == 'missing':
    def missing(name):
        raise importlib.metadata.PackageNotFoundError(name)
    importlib.metadata.version = missing
elif version == 'long':
    importlib.metadata.version = lambda name: '1.' + '0' * 120
sys.argv = ['anaconda', *args]
try:
    if entry == 'module':
        runpy.run_module('anaconda_harness', run_name='__main__')
    else:
        module, function = entry.split(':')
        raise SystemExit(getattr(importlib.import_module(module), function)())
finally:
    if track_import == 'yes' and 'anaconda_harness.cli' in sys.modules:
        print('cli imported', file=sys.stderr)
"""


def run_entry(entry, args, *, version="installed", track_import=False, columns="80"):
    env = os.environ.copy()
    env["COLUMNS"] = columns
    return subprocess.run(
        [sys.executable, "-I", "-B", "-c", _RUN, str(ROOT), entry, version,
         "yes" if track_import else "no", *args],
        cwd=ROOT, capture_output=True, env=env, timeout=15,
    )


@pytest.mark.parametrize("entry", [SCRIPTS["anaconda"], SCRIPTS["anaconda-audit"], "module"])
def test_version_does_not_load_cli(entry):
    result = run_entry(entry, ["--version"], track_import=True)
    assert result.returncode == 0
    assert result.stdout.startswith(b"anaconda ")
    assert result.stderr == b""


@pytest.mark.parametrize("entry", [SCRIPTS["anaconda"], SCRIPTS["anaconda-audit"], "module"])
@pytest.mark.parametrize("flag, language, columns", [("-h", "en", "110"), ("--help", "pt", "42")])
def test_standalone_help_uses_the_same_parser_without_starting_a_session(entry, flag, language, columns, monkeypatch):
    monkeypatch.setenv("ANACONDA_LANG", language)
    expected = run_entry("anaconda_harness.cli:main", [flag], columns=columns)
    actual = run_entry(entry, [flag], columns=columns, track_import=True)
    assert expected.returncode == actual.returncode == 0
    assert b"--from-line" in actual.stdout and actual.stdout == expected.stdout
    assert expected.stderr == actual.stderr == b""


@pytest.mark.parametrize("entry", [SCRIPTS["anaconda"], "module"])
@pytest.mark.parametrize("setting, heading", [(None, b"Usage:"), ("en", b"Usage:"),
                                               ("pt", b"Uso:"), ("auto", b"Uso:")])
def test_standalone_help_defaults_to_english_on_a_portuguese_system(entry, setting, heading, monkeypatch):
    for name in ("LC_ALL", "LC_MESSAGES", "ANACONDA_LANG"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LANG", "pt_BR.UTF-8")
    if setting:
        monkeypatch.setenv("ANACONDA_LANG", setting)
    result = run_entry(entry, ["--help"])
    assert result.returncode == 0 and not result.stderr
    assert result.stdout.startswith(heading)


def test_checkout_console_starts_in_english_and_keeps_both_language_commands(tmp_path, monkeypatch):
    for name in ("LC_ALL", "LC_MESSAGES", "ANACONDA_LANG"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LANG", "pt_BR.UTF-8")
    monkeypatch.setenv("PYTHONIOENCODING", "utf-8")
    result = subprocess.run(
        [sys.executable, "-B", str(ROOT / "harness.py")],
        input="/language\n/idioma pt\n/language en\n/idioma auto\n/language en\n/sair\n", text=True, encoding="utf-8",
        cwd=tmp_path, capture_output=True, env=os.environ.copy(), timeout=20,
    )
    assert result.returncode == 0 and not result.stderr
    assert "Software engineering and defensive review" in result.stdout
    assert result.stdout.count("Interface language: English") == 3
    assert result.stdout.count("Idioma da interface: português") == 2


@pytest.mark.parametrize("language", ["en", "pt"])
def test_global_help_works_on_an_ascii_pipe_without_site_packages(language):
    result = subprocess.run([sys.executable, "-S", "-B", "-m", "anaconda_harness", "--help"],
                            env={**os.environ, "PYTHONPATH": str(ROOT), "PYTHONIOENCODING": "ascii",
                                 "ANACONDA_LANG": language, "COLUMNS": "72"},
                            cwd=ROOT, capture_output=True, timeout=15)
    assert result.returncode == 0 and not result.stderr
    assert result.stdout.isascii() and b"--from-line" in result.stdout and b"--scope" in result.stdout


@pytest.mark.parametrize("entry", [SCRIPTS["anaconda"], SCRIPTS["anaconda-audit"], "module"])
@pytest.mark.parametrize("args", [
    ["--version"], ["--version", "--help"], ["--help", "--version"],
    ["--unknown-option"], ["--rules"], ["--benchmark-cases"],
])
def test_entry_points_match_existing_parser(entry, args):
    expected = run_entry("anaconda_harness.cli:main", args)
    actual = run_entry(entry, args)
    assert (actual.returncode, actual.stdout, actual.stderr) == (
        expected.returncode, expected.stdout, expected.stderr,
    )


@pytest.mark.parametrize("entry", [SCRIPTS["anaconda"], SCRIPTS["anaconda-audit"], "module"])
@pytest.mark.parametrize("version", ["missing", "long"])
def test_version_matches_parser_without_distribution_or_with_long_version(entry, version):
    expected = run_entry("anaconda_harness.cli:main", ["--version"], version=version, columns="20")
    actual = run_entry(entry, ["--version"], version=version, columns="20")
    assert (actual.returncode, actual.stdout, actual.stderr) == (
        expected.returncode, expected.stdout, expected.stderr,
    )
    if version == "missing":
        assert actual.stdout.replace(b"\r\n", b"\n") == b"anaconda (checkout\nlocal)\n"


@pytest.mark.parametrize("entry", [SCRIPTS["anaconda"], SCRIPTS["anaconda-audit"], "module", "anaconda_harness.cli:main"])
@pytest.mark.parametrize("language,expected", [(None, b"local checkout"), ("en", b"local checkout"), ("pt", b"checkout local")])
def test_version_without_installed_metadata_uses_the_interface_language(entry, language, expected, monkeypatch):
    monkeypatch.setenv("LANG", "pt_BR.UTF-8")
    if language:
        monkeypatch.setenv("ANACONDA_LANG", language)
    else:
        monkeypatch.delenv("ANACONDA_LANG", raising=False)
    result = run_entry(entry, ["--version"], version="missing", track_import=entry != "anaconda_harness.cli:main")
    assert result.returncode == 0 and not result.stderr
    assert result.stdout.strip() == b"anaconda (" + expected + b")"


@pytest.mark.parametrize("complete", [False, True], ids=["interrupted", "intact"])
def test_version_and_diagnostics_survive_interrupted_metadata(tmp_path, monkeypatch, capsys, complete):
    from anaconda_harness import launcher

    info = tmp_path / "anaconda_research_harness-1.2.3+local.dist-info"
    info.mkdir()
    # Interrupt a UTF-8 README in METADATA after the version header has been written.
    data = "Metadata-Version: 2.4\nName: anaconda-research-harness\nVersion: 1.2.3+local\n\nCafé".encode()
    (info / "METADATA").write_bytes(data if complete else data[:-1])
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setenv("COLUMNS", "80")
    monkeypatch.setattr(sys, "argv", ["anaconda", "--version"])
    assert launcher.main() == 0
    out, err = capsys.readouterr()
    assert out == ("anaconda 1.2.3+local\n" if complete else "anaconda (checkout local)\n")
    assert not err

    monkeypatch.setattr(sys, "argv", ["anaconda", "--doctor"])
    assert launcher.main() == 0
    out, err = capsys.readouterr()
    assert json.loads(out)["package"]["version"] == ("1.2.3+local" if complete else None)
    assert not err


def test_programmatic_cli_keeps_cache_and_json_hooks(monkeypatch, capsys):
    from anaconda_harness import cli, repository_actions

    cache = object()
    results = []

    def repository_action(request, *, ast_cache):
        assert request.action == "analyze" and ast_cache is cache
        return {"status": "offline"}

    monkeypatch.setattr(repository_actions, "run", repository_action)
    assert cli.main(["--repo", ".", "--scope", "example.py", "--authorized", "--analyze"],
                    ast_cache=cache, on_json=results.append) == 0
    assert results == [{"status": "offline"}]
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("entry", [SCRIPTS["anaconda"], SCRIPTS["anaconda-audit"], "module"])
@pytest.mark.parametrize("command", ["update", "/update"])
@pytest.mark.parametrize("failure", [False, True], ids=["success", "error"])
def test_standalone_update_can_start_without_runtime_dependencies(tmp_path, entry, command, failure):
    # -S models an installation with the console entry points but no third-party packages.
    script = """
import importlib
import runpy
import sys
root, entry, command, fail = sys.argv[1:]
sys.path.insert(0, root)
from anaconda_harness import updater
def isolated_update():
    assert "anaconda_harness.cli" not in sys.modules
    if fail == "yes":
        raise updater.UpdateError("offline")
    print("updated")
    return 0
updater.update_package = isolated_update
sys.argv = ["anaconda", command]
if entry == "module":
    runpy.run_module("anaconda_harness", run_name="__main__")
else:
    name, attr = entry.split(":")
    raise SystemExit(getattr(importlib.import_module(name), attr)())
"""
    result = subprocess.run([sys.executable, "-I", "-B", "-S", "-c", script, str(ROOT), entry,
                             command, "yes" if failure else "no"], cwd=tmp_path, capture_output=True, timeout=15)
    assert result.returncode == int(failure)
    assert result.stdout.strip() == (b"" if failure else b"updated")
    assert result.stderr.strip() == (b"ANACONDA: offline" if failure else b"")
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("header", [b"Version:", b"Version: ", b"Version:\t\n"])
def test_doctor_treats_an_empty_version_header_as_unavailable(tmp_path, monkeypatch, capsys, header):
    from anaconda_harness import launcher

    info = tmp_path / "anaconda_research_harness-1.2.3.dist-info"
    info.mkdir()
    (info / "METADATA").write_bytes(b"Metadata-Version: 2.4\nName: anaconda-research-harness\n" + header)
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setattr(sys, "argv", ["anaconda", "--doctor"])
    assert launcher.main() == 0
    out, err = capsys.readouterr()
    assert not err
    assert json.loads(out)["package"]["version"] is None
