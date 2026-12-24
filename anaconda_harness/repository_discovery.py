"""Find nearby Git checkouts without executing Git or reading file contents."""

from __future__ import annotations

import os
from pathlib import Path
import re
import stat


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


def _plain_directory(path: Path) -> bool:
    if not _allowed_component(path):
        return False
    try:
        info = path.lstat()
    except OSError:
        return False
    attributes = getattr(info, "st_file_attributes", 0)
    return stat.S_ISDIR(info.st_mode) and not attributes & (_HIDDEN_OR_SYSTEM | _REPARSE_POINT)


def _safe_directory(path: Path) -> bool:
    """Check ancestors first, before touching anything below a link or junction."""
    return _local_filesystem(path) and all(
        _plain_directory(part) for part in reversed((path, *path.parents)) if not _is_root(part)
    )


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
    if _is_root(start) or not _safe_directory(start):
        return ()
    home = _absolute(Path.home())
    is_app_search = requested in {"anaconda", "anaconda-cli"}
    candidates: set[Path] = set()
    roots = {start}

    if start != home:
        for ancestor in (start, *start.parents):
            if ancestor == home or _is_root(ancestor):
                break
            if is_repository(ancestor):
                candidates.add(ancestor)
                if not _is_root(ancestor.parent):
                    roots.add(ancestor.parent)
                break

    inspected_roots: set[Path] = set()
    for root in roots:
        if root != home:
            candidates.add(root)
            candidates.update(_children(root))
        for components in _CONVENTIONAL_DIRS:
            conventional = root.joinpath(*components)
            if conventional in inspected_roots:
                continue
            inspected_roots.add(conventional)
            if _safe_directory(conventional):
                candidates.add(conventional)
                candidates.update(_children(conventional))

    if is_app_search:
        candidates.add(_absolute(Path(__file__)).parent.parent)

    found = []
    for candidate in candidates:
        if not is_repository(candidate):
            continue
        if name is not None and not matches_repository(candidate, name):
            continue
        found.append(candidate)
    return tuple(sorted(found, key=lambda path: (str(path).casefold(), str(path))))
