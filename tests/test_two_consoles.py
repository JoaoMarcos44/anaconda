"""A second console of the same project waits for the first one instead of losing the question."""
import subprocess
import sys
import threading
import time

import pytest

from anaconda_harness import locking, motion

HOLDER = "import sys\nfrom pathlib import Path\nfrom anaconda_harness.locking import audit_lock\nwith audit_lock(Path(sys.argv[1])):\n    print('pronto', flush=True)\n    sys.stdin.read()\n"


@pytest.fixture
def other(tmp_path):
    """Another program that uses the project until `close` is called."""
    process = subprocess.Popen([sys.executable, "-c", HOLDER, str(tmp_path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    assert process.stdout.readline().strip() == "pronto"

    def close():
        if process.poll() is None:
            process.stdin.close()
            process.wait(timeout=20)
    yield close
    close()
    process.stdout.close()


def test_a_script_is_refused_at_once(tmp_path, other):
    start = time.monotonic()
    with pytest.raises(ValueError, match="Outro ANACONDA está usando este projeto agora"), locking.audit_lock(tmp_path):
        pytest.fail("two programs at once")
    assert time.monotonic() - start < 1
    other()
    with locking.audit_lock(tmp_path):
        pass


def test_the_console_waits_and_says_so(tmp_path, other, monkeypatch):
    waiting = motion.Waiting("Contacting Codex CLI", output=None)
    labels, change = [], waiting.set_label
    monkeypatch.setattr(waiting, "set_label", lambda label: (labels.append(label), change(label)))
    monkeypatch.setattr(motion, "_current", [waiting])
    threading.Timer(0.5, other).start()
    start = time.monotonic()
    with locking.patient(), locking.audit_lock(tmp_path):
        assert 0.4 < time.monotonic() - start < 15
        assert labels == ["Another ANACONDA is using this project. Waiting for its turn", "Contacting Codex CLI"]
    assert not locking._HELD


def test_ctrl_c_gives_up_and_leaves_the_other_alone(tmp_path, other, monkeypatch):
    monkeypatch.setattr(locking.time, "sleep", lambda seconds: (_ for _ in ()).throw(KeyboardInterrupt))
    with pytest.raises(KeyboardInterrupt), locking.patient(), locking.audit_lock(tmp_path):
        pytest.fail("two programs at once")
    monkeypatch.undo()
    with pytest.raises(ValueError), locking.audit_lock(tmp_path):
        pytest.fail("two programs at once")


def test_the_wait_has_an_end(tmp_path, other, monkeypatch):
    monkeypatch.setattr(locking, "_LONGEST_WAIT", 0.5)
    with pytest.raises(ValueError, match="Espere ele terminar"), locking.patient(), locking.audit_lock(tmp_path):
        pytest.fail("two programs at once")


def test_the_same_program_never_waits_for_itself(tmp_path):
    start = time.monotonic()
    with locking.patient(), locking.audit_lock(tmp_path):
        with pytest.raises(ValueError, match="Outro ANACONDA"), locking.audit_lock(tmp_path):
            pytest.fail("two locks at once")
        with pytest.raises(ValueError), locking.audit_lock(tmp_path):
            pytest.fail("two locks at once")
    with locking.audit_lock(tmp_path):
        assert time.monotonic() - start < 2


def test_only_the_console_is_patient(tmp_path, monkeypatch):
    from anaconda_harness import terminal
    seen = []
    monkeypatch.setattr(terminal.Session, "execute", lambda self, line: (seen.append(locking._PATIENT.get()), False)[1])
    monkeypatch.setattr("builtins.input", lambda prompt="": "/sair")
    monkeypatch.chdir(tmp_path)
    terminal.session(data_dir=tmp_path / "perfil")
    assert seen == [False] and not locking._PATIENT.get()  # a script that writes to the console by a pipe


@pytest.mark.parametrize("attended", [True, False])
def test_one_command_waits_only_when_somebody_watches_it(tmp_path, other, monkeypatch, capsys, attended):
    from anaconda_harness import cli
    from anaconda_harness.experiment_data import fixture_repository
    fixture_repository(tmp_path / "repo", {"a.py": "x = 1\n"}, "Base")
    monkeypatch.chdir(tmp_path / "repo")
    monkeypatch.setattr(cli, "_attended", lambda: attended)
    # Git startup may take longer than a fixed timer. Keep the lock through the first real conflict.
    wait = locking._taken_later
    waited = []

    def release_then_wait(handle):
        waited.append(True)
        other()
        return wait(handle)

    monkeypatch.setattr(locking, "_taken_later", release_then_wait)
    assert cli.main(["--ledger-dir", str(tmp_path), "analisar"]) == (0 if attended else 1)
    shown = capsys.readouterr()
    assert bool(waited) is attended
    assert ("Outro ANACONDA está usando este projeto" in shown.err) is not attended and not locking._PATIENT.get()
