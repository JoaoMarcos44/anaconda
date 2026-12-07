"""Resolve command-line tools from trusted absolute PATH entries."""
from __future__ import annotations

import os
from pathlib import Path
import shutil


def select(name: str, *, native_windows: bool = False) -> str | None:
    """Return a canonical executable outside the current checkout.

    The PATH entry and the selected command name must be absolute/literal, while
    the command itself may be a legitimate symlink (for example an npm shim) to
    an executable elsewhere.
    """
    cwd = Path.cwd().resolve()
    checkout = next((root for root in (cwd, *cwd.parents) if (root / ".git").exists()), None)
    for entry in os.get_exec_path():
        directory = Path(entry)
        if not directory.is_absolute():
            continue
        try:
            directory = directory.resolve()
            if directory == cwd or checkout is not None and directory.is_relative_to(checkout):
                continue
            found = shutil.which(str(directory / name))
            if not found:
                continue
            candidate = Path(found)
            if not candidate.is_absolute() or candidate.name.casefold() != name.casefold():
                continue
            resolved = candidate.resolve(strict=True)
            if resolved.parent == cwd or checkout is not None and resolved.is_relative_to(checkout):
                continue
            if not resolved.is_file():
                continue
            if native_windows and resolved.suffix.casefold() != ".exe":
                continue
            return str(resolved)
        except (OSError, RuntimeError):
            continue
    return None
