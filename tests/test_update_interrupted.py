"""An update that is interrupted leaves a command that works."""
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from anaconda_harness import updater

EXCHANGE = """\
import os, sys, time
folder, seconds = sys.argv[1], float(sys.argv[2])
os.rename(os.path.join(folder, "anaconda_harness"), os.path.join(folder, "~naconda_harness"))
time.sleep(seconds)
os.mkdir(os.path.join(folder, "anaconda_harness"))
os.rmdir(os.path.join(folder, "~naconda_harness"))
"""


@pytest.fixture
def site(tmp_path, monkeypatch):
    folder = tmp_path / "site"
    (folder / "anaconda_harness").mkdir(parents=True)
    monkeypatch.setattr(updater, "_site_paths", lambda: [str(folder), str(tmp_path / "ausente")])
    return folder


def run(tmp_path, code, *args, **options):
    updater._apart([sys.executable, "-I", "-c", code, *map(str, args)], scratch=tmp_path, env=dict(os.environ), description="instalar", **options)


def interrupt_when(condition):
    """Ctrl+C as the console sends it, once the condition is true."""
    def wait():
        for _ in range(1000):
            if condition():
                return signal.raise_signal(signal.SIGINT)
            time.sleep(0.01)
    thread = threading.Thread(target=wait, daemon=True)
    thread.start()
    return thread


def test_ctrl_c_during_the_exchange_waits_for_the_end(tmp_path, site, capsys):
    thread = interrupt_when(lambda: (site / "~naconda_harness").exists())
    run(tmp_path, EXCHANGE, site, 1)
    thread.join()
    assert [path.name for path in site.iterdir()] == ["anaconda_harness"]
    assert "Trocando os arquivos" in capsys.readouterr().out


def test_ctrl_c_before_the_exchange_ends_pip_and_its_programs(tmp_path, site):
    code = ("import subprocess, sys, time\nchild = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
            "open(sys.argv[1], 'w').write(str(child.pid))\ntime.sleep(60)")
    started = tmp_path / "pid"
    interrupt_when(lambda: started.exists() and started.read_text().strip())
    start = time.monotonic()
    with pytest.raises(KeyboardInterrupt):
        run(tmp_path, code, started)
    from anaconda_harness.processes import process_alive
    deadline = time.monotonic() + 5
    while process_alive(int(started.read_text())) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not process_alive(int(started.read_text())) and time.monotonic() - start < 30
    assert (site / "anaconda_harness").is_dir()


def test_ctrl_c_during_the_merge_of_the_checkout_waits_for_the_end(tmp_path, site):
    """A Git that stops here leaves half of the new files, and every later update refuses the local changes."""
    interrupt_when((site / "started").exists)
    run(tmp_path, "import time; open('started', 'w').close(); time.sleep(.6); open('ended', 'w').close()", whole=True, cwd=site)
    assert (site / "ended").exists()


def test_an_older_folder_of_pip_does_not_look_like_an_exchange(tmp_path, site):
    (site / "~naconda_harness").mkdir()
    ready = tmp_path / "ready"
    interrupt_when(ready.exists)
    with pytest.raises(KeyboardInterrupt):
        run(tmp_path, "import sys, time; open(sys.argv[1], 'w').close(); time.sleep(60)", ready)


def test_the_time_limit_gives_the_exchange_a_last_chance(tmp_path, site, monkeypatch):
    monkeypatch.setattr(updater, "_PIP_SECONDS", 0.6)
    run(tmp_path, EXCHANGE, site, 1.2)
    with pytest.raises(updater.UpdateError, match="Tempo esgotado"):
        run(tmp_path, "import time; time.sleep(60)")
    monkeypatch.setattr(updater, "_EXCHANGE_SECONDS", 0.5)
    with pytest.raises(updater.UpdateError, match="Tempo esgotado"):
        run(tmp_path, EXCHANGE, site, 60)


@pytest.mark.parametrize("written, step", [
    ("ERROR: Could not install packages due to an OSError: [Errno 28] No space left on device", "O disco está cheio"),
    ("ERROR: [WinError 32] O arquivo já está sendo usado por outro processo: 'C:\\\\p\\\\anaconda.exe'", "Feche as outras janelas"),
    ("ERROR: [WinError 5] Acesso negado: 'C:\\\\p'", "Feche as outras janelas"), ("ERROR: [Errno 13] Permission denied: '/usr/lib'", "Feche as outras janelas"),
    ("fatal: unable to access 'https://github.com/x.git/': Could not resolve host: github.com", "Confira a conexão"),
    ("fatal: Unable to create '/x/.git/index.lock': File exists.", "apague o arquivo .git/index.lock"),
    ("WARNING: Retrying after connection broken by 'NewConnectionError(...)'", "Confira a conexão"), ("ERROR: resolution-too-deep segredo-na-saida", "")])
def test_a_failure_says_the_next_step_without_the_text_of_pip(tmp_path, site, written, step):
    with pytest.raises(updater.UpdateError) as error:
        run(tmp_path, "import sys; sys.stderr.write(sys.argv[1]); sys.exit(3)", written)
    assert str(error.value).startswith("Falha ao instalar (código 3).") and step in str(error.value) and error.value.returncode == 3
    assert "segredo" not in str(error.value) and "C:" not in str(error.value) and (step or str(error.value).endswith("(código 3)."))
    with pytest.raises(updater.UpdateError) as error:
        updater._run([sys.executable, "-c", "import sys; sys.stderr.write(sys.argv[1]); sys.exit(3)", written], cwd=tmp_path, env=dict(os.environ), description="consultar")
    assert step in str(error.value)


def test_a_huge_output_of_pip_is_read_quickly():
    start = time.perf_counter()
    assert updater._why("connection " * 200_000) == updater._why("a" * 2_000_000) == ""
    assert time.perf_counter() - start < 2


def _metadata(folder: Path, version: str = "1.4.0") -> None:
    folder.mkdir()
    (folder / "METADATA").write_text(f"Metadata-Version: 2.1\nName: anaconda-research-harness\nVersion: {version}\n", encoding="utf-8")


def test_the_metadata_that_pip_set_aside_only_serve_the_repair(tmp_path, site):
    with pytest.raises(updater.UpdateError, match="não está instalada"):
        updater._distribution()
    _metadata(site / "~naconda_research_harness-1.3.0.dist-info", "1.3.0")
    left = updater._distribution()
    assert left.version == "1.3.0" and not updater._ready(left, tmp_path, dict(os.environ))
    _metadata(site / "anaconda_research_harness-1.4.0.dist-info")
    assert updater._distribution().version == "1.4.0"


def test_a_good_update_removes_only_what_it_left(tmp_path, site):
    for name in ("~naconda_harness", "~-aconda_harness", "~naconda_research_harness-1.4.0.dist-info", "~rompt_toolkit", "~", "naconda_harness"):
        (site / name).mkdir()
    (site / "~naconda_harness" / "cli.py").write_text("x")
    updater._remove_abandoned()
    assert sorted(path.name for path in site.iterdir()) == ["anaconda_harness", "naconda_harness", "~", "~rompt_toolkit"]


def test_on_windows_pip_has_no_window_to_lose(tmp_path, site, monkeypatch):
    """Without a console of its own, the window that closes would end pip in the middle of the exchange."""
    options = {}

    class Pip:
        returncode = 0

        def __init__(self, command, **given):
            options.update(given)

        def poll(self):
            return 0
    monkeypatch.setattr(updater, "os", SimpleNamespace(name="nt", listdir=os.listdir, path=os.path))
    monkeypatch.setattr(updater, "subprocess", SimpleNamespace(Popen=Pip, DEVNULL=subprocess.DEVNULL, CREATE_NO_WINDOW=0x08000000))
    run(tmp_path, "")
    assert options["creationflags"] == 0x08000000 and "start_new_session" not in options


def test_on_windows_the_programs_that_pip_started_end_with_it(monkeypatch):
    calls = []
    process = SimpleNamespace(pid=4321, kill=lambda: calls.append("kill"), wait=lambda: calls.append("wait"))
    monkeypatch.setattr(updater, "os", SimpleNamespace(name="nt", environ={"SystemRoot": "C:\\Windows"}))
    monkeypatch.setattr(updater.subprocess, "run", lambda command, **options: calls.append(command))
    updater._stop(process)
    assert calls[0][0].endswith("taskkill.exe") and calls[0][1:] == ["/PID", "4321", "/T", "/F"] and calls[1:] == ["kill", "wait"]
