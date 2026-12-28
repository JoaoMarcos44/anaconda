"""Take bounded, literal snapshots of source files from a Git commit."""

from __future__ import annotations

from collections import Counter, OrderedDict
from collections.abc import Callable, Generator
from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from functools import partial
import ntpath
import os
from os.path import abspath
from pathlib import Path
from queue import Empty, Full, Queue
import re
import subprocess
from threading import Event, Thread
import time
import unicodedata

from . import git_batch, git_cache
from .executables import select as select_executable
from .languages import SOURCE_EXTENSIONS as SOURCE_EXTENSIONS, language_for, language_rounds


CONFIG_EXTENSIONS = frozenset({".json", ".toml", ".yaml", ".yml"})
# Conversations only: data files (plus go.mod) admitted when the question cites them by path. Never in audits.
CITED_DATA_EXTENSIONS = CONFIG_EXTENSIONS | {".properties"}
MAX_FILE_BYTES = 48 * 1024
MAX_EXACT_PYTHON_BYTES = 64 * 1024
MAX_EXACT_JAVA_BYTES = 96 * 1024
MAX_TOTAL_BYTES = 96 * 1024
# A larger file never goes whole to a model. Local processing and bounded excerpts can read up to this size.
MAX_EXCERPT_FILE_BYTES = 768 * 1024
MAX_FILES = 32
DEFAULT_REVIEW_BYTES = 32_000
MAX_TREE_ENTRIES = 50_000
MAX_TREE_BYTES = 16 * 1024 * 1024
TIMEOUT_SECONDS = 30
_SCAN_CHUNK_BYTES = 4 * 1024 * 1024
_CONTROL_BYTES = bytes({*range(32), 127} - {9, 10, 12, 13})

SECRET_NAME_SKIP = "secret"
_OTHER_MODES = {b"120000": "symlink", b"160000": "submodule"}
_SECRET_NAMES = frozenset({
    "access_token", "api_key", "apikey", "client-secret", "client_secret",
    "credential", "credentials", "id_dsa", "id_ecdsa", "id_ed25519", "id_rsa",
    "passwd", "password", "passwords", "private_key", "private-key", "secret",
    "secret-key", "secret_key", "secrets", "service-account", "service_account",
    "terraform.tfvars", "token", "tokens",
    "senha", "senhas", "segredo", "segredos", "credencial", "credenciais", "chave_api", "chave-api", "chaves_api",
    "chaves-api", "chave_privada", "chave-privada", "chave_secreta", "chave-secreta",
})
# Words in the name of a data file, such as prod-secrets.yaml. Sources follow _SECRET_NAMES instead.
_SECRET_LABELS = frozenset({
    "auth", "credential", "credentials", "key", "keys", "passwd", "password", "passwords", "secret", "secrets",
    "token", "tokens", "senha", "senhas", "segredo", "segredos", "credencial", "credenciais", "chave", "chaves",
})
_SECRET_PREFIXES = tuple(name + "." for name in _SECRET_NAMES)
_SECRET_SUFFIXES = (".age", ".asc", ".gpg", ".jks", ".kdbx", ".key", ".keystore", ".p12", ".pfx", ".pem")
_OBJECT_ID = git_batch.OBJECT_ID


@dataclass(frozen=True)
class Snapshot:
    repo: Path
    commit: str
    scope: str
    files: dict[str, str]
    skipped: dict[str, int]


@dataclass(frozen=True)
class Entry:
    oid: str
    size: int


@dataclass(frozen=True)
class Inventory:
    repo: Path
    commit: str
    scope: str
    entries: dict[str, Entry]
    skipped: dict[str, int]
    # Keep only the applicable ceiling for otherwise eligible files omitted by size.
    # They participate in path disambiguation but can never be passed to read_inventory.
    size_limits: dict[str, int] = field(default_factory=dict, repr=False)
    # Their objects, to find a definition the question asks about. Only its lines can be used.
    oversized: dict[str, Entry] = field(default_factory=dict, repr=False)
    language_filter: tuple[str, ...] = ()
    source_batch: dict | None = None

    def for_languages(self, labels):
        """Narrow the authorized tree before any file content is requested."""
        selected = {p: e for p, e in self.entries.items() if language_for(p) in labels}
        limits = {p: n for p, n in self.size_limits.items() if language_for(p) in labels}
        oversized = {p: e for p, e in self.oversized.items() if p in limits}
        skipped = dict(self.skipped)
        if "file_size" in skipped:
            if limits:
                skipped["file_size"] = len(limits)
            else:
                del skipped["file_size"]
        return replace(self, entries=selected, size_limits=limits, oversized=oversized, skipped=skipped,
                       language_filter=tuple(labels))

    def for_batch(self, number):
        """Select one deterministic page of authorized source metadata."""
        if isinstance(number, bool) or not isinstance(number, int) or number < 1:
            raise ValueError("Invalid batch number. Use /index --batch=1 to see the batch count.")
        paths = sorted(path for path in self.entries if language_for(path) is not None)
        rounds = language_rounds(paths)
        paths.sort(key=lambda path: (rounds[path], path))

        batches = [[]]
        used = 0
        limit = min(MAX_TOTAL_BYTES, DEFAULT_REVIEW_BYTES)
        for path in paths:
            weight = max(1, self.entries[path].size)
            if batches[-1] and (len(batches[-1]) >= MAX_FILES or used + weight > limit):
                batches.append([])
                used = 0
            batches[-1].append(path)
            used += weight

        if number > len(batches):
            raise ValueError("Invalid batch number. Use /index --batch=1 to see the batch count.")
        selected = {path: self.entries[path] for path in batches[number - 1]}
        return replace(self, entries=selected, source_batch={
            "number": number, "count": len(batches), "eligible_files": len(paths),
            "files": len(selected), "bytes": sum(entry.size for entry in selected.values()),
        })

    @property
    def resolution_paths(self):
        return self.entries.keys() | self.size_limits.keys() if self.size_limits else self.entries.keys()


class BlobCache:
    """One batch worth of committed text. Every hit still consumes its capture budget."""

    def __init__(self):
        self.files = OrderedDict()
        self.size_bytes = self.hits = 0

    def available(self, index):
        return {path: text for (root, commit, path, entry), text in self.files.items()
                if root == index.repo and commit == index.commit and index.entries.get(path) == entry}

    def keep(self, index, path, text):
        entry = index.entries[path]
        key = index.repo, index.commit, path, entry
        if self.files.pop(key, None) is not None:
            self.size_bytes -= entry.size
        if text is not None:
            self.files[key] = text
            self.size_bytes += entry.size
        while self.size_bytes > MAX_TOTAL_BYTES or len(self.files) > MAX_FILES:
            old, _ = self.files.popitem(last=False)
            self.size_bytes -= old[-1].size


_QUESTION_BLOBS = ContextVar("anaconda_question_blobs", default=None)


@contextmanager
def reuse_question_blobs():
    """Release the temporary source texts even on interruption or in a copied context."""
    cache = BlobCache()
    token = _QUESTION_BLOBS.set(lambda: cache)
    try:
        yield
    finally:
        _QUESTION_BLOBS.reset(token)
        cache = None


_MAX_PATH_BYTES = 4096


def _scope(value: str) -> str:
    if not isinstance(value, str) or not value or "\x00" in value or "\\" in value:
        raise ValueError("scope must be a relative POSIX path")
    if value.startswith("/") or ntpath.splitdrive(value)[0]:
        raise ValueError("scope must be a relative POSIX path")
    parts = value.split("/")
    if ".." in parts:
        raise ValueError("scope may not traverse parents")
    normalized = "/".join(part for part in parts if part not in ("", ".")) or "."
    try:
        if len(normalized.encode("utf-8")) > _MAX_PATH_BYTES:
            raise ValueError("scope is too long")
    except UnicodeEncodeError:
        raise ValueError("scope must be UTF-8") from None
    return normalized


def _environment() -> dict[str, str]:
    # Git reads local objects. Only the platform environment it needs is forwarded.
    names = ("PATH", "PATHEXT", "SystemRoot", "SystemDrive", "windir", "COMSPEC", "TEMP", "TMP", "TMPDIR",
             "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA", "ProgramFiles",
             "ProgramFiles(x86)", "ProgramW6432", "LANG", "LC_ALL", "LC_CTYPE", "TZ")
    env = {name: value for name in names if (value := os.environ.get(name)) is not None}
    env.update({
        "GIT_ALLOW_PROTOCOL": "",
        # Older Git ignores GIT_CONFIG_GLOBAL and the numbered command options.
        # Keep the legacy option string static. No paths from the repository or user go into it.
        "HOME": os.devnull,
        "XDG_CONFIG_HOME": os.devnull,
        "GIT_CONFIG_PARAMETERS": f"'core.fsmonitor=false' 'core.hooksPath={os.devnull}' 'maintenance.auto=false'",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_COUNT": "3",
        "GIT_CONFIG_KEY_0": "core.fsmonitor",
        "GIT_CONFIG_VALUE_0": "false",
        "GIT_CONFIG_KEY_1": "core.hooksPath",
        "GIT_CONFIG_VALUE_1": os.devnull,
        "GIT_CONFIG_KEY_2": "maintenance.auto",
        "GIT_CONFIG_VALUE_2": "false",
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_PAGER": "cat",
        "GIT_TERMINAL_PROMPT": "0",
    })
    _trust(env, _trusted)
    return env


# The folders that the person told Git to trust (`safe.directory`), read only when Git refuses the owner of a repository.
_trusted: tuple[str, ...] = ()


def _trust(env: dict[str, str], folders: tuple[str, ...]) -> None:
    first = int(env["GIT_CONFIG_COUNT"])
    for number, folder in enumerate(folders, first):
        env[f"GIT_CONFIG_KEY_{number}"], env[f"GIT_CONFIG_VALUE_{number}"] = "safe.directory", folder
    env["GIT_CONFIG_COUNT"] = str(first + len(folders))


def _refused_owner(location: Path, env: dict[str, str], deadline: float) -> bool:
    """Whether Git refuses the repository because another user of the computer owns the folder.

    It happens on Windows to a folder made by an administrator or on a removable disk. Git tells the person to add the folder
    to `safe.directory` in the settings of the user, which the commands here ignore together with everything else there.
    """
    global _trusted
    git = [_git_executable(location), "--no-pager"]

    def output(args, settings, **options):
        return subprocess.run([*git, *args], stdin=subprocess.DEVNULL, env={**settings, "LC_ALL": "C", "LANGUAGE": "C"}, timeout=_remaining(deadline),
                              check=False, **options)

    try:
        answer = output(["-C", str(location), "rev-parse", "--show-toplevel"], env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        if b"dubious ownership" not in answer.stderr:
            return False
        own = {name: value for name, value in env.items() if name not in {"GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM"}}
        for name in ("HOME", "XDG_CONFIG_HOME"):
            if own.get(name) == os.devnull:
                del own[name]
                if name in os.environ:
                    own[name] = os.environ[name]
        listed = b""
        for level in ("--system", "--global"):
            listed += output(["config", level, "--includes", "-z", "--get-all", "safe.directory"], own, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout
        _trusted = tuple(folder.decode("utf-8") for folder in listed.split(b"\0")[:-1])[-200:]
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return False
    _trust(env, _trusted)
    return True


def _git_executable(repo: Path | str | None = None) -> str:
    """Select native Git from an absolute PATH entry, never the current directory."""
    if (cache := git_cache.current()) is None:
        return _find_git(repo)
    key = str(repo), os.environ.get("PATH"), os.getcwd()
    if (known := cache.programs.get(key)) is None or not os.path.isfile(known):
        known = cache.programs[key] = _find_git(repo)
    return known


def _find_git(repo: Path | str | None) -> str:
    name = "git.exe" if os.name == "nt" else "git"
    options = {}
    if repo is not None:
        location = Path(abspath(repo))
        roots = (location, location.resolve())
        options["excluded_roots"] = tuple(
            next((root for root in (item, *item.parents) if (root / ".git").exists()), item)
            for item in roots
        )
    if path := select_executable(name, native_windows=os.name == "nt", **options):
        return path
    raise ValueError("Git executable not found in absolute PATH entries")


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ValueError("Git operation timed out")
    return remaining


# Even a literal pathspec can be recomposed by Git on macOS before it
# reaches the command. Equivalent Unicode spellings can be different blobs.
_RAW_PATHS = ("-c", "core.precomposeunicode=false")


def _run(repo: Path, args: list[str], env: dict[str, str], deadline: float, data: bytes | None = None) -> bytes:
    try:
        command = [_git_executable(repo), "--no-pager", "-C", str(repo)]
        if args and args[0] == "--literal-pathspecs":
            command.extend(_RAW_PATHS)
        if data is not None and (result := git_batch.read(command, args, data, env, deadline)) is not None:
            return result
        result = subprocess.run(
            [*command, *args],
            input=data,
            stdin=subprocess.DEVNULL if data is None else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
            timeout=_remaining(deadline),
            check=True,
        )
    except subprocess.TimeoutExpired:
        raise ValueError("Git operation timed out") from None
    except OSError:
        raise git_batch.ReadInterrupted("Git command failed") from None
    except subprocess.SubprocessError:
        raise ValueError("Git command failed") from None
    return result.stdout


def _tree_records(repo: Path, commit: str, scope: str, env: dict[str, str], deadline: float, *, exact: bool = False):
    cache, key = git_cache.current(), (str(repo), commit, scope, exact)
    if cache is not None and (known := cache.tree(key)) is not None:
        yield from known
        return
    if cache is not None:
        records = []
        for record in _read_tree(repo, commit, scope, env, deadline, exact):
            records.append(record)
            yield record
        cache.keep_tree(key, records)  # only a complete listing gets here
        return
    yield from _read_tree(repo, commit, scope, env, deadline, exact)


def _read_tree(repo: Path, commit: str, scope: str, env: dict[str, str], deadline: float, exact: bool):
    traversal = [] if exact else ["-r", "-t"]
    command = [_git_executable(repo), "--no-pager", *_RAW_PATHS, "--literal-pathspecs", "-C", str(repo),
               "ls-tree", *traversal, "-z", "--full-tree", commit]
    if scope != ".":
        command.extend(["--", scope])
    try:
        process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
        )
    except OSError:
        raise ValueError("Git tree command failed") from None

    queue: Queue[bytes | None] = Queue(maxsize=2)
    stop = Event()
    read_failed = Event()

    def read_output() -> None:
        try:
            while not stop.is_set():
                chunk = os.read(process.stdout.fileno(), 64 * 1024)
                if not chunk:
                    break
                while not stop.is_set():
                    try:
                        queue.put(chunk, timeout=0.1)
                        break
                    except Full:
                        pass
        except OSError:
            read_failed.set()
        finally:
            while not stop.is_set():
                try:
                    queue.put(None, timeout=0.1)
                    break
                except Full:
                    pass

    reader = Thread(target=read_output, daemon=True)
    reader.start()
    pending = b""
    total = 0
    count = 0
    try:
        while True:
            try:
                chunk = queue.get(timeout=_remaining(deadline))
            except Empty:
                raise ValueError("Git operation timed out") from None
            if chunk is None:
                if read_failed.is_set():
                    raise ValueError("Git tree could not be read")
                break
            total += len(chunk)
            if total > MAX_TREE_BYTES:
                raise ValueError("Git tree exceeds byte limit")
            records = (pending + chunk).split(b"\x00")
            pending = records.pop()
            for record in records:
                count += 1
                if count > MAX_TREE_ENTRIES:
                    raise ValueError("Git tree exceeds entry limit")
                yield record
        if pending or process.wait(timeout=_remaining(deadline)) != 0:
            raise ValueError("Git tree could not be read")
    except subprocess.TimeoutExpired:
        raise ValueError("Git operation timed out") from None
    finally:
        stop.set()
        if process.poll() is None:
            process.kill()
        process.wait()
        reader.join()
        process.stdout.close()


def tree_paths(root: Path, commit: str, *, include_directories: bool = False) -> Generator[str, None, None]:
    """Stream literal, unfiltered Git names for local patch checks. Never return a truncated listing."""
    if not _OBJECT_ID.fullmatch(commit.encode("utf-8")):
        raise ValueError("Identificador do commit base inválido.")
    with closing(_tree_records(root, commit, ".", _environment(), time.monotonic() + TIMEOUT_SECONDS)) as records:
        for record in records:
            try:
                header, path = record.split(b"\t", 1)
                _, kind, oid = header.split(b" ")
                if not path or not _OBJECT_ID.fullmatch(oid):
                    raise ValueError
                name = path.decode("utf-8")
            except ValueError:
                raise ValueError("Não foi possível conferir os caminhos no commit base.") from None
            if include_directories or kind != b"tree":
                yield name


def _secret(parts: list[str]) -> bool:
    return any(map(_secret_part, parts))


def _secret_part(part: str) -> bool:
    """Match a protected name before any extension without caching private path components."""
    name = part.casefold()
    return name in _SECRET_NAMES or name.endswith(_SECRET_SUFFIXES) or name.startswith(_SECRET_PREFIXES)


def secret_name(path: str) -> bool:
    """Whether a file with this path stays out because a part of it names a credential."""
    return _secret(path.split("/"))


def is_document_path(path: str) -> bool:
    """Recognize safe, explicitly named documentation paths without inspecting files."""
    if not isinstance(path, str):
        return False
    try:
        if _scope(path) != path:
            return False
    except (ValueError, UnicodeError):
        return False
    parts = path.split("/")
    if path != "README.md" and not (len(parts) > 1 and parts[0] == "docs" and parts[-1].endswith(".md")):
        return False
    if (any(part.startswith(".") or part.endswith((".", " ")) for part in parts)
            or any(char in '<>:"|?*' or unicodedata.category(char) in {"Cc", "Cf", "Cs"} for char in path)
            or any(re.fullmatch(r"(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", part) for part in parts)
            or _secret(parts)):
        return False
    return True


def _config_path(path: str, parts: list[str], scope: str) -> bool:
    """Allow an explicitly named config, or immediate workflow YAML in its named directory."""
    extension = Path(parts[-1]).suffix.casefold()
    if extension not in CONFIG_EXTENSIONS or parts[-1].startswith("."):
        return False
    labels = set(re.split(r"[^a-z0-9]+", Path(parts[-1]).stem.casefold()))
    if labels & _SECRET_LABELS:
        return False
    if parts[:2] == [".github", "workflows"]:
        return len(parts) == 3 and extension in {".yaml", ".yml"} and scope in {path, ".github/workflows"}
    return scope == path and all(not part.startswith(".") for part in parts)


def _cited_data_path(path: str, parts: list[str], scope: str) -> bool:
    """A data file a conversation question cited by path: the scope is that file, never hidden or secret-labelled."""
    name = parts[-1]
    if scope != path or any(part.startswith(".") for part in parts):
        return False
    if Path(name).suffix.casefold() not in CITED_DATA_EXTENSIONS and name != "go.mod":
        return False
    labels = set(re.split(r"[^a-z0-9]+", Path(name).stem.casefold()))
    return not labels & _SECRET_LABELS


def exclusion(path: str, mode: bytes, permits: Callable[[str], bool] | None, *, config: bool = False) -> str:
    """Why a file of a commit stays out of every reading, or "" when its content may be read."""
    parts = path.split("/")
    if (any(part in ("", ".", "..") for part in parts) or "\\" in path or ntpath.splitdrive(path)[0]
            or len(path.encode("utf-8")) > _MAX_PATH_BYTES):  # One file that _scope refuses must not stop the review.
        return "invalid_path"
    if permits is not None and not permits(path):
        return "policy"
    if not config and any(part.startswith(".") for part in parts):
        return "hidden"
    if _secret(parts):
        return SECRET_NAME_SKIP
    if mode in _OTHER_MODES:
        return _OTHER_MODES[mode]
    if mode not in (b"100644", b"100755"):
        return "other"
    return "" if config or language_for(parts[-1]) is not None else "extension"


def _candidates(repo: Path, commit: str, scope: str, env: dict[str, str], deadline: float,
                missing_ok: bool, permits: Callable[[str], bool] | None, include_config: bool,
                cited_data: bool = False, explicit_document: bool = False):
    scope_bytes = scope.encode("utf-8")
    found = scope == "."
    skipped: Counter[str] = Counter()
    candidates: list[tuple[str, bytes]] = []
    records = (_tree_records(repo, commit, scope, env, deadline, exact=True) if explicit_document
               else _tree_records(repo, commit, scope, env, deadline))
    with closing(records) as records:
        for record in records:
            try:
                header, raw_path = record.split(b"\t", 1)
                mode, kind, oid = header.split(b" ")
            except ValueError:
                raise ValueError("invalid Git tree") from None
            if not _OBJECT_ID.fullmatch(oid):
                raise ValueError("invalid Git tree object")
            if scope != "." and raw_path != scope_bytes and not raw_path.startswith(scope_bytes + b"/"):
                continue
            if raw_path == scope_bytes:
                found = True
            if mode == b"040000" and kind == b"tree":
                continue
            try:
                path = raw_path.decode("utf-8")
            except UnicodeDecodeError:
                skipped["path_encoding"] += 1
                continue
            parts = path.split("/")
            config = (include_config and _config_path(path, parts, scope)
                      or cited_data and _cited_data_path(path, parts, scope))
            reason = exclusion(path, mode, permits, config=config)
            if reason == "extension" and explicit_document and path == scope:
                reason = ""  # The request names this document. Every other rule still holds.
            if reason:
                skipped[reason] += 1
            elif kind != b"blob":
                skipped["submodule" if kind == b"commit" else "other"] += 1
            else:
                candidates.append((path, oid))
    if not found:
        if missing_ok:
            return [], Counter({"scope_absent": 1})
        raise ValueError("A pasta ou arquivo do escopo não existe no último commit (HEAD).")
    return candidates, skipped


def _exact_scope(scope: str, exact_python: bool, exact_java: bool) -> str | None:
    suffix = Path(scope).suffix.casefold()
    if (exact_python and suffix == ".py") or (exact_java and suffix == ".java"):
        return scope
    return None


def _file_limit(path: str, exact_path: str | None) -> int:
    if path == exact_path:
        return {".py": MAX_EXACT_PYTHON_BYTES, ".java": MAX_EXACT_JAVA_BYTES}.get(
            Path(path).suffix.casefold(), MAX_FILE_BYTES)
    return MAX_FILE_BYTES


def _metadata(repo: Path, candidates: list[tuple[str, bytes]], skipped: Counter[str],
              env: dict[str, str], deadline: float, exact_path: str | None = None,
              ) -> tuple[dict[str, Entry], dict[str, int], dict[str, Entry]]:
    if not candidates:
        return {}, {}, {}
    entries, size_limits, oversized = {}, {}, {}
    for (path, oid), size in zip(candidates, _sizes(repo, [oid for _, oid in candidates], env, deadline)):
        limit = _file_limit(path, exact_path)
        if size > limit:
            skipped["file_size"] += 1
            size_limits[path] = limit
            oversized[path] = Entry(oid.decode("ascii"), size)
        else:
            entries[path] = Entry(oid.decode("ascii"), size)
    return entries, size_limits, oversized


def _sizes(repo: Path, oids: list[bytes], env: dict[str, str], deadline: float) -> list[int]:
    cache = git_cache.current()
    missing = list(dict.fromkeys(oid for oid in oids if oid not in cache.sizes)) if cache is not None else oids
    found = []
    if missing:
        request = b"".join(oid + b"\n" for oid in missing)
        response = _run(repo, ["cat-file", git_batch.CHECK], env, deadline, request)
        lines = response.split(b"\n")
        if lines.pop() or len(lines) != len(missing):
            raise ValueError("Git objects could not be inspected")
        for oid, line in zip(missing, lines):
            # cat-file returns success even when a partial clone lacks a requested object.
            if line == oid + b" missing":
                raise ValueError("Git command failed")
            fields = line.split(b" ")
            if len(fields) != 3 or fields[0] != oid or fields[1] != b"blob" or not fields[2].isdigit() or len(fields[2]) > 20:
                raise ValueError("invalid Git blob metadata")
            found.append(int(fields[2]))
    if cache is None:
        return found
    fresh = dict(zip(missing, found))
    sizes = [fresh[oid] if oid in fresh else cache.sizes[oid] for oid in oids]
    cache.keep_sizes(fresh)
    return sizes


def _blobs(repo: Path, rows: list[tuple[str, bytes, int]], env: dict[str, str],
           deadline: float) -> Generator[tuple[str, bytes], None, None]:
    """Yield the exact bytes of the requested blobs, in order."""
    if (cache := git_cache.current()) is None:
        yield from _read_blobs(repo, rows, env, deadline)
        return
    # Hold the ones of this request, because the cache may have no room for them.
    held = {oid: cache.texts[oid] for _, oid, _ in rows if oid in cache.texts}
    missing = list({oid: (path, oid, size) for path, oid, size in rows if oid not in held}.values())
    if missing:
        for (_, oid, _), (_, contents) in zip(missing, _read_blobs(repo, missing, env, deadline)):
            held[oid] = contents
            cache.keep_text(oid, contents)
    for path, oid, size in rows:
        if len(held[oid]) != size:
            raise ValueError("invalid Git blob response")
        yield path, held[oid]


def _read_blobs(repo: Path, rows: list[tuple[str, bytes, int]], env: dict[str, str],
                deadline: float) -> Generator[tuple[str, bytes], None, None]:
    request = b"".join(oid + b"\n" for _, oid, _ in rows)
    response = _run(repo, ["cat-file", "--batch"], env, deadline, request)
    # A caller may stop after the first match. Validate the entire bounded batch before releasing any bytes.
    checked = []
    offset = 0
    for path, oid, size in rows:
        end = response.find(b"\n", offset)
        if end >= 0 and response[offset:end] == oid + b" missing":
            raise ValueError("Git command failed")
        if end < 0 or response[offset:end] != oid + b" blob " + str(size).encode("ascii"):
            raise ValueError("invalid Git blob response")
        offset = end + 1
        contents = response[offset:offset + size]
        offset += size
        if len(contents) != size or response[offset:offset + 1] != b"\n":
            raise ValueError("invalid Git blob response")
        if git_batch.blob_id(contents, oid).encode("ascii") != oid:
            raise ValueError("invalid Git blob response")
        offset += 1
        checked.append((path, contents))
    if offset != len(response):
        raise ValueError("invalid Git blob response")
    yield from checked


def text_of(contents: bytes) -> tuple[str | None, str]:
    """(text, "") of a source blob, or (None, reason) for binary data and other encodings."""
    if len(contents.translate(None, _CONTROL_BYTES)) != len(contents):
        return None, "binary"
    try:
        return contents.decode("utf-8"), ""
    except UnicodeDecodeError:
        return None, "encoding"


def scan(index: Inventory, entries: dict[str, Entry], deadline: float) -> Generator[tuple[str, bytes], None, None]:
    """Yield inventoried blobs in memory-bounded chunks, for a local lookup.

    The capture limits decide which whole files a prompt may carry. A file above them can supply only an excerpt.
    """
    yield from blobs(index.repo, entries, deadline)


def blobs(repo: Path, entries: dict[str, Entry], deadline: float) -> Generator[tuple[str, bytes], None, None]:
    env = _environment()
    rows, used = [], 0
    for path, entry in entries.items():
        if rows and used + entry.size > _SCAN_CHUNK_BYTES:
            yield from _blobs(repo, rows, env, deadline)
            rows, used = [], 0
        rows.append((path, entry.oid.encode("ascii"), entry.size))
        used += entry.size
    if rows:
        yield from _blobs(repo, rows, env, deadline)


def project_files(index: Inventory, names: frozenset[str], permits: Callable[[str], bool], *,
                  most: int = 200) -> tuple[set[str], dict[str, str]]:
    """(every path of the commit, the texts of the files with these names, such as `go.mod`), for local use only.

    The texts follow every rule of the sources but the extension. At most `most` are read, the ones nearest the root first.
    """
    env, deadline, found, paths = _environment(), time.monotonic() + TIMEOUT_SECONDS, [], set()
    with closing(_tree_records(index.repo, index.commit, ".", env, deadline)) as records:
        for record in records:
            header, _, raw_path = record.partition(b"\t")
            mode, kind, oid = header.split(b" ")
            try:
                path = raw_path.decode("utf-8")
            except UnicodeDecodeError:
                continue
            if kind != b"blob":
                continue
            paths.add(path)
            if path.rpartition("/")[2] in names and exclusion(path, mode, permits) in {"", "extension"}:
                found.append((path, oid))
    found = sorted(found, key=lambda item: (item[0].count("/"), item[0]))[:most]
    entries, _, _ = _metadata(index.repo, found, Counter(), env, deadline)
    texts = {path: text_of(contents)[0] for path, contents in blobs(index.repo, entries, deadline)}
    return paths, {path: text for path, text in texts.items() if text is not None}


def large_files(index: Inventory) -> dict[str, Entry]:
    """The files above the capture limit from which a part can go."""
    return {path: entry for path, entry in index.oversized.items() if path in index.size_limits and entry.size <= MAX_EXCERPT_FILE_BYTES}


def explicit_source(index: Inventory) -> Entry | None:
    """A single named, authorized source. Batches retain their own metadata and capture limits."""
    path = index.scope
    if index.source_batch is not None or not language_for(path):
        return None
    if path in index.entries:
        return index.entries[path]
    if path in index.size_limits and (entry := index.oversized.get(path)) and entry.size <= MAX_EXCERPT_FILE_BYTES:
        return entry
    return None


def read_explicit(index: Inventory, *, budget: int | None = None) -> Snapshot:
    """Read one named file locally, never as a whole-file submission. The callers apply privacy before use."""
    path = index.scope
    entry = explicit_source(index)
    if entry is None:
        return read_inventory(index, [])
    skipped = Counter(index.skipped)
    if path not in index.entries:
        skipped.subtract({"file_size": 1})
    if budget is not None and entry.size > budget:
        skipped["review_budget"] += 1
        return Snapshot(index.repo, index.commit, path, {}, dict(+skipped))
    if path in index.entries:
        return read_inventory(index, [path])
    text, reason = oversized_text(index, path, MAX_EXCERPT_FILE_BYTES)
    if text is None:
        skipped[reason] += 1
    return Snapshot(index.repo, index.commit, path, {path: text} if text is not None else {}, dict(+skipped))


def oversized_text(index: Inventory, path: str, limit: int) -> tuple[str | None, str]:
    """(text, "") of a file above the capture limit and up to `limit` bytes, for local use, or (None, reason)."""
    entry = index.oversized.get(path)
    if entry is None or path not in index.size_limits or entry.size > limit:
        return None, "file_size"
    (_, contents), = scan(index, {path: entry}, time.monotonic() + TIMEOUT_SECONDS)
    return text_of(contents)


def _read_files(repo: Path, candidates: list[tuple[str, Entry]], skipped: Counter[str],
                env: dict[str, str], deadline: float, exact_path: str | None = None, *, known=None) -> dict[str, str]:
    selected: list[tuple[str, bytes, int]] = []
    total = 0
    for path, entry in candidates:
        size = entry.size
        if size > _file_limit(path, exact_path):
            skipped["file_size"] += 1
        elif len(selected) >= MAX_FILES:
            skipped["file_limit"] += 1
        elif total + size > MAX_TOTAL_BYTES:
            skipped["total_size"] += 1
        else:
            selected.append((path, entry.oid.encode("ascii"), size))
            total += size
    files = {p: known[p] for p, _, _ in selected if known and p in known}
    missing = [row for row in selected if row[0] not in files]
    if not missing:
        return files
    for path, contents in _blobs(repo, missing, env, deadline):
        text, reason = text_of(contents)
        if text is None:
            skipped[reason] += 1
        else:
            files[path] = text
    return {p: files[p] for p, _, _ in selected if p in files}


def _repository_location(repo: Path) -> Path:
    try:
        location = Path(repo).resolve(strict=True)
    except (OSError, TypeError, RuntimeError):
        raise ValueError("invalid repository path") from None
    if not location.is_dir():
        raise ValueError("invalid repository path")
    return location


def _repository(repo: Path, env: dict[str, str], deadline: float) -> tuple[Path, Path]:
    location = _repository_location(repo)
    return location, _repository_at_location(location, env, deadline)


def _remembered(location: Path):
    """(what the session knows about this folder, a function that keeps what Git answers now)."""
    if (cache := git_cache.current()) is None:
        return {}, lambda **found: None
    if known := cache.head(location):
        return known, partial(cache.keep_head, location, git_cache.head_state(location))
    return {}, partial(cache.keep_head, location, git_cache.head_state(location))


def _repository_at_location(location: Path, env: dict[str, str], deadline: float) -> Path:
    known, keep = _remembered(location)
    if "root" in known:
        return known["root"]
    root = _asked_root(location, env, deadline)
    keep(root=root)
    return root


def _asked_root(location: Path, env: dict[str, str], deadline: float) -> Path:
    try:
        root_bytes = _run(location, ["rev-parse", "--show-toplevel"], env, deadline)
    except ValueError:
        if not _refused_owner(location, env, deadline):
            raise
        try:
            root_bytes = _run(location, ["rev-parse", "--show-toplevel"], env, deadline)
        except ValueError:
            raise ValueError("O Git recusa este repositório porque a pasta pertence a outro usuário do computador. "
                             f'Se você confia nela, rode git config --global --add safe.directory "{location.as_posix()}" e tente de novo.') from None
    try:
        root = Path(root_bytes.decode("utf-8").rstrip("\n")).resolve(strict=True)
    except (OSError, UnicodeError, RuntimeError):
        raise ValueError("invalid repository root") from None
    if not location.is_relative_to(root):
        raise ValueError("O escopo ultrapassa o diretório indicado em --repo. Informe a raiz Git e o escopo autorizado.")
    return root


def repository_root(repo: Path) -> Path:
    """Resolve and validate the Git root without inventorying its files."""
    _, root = _repository(repo, _environment(), time.monotonic() + TIMEOUT_SECONDS)
    return root


def _head(root: Path, env: dict[str, str], deadline: float) -> str:
    known, keep = _remembered(Path(root))
    if "commit" in known:
        return known["commit"]
    commit_bytes = _run(root, ["rev-parse", "--verify", "HEAD^{commit}"], env, deadline).strip()
    if not _OBJECT_ID.fullmatch(commit_bytes):
        raise ValueError("invalid HEAD commit")
    commit = commit_bytes.decode("ascii")
    keep(commit=commit)
    return commit


def _probe_root_commit(location: Path, env: dict[str, str], deadline: float) -> tuple[Path, str] | None:
    marker = location / ".git"
    known, keep = _remembered(location)
    if known.get("root") == location and "commit" in known:
        return location, known["commit"]
    try:
        if marker.is_dir() or marker.is_file():
            raw = _run(location, ["rev-parse", "--show-toplevel", "--verify", "HEAD^{commit}"], env, deadline)
            root_bytes, _, oid = raw[:-1].rpartition(b"\n")
            if raw.endswith(b"\n") and root_bytes and _OBJECT_ID.fullmatch(oid):
                root = Path(root_bytes.decode("utf-8").rstrip("\n"))
                # core.worktree can report a root whose own Git directory has a different HEAD.
                if root.is_absolute() and str(root.resolve(strict=True)) == str(location):
                    keep(root=location, commit=oid.decode("ascii"))
                    return location, oid.decode("ascii")
    except (OSError, RuntimeError, ValueError):
        pass
    return None


def repository_revision(repo: Path) -> tuple[Path, str]:
    """Resolve the current Git root and commit without opening any blobs."""
    env, deadline = _environment(), time.monotonic() + TIMEOUT_SECONDS
    location = _repository_location(repo)
    if revision := _probe_root_commit(location, env, deadline):
        return revision
    _, root = _repository(location, env, deadline)
    return root, _head(root, env, deadline)


def repository_state(path: Path) -> str | None:
    """"repo", "empty" (no commit yet), "none" (not a Git folder) or None (Git itself failed): read only."""
    return repository_context(path)[1]


def incomplete_kind(path: Path, state: str | None) -> str | None:
    """"partial" for a clone that left files on the server, which are never fetched here, and "bare" for one without a working folder."""
    folder = Path(path)
    try:
        if state == "none":
            return "bare" if (folder / "HEAD").is_file() and (folder / "objects").is_dir() and (folder / "refs").is_dir() else None
        top = next((parent for parent in (folder.resolve(), *folder.resolve().parents) if (parent / ".git").is_dir()), None)
        if top is None:
            return None
        with (top / ".git" / "config").open("rb") as config:
            return "partial" if re.search(rb"(?im)^[ \t]{0,20}promisor[ \t]{0,20}=[ \t]{0,20}true", config.read(65536)) else None
    except OSError:
        return None


def repository_context(path: Path) -> tuple[Path | None, str | None]:
    """Find the Git root and its state in one probe, including an empty repository."""
    try:
        root = repository_root(Path(path))
    except ValueError as exc:
        return None, "none" if str(exc) == "Git command failed" else None
    try:
        _head(root, _environment(), time.monotonic() + TIMEOUT_SECONDS)
    except ValueError as exc:
        return root, "empty" if str(exc) == "Git command failed" else None
    return root, "repo"


class NoCommits(ValueError):
    """The repository exists but HEAD has no commit yet."""


def head_kind(root: Path, scope: str) -> str | None:
    """Git object type of ``scope`` in HEAD ("tree", "blob", ...), None when absent; NoCommits without HEAD."""
    env, deadline = _environment(), time.monotonic() + TIMEOUT_SECONDS
    try:
        commit = _head(root, env, deadline)
    except ValueError:
        raise NoCommits("O repositório ainda não tem commits; faça um commit antes de escolher a pasta.") from None
    if scope == ".":
        return "tree"
    cache = git_cache.current()
    records = cache.tree((str(root), commit, ".", False)) if cache is not None else None
    try:
        # The tree records the type even when a submodule's commit is absent from this checkout.
        if records is None:
            records = tuple(_tree_records(root, commit, scope, env, deadline, exact=True))
        name = scope.encode("utf-8", "surrogateescape")
        return next((record.split(b" ", 2)[1].decode("ascii") for record in records
                     if record.partition(b"\t")[2] == name), None)
    except (ValueError, UnicodeDecodeError):
        return None


def _inventory(repo: Path, scope: str, missing_ok: bool, permits: Callable[[str], bool] | None,
               env: dict[str, str], deadline: float, include_config: bool = False,
               exact_python: bool = False, exact_java: bool = False, cited_data: bool = False,
               explicit_document: bool = False) -> Inventory:
    from .path_spelling import directory_scope, within_directory

    normalized = _scope(scope)
    if permits is not None and not callable(permits):
        raise TypeError("permits must be callable")
    location = _repository_location(repo)
    direct = _probe_root_commit(location, env, deadline)
    if direct is None:
        root = _repository_at_location(location, env, deadline)
    else:
        root, commit = direct
    if not within_directory(normalized, directory_scope(root, location)):
        raise ValueError("O escopo ultrapassa o diretório indicado em --repo. Informe a raiz Git e o escopo autorizado.")
    if direct is None:
        commit = _head(root, env, deadline)
    candidates, skipped = _candidates(root, commit, normalized, env, deadline, missing_ok, permits, include_config,
                                      cited_data, explicit_document)
    exact = _exact_scope(normalized, exact_python, exact_java)
    entries, size_limits, oversized = _metadata(root, candidates, skipped, env, deadline, exact)
    return Inventory(root, commit, normalized, entries, dict(skipped), size_limits, oversized)


def inventory(repo: Path, scope: str, *, missing_ok: bool = False,
              permits: Callable[[str], bool] | None = None, include_config: bool = False,
              exact_python: bool = False, exact_java: bool = False, cited_data: bool = False) -> Inventory:
    """Index eligible HEAD blobs by object ID and size without reading contents.

    `cited_data` (conversations only) admits the scope itself when it is a data file the question cited by path;
    hidden paths, secret names and labels stay excluded.
    """
    return _inventory(repo, scope, missing_ok, permits, _environment(), time.monotonic() + TIMEOUT_SECONDS,
                      include_config, exact_python, exact_java, cited_data)


def inventory_document(repo: Path, path: str, *, permits: Callable[[str], bool] | None = None) -> Inventory:
    """Index one explicit documentation path at HEAD, retaining all normal filters and budgets."""
    if not is_document_path(path):
        raise ValueError("Invalid or protected documentation path.")
    return _inventory(repo, path, True, permits, _environment(), time.monotonic() + TIMEOUT_SECONDS,
                      explicit_document=True)


def _read_inventory(index: Inventory, paths: list[str], env: dict[str, str], deadline: float,
                    exact_python: bool = False, exact_java: bool = False, *, cache=None) -> Snapshot:
    if not isinstance(paths, list) or any(not isinstance(path, str) for path in paths):
        raise ValueError("paths must be a list of inventory paths")
    if len(paths) != len(set(paths)):
        raise ValueError("duplicate inventory path")
    if any(path not in index.entries for path in paths):
        raise ValueError("unknown inventory path")
    skipped = Counter(index.skipped)
    exact_path = _exact_scope(index.scope, exact_python, exact_java) if paths == [index.scope] else None
    known = cache.available(index) if cache is not None else None
    files = _read_files(index.repo, [(path, index.entries[path]) for path in paths], skipped, env, deadline,
                        exact_path, known=known)
    if known:
        cache.hits += len(known.keys() & files.keys())
    return Snapshot(index.repo, index.commit, index.scope, files, dict(skipped))


def read_inventory(index: Inventory, paths: list[str], *, exact_python: bool = False,
                   exact_java: bool = False, cache: BlobCache | None = None, deadline: float | None = None) -> Snapshot:
    """Read requested blobs within the capture limits and the caller's remaining time, if bounded."""
    current = _QUESTION_BLOBS.get()
    transient = current() if current and cache is None else None
    limit = time.monotonic() + TIMEOUT_SECONDS
    if deadline is not None:
        limit = min(deadline, limit)
        _remaining(limit)
    result = _read_inventory(index, paths, _environment(), limit, exact_python, exact_java, cache=transient or cache)
    # A session cache retains only texts that passed the caller's privacy check.
    if transient is not None:
        for path, text in result.files.items():
            transient.keep(index, path, text)
    return result


def capture(repo: Path, scope: str, *, missing_ok: bool = False, include_config: bool = False) -> Snapshot:
    """Read eligible source blobs from HEAD without inspecting worktree files.

    Scope is a literal POSIX path relative to the repository root. Its tree is
    inventoried before filtering, and an excessive or unreadable tree
    rejects the capture. Skip counts apply to leaf entries, with the first
    applicable filter winning. File and byte budgets are reserved before blob
    contents are examined, so binary or non-UTF-8 blobs also consume budget.
    """
    deadline = time.monotonic() + TIMEOUT_SECONDS
    env = _environment()
    index = _inventory(repo, scope, missing_ok, None, env, deadline, include_config)
    return _read_inventory(index, list(index.entries), env, deadline)
