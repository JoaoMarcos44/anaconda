"""What a person on Windows types, installs and reads. The system calls have their own tests, which only run there."""
import ast
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from anaconda_harness import bounded_io, codex, display, executables, inspection, patch_ui, path_spelling, sandbox_git, snapshot, theme
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.dependency_context import both
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.question_target import posix_paths
from anaconda_harness.reader import read_source
from anaconda_harness.review import ProviderError
from anaconda_harness.source_offer import about_the_code

FOLDERS = {"src/web/", "web/", "src/"}


@pytest.mark.parametrize("typed, read", [
    (r"o que faz src\web\a.py?", "o que faz src/web/a.py?"), (r"quem importa .\src\a.py", "quem importa ./src/a.py"), (r"explique src\web", "explique src/web"),
    (r"o que tem em src\web\?", "o que tem em src/web/?"), (r"o que faz a pasta loja\api?", "o que faz a pasta loja/api?"), (r"compare src\a.py, src\b.py e web\c.ts.", "compare src/a.py, src/b.py e web/c.ts."),
    (r"explique `src\web\a.py`", "explique `src/web/a.py`"), (r'explique "src\web\a b.py"', 'explique "src/web/a b.py"'), (r"(src\a.py)", "(src/a.py)"),
    # What is no path of the project stays as it is.
    (r"o que faz App\Models\User?", None), (r"a regex \w+\.py está certa?", None), (r"print('a\nb') quebra?", None), (r"explique C:\src\a.py", None), (r"o que faz `\d+`?", None),
    (r"src\a.py:10 está certo?", None), (r"src\a.py,src\b.py", None), (r"`src\a.py:10`", None), (r"\\servidor\pasta\a.py", None), (r"%APPDATA%\a.py", None), ("sem barra", None),
])
def test_a_question_with_the_paths_of_windows(typed, read):
    assert posix_paths(typed, FOLDERS.__contains__) == (read or typed)


FILES = {"loja/pagamento/base.py": "def cobrar(x):\n    return x\n", "loja/pagamento/uso.py": "from loja.pagamento.base import cobrar\n\n\ndef usar():\n    return cobrar(1)\n",
         "outro/a.py": "def a():\n    return 1\n" * 90, "outro/b.py": "def b():\n    return 2\n" * 900}


@pytest.fixture
def project(tmp_path):
    fixture_repository(tmp_path / "repo", FILES, "Projeto")
    return GitScope(tmp_path / "repo", ".", tmp_path / "p")


@pytest.mark.parametrize("question", ["o que faz loja/pagamento/base.py?", "quem importa loja/pagamento/base.py?", "o que loja/pagamento/uso.py importa?", "o que faz a pasta loja/pagamento?",
                                      "explique loja/pagamento", "o que tem em loja/pagamento/?", "o que quebra se eu mudar loja/pagamento/base.py?", "explique `loja/pagamento/uso.py`"])
def test_both_bars_send_the_same_sources(project, question):
    asked = [Conversation()._prepare(text, ChatSettings(), project)[2] for text in (question, question.replace("/", "\\"))]
    assert asked[0].sources.text == asked[1].sources.text and asked[0].sources.paths
    assert "\\\\" in asked[1].text  # the model reads the question as it was typed
    assert about_the_code(project, question) and about_the_code(project, question.replace("/", "\\"))


def test_the_links_of_a_file_accept_both_bars(project):
    assert both(project.location, ".", project.profile, r"loja\pagamento\base.py") == both(project.location, ".", project.profile, "loja/pagamento/base.py")


@pytest.mark.parametrize("name, program", [
    ("codex.exe", "@openai/codex/node_modules/@openai/codex-win32-x64/vendor/x86_64-pc-windows-msvc/bin/codex.exe"),
    ("codex.exe", "@openai/codex-win32-arm64/vendor/aarch64-pc-windows-msvc/bin/codex.exe"), ("claude.exe", "@anthropic-ai/claude-code/bin/claude.exe")])
def test_the_program_that_npm_installs_is_found(tmp_path, monkeypatch, name, program):
    folder = tmp_path / "npm"
    path = folder / "node_modules" / program
    path.parent.mkdir(parents=True)
    path.write_bytes(b"MZ")
    monkeypatch.setattr(executables.os, "get_exec_path", lambda: [str(folder)])
    assert executables.select(name, native_windows=True) is None  # no command of npm on the PATH
    (folder / name).with_suffix(".cmd").write_text("@echo off\n")
    assert executables.select(name, native_windows=True) == str(path.resolve())
    assert executables.select(name) is None
    assert executables.select(name, native_windows=True, excluded_roots=(tmp_path,)) is None


def test_a_newer_codex_says_what_to_do(tmp_path, monkeypatch):
    binary = tmp_path / "codex.exe"
    binary.write_bytes(b"MZ00nova")
    monkeypatch.delenv("ANACONDA_CODEX_SHA256", raising=False)
    monkeypatch.setattr(executables, "os", SimpleNamespace(name="nt", environ={}))
    monkeypatch.setattr(codex, "installed_path", lambda: str(binary))
    monkeypatch.setattr(codex, "os", SimpleNamespace(name="nt"))
    with pytest.raises(ProviderError) as caught:
        codex.verified_binary()
    text, digest = str(caught.value), hashlib.sha256(b"MZ00nova").hexdigest()
    assert text == ("Este ANACONDA ainda não reconhece a versão instalada de Codex. Use /update ou rode npm install -g @openai/codex@0.180.0 em um terminal. "
                    f"Para usar a versão instalada, confira o SHA-256 {digest} na distribuição oficial e configure ANACONDA_CODEX_SHA256. Nada foi enviado.")
    assert "Use anaconda update ou" in display.human_error(text, console=False) and display.human_error(text, console=True) == text
    monkeypatch.setattr(executables, "os", SimpleNamespace(name="nt", environ={"ANACONDA_CODEX_SHA256": digest}))
    assert codex.verified_binary() == ([str(binary)], digest)
    monkeypatch.setattr(executables, "os", SimpleNamespace(name="nt", environ={"ANACONDA_CODEX_SHA256": "0" * 64}))
    with pytest.raises(ProviderError) as caught:
        codex.verified_binary()
    assert display.human_error(str(caught.value), console=True).endswith("Comum após atualizar o Codex. Nada foi enviado. Veja /diagnostico.")


@pytest.mark.parametrize("system, command", [("nt", "rode setx ANACONDA_CLAUDE_CODE_SHA256 {} e abra o ANACONDA em um terminal novo"), ("posix", "rode export ANACONDA_CLAUDE_CODE_SHA256={} e abra o ANACONDA de novo")])
@pytest.mark.parametrize("pin", [None, "x"])
def test_a_client_without_a_known_checksum_says_how_to_check_it(tmp_path, monkeypatch, system, command, pin):
    if system == "posix" and sys.platform != "linux":
        pytest.skip("the header of a program depends on the system")
    binary = tmp_path / "claude"
    binary.write_bytes({"nt": b"MZ00", "posix": b"\x7fELF"}[system] + b"x")
    monkeypatch.setattr(executables, "os", SimpleNamespace(name=system, environ={} if pin is None else {"ANACONDA_CLAUDE_CODE_SHA256": pin}))
    with pytest.raises(ProviderError) as caught:
        executables.verified(str(binary), "ANACONDA_CLAUDE_CODE_SHA256", "Claude Code")
    digest = hashlib.sha256(binary.read_bytes()).hexdigest()
    assert command.format(digest) in str(caught.value)
    assert "Compare este SHA-256 com o manifesto oficial" in str(caught.value) and caught.value.kind == "binary_integrity"


def test_the_newest_release_is_in_the_list():
    source = Path(codex.__file__).read_text(encoding="utf-8")
    assert source.rindex("# rust-v") == source.index(f"# rust-v{codex._NEWEST_WINDOWS_RELEASE}")
    assert len(codex._WINDOWS_RELEASE_DIGESTS) == len(set(codex._WINDOWS_RELEASE_DIGESTS)) == 2 * source.count("# rust-v")


def test_a_long_windows_path_breaks_after_a_folder():
    path = r"C:\Users\Joao\Documents\projetos\loja\pagamento\servicos\cobranca_recorrente.py"
    lines = theme.wrap(path, 40)
    assert "".join(lines) == path and lines[0].endswith("\\")


def test_undo_gives_a_command_that_every_shell_of_windows_reads(monkeypatch):
    monkeypatch.setattr(patch_ui, "os", SimpleNamespace(name="nt"))

    def text(*names):
        return "\n".join(getattr(block, "text", "") for block in patch_ui._undo_blocks(list(names), []))
    assert 'Undo: git --literal-pathspecs restore -- src/a.py "a b.py"' in text("src/a.py", "a b.py")
    for name in ("file%VAR%.py", "-x.py", "a'b.py", "$(x).py", "a&b.py", "a`b.py"):
        assert "Undo: use Git to restore" in text("src/a.py", name)


def test_the_last_column_stays_free_on_windows(monkeypatch):
    monkeypatch.setenv("COLUMNS", "60")
    widths = []
    for platform in ("linux", "win32"):
        monkeypatch.setattr(theme, "sys", SimpleNamespace(platform=platform, stdout=sys.stdout))
        widths.append(theme.mode().width)
    assert widths == [60, 59]


@pytest.mark.parametrize("name, real", [("Loja/Pagamento/BASE.py", "loja/pagamento/base.py"), ("LOJA", "loja"), ("loja/nada.py", "loja/nada.py"), ("Loja/x/base.py", "Loja/x/base.py"), (".", ".")])
def test_the_case_of_a_path_follows_the_commit(project, name, real):
    assert path_spelling.spelled(project.location, name) == real or name == "."
    assert path_spelling.typed_scope(project.location, name.replace("/", "\\")) == real


def test_two_files_that_only_differ_in_case_stay_ambiguous(tmp_path):
    fixture_repository(tmp_path / "repo", {"a/x.py": "A = 1\n"}, "Projeto")
    names = ["a/x.py", "a/X.py", "b/unico.py"]
    assert path_spelling.as_committed(names, ("A/x.PY",), "explique A/x.PY") == (("A/x.PY",), "explique A/x.PY")
    assert path_spelling.as_committed(names, ("B/Unico.py", "a/X.py"), "compare B/Unico.py e a/X.py") == (("b/unico.py", "a/X.py"), "compare b/unico.py e a/X.py")
    assert path_spelling.as_committed(names, ("UNICO.PY",), "explique UNICO.PY") == (("unico.py",), "explique unico.py")


@pytest.mark.parametrize("question", ["o que faz loja/pagamento/base.py?", "quem importa loja/pagamento/base.py?", "o que faz a pasta loja/pagamento?", "explique uso.py"])
def test_a_question_accepts_another_case(project, question):
    first, second = (Conversation()._prepare(text, ChatSettings(), project)[2].sources for text in (question, question.replace("loja", "Loja").replace("base", "BASE").replace("uso", "Uso")))
    assert first.paths and first.text == second.text


def test_commands_accept_another_case(project):
    page = read_source(project.location, ".", r"Loja\Pagamento\USO.py", project.profile)
    assert page["path"] == "loja/pagamento/uso.py" and page["lines"][0].startswith("from loja")
    assert both(project.location, ".", project.profile, "LOJA/pagamento/base.py")["path"] == "loja/pagamento/base.py"
    with pytest.raises(ValueError):
        read_source(project.location, "outro", "LOJA/pagamento/base.py", project.profile)


# ---------------------------------------------------------------- what the code may use without Windows breaking

POSIX_MODULES = {"fcntl", "termios", "resource", "pty", "tty", "pwd", "grp", "readline", "curses", "syslog"}
POSIX_NAMES = {
    "os": set("""fork forkpty getuid geteuid getgid getegid getpgrp getpgid setpgid setsid killpg tcgetpgrp tcsetpgrp uname mkfifo fchmod fchown chown lchown chroot nice getloadavg sched_getaffinity
                 sched_setaffinity pread pwrite O_NOFOLLOW O_DIRECTORY O_NONBLOCK O_CLOEXEC O_SYNC WNOHANG waitid wait3 wait4 openpty ttyname pidfd_open memfd_create sendfile getxattr setxattr statvfs""".split()),
    "signal": set("SIGKILL SIGHUP SIGQUIT SIGPIPE SIGALRM SIGCHLD SIGCONT SIGSTOP SIGTSTP SIGTTIN SIGTTOU SIGUSR1 SIGUSR2 SIGWINCH alarm pause setitimer pthread_sigmask pthread_kill sigwait SIG_BLOCK SIG_SETMASK".split()),
    "select": {"poll", "epoll", "kqueue", "POLLIN", "POLLERR", "POLLHUP"},
}
# Each of these runs only where the name exists: behind `os.name`, `sys.platform`, `hasattr` or an `except` that covers Windows.
GUARDED = {"updater.py", "_update_linux.py", "console_ui.py", "contained_files.py", "launcher.py", "locking.py", "motion.py", "private_prompt.py",
           "processes.py", "sandbox_git.py", "experiment_resources.py", "repository_discovery.py", "profile_conversion.py",
           "worktree_lock.py"}
SOURCES = sorted(Path(codex.__file__).parent.rglob("*.py"))


def test_only_the_guarded_modules_use_what_windows_does_not_have():
    found = {}
    for path in SOURCES:
        tree = ast.parse(path.read_bytes())
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.attr in POSIX_NAMES.get(node.value.id, ()):
                found.setdefault(path.name, set()).add(f"{node.value.id}.{node.attr}")
            elif isinstance(node, ast.Import):
                found.setdefault(path.name, set()).update({alias.name for alias in node.names} & POSIX_MODULES)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module in {*POSIX_MODULES, *POSIX_NAMES}:
                names = {alias.name for alias in node.names}
                found.setdefault(path.name, set()).update(names if node.module in POSIX_MODULES else names & POSIX_NAMES[node.module])
        for node in tree.body:  # an import at the top would stop the program from starting
            assert not (isinstance(node, ast.Import) and {alias.name for alias in node.names} & POSIX_MODULES), path.name
    assert {name for name, used in found.items() if used} <= GUARDED
    assert found.get("worktree_lock.py", set()) <= {"fcntl", "os.O_DIRECTORY"}


@pytest.mark.parametrize("interrupt", [False, True])
def test_windows_worktree_registry_uses_only_the_native_mutex(tmp_path, monkeypatch, interrupt):
    from contextlib import contextmanager

    from anaconda_harness import worktree_lock

    events = []

    def remaining():
        return 0.5

    @contextmanager
    def mutex(directory, timeout, clock):
        assert (directory, timeout, clock) == (tmp_path, 1.5, remaining)
        events.append("enter")
        try:
            yield
        finally:
            events.append("exit")

    with monkeypatch.context() as patch:
        patch.setattr(worktree_lock, "os", SimpleNamespace(name="nt"))
        patch.setattr(worktree_lock, "_windows_mutex", mutex)
        patch.setitem(sys.modules, "fcntl", None)
        try:
            with worktree_lock.worktree_lock(tmp_path, timeout=1.5, remaining=remaining):
                events.append("inside")
                if interrupt:
                    raise InterruptedError
        except InterruptedError:
            events.append("interrupted")
    assert events == ["enter", "inside", "exit"] + (["interrupted"] if interrupt else [])


def test_profile_conversion_directory_sync_does_nothing_on_windows(monkeypatch):
    from anaconda_harness import profile_conversion

    monkeypatch.setattr(profile_conversion, "os", SimpleNamespace(name="nt"))
    assert profile_conversion._sync_directory(Path("unused")) is None


def test_every_text_file_has_an_encoding():
    """Windows reads and writes in the code page of the system when none is given."""
    missing = []
    for path in SOURCES:
        for node in ast.walk(ast.parse(path.read_bytes())):
            if not isinstance(node, ast.Call):
                continue
            name = node.func.attr if isinstance(node.func, ast.Attribute) else node.func.id if isinstance(node.func, ast.Name) else ""
            owner = node.func.value.id if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name) else ""
            given = {keyword.arg: keyword.value for keyword in node.keywords}
            if "encoding" in given or None in given:
                continue
            if name == "read_text" and not node.args or name == "write_text" and len(node.args) < 2:
                missing.append(f"{path.name}:{node.lineno}")
            elif name == "open" and owner != "os":
                modes = [value.value for value in (*node.args[:2], given.get("mode")) if isinstance(value, ast.Constant) and isinstance(value.value, str) and re.fullmatch(r"[rwxabt+]{1,4}", value.value)]
                if not any("b" in mode for mode in modes):
                    missing.append(f"{path.name}:{node.lineno}")
            elif name in {"run", "Popen", "check_output"} and isinstance(value := given.get("text") or given.get("universal_newlines"), ast.Constant) and value.value:
                missing.append(f"{path.name}:{node.lineno}")
    assert missing == []


@pytest.mark.parametrize("level", ["user", "system"])
def test_a_folder_of_another_user_says_how_to_trust_it(project, tmp_path, monkeypatch, level):
    folder = project.location.as_posix()
    # A runner can already trust the directory. Exercise the fallback with controlled
    # system and XDG files, even if the surrounding shell would allow this repository.
    outer = tmp_path / "outer" / "git"
    outer.mkdir(parents=True)
    (outer / "config").write_text(f"[safe]\n\tdirectory = {folder}\n", encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(outer.parent))
    system = tmp_path / "system.gitconfig"
    system.write_text("", encoding="utf-8")
    real = snapshot._environment
    monkeypatch.setattr(snapshot, "_environment", lambda: real() | {
        "GIT_TEST_ASSUME_DIFFERENT_OWNER": "1", "HOME": str(tmp_path), "USERPROFILE": str(tmp_path),
        "GIT_CONFIG_SYSTEM": str(system), "XDG_CONFIG_HOME": str(tmp_path / "isolated"),
    })
    monkeypatch.setattr(snapshot, "_trusted", ())
    probe = subprocess.run(
        [snapshot._git_executable(project.location), "-C", str(project.location), "rev-parse", "--show-toplevel"],
        env=snapshot._environment() | {"LC_ALL": "C", "LANGUAGE": "C"},
        capture_output=True, timeout=10, check=False,
    )
    assert probe.returncode != 0 and b"dubious ownership" in probe.stderr
    with pytest.raises(ValueError) as caught:
        snapshot.repository_root(project.location)
    assert f'rode git config --global --add safe.directory "{folder}" e tente de novo.' in str(caught.value)
    assert snapshot.repository_context(project.location) == (None, None)
    assert snapshot._trusted == ()
    settings = tmp_path / ".gitconfig" if level == "user" else system
    settings.write_text("[safe]\n\tdirectory = /outra pasta\n", encoding="utf-8")
    with pytest.raises(ValueError, match=r"safe\.directory"):
        snapshot.repository_root(project.location)
    assert snapshot._trusted == ("/outra pasta",)
    settings.write_text(f"[safe]\n\tdirectory = /outra pasta\n\tdirectory = {folder}\n", encoding="utf-8")
    assert snapshot.repository_root(project.location) == project.location.resolve()
    assert snapshot._trusted == ("/outra pasta", folder) and snapshot._environment()["GIT_CONFIG_COUNT"] == "5"
    assert snapshot.inventory(project.location, ".").entries


@pytest.mark.parametrize("unit", ["a\\", "\\", "..\\", "a\\b.py ", "%A%\\", "`a\\", "-"])
def test_a_long_question_with_bars_is_read_quickly(unit):
    started = time.perf_counter()
    posix_paths((unit * 20_000)[:20_000], lambda name: False)
    assert time.perf_counter() - started < 2


def test_the_output_of_the_tests_keeps_its_accents(monkeypatch):
    monkeypatch.setattr("locale.getencoding", lambda: "cp1252")
    raw = "falhou: ação\r\n".encode("cp1252") + "ok: ação ✓\n".encode() + "cortado: é".encode()[:-1]
    assert sandbox_git._output_text(raw, windows=True) == "falhou: ação\r\nok: ação ✓\ncortado: Ã"
    assert sandbox_git._output_text("ação ✓".encode(), windows=False) == "ação ✓"


@pytest.mark.parametrize("typed, expected", [
    ("/ler src\\t", ["src/total.py"]), ("/ler .\\src\\t", ["src/total.py"]), ("/ler SRC\\To", ["src/total.py"]), ("/escopo SRC\\lo", ["src/loja", "src/loja/preço final.py"]), ('/ler ".\\src\\loja\\pre', ['"src/loja/preço final.py"']),
    ("/implementar --alvo src\\t", ["src/total.py"]), ("/implementar --alvo .\\SRC\\t", ["src/total.py"]), ("/implementar --alvo src/total.py --n", ["--novo="]),
    ("/implementar --testes tests\\te", ["tests/test_total.py"]), ("/implementar --alvo ", ["src/total.py", '"src/loja/preço final.py"']), ("explique SRC\\to", ["src/total.py"]), ("/buscar defs:total@.\\src\\t", []),
])
def test_tab_completes_the_paths_of_windows(typed, expected):
    from prompt_toolkit.completion import CompleteEvent
    from prompt_toolkit.document import Document

    from anaconda_harness import console_ui, terminal
    made = console_ui._ConsoleCompleter(terminal.completion_commands())
    made.load_paths = lambda: ("src/total.py", "src/loja/preço final.py", "tests/test_total.py")
    assert [item.text for item in made.get_completions(Document(typed), CompleteEvent(completion_requested=True))] == expected


@pytest.mark.parametrize("system", ["nt", "posix"])
def test_a_report_goes_to_a_disk_without_links(tmp_path, monkeypatch, system):
    def refused(*_):
        raise OSError(22, "Incorrect function")

    def rename(old, new):  # the one of Windows
        if Path(new).exists():
            raise FileExistsError(17, "exists")
        Path(old).replace(new)
    monkeypatch.setattr(bounded_io, "os", SimpleNamespace(name=system, link=refused, rename=rename, fsync=lambda _: None))
    target = tmp_path / "relatório.md"
    assert inspection.write_markdown("# Relatório\n", target) == str(target.resolve()) and target.read_bytes() == "# Relatório\n".encode()
    with pytest.raises(FileExistsError):
        inspection.write_markdown("outro", target)
    if system == "posix":
        monkeypatch.setattr(bounded_io.os, "fsync", refused)
        with pytest.raises(OSError):
            inspection.write_markdown("x", tmp_path / "incompleto.md")
    assert [path.name for path in tmp_path.iterdir()] == ["relatório.md"] and "Relatório" in target.read_text(encoding="utf-8")


@pytest.mark.parametrize("name, device", [("nul.md", True), ("CON", True), ("com1.txt", True), ("lpt9 .md", True), ("aux.tar.gz", True), ("console.md", False), ("com10.md", False), ("nulo.md", False), ("relatorio.md", False)])
def test_a_report_never_goes_to_a_device(tmp_path, monkeypatch, name, device):
    assert (inspection._DEVICE.match(name) is not None) == device
    if device:
        monkeypatch.setattr(inspection, "os", SimpleNamespace(name="nt"))
        with pytest.raises(ValueError, match="nome reservado do Windows"):
            inspection.write_markdown("x", tmp_path / name)


def _held_folder(monkeypatch, folder, errors):
    """A folder that Windows refuses to remove once for each error."""
    from anaconda_harness import processes
    calls = []

    class Held:
        name = str(folder)

        def cleanup(self):
            calls.append(1)
            if len(calls) <= len(errors):
                error = PermissionError(13, "synthetic")
                error.winerror = errors[len(calls) - 1]
                raise error
    monkeypatch.setattr(processes, "_swept", True)
    monkeypatch.setattr(processes, "os", SimpleNamespace(name="nt", getpid=os.getpid))
    monkeypatch.setattr(processes.tempfile, "TemporaryDirectory", lambda **_: Held())
    return calls


def test_a_folder_in_use_for_a_moment_does_not_lose_the_answer(tmp_path, monkeypatch):
    from anaconda_harness import processes
    calls = _held_folder(monkeypatch, tmp_path, [32, 5, 145, 33])
    with processes.temporary_workdir(prefix="fixture-") as folder:
        assert folder == str(tmp_path)
    assert len(calls) == 5
    calls, later, now = _held_folder(monkeypatch, tmp_path, [32] * 9), [], iter(range(100))
    monkeypatch.setattr(processes, "atexit", SimpleNamespace(register=lambda *call, **_: later.append(call[1])))
    monkeypatch.setattr(processes, "time", SimpleNamespace(monotonic=lambda: next(now), sleep=lambda _: None))
    with processes.temporary_workdir(prefix="fixture-"):  # an antivirus holds it: the answer goes on, and the folder goes at the end
        pass
    assert later == [str(tmp_path)] and len(calls) < 5
    calls = _held_folder(monkeypatch, tmp_path, [2])
    with pytest.raises(PermissionError), processes.temporary_workdir(prefix="fixture-"):
        pass
    assert len(calls) == 1


@pytest.mark.parametrize("blocked", [2, 100])
def test_deferred_cleanup_allows_for_a_late_cwd_release_without_waiting_forever(tmp_path, monkeypatch, blocked):
    from anaconda_harness import processes
    _held_folder(monkeypatch, tmp_path, [32] * 100)
    clock, later, attempts = [0.0], [], []

    def advance(seconds):
        clock[0] += seconds

    def remove(path, **kwargs):
        assert path == str(tmp_path)
        attempts.append(clock[0])
        if len(attempts) <= blocked:
            error = PermissionError("cwd still held")
            error.winerror = 32
            raise error

    monkeypatch.setattr(processes, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=advance))
    monkeypatch.setattr(processes, "atexit", SimpleNamespace(register=lambda *args, **kwargs: later.append((args, kwargs))))
    monkeypatch.setattr(processes, "shutil", SimpleNamespace(rmtree=remove))
    with processes.temporary_workdir(prefix="fixture-"):
        pass
    ((cleanup, path), options), = later
    cleanup(path, **options)
    assert 3 <= len(attempts) < 10 and attempts[-1] - attempts[0] <= 0.5
    if blocked == 2:
        assert len(attempts) == 3


def test_only_the_shared_function_makes_the_folders_of_the_providers():
    """`TemporaryDirectory` gives up at the first refusal of Windows, after the answer already arrived."""
    root = Path(codex.__file__).parent
    for name in ("codex.py", "claude_code.py", "codex_models.py", "typescript_context.py", "java_context.py", "forensics.py", "sandbox_git.py"):
        text = (root / name).read_text(encoding="utf-8")
        assert "TemporaryDirectory(" not in text and "temporary_workdir(" in text, name
    # The updater also repairs an installation without the other modules, so it has its own.
    assert "ignore_cleanup_errors=True" in (root / "updater.py").read_text(encoding="utf-8")


def test_a_wrong_place_for_a_report_says_what_to_do(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="é uma pasta. Informe também o nome"):
        inspection.write_markdown("x", tmp_path)
    with pytest.raises(ValueError, match="A pasta .*nada não existe. Crie a pasta"):
        inspection.write_markdown("x", tmp_path / "nada" / "a.md")

    def refused(**_):
        raise PermissionError(13, "synthetic")
    monkeypatch.setattr(inspection.tempfile, "mkstemp", refused)
    with pytest.raises(ValueError, match="Sem permissão para gravar em .*Escolha outra pasta"):
        inspection.write_markdown("x", tmp_path / "a.md")


@pytest.mark.parametrize("system, found", [("nt", True), ("posix", False)])
def test_the_copy_of_a_patch_accepts_the_long_paths_of_windows(tmp_path, monkeypatch, system, found):
    calls = []

    def run(argv, **_):
        calls.append(argv)
        return SimpleNamespace(stdout=b"", returncode=0)
    monkeypatch.setattr(sandbox_git, "_git_executable", lambda _: "git")
    monkeypatch.setattr(sandbox_git, "_environment", dict)
    monkeypatch.setattr(sandbox_git.subprocess, "run", run)
    monkeypatch.setattr(sandbox_git, "os", SimpleNamespace(name=system))
    sandbox_git._git(tmp_path, ["status"])
    assert ("core.longpaths=true" in calls[0]) == found and calls[0][-3:] == ["-C", str(tmp_path), "status"]


@pytest.mark.parametrize("encoding, language", [("cp437", "pt"), ("cp850", "pt"), ("ascii", "en")])
def test_the_help_goes_to_a_file_of_any_code_page(encoding, language):
    environment = {**os.environ, "PYTHONIOENCODING": encoding, "ANACONDA_LANG": language}
    done = subprocess.run([sys.executable, "-m", "anaconda_harness", "--help"], cwd=Path(codex.__file__).parents[1], env=environment, capture_output=True, timeout=60)
    assert done.returncode == 0 and b"Traceback" not in done.stderr and "--repo" in done.stdout.decode(encoding)


def test_a_character_that_the_console_splits_is_joined():
    from anaconda_harness.stray_input import whole_characters
    assert whole_characters("explique \ud83d\ude00 ação") == "explique 😀 ação"
    assert whole_characters("a\ud83d b") == "a\ufffd b" and whole_characters("\ude00") == "\ufffd"
    for plain in ("", "/ler a.py", "ação 😀 名"):
        assert whole_characters(plain) is plain


def _busy(times, action):
    """The action of a file that another program holds for its first `times` calls."""
    calls = []

    def run(*args, **options):
        calls.append(args)
        if len(calls) <= times:
            raise PermissionError(13, "The process cannot access the file because it is being used by another process")
        return action(*args, **options)
    return run, calls


@pytest.mark.parametrize("times, system, works", [(3, "nt", True), (99, "nt", False), (1, "posix", False)])
def test_a_new_file_that_an_antivirus_holds_gets_its_name(tmp_path, monkeypatch, times, system, works):
    link, calls = _busy(times, os.link)
    monkeypatch.setattr(bounded_io, "os", SimpleNamespace(name=system, link=link))
    monkeypatch.setattr(bounded_io.time, "sleep", lambda _seconds: None)
    if works:
        inspection.write_markdown("# Relatório\n", tmp_path / "a.md")
    else:
        with pytest.raises(PermissionError):
            inspection.write_markdown("# Relatório\n", tmp_path / "a.md")
    assert len(calls) == {3: 4, 99: 6, 1: 1}[times] and [path.name for path in tmp_path.iterdir()] == (["a.md"] if works else [])


def test_a_temporary_name_that_stays_does_not_undo_the_report(tmp_path, monkeypatch):
    unlink, calls = _busy(99, Path.unlink)
    monkeypatch.setattr(bounded_io, "os", SimpleNamespace(name="nt", link=os.link))
    monkeypatch.setattr(bounded_io.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(Path, "unlink", unlink)
    assert inspection.write_markdown("# Relatório\n", tmp_path / "a.md").endswith("a.md") and len(calls) == 6
    assert (tmp_path / "a.md").read_bytes() == "# Relatório\n".encode()


def test_the_lock_of_a_new_project_waits_for_the_antivirus(tmp_path, monkeypatch):
    from anaconda_harness import locking
    rename, calls = _busy(2, Path.rename)
    monkeypatch.setattr(bounded_io, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(bounded_io.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(locking, "os", SimpleNamespace(**{**vars(os), "name": "nt"}))
    monkeypatch.setattr(Path, "rename", rename)
    os.close(locking._open_lock(tmp_path / ".anaconda.lock"))
    assert len(calls) == 3 and [path.name for path in tmp_path.iterdir()] == [".anaconda.lock"]
