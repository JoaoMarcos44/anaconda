"""Find nearby Git checkouts without executing Git or reading file contents."""

from __future__ import annotations

import os
from pathlib import Path
import re
import stat
import sys


_EXCLUDED_NAMES = frozenset({
    "$recycle.bin", "appdata", "application data", "node_modules", "vendor",
    "venv", "__pycache__", "windows", "system32", "program files",
    "program files (x86)", "programdata", "system volume information",
})
_SYSTEM_ROOT_NAMES = frozenset({
    "boot", "dev", "etc", "library", "perflogs", "proc", "recovery", "run",
    "sys", "system", "usr", "var",
})
_CONVENTIONAL_DIRS = (
    ("Projects",), ("projects",), ("Repos",), ("repos",),
    ("Repositories",), ("repositories",), ("src",), ("Src",),
    ("code",), ("Code",), ("workspace",), ("Workspace",),
    ("dev",), ("Dev",), ("source", "repos"), ("source", "Repos"),
    ("Source", "repos"), ("Source", "Repos"),
)
_HIDDEN_OR_SYSTEM = 2 | 4
_REPARSE_POINT = 1024


def _absolute(path: Path) -> Path:
    return Path(os.path.abspath(os.fspath(path)))


def _is_root(path: Path) -> bool:
    return path == path.parent


def _allowed_component(path: Path) -> bool:
    name = path.name.casefold()
    if not name or name.startswith(".") or name in _EXCLUDED_NAMES:
        return False
    return not (_is_root(path.parent) and name in _SYSTEM_ROOT_NAMES)


def _local_filesystem(path: Path) -> bool:
    if os.name != "nt":
        return not str(path).startswith("//")
    drive = path.drive
    if len(drive) != 2 or not drive[0].isalpha() or drive[1] != ":":
        return False
    try:
        import ctypes

        # DRIVE_REMOVABLE, DRIVE_FIXED and DRIVE_RAMDISK; reject network drives.
        return ctypes.windll.kernel32.GetDriveTypeW(path.anchor) in (2, 3, 6)
    except (AttributeError, OSError):
        return False


def _directory_identity(path: Path) -> tuple[int, int] | Path | None:
    """Identify a plain directory even when two POSIX paths differ only in case."""
    if not _allowed_component(path):
        return None
    try:
        info = path.lstat()
    except OSError:
        return None
    attributes = getattr(info, "st_file_attributes", 0)
    if not stat.S_ISDIR(info.st_mode) or attributes & (_HIDDEN_OR_SYSTEM | _REPARSE_POINT):
        return None
    return (info.st_dev, info.st_ino) if info.st_ino else path


def _plain_directory(path: Path) -> bool:
    return _directory_identity(path) is not None


def _safe_identity(path: Path) -> tuple[int, int] | Path | None:
    """Check ancestors first, before touching anything below a link or junction."""
    if not _local_filesystem(path) or any(
        not _plain_directory(part) for part in reversed(path.parents) if not _is_root(part)
    ):
        return None
    return _directory_identity(path)


def _safe_directory(path: Path) -> bool:
    return _safe_identity(path) is not None


def _conventional_spelling(path: Path, components: tuple[str, ...]) -> Path:
    """Recover the on-disk case on macOS without listing the user's home."""
    if sys.platform != "darwin":
        return path
    try:
        import fcntl

        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            actual = fcntl.fcntl(fd, fcntl.F_GETPATH, bytes(1024))
        finally:
            os.close(fd)
        parts = Path(os.fsdecode(actual.split(b"\0", 1)[0])).parts[-len(components):]
        if len(parts) == len(components) and all(
            actual_name.casefold() == requested.casefold()
            for actual_name, requested in zip(parts, components)
        ):
            return path.parents[len(components) - 1].joinpath(*parts)
    except (AttributeError, ImportError, OSError):
        pass
    return path


def _plain_marker(path: Path, *, directory_allowed: bool = False) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    if getattr(info, "st_file_attributes", 0) & _REPARSE_POINT:
        return False
    return stat.S_ISREG(info.st_mode) or (directory_allowed and stat.S_ISDIR(info.st_mode))


def is_repository(path: Path) -> bool:
    return _safe_directory(path) and _plain_marker(path / ".git", directory_allowed=True)


def _is_anaconda(path: Path) -> bool:
    package = path / "anaconda_harness"
    return (
        _safe_directory(package)
        and _plain_marker(package / "cli.py")
        and _plain_marker(package / "model_ui.py")
    )


def _normalized_name(name: str) -> str | None:
    if not name or name.startswith("."):
        return None
    if not all(char.isalnum() or char in " -_." for char in name):
        return None
    normalized = re.sub(r"[-_.\s]+", "-", name.casefold()).strip("-")
    return normalized or None


def _children(path: Path) -> tuple[Path, ...]:
    if _is_root(path) or not _safe_directory(path):
        return ()
    try:
        children = []
        for position, child in enumerate(path.iterdir()):
            if position >= 1024:
                raise ValueError("Too many directory entries to search locally. Use /repo PATH.")
            if _plain_directory(child):
                children.append(child)
        return tuple(children)
    except OSError:
        return ()


def matches_repository(path: Path, name: str) -> bool:
    """Check the active checkout first, including the app's package markers."""
    requested = _normalized_name(name)
    if requested in {"anaconda", "anaconda-cli"}:
        return _is_anaconda(path)
    return requested is not None and _normalized_name(path.name) == requested


def discover_repositories(start: Path, name: str | None = None) -> tuple[Path, ...]:
    """Return nearby checkouts using a fixed-depth, metadata-only search.

    The home directory is never enumerated: only conventional development
    directories beneath it are inspected. A named Anaconda search additionally
    considers the checkout containing this module, if its markers are present.
    """
    requested = None if name is None else _normalized_name(name)
    if name is not None and requested is None:
        return ()

    start = _absolute(start)
    start_identity = _safe_identity(start)
    if start_identity is None:
        return ()
    home = _absolute(Path.home())
    home_identity = start_identity if start == home else _safe_identity(home)
    is_app_search = requested in {"anaconda", "anaconda-cli"}
    candidates: set[Path] = set()
    roots = {start}

    for ancestor in (start, *start.parents):
        if ancestor == home or _is_root(ancestor):
            break
        identity = start_identity if ancestor == start else _safe_identity(ancestor)
        if identity is None or identity == home_identity:
            break
        if _plain_marker(ancestor / ".git", directory_allowed=True):
            candidates.add(ancestor)
            if not _is_root(ancestor.parent):
                roots.add(ancestor.parent)
            break

    inspected_roots: set[tuple[int, int] | Path] = set()

    def inspect(path: Path, components: tuple[str, ...] = ()) -> None:
        identity = _safe_identity(path)
        if identity is None or identity == home_identity or identity in inspected_roots:
            return
        inspected_roots.add(identity)
        if components:
            path = _conventional_spelling(path, components)
        candidates.add(path)
        candidates.update(_children(path))

    for root in roots:
        inspect(root)
        for components in _CONVENTIONAL_DIRS:
            inspect(root.joinpath(*components), components)

    def checkouts() -> tuple[Path, ...]:
        ordered_candidates = list(candidates)
        if is_app_search:
            # Prefer a discovered path over a differently spelled installation alias.
            ordered_candidates.append(_absolute(Path(__file__)).parent.parent)
        found: dict[tuple[int, int] | Path, Path] = {}
        for candidate in ordered_candidates:
            identity = _safe_identity(candidate)
            if identity is None or not _plain_marker(candidate / ".git", directory_allowed=True):
                continue
            if name is not None and not matches_repository(candidate, name):
                continue
            found.setdefault(identity, candidate)
        return tuple(sorted(found.values(), key=lambda path: (str(path).casefold(), str(path))))

    if (nearby := checkouts()) or home_identity is None:
        return nearby
    # Nothing around the current folder: look where people keep their projects.
    for components in _CONVENTIONAL_DIRS:
        inspect(home.joinpath(*components), components)
    return checkouts()
