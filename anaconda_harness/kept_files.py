"""Keep the files of the project as they are while a patch is written, so that a failure or Ctrl+C never leaves half of it."""
from __future__ import annotations

from contextlib import ExitStack, nullcontext, suppress
import hashlib
import os
from os import chmod, fstat
from pathlib import Path
import stat
import time
from typing import BinaryIO, NamedTuple

from .contained_files import regular_file

_LATE_WRITE = 0.3
_TRIES = 5  # on Windows an antivirus or an editor can hold a file for a moment


class Postimage(NamedTuple):
    contents: bytes
    mode: int


def postimage(path: Path, limit: int = -1) -> Postimage | None:
    """Read the contents and permissions from the same file. Absence is different from an empty file."""
    try:
        with regular_file(path, single_link=True) as stream:
            return Postimage(stream.read(limit), fstat(stream.fileno()).st_mode)
    except FileNotFoundError:
        return None


def crlf_paths(entries: str) -> list[str]:
    """Identify CRLF checkouts whose index blobs use LF from git ls-files --eol -z."""
    paths = []
    for entry in entries.split("\0"):
        attributes, _, path = entry.partition("\t")
        if attributes.split()[:2] == ["i/lf", "w/crlf"]:
            paths.append(path)
    return paths


def git_image(path: Path) -> tuple[bytes | None, int]:
    """Git can convert line endings and records only the owner execute bit."""
    image = postimage(path)
    return (image.contents.replace(b"\r\n", b"\n"), image.mode & stat.S_IXUSR) if image else (None, 0)


class _File(NamedTuple):
    contents: bytes
    mode: int
    observed: tuple[tuple | None, bytes | None] | None = None
    stream: BinaryIO | None = None


def fingerprint(image: Postimage | _File) -> str:
    """Bind the original file type and permissions to its exact bytes, including BOM and line endings."""
    digest = hashlib.sha256(image.mode.to_bytes(4))
    digest.update(image.contents)
    return digest.hexdigest()


def _keep(path: Path) -> _File:
    image = postimage(path)
    if image is None:
        raise FileNotFoundError(path)
    return _File(*image)


class Kept:
    def __init__(self, root: Path, changed: list[str], new: list[str]):
        self.files = {root / path: _keep(root / path) for path in changed}
        self.new = [root / path for path in new]
        folders = {folder for path in self.new for folder in path.parents if folder != root and folder.is_relative_to(root) and not folder.exists()}
        self.folders = sorted(folders, key=lambda folder: len(folder.parts), reverse=True)
        self.root = root

    def originals(self, names: list[str]) -> list[str | None]:
        """Keep the patch order. New and previously applied files have no original in this attempt."""
        return [fingerprint(before) if (before := self.files.get(self.root / name)) else None for name in names]

    def modes_changed(self) -> bool:
        return any((info := _stamp(path)) and info[-1] != before.mode for path, before in self.files.items())

    def preserve_modes(self, expected: dict[Path, Postimage | None], opened: ExitStack) -> None:
        """Git recreates modified files with the current umask. Keep the original permissions on our edits."""
        for path, before in self.files.items():
            if (image := expected.get(path)) is None or image.mode == before.mode:
                continue
            # Keep a checked handle so even a read-only file can be rolled back without relaxing its mode.
            stream = opened.enter_context(regular_file(path, single_link=True, update=True))
            if os.fstat(stream.fileno()).st_mode != image.mode or stream.read(len(image.contents) + 1) != image.contents:
                raise _Conflict
            _restore_mode(path, stream, before.mode)
            self.files[path] = before._replace(observed=(_stamp(path), image.contents), stream=stream)

    def interrupted_files(self, paths: list[str]) -> dict:
        """A later save during reconstruction is not a partial Git write, even if it is a prefix."""
        return {self.root / name: _stamp(self.root / name) for name in paths}

    def put_back(self, expected: dict[Path, Postimage | bytes | None] | None = None, partial=None) -> list[str]:
        """Leave each file as it was and return the paths where it was not possible. A second Ctrl+C does not stop it."""
        conflicts = set()
        for _ in range(_TRIES):
            with suppress(KeyboardInterrupt):
                failed = self._put_back(expected, partial, conflicts)
                if os.name == "nt":  # git.exe starts another program there, which can write for a moment after git.exe ended
                    time.sleep(_LATE_WRITE)
                    failed = self._put_back(expected, partial, conflicts)
                return failed
        return self._put_back(expected, partial, conflicts)

    def _put_back(self, expected, partial, conflicts) -> list[str]:
        def restore(path):
            before = self.files.get(path)
            if expected is not None:
                if path not in expected:
                    return  # Git never attempted this file.
                image = expected[path]
                target = image.contents if isinstance(image, Postimage) else image
                stamp = _stamp(path)
                try:
                    with regular_file(path, single_link=True) as stream:
                        current = stream.read(max(len(target or b""), len(before.contents) if before else 0) + 1)
                except FileNotFoundError:
                    current = None
                if (stamp is None) != (current is None) or stamp != _stamp(path):
                    raise _Conflict
                if current == (before.contents if before else None):
                    return
                if before and before.observed:
                    if before.observed[0] != stamp:
                        raise _Conflict
                elif isinstance(image, Postimage) and stamp and stamp[-1] != image.mode:
                    raise _Conflict
                if partial and path in partial and partial[path] != stamp:
                    raise _Conflict
                if current != target and not (partial and path in partial and target and current and target.startswith(current)):
                    raise _Conflict
                if before is not None:
                    before = before._replace(observed=(stamp, current))
            if before is None:
                path.unlink(missing_ok=True)
            else:
                _write(path, before)

        failed = [path for path in (*self.files, *self.new) if not _tried(path, conflicts, lambda path=path: restore(path))]
        for folder in self.folders:
            with suppress(OSError):
                folder.rmdir()  # only an empty one, which the patch created
        return [path.relative_to(self.root).as_posix() for path in failed]


def _stamp(path: Path):
    try:
        info = path.lstat()
    except OSError:
        return None
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_mode


def _restore_mode(path, stream, mode) -> None:
    """Finish the permission change here. A later attempt sees the original bytes already."""
    fd = stream.fileno()
    info = os.fstat(fd)
    if info.st_mode == mode:
        return
    written = _stamp(path)
    if written is None or written[:2] != (info.st_dev, info.st_ino):
        raise _Conflict
    # Windows keeps the path locked against replacement while this handle is open.
    target = fd if os.chmod in os.supports_fd else path
    for attempt in range(_TRIES):
        if _stamp(path) != written:
            raise _Conflict
        try:
            chmod(target, mode)
        except (KeyboardInterrupt, OSError):
            pass  # Even an interrupted call may have already changed the mode.
        current = _stamp(path)
        if current is None or current[:4] != written[:4]:
            raise _Conflict
        if os.fstat(fd).st_mode == mode:
            return
        time.sleep(0.05 * (attempt + 1))
    raise _Conflict


def _write(path: Path, before: _File) -> None:
    if before.observed is not None:
        # Restore a deletion only if the path is still absent. For an edit, check
        # the file that will actually be written before changing any of its bytes.
        stamp, current = before.observed
        try:
            handle = nullcontext(before.stream) if before.stream is not None else regular_file(
                path, single_link=True, create=current is None, exclusive=current is None, update=current is not None)
            with handle as stream:
                if current is not None:
                    stream.seek(0)
                    if stream.read(len(current) + 1) != current or _stamp(path) != stamp:
                        raise _Conflict
                    stream.seek(0)
                if stream.write(before.contents) != len(before.contents):
                    raise OSError("Incomplete rollback write.")
                if current is not None:
                    stream.truncate()
                stream.flush()
                _restore_mode(path, stream, before.mode)
        except (FileExistsError, FileNotFoundError) as exc:
            raise _Conflict from exc
        return
    with suppress(FileNotFoundError):
        mode = path.lstat().st_mode
        if not stat.S_ISREG(mode):
            raise OSError("Expected a regular file during rollback.")
        same = path.read_bytes() == before.contents
        # A retry may find the right bytes but the wrong permissions. A file
        # that was writable may also have become read-only during the patch.
        if mode != before.mode and (same or before.mode & stat.S_IWUSR):
            # Use the Windows default for following links. Path.chmod forces
            # a handle-based update that can fail on a read-only file.
            chmod(path, before.mode)
        if same:
            return
    path.write_bytes(before.contents)
    chmod(path, before.mode)


class _Conflict(Exception):
    """Another writer changed the file after the patch."""


def _tried(path: Path, conflicts, action) -> bool:
    if path in conflicts:
        return False
    for attempt in range(_TRIES):
        try:
            action()
            return True
        except _Conflict:
            conflicts.add(path)
            return False
        except OSError:
            time.sleep(0.05 * (attempt + 1))
    return False
