"""Exercise disposable worktrees, patch application, timeouts and minimal environments."""
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time

import pytest

from anaconda_harness import processes, sandbox_git
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.sandbox_git import (
    OUTPUT_LIMIT, Outcome, minimal_environment, apply_patch, with_worktree, execute,
)
from anaconda_harness.snapshot import _environment, _git_executable


PATCH_VALID = (
    "diff --git a/valor.py b/valor.py\n"
    "--- a/valor.py\n"
    "+++ b/valor.py\n"
    "@@ -1 +1 @@\n"
    "-VALOR = 1\n"
    "+VALOR = 2\n"
)
PATCH_INVALID = PATCH_VALID.replace("-VALOR = 1", "-VALOR = 99")


@pytest.fixture
def repository(tmp_path):
    repo = tmp_path / "repo"
    commit = fixture_repository(repo, {"valor.py": "VALOR = 1\n"}, "base")
    return repo, commit


def _worktrees(repo):
    output = subprocess.check_output(
        [_git_executable(), "-C", str(repo), "worktree", "list", "--porcelain"], env=_environment(), text=True
    )
    return [Path(line[len("worktree "):]).resolve() for line in output.splitlines() if line.startswith("worktree ")]


def test_valid_patch_and_command_run_in_worktree(repository):
    repo, commit = repository
    with with_worktree(repo, commit) as worktree:
        assert not worktree.resolve().is_relative_to(repo.resolve())
        applied = apply_patch(worktree, PATCH_VALID)
        run = execute([sys.executable, "-c", "import valor; print(valor.VALOR)"], worktree, 60)
    assert isinstance(applied, Outcome) and applied.code == 0
    assert run.code == 0 and run.output.strip() == "2" and not run.timed_out
    assert (repo / "valor.py").read_text() == "VALOR = 1\n"


def test_invalid_patch_fails_check_without_changes(repository):
    repo, commit = repository
    with with_worktree(repo, commit) as worktree:
        outcome = apply_patch(worktree, PATCH_INVALID)
        content = (worktree / "valor.py").read_text()
    assert outcome.code != 0 and not outcome.timed_out
    assert content == "VALOR = 1\n"


@pytest.mark.parametrize("kind", ["smudge", "process"])
def test_worktree_skips_local_filter(tmp_path, kind):
    repo = tmp_path / "repo-filtro"
    commit = fixture_repository(
        repo, {".gitattributes": "payload.txt filter=pwn\n", "payload.txt": "conteudo original\n"}, "base",
    )
    marker = tmp_path / f"filtro-{kind}-executado"
    code = f"from pathlib import Path; Path({str(marker)!r}).write_text('executado')"
    command = subprocess.list2cmdline([sys.executable, "-c", code]) if os.name == "nt" else shlex.join(
        [sys.executable, "-c", code]
    )
    subprocess.run(
        [_git_executable(), "-C", str(repo), "config", f"filter.pwn.{kind}", command],
        env=_environment(), check=True,
    )
    subprocess.run(
        [_git_executable(), "-C", str(repo), "config", "filter.pwn.required", "true"],
        env=_environment(), check=True,
    )

    with with_worktree(repo, commit) as worktree:
        assert not marker.exists()
        assert (worktree / "payload.txt").read_text() == "conteudo original\n"


def test_worktree_preserves_symbolic_revision(repository):
    repo, _ = repository
    with with_worktree(repo, "HEAD") as worktree:
        assert (worktree / "valor.py").read_text() == "VALOR = 1\n"


def test_worktree_removed_on_exception(repository):
    repo, commit = repository
    with pytest.raises(RuntimeError):
        with with_worktree(repo, commit) as worktree:
            created = worktree
            assert worktree.resolve() in _worktrees(repo)
            raise RuntimeError("falha no meio")
    assert not created.exists()
    assert _worktrees(repo) == [repo.resolve()]


def test_reject_option_like_commit(repository):
    repo, _ = repository
    with pytest.raises(ValueError):
        with with_worktree(repo, "--orphan"):
            pass
    assert _worktrees(repo) == [repo.resolve()]


def _exits_within(pid, timeout_s):
    """Check whether the process exits before the deadline or has already exited."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not handle:
            assert ctypes.get_last_error() == 87, ctypes.get_last_error()  # Invalid parameter indicates the process already exited.
            return True
        try:
            return kernel.WaitForSingleObject(handle, round(timeout_s * 1000)) == 0
        finally:
            kernel.CloseHandle(handle)
    limit = time.monotonic() + timeout_s
    while time.monotonic() < limit:
        if not processes.process_alive(pid):
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def adopt_timeout_grandchild():
    """Temporarily adopt the test's orphan on Linux, even when the container has no reaping init."""
    if not sys.platform.startswith("linux") or not Path("/proc/self/stat").is_file():
        yield False
        return

    import ctypes

    prctl = ctypes.CDLL(None, use_errno=True).prctl
    set_subreaper, get_subreaper = 36, 37
    previous = ctypes.c_int()
    if prctl(get_subreaper, ctypes.byref(previous), 0, 0, 0) or prctl(set_subreaper, 1, 0, 0, 0):
        # A restricted runner can still perform the original process-tree check.
        yield False
        return
    try:
        yield True
    finally:
        if prctl(set_subreaper, previous.value, 0, 0, 0):
            raise OSError(ctypes.get_errno(), "Cannot restore the child subreaper flag")


def test_timeout_terminates_process_tree(tmp_path, adopt_timeout_grandchild):
    marker = tmp_path / "grandchild.pid"
    pending_marker = tmp_path / "grandchild.pid.tmp"
    grandchild = "import time; time.sleep(30)"
    child = (
        "import os, subprocess, sys, time; "
        # Avoid inheriting the output pipe so the check below is decisive.
        f"p = subprocess.Popen([sys.executable, '-c', {grandchild!r}], stdout=subprocess.DEVNULL, "
        "stderr=subprocess.DEVNULL); "
        f"open({str(pending_marker)!r}, 'w').write(str(p.pid)); "
        f"os.replace({str(pending_marker)!r}, {str(marker)!r}); time.sleep(60)"
    )
    start = time.monotonic()
    outcome = execute([PYTHON_BASE, "-c", child], tmp_path, 1.5)
    assert outcome.timed_out and outcome.code != 0
    assert time.monotonic() - start < 15
    assert marker.exists(), "The child did not record the grandchild PID before the deadline"
    pid = int(marker.read_text())
    assert _exits_within(pid, 5), "The grandchild survived the timeout"
    if adopt_timeout_grandchild:
        # Reap only this known descendant, after checking that the timeout stopped it.
        reaped, _ = os.waitpid(pid, os.WNOHANG)
        assert reaped == pid


def test_output_truncated_at_limit(tmp_path):
    outcome = execute([sys.executable, "-c", f"print('x' * {OUTPUT_LIMIT * 3})"], tmp_path, 60)
    assert outcome.code == 0
    assert OUTPUT_LIMIT <= len(outcome.output) <= OUTPUT_LIMIT + 200


def test_command_environment_excludes_credentials(tmp_path, monkeypatch):
    for name in ("GITHUB_TOKEN", "GH_HOST", "OPENAI_ORG", "ANTHROPIC_MODEL", "MEU_SECRET", "DB_PASSWORD",
                 "API_KEY_X", "QUALQUER_COISA"):
        monkeypatch.setenv(name, "sentinela")
    script = "import json, os; print(json.dumps(dict(os.environ)))"
    outcome = execute([sys.executable, "-c", script], tmp_path, 60)
    environment = {name.upper(): value for name, value in json.loads(outcome.output).items()}
    assert "sentinela" not in environment.values()
    assert "PATH" in environment
    if os.name == "nt":
        assert "SYSTEMROOT" in environment
    assert environment["TEMP"] == environment["TMP"]
    assert Path(environment["TEMP"]).resolve() != Path(os.environ.get("TEMP", "/")).resolve()
    assert not Path(environment["TEMP"]).exists()


def test_minimal_environment_filters_even_allowed_names():
    origin = {"PATH": "p", "SystemRoot": "r", "GITHUB_TOKEN": "t", "HOME": "h"}
    environment = minimal_environment(origin, "C:/tmp/x")
    assert environment["PATH"] == "p" and environment["SystemRoot"] == "r"
    assert environment["TEMP"] == environment["TMP"] == environment["TMPDIR"] == "C:/tmp/x"
    assert "GITHUB_TOKEN" not in environment and environment["HOME"] == "C:/tmp/x"


only_windows = pytest.mark.skipif(os.name != "nt", reason="Teto de recursos via Job Object do Windows.")


# On Windows, a virtual environment redirector and its interpreter use two process slots.
PYTHON_BASE = getattr(sys, "_base_executable", None) or sys.executable


@only_windows
def test_memory_limit_stops_command(tmp_path):
    cap = 128 * 2**20
    below = execute([PYTHON_BASE, "-c", "b = bytearray(16 * 2**20)"], tmp_path, 30, cap_ram=cap)
    assert below.code == 0 and not below.timed_out, below.output
    above = execute([PYTHON_BASE, "-c", "b = bytearray(512 * 2**20)"], tmp_path, 30, cap_ram=cap)
    assert above.code != 0 and not above.timed_out


@only_windows
def test_process_limit_rejects_grandchild(tmp_path):
    # The launcher and command fill both slots. A grandchild needs a third.
    without_grandchild = execute([PYTHON_BASE, "-c", "pass"], tmp_path, 30, max_processes=2)
    assert without_grandchild.code == 0 and not without_grandchild.timed_out, without_grandchild.output
    child = "import subprocess, sys; subprocess.run([sys.executable, '-c', 'pass'], check=True)"
    with_grandchild = execute([PYTHON_BASE, "-c", child], tmp_path, 30, max_processes=2)
    assert with_grandchild.code != 0 and not with_grandchild.timed_out
    headroom = execute([PYTHON_BASE, "-c", child], tmp_path, 30, max_processes=3)
    assert headroom.code == 0, headroom.output


def test_default_process_limit_reserves_redirector_slots():
    assert sandbox_git.SLOTS_PER_VENV_PYTHON == 2
    assert sandbox_git.MAX_SANDBOX_PROCESSES == 1 + 2 * sandbox_git.CONCURRENT_PYTHONS


def test_minimal_environment_is_deterministic_and_excludes_user_home():
    origin = {"HOME": "C:/x", "USERPROFILE": "C:/x", "PYTHONHASHSEED": "random", "PATH": "p"}
    environment = minimal_environment(origin, "T")
    assert environment["HOME"] == environment["USERPROFILE"] == "T"
    assert environment["PYTHONHASHSEED"] == "0" and environment["PYTHONNOUSERSITE"] == "1"
    assert environment["GIT_CONFIG_NOSYSTEM"] == "1" and environment["GIT_TERMINAL_PROMPT"] == "0"
    assert "GIT_ALLOW_PROTOCOL" not in environment and "GIT_DIR" not in environment


def test_command_uses_fixed_hash_seed(tmp_path):
    outcome = execute([sys.executable, "-c", "import sys; print(sys.flags.hash_randomization)"], tmp_path, 20)
    assert outcome.code == 0 and outcome.output.strip() == "0"


def _git_with_remove(monkeypatch, calls, remove):
    real = sandbox_git._git

    def fake(repo, args, stdin=None):
        calls.append(list(args))
        if args[:2] == ["worktree", "remove"]:
            return remove()
        return real(repo, args, stdin)

    monkeypatch.setattr(sandbox_git, "_git", fake)


def test_prune_runs_when_remove_raises(repository, monkeypatch):
    repo, commit = repository
    calls = []

    def raises():
        raise OSError("git sumiu")

    _git_with_remove(monkeypatch, calls, raises)
    with pytest.raises(OSError):
        with with_worktree(repo, commit):
            pass
    assert ["worktree", "prune"] in calls
    assert _worktrees(repo) == [repo.resolve()]


def test_failed_removal_preserves_original_error(repository, monkeypatch):
    repo, commit = repository
    calls = []
    _git_with_remove(monkeypatch, calls, lambda: Outcome(1, "locked", 0, False))
    with pytest.raises(RuntimeError, match="não foi removido"):
        with with_worktree(repo, commit):
            pass
    with pytest.raises(ValueError, match="corpo") as error:
        with with_worktree(repo, commit):
            raise ValueError("corpo")
    assert any("não foi removido" in note for note in getattr(error.value, "__notes__", []))
    assert ["worktree", "prune"] in calls
    assert _worktrees(repo) == [repo.resolve()]


def test_remove_worktree_of_dead_process(repository, tmp_path, monkeypatch):
    repo, commit = repository
    temporary = tmp_path / "tempdir"
    temporary.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temporary))
    orphan = temporary / "anaconda-worktree-999999-x" / "wt"
    subprocess.run([_git_executable(), "-C", str(repo), "worktree", "add", "--detach", str(orphan), commit],
                   env=_environment(), check=True, capture_output=True)
    assert orphan.resolve() in _worktrees(repo)
    with with_worktree(repo, commit):
        pass
    assert _worktrees(repo) == [repo.resolve()]
    assert not orphan.parent.exists()


def test_preserve_worktree_of_live_process(repository, tmp_path, monkeypatch):
    repo, commit = repository
    temporary = tmp_path / "tempdir"
    temporary.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temporary))
    alive = temporary / f"anaconda-worktree-{os.getpid()}-x" / "wt"
    subprocess.run([_git_executable(), "-C", str(repo), "worktree", "add", "--detach", str(alive), commit],
                   env=_environment(), check=True, capture_output=True)
    try:
        with with_worktree(repo, commit):
            pass
        assert alive.resolve() in _worktrees(repo)
        assert alive.exists()
    finally:
        subprocess.run([_git_executable(), "-C", str(repo), "worktree", "remove", "--force", str(alive)],
                       env=_environment(), capture_output=True)


@pytest.mark.skipif(not sys.platform.startswith("linux") or not Path("/proc/self/stat").is_file(),
                    reason="O estado do processo depende de /proc no Linux.")
def test_remove_worktree_of_zombie_process(repository, tmp_path, monkeypatch):
    repo, commit = repository
    temporary = tmp_path / "tempdir"
    temporary.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temporary))
    with subprocess.Popen([sys.executable, "-I", "-c", "pass"]) as process:
        os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOWAIT)
        orphan = temporary / f"anaconda-worktree-{process.pid}-x" / "wt"
        subprocess.run([_git_executable(), "-C", str(repo), "worktree", "add", "--detach", str(orphan), commit],
                       env=_environment(), check=True, capture_output=True)
        with with_worktree(repo, commit):
            pass
        assert _worktrees(repo) == [repo.resolve()]
        assert not orphan.parent.exists()


def test_worktree_add_failure_includes_git_message(repository):
    repo, _ = repository
    with pytest.raises(ValueError, match="deadbeef"):
        with with_worktree(repo, "deadbeef" * 5):
            pass
    assert _worktrees(repo) == [repo.resolve()]


def test_worktree_add_timeout_reports_deadline(repository, monkeypatch):
    repo, commit = repository
    real = sandbox_git._git

    def fake(repo, args, stdin=None):
        if args[:2] == ["worktree", "add"]:
            return Outcome(-1, "", 60, True)
        return real(repo, args, stdin)

    monkeypatch.setattr(sandbox_git, "_git", fake)
    with pytest.raises(ValueError, match="excedeu 60 s"):
        with with_worktree(repo, commit):
            pass


def test_prune_failure_preserves_block_exception(repository, monkeypatch):
    repo, commit = repository
    real = sandbox_git._git

    def fake(repo, args, stdin=None):
        if args[:2] == ["worktree", "prune"]:
            raise OSError("git sumiu no prune")
        return real(repo, args, stdin)

    monkeypatch.setattr(sandbox_git, "_git", fake)
    with pytest.raises(RuntimeError, match="corpo") as error:
        with with_worktree(repo, commit):
            raise RuntimeError("corpo")
    assert any("git sumiu no prune" in note for note in getattr(error.value, "__notes__", []))
    with pytest.raises(OSError, match="git sumiu no prune"):
        with with_worktree(repo, commit):
            pass


# Request a nonexistent clipboard format to distinguish the default Windows error
# from a denied read under JOB_OBJECT_UILIMIT_READCLIPBOARD. No user clipboard
# data is read. Exit successfully only for a denied read.
_READ_CLIPBOARD = (
    "import ctypes, sys; u = ctypes.WinDLL('user32', use_last_error=True); "
    "u.GetClipboardData.restype = ctypes.c_void_p; "
    "aberto = u.OpenClipboard(None); ctypes.set_last_error(0); "
    "dado = u.GetClipboardData(0x7ABC); erro = ctypes.get_last_error(); "
    "aberto and u.CloseClipboard(); "
    "sys.exit(0 if dado is None and erro == 5 else 1)"
)


@only_windows
def test_command_cannot_read_clipboard(tmp_path):
    outcome = execute([PYTHON_BASE, "-c", _READ_CLIPBOARD], tmp_path, 30)
    assert outcome.code == 0 and not outcome.timed_out, outcome.output


@only_windows
def test_unrestricted_process_keeps_ui_access(tmp_path):
    # Negative control for the unrestricted interactive login path.
    from anaconda_harness.processes import owned_process
    with owned_process([PYTHON_BASE, "-c", _READ_CLIPBOARD], cwd=str(tmp_path),
                       stdin=subprocess.PIPE) as process:
        process.stdin.close()
        assert process.wait(timeout=30) == 1


@pytest.mark.parametrize("module", ["implementation", "rsi"])
def test_reviewed_execution_uses_minimal_python_environment(tmp_path, module):
    from anaconda_harness import implementation, rsi

    command = [sys.executable, "-c", "import os; print(os.environ.get('PYTEST_DISABLE_PLUGIN_AUTOLOAD'))"]
    result = {"implementation": implementation, "rsi": rsi}[module].execute(command, tmp_path, 15)
    assert result.code == 0 and not result.timed_out
    assert result.output.strip() == "1"


@pytest.mark.skipif(sys.platform != "linux", reason="Linux namespaces")
def test_reviewed_suite_isolates_worktree_processes_and_network(tmp_path):
    from anaconda_harness import rsi

    worktree = tmp_path / "worktree with spaces"
    worktree.mkdir()
    (worktree / "number").write_text("42", encoding="utf-8")
    outside = tmp_path / "unrelated"
    outside.write_text("private", encoding="utf-8")
    script = """
import json, os, resource, subprocess, sys
from pathlib import Path
Path("result").write_text(Path("number").read_text(), encoding="utf-8")
home = Path.home() / "marker"
home.write_text("private home", encoding="utf-8")
print(json.dumps({
    "visible": Path(sys.argv[1]).exists(),
    "child": subprocess.check_output([sys.executable, "-c",
        "import sys, pathlib; print(pathlib.Path(sys.argv[1]).exists())", sys.argv[1]], text=True).strip(),
    "namespaces": [os.stat("/proc/self/ns/" + name).st_ino for name in ("net", "pid", "mnt")],
    "address_space": resource.getrlimit(resource.RLIMIT_AS)[1],
    "home": str(home),
}))
"""
    result = rsi.execute([sys.executable, "-c", script, str(outside)], worktree, 15)
    assert result.code == 0 and not result.timed_out, result.output
    data = json.loads(result.output)
    assert (worktree / "result").read_text("utf-8") == "42"
    assert not data["visible"] and data["child"] == "False"
    for name, inode in zip(("net", "pid", "mnt"), data["namespaces"], strict=True):
        assert inode != os.stat(f"/proc/self/ns/{name}").st_ino
    assert 0 < data["address_space"] <= sandbox_git.SANDBOX_RAM_LIMIT
    assert not Path(data["home"]).exists()


@pytest.mark.skipif(sys.platform != "linux", reason="Linux namespaces")
def test_reviewed_runtime_follows_a_version_alias_without_mounting_its_parent(tmp_path, monkeypatch):
    # uv's venv points at cpython-3.14/bin/python while base_prefix names cpython-3.14.10.
    work, runtimes = tmp_path / "work", tmp_path / "installed versions"
    work.mkdir()
    runtimes.mkdir()
    alias = runtimes / "current"
    alias.symlink_to(sys.base_prefix, target_is_directory=True)
    executable = alias / "bin" / Path(sys._base_executable).name
    private = runtimes / "other"
    private.write_text("kept outside")
    monkeypatch.setattr(sys, "_base_executable", str(executable))
    script = "import pathlib, sys; print('ready', pathlib.Path(sys.argv[1]).exists())"
    result = sandbox_git.execute_reviewed([str(executable), "-c", script, str(private)], work, 15)
    assert result.code == 0 and result.output.strip() == "ready False"


@pytest.mark.skipif(sys.platform != "linux", reason="Linux namespaces")
@pytest.mark.parametrize("program", ["/usr/bin/false", "/usr/bin/true", "/missing/bwrap"])
def test_reviewed_setup_failure_cannot_run_or_count_as_red(tmp_path, monkeypatch, program):
    from anaconda_harness import implementation

    monkeypatch.setattr(sandbox_git, "_BWRAP", program, raising=False)
    script = "from pathlib import Path; Path('started').touch(); raise SystemExit(1)"
    with pytest.raises(ValueError, match="Bubblewrap"):
        implementation.execute([sys.executable, "-c", script], tmp_path, 15)
    assert not (tmp_path / "started").exists()


@pytest.mark.skipif(sys.platform != "linux", reason="Linux namespaces")
@pytest.mark.parametrize("code", [0, 1, 2, 97, 124])
def test_reviewed_execution_preserves_child_exit_codes(tmp_path, code):
    from anaconda_harness import implementation

    result = implementation.execute([sys.executable, "-c", f"raise SystemExit({code})"], tmp_path, 15)
    assert (result.code, result.timed_out) == (code, False)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux namespaces")
def test_reviewed_timeout_releases_child_output_pipe(tmp_path, adopt_timeout_grandchild):
    from anaconda_harness import rsi

    command = [sys.executable, "-c", "import os, subprocess, sys, time; "
               "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
               "print('ready', child.pid, os.stat('/proc/self/ns/pid').st_ino, flush=True); time.sleep(30)"]
    result = rsi.execute(command, tmp_path, 1.5)
    assert result.timed_out and result.code == -1
    marker, pid, namespace = result.output.split()
    assert marker == "ready"
    assert result.elapsed < 6
    same_namespace = int(namespace) == os.stat("/proc/self/ns/pid").st_ino
    if same_namespace and adopt_timeout_grandchild:
        # Reap only a known test child if execution regresses to the host namespace.
        assert _exits_within(int(pid), 5)
        os.waitpid(int(pid), os.WNOHANG)
    assert not same_namespace


@pytest.mark.skipif(sys.platform != "linux", reason="Linux namespaces")
def test_missing_reviewed_command_is_not_a_pytest_exit(tmp_path):
    from anaconda_harness import implementation

    with pytest.raises(ValueError, match="Bubblewrap"):
        implementation.execute(["/not-an-installed-command"], tmp_path, 15)


def test_execution_drains_output_after_process_context_closes(tmp_path, monkeypatch):
    from contextlib import contextmanager
    from threading import Event

    original = sandbox_git.owned_process
    read = sandbox_git._read_bounded
    released = Event()
    closed = []

    @contextmanager
    def signal_release(*args, **kwargs):
        try:
            with original(*args, **kwargs) as process:
                yield process
        finally:
            released.set()

    def delayed_read(stream, parts):
        if not released.wait(10):
            return
        closed.append(stream.closed)
        if not stream.closed:
            read(stream, parts)

    monkeypatch.setattr(sandbox_git, "owned_process", signal_release)
    monkeypatch.setattr(sandbox_git, "_read_bounded", delayed_read)
    result = execute([sys.executable, "-c", "print('completed')"], tmp_path, 20)
    assert closed == [False]
    assert not result.timed_out and result.code == 0 and result.output.splitlines() == ["completed"]


@pytest.mark.skipif(sys.platform != "linux", reason="Linux process descriptors")
def test_execution_can_wait_without_process_descriptors(tmp_path, monkeypatch):
    def unsupported(pid):
        raise OSError("Process descriptors unavailable")

    monkeypatch.setattr(os, "pidfd_open", unsupported, raising=False)
    result = execute([sys.executable, "-c", "print('completed')"], tmp_path, 20)
    assert not result.timed_out and result.code == 0 and result.output.splitlines() == ["completed"]


def test_output_failure_never_reports_success(tmp_path, monkeypatch):
    def failed_read(stream, parts):
        raise OSError("Simulated read failure")

    monkeypatch.setattr(sandbox_git, "_read_bounded", failed_read)
    with pytest.raises(ValueError, match="saída"):
        execute([sys.executable, "-c", "pass"], tmp_path, 20)


_SUITE = {
    "test_ok.py": "import os\n\n\ndef test_ok():\n    os.chdir('/')\n    import helper\n    assert helper.VALUE == 1\n",
    "helper.py": "VALUE = 1\n",
    "test_bad.py": "def test_bad():\n    assert False\n",
    "test_broken.py": "def test_broken(:\n",
    "test_skip.py": "import pytest\n\n\ndef test_a():\n    pass\n\n\n@pytest.mark.skip\ndef test_b():\n    pass\n",
    "test_none.py": "VALUE = 1\n",
    "test_exit.py": "import os\n\n\ndef test_exit():\n    os._exit(CODE)\n",
}


def _reviewed_pytest(folder, *targets, **options):
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *targets]
    return sandbox_git.execute_reviewed(command, folder, 60, **options)


@pytest.fixture
def suite(tmp_path):
    folder = tmp_path / "pasta de testes"
    folder.mkdir()
    for name, source in _SUITE.items():
        (folder / name).write_text(source, encoding="utf-8")
    return folder


@pytest.mark.parametrize("targets, code", [
    (["test_ok.py"], 0), (["test_bad.py"], 1), (["test_ok.py", "test_bad.py"], 1), (["test_broken.py"], 2),
    (["ausente.py"], 4), (["test_none.py"], 5), (["test_skip.py"], 0),
])
def test_reviewed_pytest_keeps_its_documented_exit_codes(suite, targets, code):
    result = _reviewed_pytest(suite, *targets)
    assert (result.code, result.timed_out) == (code, False), result.output


@pytest.mark.parametrize("flags, source", [
    (("--collect-only",), "def test_case():\n    assert True\n"),
    (("--setup-only",), "def test_case():\n    assert True\n"),
    (("--setup-plan",), "def test_case():\n    assert True\n"),
    (("-s",), "import pytest\nprint('1 passed in 0.01s')\n"
              "@pytest.mark.skip(reason='not executed')\ndef test_case():\n    pass\n"),
    ((), "import pytest\n@pytest.mark.xfail(reason='expected failure')\n"
         "def test_case():\n    assert False\n"),
    ((), "import pytest\n@pytest.mark.xfail(reason='unexpected pass')\n"
         "def test_case():\n    assert True\n"),
    ((), "import pytest\n@pytest.fixture\ndef resource():\n    yield\n    pytest.skip('teardown')\n"
         "def test_case(resource):\n    assert True\n"),
], ids=["collect-only", "setup-only", "setup-plan", "skipped", "xfail", "xpass", "teardown-skipped"])
def test_reviewed_pytest_without_required_targets_needs_an_executed_pass(tmp_path, flags, source):
    (tmp_path / "test_suite.py").write_text(source, encoding="utf-8")
    result = _reviewed_pytest(tmp_path, *flags, "test_suite.py")
    assert (result.code, result.timed_out) == (sandbox_git.UNPROVEN_CODE, False), result.output


def test_reviewed_pytest_without_required_targets_allows_a_pass_and_skips(tmp_path):
    source = ("import pytest\ndef test_pass():\n    assert True\n"
              "@pytest.mark.skip(reason='not run')\ndef test_skip():\n    pass\n"
              "@pytest.mark.xfail(reason='expected failure')\ndef test_xfail():\n    assert False\n"
              "@pytest.mark.xfail(reason='unexpected pass')\ndef test_xpass():\n    assert True\n")
    (tmp_path / "test_suite.py").write_text(source, encoding="utf-8")
    result = _reviewed_pytest(tmp_path, "test_suite.py")
    assert (result.code, result.timed_out) == (0, False), result.output


@pytest.mark.parametrize("source", [
    pytest.param("def test_case(subtests):\n    with subtests.test(value=1):\n        assert True\n",
                 marks=pytest.mark.skipif(pytest.version_tuple[0] < 9, reason="pytest 9 subtests"), id="pytest"),
    pytest.param("import unittest\nclass TestCase(unittest.TestCase):\n"
                 "    def test_case(self):\n        with self.subTest(value=1):\n            self.assertTrue(True)\n",
                 id="unittest"),
])
def test_reviewed_pytest_without_required_targets_accepts_passing_subtests(tmp_path, source):
    (tmp_path / "test_suite.py").write_text(source, encoding="utf-8")
    result = _reviewed_pytest(tmp_path, "test_suite.py")
    assert (result.code, result.timed_out) == (0, False), result.output


@pytest.mark.skipif(pytest.version_tuple[0] < 9, reason="pytest 9 subtests")
def test_a_passing_subtest_does_not_replace_a_skipped_parent(tmp_path):
    source = ("import pytest\ndef test_case(subtests):\n    with subtests.test(value=1):\n"
              "        assert True\n    pytest.skip('parent not completed')\n")
    (tmp_path / "test_suite.py").write_text(source, encoding="utf-8")
    result = _reviewed_pytest(tmp_path, "test_suite.py")
    assert (result.code, result.timed_out) == (sandbox_git.UNPROVEN_CODE, False), result.output


@pytest.mark.parametrize("phase", ["setup", "call", "teardown"])
def test_reviewed_pytest_without_required_targets_rejects_a_rewritten_failure(tmp_path, phase):
    hook = ("import pytest\n@pytest.hookimpl(wrapper=True)\n"
            "def pytest_runtest_makereport(item, call):\n    report = yield\n"
            f"    if call.when == '{phase}':\n        report.outcome = 'passed'\n    return report\n")
    source = {"setup": "def setup_module():\n    assert False\ndef test_case():\n    pass\n",
              "call": "def test_case():\n    assert False\n",
              "teardown": "def test_case():\n    pass\ndef teardown_module():\n    assert False\n"}[phase]
    (tmp_path / "conftest.py").write_text(hook, encoding="utf-8")
    (tmp_path / "test_suite.py").write_text(source, encoding="utf-8")
    result = _reviewed_pytest(tmp_path, "test_suite.py")
    assert (result.code, result.timed_out) == (sandbox_git.UNPROVEN_CODE, False), result.output


@pytest.mark.parametrize("stage", ["makereport", "logreport"])
@pytest.mark.parametrize("phase", ["setup", "call", "teardown"])
def test_passing_sibling_cannot_hide_an_exception_reported_as_a_pass(tmp_path, stage, phase):
    hook = ("import pytest\n@pytest.hookimpl(wrapper=True)\n"
            "def pytest_runtest_makereport(item, call):\n    report = yield\n"
            "    if report.failed:\n        report.outcome = 'passed'\n    return report\n"
            if stage == "makereport" else
            "import pytest\n@pytest.hookimpl(wrapper=True)\n"
            "def pytest_runtest_logreport(report):\n    if report.failed:\n        report.outcome = 'passed'\n"
            "    return (yield)\n")
    test = ("import pytest\n"
            "def test_genuine_pass():\n    assert True\n"
            "@pytest.fixture\ndef resource():\n"
            f"    assert '{phase}' != 'setup'\n    yield\n    assert '{phase}' != 'teardown'\n"
            f"def test_other(resource):\n    assert '{phase}' != 'call'\n")
    (tmp_path / "conftest.py").write_text(hook, encoding="utf-8")
    (tmp_path / "test_suite.py").write_text(test, encoding="utf-8")
    result = _reviewed_pytest(tmp_path, "test_suite.py")
    assert (result.code, result.timed_out) == (sandbox_git.UNPROVEN_CODE, False), result.output


@pytest.mark.parametrize("code", [0, 7])
def test_only_evaluations_keep_private_diagnostics_out_of_stdout(tmp_path, code):
    work = tmp_path / "checkout"
    dataset = tmp_path / "dataset"
    output = tmp_path / "result" / "report.json"
    for folder in (work, dataset, output.parent):
        folder.mkdir()
    evaluator = tmp_path / "evaluator.py"
    evaluator.write_text("pass\n", encoding="utf-8")
    command = [sys.executable, "-P", "-c", (
        "import sys\n"
        "sys.stderr.buffer.write(b'private-warning' * 5000)\n"
        "sys.stderr.flush()\n"
        "sys.stdout.buffer.write(b'confirmed-output')\n"
        f"raise SystemExit({code})\n"
    )]
    result = sandbox_git.execute_reviewed(command, work, 30, evaluation=(evaluator, dataset, output))
    assert (result.timed_out, result.code, result.output) == (False, code, "confirmed-output")
    ordinary = sandbox_git.execute_reviewed(command, work, 30)
    assert not ordinary.timed_out and ordinary.code == code
    assert "private-warning" in ordinary.output and "saída truncada" in ordinary.output
    assert "confirmed-output" not in ordinary.output


@pytest.mark.parametrize("code", [0, 7])
def test_reviewed_non_pytest_command_keeps_its_exit_code(tmp_path, code):
    result = sandbox_git.execute_reviewed([sys.executable, "-c", f"raise SystemExit({code})"], tmp_path, 60)
    assert (result.code, result.timed_out) == (code, False), result.output


@pytest.mark.parametrize("code", [0, 1, 2, 5, 137])
def test_reviewed_pytest_rejects_a_process_that_ends_early(suite, code):
    path = suite / "test_exit.py"
    path.write_text(path.read_text("utf-8").replace("CODE", str(code)), encoding="utf-8")
    result = _reviewed_pytest(suite, "test_exit.py")
    assert result.code == sandbox_git.UNFINISHED_CODE and not result.timed_out
    assert f"terminou com código {code} antes" in result.output


@pytest.mark.parametrize("required, code", [
    ((), 0), (("test_ok.py",), 0), (("test_ok.py", "test_skip.py"), sandbox_git.UNPROVEN_CODE),
    (("test_ok.py", "test_none.py"), sandbox_git.UNPROVEN_CODE), (("ausente.py",), sandbox_git.UNPROVEN_CODE),
])
def test_reviewed_pytest_requires_a_pass_from_each_named_file(suite, required, code):
    result = _reviewed_pytest(suite, "test_ok.py", "test_skip.py", "test_none.py", must_pass=required)
    assert result.code == code, result.output


def test_required_passes_need_a_pytest_command(tmp_path):
    with pytest.raises(ValueError, match="must_pass"):
        sandbox_git.execute_reviewed([sys.executable, "-c", "pass"], tmp_path, 5, must_pass=("test_a.py",))


_LINUX = pytest.mark.skipif(sys.platform != "linux", reason="Linux sandbox")


def _reviewed_script(folder, source):
    (folder / "candidato.py").write_text(source, encoding="utf-8")
    result = sandbox_git.execute_reviewed([sys.executable, "candidato.py"], folder, 60)
    assert result.code == 0, result.output
    return result.output


@_LINUX
def test_reviewed_run_has_task_file_and_shared_memory_limits(tmp_path):
    output = _reviewed_script(tmp_path, (
        "import json, os, resource as r\n"
        "shm = os.statvfs('/dev/shm')\n"
        "print(json.dumps([r.getrlimit(r.RLIMIT_NPROC), r.getrlimit(r.RLIMIT_FSIZE), shm.f_blocks * shm.f_frsize]))\n"))
    tasks, files, shared = json.loads(output)
    assert tasks[0] == tasks[1] and 0 < tasks[0] - sandbox_git.SANDBOX_EXTRA_TASKS < 100_000
    # The guest has its own PID 1. Work on the host cannot enlarge its quota.
    assert tasks[1] <= sandbox_git.SANDBOX_EXTRA_TASKS + 1
    assert files == [sandbox_git.SANDBOX_FILE_LIMIT] * 2
    assert shared <= 512 * 2**20


@pytest.mark.skipif(sys.platform != "linux", reason="Linux resource limits")
def test_supervisor_cannot_expand_a_preexisting_soft_limit(monkeypatch):
    import resource

    caps = {}
    monkeypatch.setattr(sandbox_git, "_user_tasks", lambda: 150)
    monkeypatch.setattr(resource, "getrlimit", lambda kind: (64, 128))
    monkeypatch.setattr(resource, "setrlimit", lambda kind, pair: caps.update({kind: pair}))
    sandbox_git._limit_tasks_and_files()
    assert caps == {resource.RLIMIT_NPROC: (64, 64), resource.RLIMIT_FSIZE: (64, 64)}


@pytest.mark.skipif(sys.platform != "linux", reason="Linux process accounting")
@pytest.mark.parametrize("limits", [(12, 16), (64, 64), (-1, -1)])
def test_guest_gate_preserves_stricter_limits(monkeypatch, limits):
    import resource
    from types import SimpleNamespace

    applied = []

    def change(pid, name, new=None):
        assert name == resource.RLIMIT_NPROC and pid == os.getpid()
        if new is not None:
            applied.append(new)
        return limits

    monkeypatch.setattr(resource, "prlimit", change)
    read, write = os.pipe()
    with os.fdopen(read, "rb", buffering=0) as info, os.fdopen(write, "wb", buffering=0) as sender:
        sender.write(json.dumps({"child-pid": os.getpid()}).encode())
        process = SimpleNamespace(pid=os.getppid())
        sandbox_git._limit_guest(process, info, time.monotonic() + 3)
    cap = limits[0] if limits[0] > 0 else 1 + sandbox_git.SANDBOX_EXTRA_TASKS
    assert applied == [(cap, cap)]


@_LINUX
def test_unconfirmed_guest_cannot_start_the_command(tmp_path, monkeypatch, adopt_timeout_grandchild):
    work = tmp_path / "candidate"
    work.mkdir()
    command = [sys.executable, "-c", "from pathlib import Path; Path('started').touch()"]
    monkeypatch.chdir(tmp_path)

    from contextlib import suppress
    import resource

    children = []

    def unavailable(pid, name):
        children.append(pid)
        raise OSError("unavailable")

    monkeypatch.setattr(resource, "prlimit", unavailable)
    assert sandbox_git._run_bubblewrap(15, sandbox_git._linux_command(command, work, None)) == 1
    pid, = children
    assert _exits_within(pid, 3), "The blocked guest survived its launcher"
    if adopt_timeout_grandchild:
        with suppress(ChildProcessError):
            os.waitpid(pid, os.WNOHANG)
    assert not (work / "started").exists()


@_LINUX
def test_reviewed_run_cannot_raise_its_limits_or_fill_shared_memory(tmp_path):
    output = _reviewed_script(tmp_path, (
        "import resource as r\n"
        "for kind in (r.RLIMIT_NPROC, r.RLIMIT_FSIZE, r.RLIMIT_AS):\n"
        "    soft, hard = r.getrlimit(kind)\n"
        "    try: r.setrlimit(kind, (soft, hard + 1)); print('elevou')\n"
        "    except (OSError, ValueError): pass\n"
        "try:\n"
        "    with open('/dev/shm/enche', 'wb') as stream:\n"
        "        for _ in range(600): stream.write(bytes(2**20))\n"
        "    print('encheu')\n"
        "except OSError: print('limite')\n"))
    assert output.split() == ["limite"]


@_LINUX
@pytest.mark.skipif(sys.platform == "linux" and os.getuid() == 0, reason="the kernel exempts root from RLIMIT_NPROC")
def test_fork_loop_stops_at_the_task_limit(tmp_path):
    output = _reviewed_script(tmp_path, (
        "import os, time\nn = 0\ntry:\n    while n < 3000:\n        if os.fork() == 0: time.sleep(3); os._exit(0)\n"
        "        n += 1\nexcept OSError: pass\nprint(n)\n"))
    assert 0 < int(output) <= sandbox_git.SANDBOX_EXTRA_TASKS


@_LINUX
def test_memory_limit_tolerates_a_child_that_lowered_its_own(monkeypatch):
    import resource
    calls = []

    def prlimit(pid, kind, limits=None):
        calls.append(limits)
        if limits is not None:
            raise ValueError("not allowed to raise maximum limit")
        return (resource.RLIM_INFINITY, resource.RLIM_INFINITY)

    monkeypatch.setattr(resource, "prlimit", prlimit)
    processes._limit_memory(os.getpid(), 2**30)
    assert calls == [None, (2**31, 2**31)]
