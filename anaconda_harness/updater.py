"""Update the installed ANACONDA package from its fixed official repository."""
from __future__ import annotations

import contextlib
import gc
import importlib
from importlib import metadata
import json
import os
from pathlib import Path
import re
import shutil
import signal
import site
import subprocess
import sys
import sysconfig
import tempfile
import threading
import time
import tomllib
from urllib.parse import urlsplit
from urllib.request import url2pathname

from .executables import select as select_executable

try:
    from .i18n import say
except ImportError:  # an incomplete install must still be able to repair itself
    say = print


OFFICIAL_REPOSITORY = "https://github.com/JoaoMarcos44/anaconda.git"
DISTRIBUTION = "anaconda-research-harness"
# `stable` moves after the manual test matrix passes. Until it exists, every update follows main.
CHANNELS = {"stable": ("stable", "main"), "main": ("main",)}


_PIP_SECONDS, _EXCHANGE_SECONDS = 600, 120
_LINUX_HELPER = Path(__file__).with_name("_update_linux.py")
_LINUX_LAUNCH = [sys.executable, "-I", "-S", str(_LINUX_HELPER)]
_GIT_OPTIONS = ("--no-pager", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-c", "submodule.recurse=false")
_REASONS = (
    (r"index\.lock", "Outro Git usa a pasta da instalação, ou foi interrompido nela. Se nenhum estiver aberto, apague o arquivo .git/index.lock e tente de novo."),
    (r"no space left|winerror 112\b|errno 28\b|not enough space", "O disco está cheio. Libere espaço e tente de novo."),
    (r"winerror (?:5|32|33)\b|access is denied|acesso negado|used by another process|errno 13\b|permission denied",
     "Os arquivos da instalação estão em uso ou protegidos. Feche as outras janelas do ANACONDA e tente de novo."),
    (r"could not resolve|couldn't connect|failed to connect|could not connect|connection (?:timed out|reset|refused|was)|newconnectionerror|max retries exceeded|network is unreachable|unable to access",
     "Não foi possível chegar à internet ou ao GitHub. Confira a conexão e tente de novo."),
)


class UpdateError(ValueError):
    """A safe update could not be completed; returncode is suitable for a CLI."""

    def __init__(self, message: str, returncode: int = 1):
        super().__init__(message)
        self.returncode = returncode if 0 < returncode < 256 else 1


def _environment() -> dict[str, str]:
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith(("GIT_", "PIP_", "PYTHON"))}
    cwd = Path.cwd().resolve()
    checkout = next((path for path in (cwd, *cwd.parents) if (path / ".git").exists()), None)
    paths = []
    for entry in os.get_exec_path():
        try:
            directory = Path(entry.strip('"'))
            if not directory.is_absolute():
                continue
            directory = directory.resolve()
            if directory == cwd or checkout is not None and directory.is_relative_to(checkout):
                continue
            paths.append(str(directory))
        except (OSError, RuntimeError, ValueError):
            continue
    env["PATH"] = os.pathsep.join(paths)
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_CONFIG_PARAMETERS="'maintenance.auto=false'",  # Git before 2.31
               GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="maintenance.auto", GIT_CONFIG_VALUE_0="false",
               GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0")
    return env


def _git_environment(env: dict[str, str]) -> dict[str, str]:
    # Older Git ignores GIT_CONFIG_GLOBAL. Only Git changes home, so pip keeps the user's installation.
    return env | {"HOME": os.devnull, "XDG_CONFIG_HOME": os.devnull}


def _git_executable() -> str:
    name = "git.exe" if os.name == "nt" else "git"
    if executable := select_executable(name, native_windows=os.name == "nt"):
        return executable
    raise UpdateError("Git não encontrado em um diretório absoluto do PATH.")


def _run(command: list[str], *, cwd: Path, env: dict[str, str], description: str,
         timeout: int = 300, allow_failure: bool = False) -> subprocess.CompletedProcess[str]:
    try:
        result = subprocess.run(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        raise UpdateError(f"Tempo esgotado ao {description}.") from None
    except OSError:
        raise UpdateError(f"Não foi possível {description}.") from None
    if result.returncode and not allow_failure:
        raise UpdateError(f"Falha ao {description} (código {result.returncode}).{_why(result.stderr or '')}", result.returncode)
    return result


def _why(output: str) -> str:
    """The next step for a failure that is not of ANACONDA, from what pip or Git wrote. The text itself is not shown."""
    # All patterns are lowercase. Fold large ASCII logs once and keep Unicode regex semantics otherwise.
    flags = re.IGNORECASE
    if output.isascii():
        output = output.lower()
        flags = 0
    for pattern, step in _REASONS:
        if re.search(pattern, output, flags):
            return " " + step
    return ""


def _stop(process: subprocess.Popen) -> None:
    """End pip and the programs that it started."""
    if os.name == "nt":
        taskkill = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe"
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            subprocess.run([str(taskkill), "/PID", str(process.pid), "/T", "/F"], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
    elif sys.platform == "linux" and process.args[:4] == _LINUX_LAUNCH:
        # Ask the supervisor to kill and reap the installer group first.
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            process.terminate()
            process.send_signal(signal.SIGCONT)
            process.wait(timeout=5)
            return
    else:
        with contextlib.suppress(OSError):
            os.killpg(process.pid, signal.SIGKILL)
    with contextlib.suppress(OSError):
        process.kill()
    process.wait()


def _set_aside() -> set[str]:
    """The folders that pip renamed with a ``~``. While it exchanges the files, the old ones have this name."""
    found = set()
    for folder in _site_paths():
        with contextlib.suppress(OSError):
            found.update(os.path.join(folder, name) for name in os.listdir(folder) if name.startswith("~"))
    return found


@contextlib.contextmanager
def _defer_ctrl_c():
    """Only deliver Ctrl+C where the updater can finish or stop the entire child process tree."""
    pending = False

    def remember(signum, frame):
        nonlocal pending
        pending = True

    def check():
        nonlocal pending
        if pending:
            pending = False
            raise KeyboardInterrupt

    previous = signal.getsignal(signal.SIGINT)
    if previous is not signal.default_int_handler or threading.current_thread() is not threading.main_thread():
        yield check
        return
    try:
        # An asynchronous exception inside Popen can lose the handle to an already running installer.
        signal.signal(signal.SIGINT, remember)
        yield check
    finally:
        signal.signal(signal.SIGINT, previous)


def _apart(command: list[str], *, scratch: Path, env: dict[str, str], description: str, cwd: Path | None = None, whole: bool = False) -> None:
    """Run a program that changes the installation out of the reach of Ctrl+C and of a window that closes.

    pip does not undo its work when Ctrl+C stops it while it exchanges the files, and the command would be gone. So a Ctrl+C
    before this step ends pip, and during it the update goes on to the end. With ``whole``, the program is that step.
    """
    before, told, deadline = _set_aside(), False, time.monotonic() + _PIP_SECONDS
    alone: dict = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {"start_new_session": True}
    # Preserve direct launch for repairs of an incomplete package.
    supervised = os.name != "nt" and sys.platform == "linux" and _LINUX_HELPER.is_file()
    if supervised:
        command = [*_LINUX_LAUNCH, *command]
    log = scratch / "pip.log"
    report = tempfile.TemporaryFile(dir=scratch) if supervised else contextlib.nullcontext()
    with report as status, log.open("wb") as output, _defer_ctrl_c() as check_interrupt:
        try:
            process = subprocess.Popen(command, cwd=cwd or scratch, env=env, stdin=subprocess.DEVNULL,
                                       stdout=status or output, stderr=output, **alone)
        except OSError:
            raise UpdateError(f"Não foi possível {description}.") from None
        while True:
            try:
                if process.poll() is not None:
                    break
                check_interrupt()
                time.sleep(0.1)  # Ctrl+C reaches a sleep on Windows, and not a wait for another program
                check_interrupt()
                if time.monotonic() < deadline:
                    continue
                error: BaseException = UpdateError(f"Tempo esgotado ao {description}.")
            except KeyboardInterrupt as stopped:
                error = stopped
            if not told and (whole or _set_aside() - before):
                say("Trocando os arquivos da instalação. Espere alguns segundos.", flush=True)
                told, deadline = True, time.monotonic() + _EXCHANGE_SECONDS
            elif not told or time.monotonic() >= deadline:
                _stop(process)
                raise error
        code = process.returncode
        if status is not None and code:
            status.seek(0)
            detail = status.read(16).strip()
            if detail == b"launch":
                raise UpdateError(f"Não foi possível {description}.")
            if re.fullmatch(rb"-[0-9]+", detail):
                code = int(detail)
    if code:
        with log.open("rb") as output:
            output.seek(max(0, log.stat().st_size - 65536))
            reason = _why(output.read().decode("utf-8", "replace"))
        raise UpdateError(f"Falha ao {description} (código {code}).{reason}", code)


def _git(git: str, cwd: Path, env: dict[str, str], *args: str,
         allow_failure: bool = False) -> subprocess.CompletedProcess[str]:
    return _run([git, *_GIT_OPTIONS, *args],
                cwd=cwd, env=_git_environment(env), description="consultar ou atualizar o Git oficial",
                allow_failure=allow_failure)


def _site_paths() -> list[str]:
    paths = {sysconfig.get_path("purelib"), sysconfig.get_path("platlib")}
    if site.ENABLE_USER_SITE:
        paths.add(site.getusersitepackages())
    # Follow Python's site directory precedence without inspecting the caller's cwd.
    search = [entry for entry in sys.path if entry and entry in paths]
    search.extend(path for path in paths if path and path not in search)
    return search


def _abandoned(dist: metadata.Distribution) -> bool:
    """Whether pip set these metadata aside and stopped before the end."""
    return Path(getattr(dist, "_path", None) or "x").name.startswith("~")


def _distribution() -> metadata.Distribution:
    """The installed package. The metadata that an interrupted pip set aside still tell where it came from, so they can repair it."""
    # Pip can replace .dist-info folders within a single directory timestamp tick.
    metadata.MetadataPathFinder.invalidate_caches()
    found = [dist for dist in metadata.distributions(path=_site_paths())
             if re.sub(r"[-_.]+", "-", dist.metadata.get("Name") or "").casefold() == DISTRIBUTION]
    if not found:
        raise UpdateError("A distribuição ANACONDA não está instalada neste interpretador Python.")
    return min(found, key=_abandoned)  # the first one, unless pip set it aside


def _remove_abandoned() -> None:
    """After a good update, remove what an earlier interrupted one left. pip warns about these folders at each use."""
    for path in _set_aside():
        if re.fullmatch(r"~[-~.=%0-9]*n?a?c?onda_(?:harness|research_harness-[\w.]+\.dist-info)", os.path.basename(path)):
            shutil.rmtree(path, ignore_errors=True)


def _direct_url(dist: metadata.Distribution) -> dict:
    raw = dist.read_text("direct_url.json")
    if raw is None:
        return {}
    try:
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError
        return data
    except (ValueError, TypeError):
        raise UpdateError("A origem da instalação está inválida; não é seguro atualizá-la.") from None


def _editable_checkout(direct: dict) -> Path | None:
    info = direct.get("dir_info")
    if not isinstance(info, dict) or not info.get("editable"):
        return None
    url = direct.get("url")
    if not isinstance(url, str):
        raise UpdateError("A instalação editável não informa um diretório válido.")
    parsed = urlsplit(url)
    if parsed.scheme != "file" or parsed.netloc not in ("", "localhost") or parsed.query or parsed.fragment:
        raise UpdateError("A instalação editável não aponta para um diretório local válido.")
    try:
        return Path(url2pathname(parsed.path)).resolve(strict=True)
    except (OSError, ValueError, RuntimeError):
        raise UpdateError("O diretório da instalação editável não existe ou é inválido.") from None


def _upstream(git: str, scratch: Path, env: dict[str, str], channel: str = "stable") -> str:
    branches = CHANNELS[channel]
    refs = [f"refs/heads/{branch}" for branch in branches]
    result = _git(git, scratch, env, "ls-remote", "--exit-code", "--refs", OFFICIAL_REPOSITORY, *refs)
    rows = [line.split() for line in result.stdout.splitlines()]
    found = {row[1]: row[0] for row in rows if len(row) == 2 and re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", row[0])}
    if len(found) != len(rows) or not found.keys() <= set(refs) or refs[-1] not in found:
        raise UpdateError("Não foi possível identificar a revisão oficial de main.")
    branch = next(branch for branch, ref in zip(branches, refs) if ref in found)
    say(f"Canal de atualização: {branch}")
    return found[f"refs/heads/{branch}"]


def _same_commit(direct: dict, commit: str) -> bool:
    vcs = direct.get("vcs_info")
    url = direct.get("url")
    return (isinstance(url, str) and url.rstrip("/").casefold() == OFFICIAL_REPOSITORY.rstrip("/").casefold()
            and isinstance(vcs, dict) and vcs.get("vcs") == "git" and vcs.get("commit_id") == commit)


def _scripts_present(dist: metadata.Distribution) -> bool:
    scripts = [entry.name for entry in dist.entry_points if entry.group == "console_scripts"]
    records = dist.files
    if "anaconda" not in scripts or not records:
        return False
    try:
        script_path = sysconfig.get_path("scripts")
        if not script_path:
            return False
        directories = {Path(script_path).resolve()}
        if site.ENABLE_USER_SITE:
            try:
                user_path = sysconfig.get_path("scripts", sysconfig.get_preferred_scheme("user"))
            except (KeyError, ValueError):
                user_path = None
            if user_path:
                directories.add(Path(user_path).resolve())
        expected = {name.casefold() + ".exe" if os.name == "nt" else name for name in scripts}
        found = set()
        for record in records:
            name = record.name.casefold() if os.name == "nt" else record.name
            if name not in expected:
                continue
            path = Path(dist.locate_file(record))
            if (path.parent.resolve() in directories and path.is_file()
                    and (os.name == "nt" or os.access(path, os.X_OK))):
                found.add(name)
        return expected <= found
    except (OSError, ValueError, KeyError):
        return False


# Run checks in the installed interpreter, outside the caller's project. Older
# editable installations may only have the copy of packaging shipped with pip.
_PACKAGING_IMPORTS = """\
import json, sys
try:
    from packaging.markers import Marker
    from packaging.requirements import Requirement
    from packaging.specifiers import SpecifierSet
    from packaging.utils import canonicalize_name
except ModuleNotFoundError:
    from pip._vendor.packaging.markers import Marker
    from pip._vendor.packaging.requirements import Requirement
    from pip._vendor.packaging.specifiers import SpecifierSet
    from pip._vendor.packaging.utils import canonicalize_name
"""


def _ready(dist: metadata.Distribution, scratch: Path, env: dict[str, str]) -> bool:
    """A matching revision can still have missing or incompatible runtime dependencies."""
    if _abandoned(dist) or not _scripts_present(dist):
        return False
    requirements = getattr(dist, "requires", None)
    if not requirements:
        return True
    paths = _site_paths()
    paths.extend(path for path in site.getsitepackages() if path in sys.path and path not in paths)
    data = json.dumps([requirements, paths])
    code = _PACKAGING_IMPORTS + """\
from importlib import metadata
requirements, paths = json.loads(sys.argv[1])
for text in requirements:
    req = Requirement(text)
    if req.marker and not req.marker.evaluate({"extra": ""}):
        continue
    installed = next(metadata.distributions(name=req.name, path=paths), None)
    if installed is None or not req.specifier.contains(installed.version, prereleases=True):
        sys.exit(1)
"""
    result = _run([sys.executable, "-I", "-c", code, data], cwd=scratch, env=env,
                  description="conferir as dependências da instalação", allow_failure=True)
    return result.returncode == 0


def _metadata_matches(dist: metadata.Distribution, project: dict, scratch: Path,
                      env: dict[str, str]) -> bool:
    if not isinstance(project.get("version"), str) or dist.version != project["version"]:
        return False
    scripts = project.get("scripts", {})
    if not isinstance(scripts, dict):
        return False
    actual_scripts = {entry.name: entry.value for entry in dist.entry_points
                      if entry.group == "console_scripts"}
    if actual_scripts != scripts:
        return False
    required = project.get("dependencies", [])
    if not isinstance(required, list) or not all(isinstance(item, str) for item in required):
        return False
    optional = project.get("optional-dependencies", {})
    if not isinstance(optional, dict) or not all(
        isinstance(name, str) and isinstance(items, list) and all(isinstance(item, str) for item in items)
        for name, items in optional.items()
    ):
        return False
    data = json.dumps({"required": required, "optional": optional, "installed": dist.requires or [],
                       "installed_extras": dist.metadata.get_all("Provides-Extra", []),
                       "python": project.get("requires-python"),
                       "installed_python": dist.metadata.get("Requires-Python", "")})
    code = _PACKAGING_IMPORTS + (
        "d = json.loads(sys.argv[1])\n"
        "def requirement(value):\n"
        "    result = Requirement(value)\n"
        "    result.extras = {canonicalize_name(x) for x in result.extras}\n"
        "    return result\n"
        "expected = {requirement(x) for x in d['required']}\n"
        "for extra, values in d['optional'].items():\n"
        "    for value in values:\n"
        "        item = requirement(value)\n"
        "        condition = f'({item.marker}) and ' if item.marker else ''\n"
        "        item.marker = Marker(f'{condition}extra == {canonicalize_name(extra)!r}')\n"
        "        expected.add(item)\n"
        "same = {canonicalize_name(x) for x in d['optional']} == {canonicalize_name(x) for x in d['installed_extras']}\n"
        "same = same and expected == {requirement(x) for x in d['installed']}\n"
        "same = same and (not d['python'] or SpecifierSet(d['python']) == SpecifierSet(d['installed_python']))\n"
        "sys.exit(0 if same else 1)\n"
    )
    result = _run([sys.executable, "-I", "-c", code, data], cwd=scratch, env=env,
                  description="verificar os metadados instalados", allow_failure=True)
    return result.returncode == 0


def _checkout_project(git: str, checkout: Path, env: dict[str, str], commit: str) -> dict:
    raw = _git(git, checkout, env, "show", f"{commit}:pyproject.toml").stdout
    try:
        project = tomllib.loads(raw)["project"]
        if not isinstance(project, dict) or project.get("name") != DISTRIBUTION:
            raise ValueError
        return project
    except (KeyError, TypeError, ValueError, tomllib.TOMLDecodeError):
        raise UpdateError("A revisão oficial não contém os metadados esperados do projeto.") from None


def _release_windows_launcher() -> None:
    if os.name == "nt":
        # Metadata discovery can retain the running launcher's ZIP file open.
        importlib.invalidate_caches()
        gc.collect()


def _install(source: str, scratch: Path, env: dict[str, str], *, editable: bool) -> None:
    if sys.prefix != sys.base_prefix:
        # Some virtual environments are created without pip. Use the interpreter's
        # bundled installer only when a repair or a new installation is necessary.
        bootstrap = ("import importlib.util\n"
                     "if importlib.util.find_spec('pip') is None:\n"
                     "    import ensurepip\n"
                     "    ensurepip.bootstrap(default_pip=True)\n")
        _run([sys.executable, "-I", "-c", bootstrap], cwd=scratch, env=env,
             description="preparar o pip com ensurepip no ambiente virtual")
    command = [sys.executable, "-I", "-m", "pip", "--isolated", "--disable-pip-version-check",
               "--no-input", "--no-cache-dir", "install", "--upgrade"]
    if editable:
        command.append("--editable")
    command.append(source)
    _release_windows_launcher()
    _apart(command, scratch=scratch, env=env, description="instalar a atualização no Python atual")


def _verify_editable(checkout: Path, project: dict, scratch: Path, env: dict[str, str]) -> None:
    installed = _distribution()
    if (_editable_checkout(_direct_url(installed)) != checkout or not _ready(installed, scratch, env)
            or not _metadata_matches(installed, project, scratch, env)):
        raise UpdateError("A instalação editável está incompleta; não foi possível confirmar os metadados e comandos.")


def _import_official_commit(git: str, checkout: Path, scratch: Path,
                            env: dict[str, str], commit: str) -> None:
    # Fetch in a new bare repository so the checkout cannot redirect the official URL.
    bare = scratch / "official.git"
    bundle = scratch / "official.bundle"
    _git(git, scratch, env, "init", "--bare", "--quiet", str(bare))
    _git(git, scratch, env, "--git-dir", str(bare), "fetch", "--quiet", "--no-tags",
         "--no-recurse-submodules", OFFICIAL_REPOSITORY, f"{commit}:refs/heads/official")
    _git(git, scratch, env, "--git-dir", str(bare), "bundle", "create", str(bundle), "refs/heads/official")
    _git(git, checkout, env, "bundle", "unbundle", str(bundle))


def _print_revision(commit: str, *, head: str | None = None, dirty: bool = False) -> None:
    say(f"Revisão oficial verificada: {commit}")
    if head is not None:
        suffix = " (com alterações locais não commitadas)" if dirty else ""
        say(f"Revisão do checkout: {head}{suffix}")


def _update_editable(dist: metadata.Distribution, checkout: Path, commit: str,
                     git: str, scratch: Path, env: dict[str, str]) -> int:
    root = _git(git, checkout, env, "rev-parse", "--show-toplevel").stdout.strip()
    if Path(root).resolve() != checkout:
        raise UpdateError("A instalação editável não está na raiz de um checkout Git.")
    branch = _git(git, checkout, env, "branch", "--show-current").stdout.strip()
    if branch != "main":
        raise UpdateError("A instalação editável precisa estar na branch main para atualizar.")
    head = _git(git, checkout, env, "rev-parse", "HEAD").stdout.strip()
    dirty = bool(_git(git, checkout, env, "status", "--porcelain", "--untracked-files=normal").stdout)
    if head == commit:
        if dirty:
            if not _ready(dist, scratch, env):
                raise UpdateError("A instalação está incompleta e o checkout tem alterações locais; preserve-as antes de reparar.")
            say("Nenhuma nova revisão oficial; o checkout contém alterações locais.")
            _print_revision(commit, head=head, dirty=True)
            return 0
        project = _checkout_project(git, checkout, env, head)
        if _metadata_matches(dist, project, scratch, env) and _ready(dist, scratch, env):
            say("ANACONDA já está atualizado na revisão oficial.")
            _print_revision(commit)
            return 0
        _install(str(checkout), scratch, env, editable=True)
        _verify_editable(checkout, project, scratch, env)
        say("ANACONDA já estava na revisão oficial; metadados e comandos foram atualizados.")
        _print_revision(commit)
        return 0
    if _git(git, checkout, env, "merge-base", "--is-ancestor", commit, head, allow_failure=True).returncode == 0:
        if not _ready(dist, scratch, env):
            raise UpdateError("A instalação está incompleta e o checkout contém commits locais; preserve-os antes de reparar.")
        say("A instalação editável está à frente da revisão publicada. Os commits locais foram preservados.")
        _print_revision(commit, head=head, dirty=dirty)
        return 0
    if dirty:
        raise UpdateError("O checkout tem alterações locais; preserve-as antes de atualizar.")
    _import_official_commit(git, checkout, scratch, env, commit)
    ancestor = _git(git, checkout, env, "merge-base", "--is-ancestor", head, commit, allow_failure=True)
    if ancestor.returncode == 1:
        raise UpdateError("A branch main local divergiu da oficial; nenhuma alteração foi aplicada.")
    if ancestor.returncode:
        raise UpdateError("Não foi possível verificar a continuidade da branch main.", ancestor.returncode)
    project = _checkout_project(git, checkout, env, commit)
    _apart([git, *_GIT_OPTIONS, "merge", "--ff-only", "--no-overwrite-ignore", "--no-edit", commit], scratch=scratch,
           env=_git_environment(env), cwd=checkout,
           description="consultar ou atualizar o Git oficial", whole=True)
    try:
        _install(str(checkout), scratch, env, editable=True)
        _verify_editable(checkout, project, scratch, env)
    except UpdateError as exc:
        raise UpdateError("O checkout avançou, mas a atualização dos metadados falhou; execute update novamente. " + str(exc), exc.returncode) from None
    say("ANACONDA atualizado; instalação editável e comandos foram preservados.")
    _print_revision(commit)
    return 0


def update_package(channel: str = "stable") -> int:
    """Update this interpreter's installation and return 0, or raise UpdateError."""
    if channel not in CHANNELS:
        raise UpdateError("Use anaconda update ou anaconda update main.")
    dist = _distribution()
    direct = _direct_url(dist)
    checkout = _editable_checkout(direct)
    env = _environment()
    git = _git_executable()
    # On Windows an antivirus can still read the files. The update is what matters, not the copy that it leaves.
    with tempfile.TemporaryDirectory(prefix=f"anaconda-update-p{os.getpid()}-", ignore_cleanup_errors=True) as temporary:
        scratch = Path(temporary)
        commit = _upstream(git, scratch, env, channel)
        if checkout is not None:
            done = _update_editable(dist, checkout, commit, git, scratch, env)
            _remove_abandoned()
            return done
        if _same_commit(direct, commit) and _ready(dist, scratch, env):
            say("ANACONDA já está atualizado na revisão oficial.")
            _print_revision(commit)
            return 0
        _install(f"git+{OFFICIAL_REPOSITORY}@{commit}", scratch, env, editable=False)
        installed = _distribution()
        if not _same_commit(_direct_url(installed), commit) or not _ready(installed, scratch, env):
            # pip may keep an installed release with the same version at an older commit.
            _release_windows_launcher()
            _apart([sys.executable, "-I", "-m", "pip", "--isolated", "--disable-pip-version-check",
                  "--no-input", "--no-cache-dir", "install", "--force-reinstall", "--no-deps",
                    f"git+{OFFICIAL_REPOSITORY}@{commit}"], scratch=scratch, env=env,
                 description="instalar a revisão oficial no Python atual")
        installed = _distribution()
        if not _same_commit(_direct_url(installed), commit) or not _ready(installed, scratch, env):
            raise UpdateError("A instalação está incompleta. Confira a revisão, as dependências e os comandos.")
        _remove_abandoned()
        say("ANACONDA atualizado a partir da revisão oficial.")
        _print_revision(commit)
        return 0
