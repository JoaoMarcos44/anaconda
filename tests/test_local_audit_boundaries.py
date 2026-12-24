"""Regressions for copied commands, private journal paths and terminal path round trips."""
import os
import shutil
import subprocess
from types import SimpleNamespace

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document

from anaconda_harness import console_ui, patch_ui, rsi, terminal
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.snapshot import _environment
from anaconda_harness.terminal_views import _argument


@pytest.mark.skipif(os.name != "posix", reason="The copied command is explicitly for sh/Bash")
def test_copied_undo_restores_only_literal_paths_without_shell_expansion(tmp_path):
    names = ["pkg/$(touch UNDO_MARKER).py", "pkg/`touch UNDO_MARKER`.py", "a b.py", "a'\"b.py",
             "-option.py", ":(glob)*.py", "[ab].py"]
    repo = tmp_path / "repo"
    fixture_repository(repo, {name: "VALUE = 1\n" for name in [*names, "other.py"]}, "fixture")
    for name in [*names, "other.py"]:
        (repo/name).write_text("VALUE = 2\n", encoding="utf-8")
    blocks = patch_ui._undo_blocks(names, [])
    line = next(block.text for block in blocks if getattr(block, "text", "").startswith("Undo"))
    command = line.split(": ", 1)[1]
    subprocess.run([shutil.which("sh"), "-c", command], cwd=repo, env=_environment(), check=True,
                   capture_output=True, timeout=10)
    assert not (repo/"UNDO_MARKER").exists()
    assert all((repo/name).read_text(encoding="utf-8") == "VALUE = 1\n" for name in names)
    assert (repo/"other.py").read_text(encoding="utf-8") == "VALUE = 2\n"


def test_unknown_windows_shell_gets_manual_undo_instructions(monkeypatch):
    monkeypatch.setattr(patch_ui, "os", SimpleNamespace(name="nt"))
    blocks = patch_ui._undo_blocks(["file%VAR%.py"], ["new.py"])
    text = "\n".join(getattr(block, "text", "") for block in blocks)
    assert "git restore" not in text and "--literal-pathspecs" not in text
    assert "use Git to restore" in text and "manually remove" in text


def _symlink(link, target, *, directory=False):
    try:
        link.symlink_to(target, target_is_directory=directory)
    except (NotImplementedError, OSError) as exc:
        pytest.skip(f"symlink creation unavailable: {exc}")


@pytest.mark.parametrize("existing", [False, True])
def test_journal_refuses_final_symlink_without_touching_destination(tmp_path, existing):
    profile = tmp_path/"profile"
    path = rsi.journal_path(profile)
    path.parent.mkdir(parents=True)
    outside = tmp_path/"outside.jsonl"
    if existing:
        outside.write_bytes(b"")
    _symlink(path, outside)
    with pytest.raises(OSError):
        rsi.record(profile, "inicio", {})
    assert outside.exists() is existing
    if existing:
        assert outside.read_bytes() == b""


@pytest.mark.parametrize("component", ["profile", "rsi"])
def test_journal_refuses_linked_profile_or_internal_directory(tmp_path, component):
    profile = tmp_path/"profile"
    outside = tmp_path/"outside"
    outside.mkdir()
    if component == "profile":
        link = profile
    else:
        profile.mkdir()
        link = profile/"rsi"
    _symlink(link, outside, directory=True)
    with pytest.raises(OSError):
        rsi.record(profile, "inicio", {})
    assert list(outside.iterdir()) == []


def test_journal_accepts_a_physical_profile_below_a_trusted_parent_alias(tmp_path):
    physical = tmp_path/"physical"
    physical.mkdir()
    alias = tmp_path/"parent-alias"
    _symlink(alias, physical, directory=True)
    profile = alias/"profile"
    rsi.record(profile, "inicio", {})
    rsi.record(profile, "fim", {})
    assert rsi.verify_journal(rsi.journal_path(profile)) == 2
    assert (physical/"profile/rsi/diario.jsonl").is_file()


def test_journal_refuses_hardlinks_before_append(tmp_path):
    profile = tmp_path/"profile"
    path = rsi.journal_path(profile)
    path.parent.mkdir(parents=True)
    outside = tmp_path/"outside.jsonl"
    outside.write_bytes(b"")
    try:
        path.hardlink_to(outside)
    except OSError as exc:
        pytest.skip(f"hardlinks unavailable: {exc}")
    with pytest.raises(OSError):
        rsi.record(profile, "inicio", {})
    assert outside.read_bytes() == b""


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX FIFO")
def test_journal_refuses_fifo_without_blocking(tmp_path):
    path = rsi.journal_path(tmp_path/"profile")
    path.parent.mkdir(parents=True)
    os.mkfifo(path)
    with pytest.raises(OSError):
        rsi.record(tmp_path/"profile", "inicio", {})


@pytest.mark.skipif(os.name != "nt", reason="Windows junction")
def test_journal_refuses_directory_junction(tmp_path):
    profile = tmp_path/"profile"
    profile.mkdir()
    outside = tmp_path/"outside"
    outside.mkdir()
    created = subprocess.run(["cmd", "/c", "mklink", "/J", str(profile/"rsi"), str(outside)],
                             capture_output=True, timeout=10)
    if created.returncode:
        pytest.skip("junction creation unavailable")
    with pytest.raises(OSError):
        rsi.record(profile, "inicio", {})
    assert list(outside.iterdir()) == []


def test_journal_verifies_and_appends_the_same_open_file(tmp_path, monkeypatch):
    profile = tmp_path/"profile"
    rsi.record(profile, "inicio", {})
    path = rsi.journal_path(profile)
    held = path.with_name("held.jsonl")
    outside = tmp_path/"outside.jsonl"
    outside.write_bytes(b"")
    original = rsi._chain

    def replace_after_read(path, *, stream=None, **kwargs):
        result = original(path, stream=stream, **kwargs)
        if stream is not None:
            if os.name == "nt":
                with pytest.raises(PermissionError):
                    path.rename(held)
            else:
                path.rename(held)
                path.symlink_to(outside)
        return result

    monkeypatch.setattr(rsi, "_chain", replace_after_read)
    rsi.record(profile, "fim", {})
    assert outside.read_bytes() == b""
    assert rsi.verify_journal(path if os.name == "nt" else held) == 2


def test_rejected_rsi_cycle_escapes_untrusted_diagnostics(tmp_path, monkeypatch, capsys):
    repo, dev = tmp_path / "repo", tmp_path / "dev"
    fixture_repository(repo, {"sample.py": "def total(): return 1\n"}, "Local preparation")
    dev.mkdir()
    (dev / "example.txt").write_text("fixture", encoding="utf-8")
    rsi.seal_dataset(dev)
    cycle = rsi.CycleResult("patch\x1b[2J", "REJEITADO", ("bad\x1b[31m.py\r\nforged",), None)
    report = rsi.Report(rsi.Metrics(1, 1.0, 1.0, 10), (cycle,), "max_ciclos", 0, 0.0)
    monkeypatch.setattr(rsi, "implementation_generator", lambda *a, **k: None)
    monkeypatch.setattr(rsi, "execute_cycle", lambda *a, **k: report)
    monkeypatch.setattr("builtins.input", lambda *_: "RSI")
    assert rsi.main_cli(["ciclo", "--repo", str(repo), "--dev-set", str(dev), "--scope", ".",
                         "--ledger-dir", str(tmp_path/"profile"), "--authorized"]) == 0
    output = capsys.readouterr().out
    assert "\x1b" not in output and "\r" not in output
    assert "bad\\u001b[31m.py\\u000d\\u000aforged" in output


@pytest.mark.parametrize("path", ['"."/target.py', "'.'/target.py", '"leading.py', "'leading.py", "plain.py"])
@pytest.mark.parametrize("typed", ["/ler ", '/ler "', "/ler '"])
def test_completed_paths_survive_the_argument_parser(path, typed):
    completer = console_ui._ConsoleCompleter(terminal.completion_commands())
    completer.paths = (path,)
    items = list(completer.get_completions(Document(typed), CompleteEvent(completion_requested=True)))
    assert len(items) == 1
    assert _argument(items[0].text, with_line=True) == path


@pytest.mark.skipif(os.name == "nt", reason="Windows filenames cannot contain double quotes")
def test_completed_quoted_directory_selects_it_instead_of_the_repository_root(tmp_path, capsys):
    repo = tmp_path/"repo"
    fixture_repository(repo, {'"."/target.py': "VALUE = 1\n", "other.py": "VALUE = 2\n"}, "fixture")
    session = terminal.Session(repo=repo, data_dir=tmp_path/"profile")
    session.execute("/indexar")
    completer = console_ui._ConsoleCompleter(terminal.completion_commands())
    completer.paths = session.paths
    items = list(completer.get_completions(Document("/escopo "), CompleteEvent(completion_requested=True)))
    chosen = next(item for item in items if item.display_meta_text == "pasta")
    session.execute("/escopo " + chosen.text)
    assert session.scope == '"."'
    assert session.scope != "."
