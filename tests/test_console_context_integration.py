"""Console context workflows through real processes and local Git repositories."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import time


PROJECT = Path(__file__).resolve().parents[1]


def _environment(home: Path) -> dict[str, str]:
    names = ("PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC")
    env = {name: os.environ[name] for name in names if name in os.environ}
    env.update({name: str(home) for name in ("TEMP", "TMP", "TMPDIR", "HOME", "APPDATA", "LOCALAPPDATA", "USERPROFILE")})
    env.update({
        "ANACONDA_LANG": "source",
        "GIT_ALLOW_PROTOCOL": "",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "NO_COLOR": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONPATH": str(PROJECT),
        "PYTHONUTF8": "1",
    })
    return env


def _git(repo: Path, env: dict[str, str], *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], cwd=repo, env=env, check=True, capture_output=True, timeout=30)


def _commit(repo: Path, env: dict[str, str]) -> None:
    # This fixture builds a fresh environment without conftest's settings for disposable repositories.
    _git(repo, env, "-c", "maintenance.auto=false", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
         "-c", "commit.gpgsign=false", "-c", f"core.hooksPath={os.devnull}", "commit", "-qm", "fixture")


def _console(cwd: Path, profile: Path, env: dict[str, str], commands: list[str]) -> str:
    result = subprocess.run(
        [sys.executable, "-B", "-m", "anaconda_harness", "--console", "--ledger-dir", str(profile)],
        cwd=cwd, env=env, input="\n".join(commands) + "\n", text=True, encoding="utf-8",
        capture_output=True, timeout=60,
    )
    assert result.returncode == 0, result.stderr + result.stdout
    assert not result.stderr, result.stderr
    return result.stdout


def _wait_for_output(process: subprocess.Popen, output: Path, message: str, *, occurrences: int = 1) -> None:
    deadline = time.monotonic() + 30
    while output.read_text(encoding="utf-8").count(message) < occurrences:
        assert process.poll() is None, "Console exited before showing the expected message"
        assert time.monotonic() < deadline, "Console did not show the expected message"
        time.sleep(0.05)


def _repository(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    env = _environment(tmp_path)
    repo = tmp_path / "repository"
    source = repo / "src" / "a.py"
    source.parent.mkdir(parents=True)
    source.write_text("def first():\n    return 1\n" +
                      "".join(f"value_{line:03} = {line}\n" for line in range(3, 128)), encoding="utf-8")
    (source.parent / "b.py").write_text("other_value = 1\n", encoding="utf-8")
    (repo / "outside.py").write_text("outside_fixture_value = 1\n", encoding="utf-8")
    _git(repo, env, "init", "-q")
    _git(repo, env, "add", ".")
    _commit(repo, env)
    return repo, env


def test_subdirectory_console_restores_reading_context_across_processes(tmp_path: Path) -> None:
    repo, env = _repository(tmp_path)
    subdir = repo / "src"
    profile = tmp_path / "profile"

    saved = _console(subdir, profile, env, [
        "/contexto", "/contexto on", "/ler src/a.py", "/checkpoint", "/sair",
    ])
    assert "Scope: src" in saved
    assert "Git sources in chat: off" in saved
    assert "def first():" in saved and "value_061" not in saved
    assert "Checkpoint salvo" in saved
    assert "ANACONDA:" not in saved

    resumed = _console(subdir, profile, env, ["/retomar", "/contexto", "/mais", "/sair"])
    assert "Sessão retomada" in resumed
    assert "Git sources in chat: on" in resumed
    assert "value_061" in resumed and "def first():" not in resumed
    assert "ANACONDA:" not in resumed

    denied = _console(subdir, profile, env, ["/ler outside.py", "/sair"])
    assert "Arquivo indisponível no escopo permitido" in denied
    assert "outside_fixture_value" not in denied


def test_subdirectory_slice_and_sources_survive_checkpoint(tmp_path: Path) -> None:
    repo, env = _repository(tmp_path)
    subdir, profile = repo / "src", tmp_path / "profile"

    saved = _console(subdir, profile, env, [
        "/fatiar src/a.py:2", "/ler src/a.py", "/contexto off", "/checkpoint", "/sair",
    ])
    assert "Selected scope: src/a.py" in saved
    assert "Checkpoint salvo" in saved
    assert "ANACONDA:" not in saved

    resumed = _console(subdir, profile, env, [
        "/retomar", "/contexto", "/mais", "/contexto on", "/orcamento prever Explique a função", "/sair",
    ])
    assert "Fatia de contexto na linha 2." in resumed
    assert "Git sources in chat: off" in resumed
    assert "value_061" in resumed
    assert "Local prompt preview" in resumed
    assert "src/a.py" in resumed
    assert "ANACONDA:" not in resumed


def test_subdirectory_shell_read_can_continue_in_console(tmp_path: Path) -> None:
    repo, env = _repository(tmp_path)
    command = [sys.executable, "-B", "-m", "anaconda_harness", "ler", "src/a.py",
               "--ledger-dir", str(tmp_path / "profile")]
    for flags, text in (([], ""), (["--console"], "/mais\n/sair\n")):
        result = subprocess.run([*command, *flags], cwd=repo / "src", env=env, input=text, text=True,
                                encoding="utf-8", capture_output=True, timeout=30)
        assert result.returncode == 0, result.stderr
        assert "def first():" in result.stdout
        if flags:
            assert "value_061" in result.stdout and "Scope: src" in result.stdout
        else:
            assert "value_061" not in result.stdout and 'anaconda read "src/a.py:61"' in result.stdout


def test_next_page_discards_cursor_when_new_commit_removes_file(tmp_path: Path) -> None:
    repo, env = _repository(tmp_path)
    output = tmp_path / "console.log"
    command = [sys.executable, "-B", "-m", "anaconda_harness", "--console", "--ledger-dir", str(tmp_path / "profile")]
    with output.open("w", encoding="utf-8") as capture:
        process = subprocess.Popen(command, cwd=repo / "src", env=env, stdin=subprocess.PIPE,
                                   stdout=capture, stderr=subprocess.STDOUT, text=True, encoding="utf-8")
        try:
            process.stdin.write("/ler src/a.py\n")
            process.stdin.flush()
            _wait_for_output(process, output, "/more to continue at line 61")
            _git(repo, env, "rm", "-q", "src/a.py")
            _commit(repo, env)
            process.stdin.write("/mais\n/mais\n/sair\n")
            process.stdin.flush()
            assert process.wait(timeout=30) == 0
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            process.stdin.close()

    printed = output.read_text(encoding="utf-8")
    assert "O commit mudou. Use /ler CAMINHO" in printed
    assert "Nenhuma página seguinte" in printed
    assert "Arquivo indisponível no escopo permitido" not in printed


def test_next_page_can_retry_after_transient_git_failure(tmp_path: Path) -> None:
    repo, env = _repository(tmp_path)
    offline = tmp_path / "offline"
    output = tmp_path / "console.log"
    command = [sys.executable, "-B", "-m", "anaconda_harness", "--console", "--repo", str(repo),
               "--ledger-dir", str(tmp_path / "profile")]
    with output.open("w", encoding="utf-8") as capture:
        process = subprocess.Popen(command, cwd=tmp_path, env=env, stdin=subprocess.PIPE,
                                   stdout=capture, stderr=subprocess.STDOUT, text=True, encoding="utf-8")
        try:
            process.stdin.write("/ler src/a.py\n")
            process.stdin.flush()
            _wait_for_output(process, output, "/more to continue at line 61")
            repo.rename(offline)
            process.stdin.write("/mais\n")
            process.stdin.flush()
            _wait_for_output(process, output, "ANACONDA:")
            offline.rename(repo)
            process.stdin.write("/mais\n")
            process.stdin.flush()
            _wait_for_output(process, output, "/more to continue at line 121")
            repo.rename(offline)
            process.stdin.write("/mais\n")
            process.stdin.flush()
            _wait_for_output(process, output, "ANACONDA:", occurrences=2)
            offline.rename(repo)
            process.stdin.write("/mais\n/sair\n")
            process.stdin.flush()
            assert process.wait(timeout=30) == 0
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            process.stdin.close()
            if offline.exists():
                offline.rename(repo)

    printed = output.read_text(encoding="utf-8")
    assert printed.count("ANACONDA:") == 2
    assert "value_061" in printed and "value_121" in printed
    assert "O commit mudou" not in printed
    assert "Nenhuma página seguinte" not in printed


def test_console_still_opens_outside_a_git_repository(tmp_path: Path) -> None:
    output = _console(tmp_path, tmp_path / "profile", _environment(tmp_path), ["/contexto", "/sair"])
    assert "Scope: ." in output
    assert "Git sources in chat: off" in output


def test_missing_provider_is_reported_before_asking_for_consent(tmp_path: Path) -> None:
    env = _environment(tmp_path)
    # Start Python by absolute path in a profile with no provider executables.
    env["PATH"] = str(tmp_path)
    for provider, label in (("claude-code", "Claude Code"), ("codex", "Codex CLI")):
        output = _console(tmp_path, tmp_path / "profile", env, [
            f"/provedor {provider}", "/perguntar Como começar?", "", "/sair",
        ])
        assert f"{label} não está instalado, e falta o Node.js" in " ".join(output.split())  # this PATH has no npm either
        assert "npm install -g" in output and "Type yes to send" not in output


def test_search_reads_every_file_of_a_scope_larger_than_a_capture(tmp_path: Path) -> None:
    repo, env = _repository(tmp_path)
    for number in range(32):
        (repo / f"item_{number:02}.py").write_text(f"preco = {number}\n", encoding="utf-8")
    _git(repo, env, "add", ".")
    _commit(repo, env)
    profile = tmp_path / "profile"
    output = _console(repo, profile, env, [
        "/buscar first", "/escopo src/a.py", "/buscar first", "/sair",
    ])
    before, after = output.split("Selected scope: src/a.py")
    assert "35/35 files searched" in before and "src/a.py:1  def first()" in before
    assert "Partial search" not in before
    assert "1/1 file searched · 1/1 result\n" in after and "def first()" in after
    assert "Partial search" not in after

    def search(*flags):
        return subprocess.run(
            [sys.executable, "-B", "-m", "anaconda_harness", "buscar", "first",
             "--ledger-dir", str(profile), *flags], cwd=repo, env=env, text=True, encoding="utf-8",
            capture_output=True, timeout=30, check=True,
        ).stdout

    direct = search()
    assert "35/35 files searched" in direct and "/scope PATH" not in direct
    assert "def first()" in search("--scope", "src/a.py")
