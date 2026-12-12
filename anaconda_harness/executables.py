"""Resolve command-line tools from trusted absolute PATH entries."""
from __future__ import annotations

import hashlib
import hmac
import os
from os.path import abspath
from pathlib import Path
import re
import shutil
import sys

from .review import ProviderError


def select(name: str, *, native_windows: bool = False, excluded_roots: tuple[Path, ...] = ()) -> str | None:
    """Return a canonical executable outside the current checkout.

    The PATH entry and the selected command name must be absolute/literal, while
    the command itself may be a legitimate symlink (for example an npm shim) to
    an executable elsewhere.
    """
    cwd = Path.cwd().resolve()
    checkout = next((root for root in (cwd, *cwd.parents) if (root / ".git").exists()), None)
    excluded_text = tuple(Path(abspath(root)) for root in excluded_roots)
    excluded = tuple(dict.fromkeys((*excluded_text, *(root.resolve() for root in excluded_text))))
    for entry in os.get_exec_path():
        directory = Path(entry)
        if not directory.is_absolute():
            continue
        try:
            directory = Path(abspath(directory))
            if any(directory.is_relative_to(root) for root in excluded):
                continue
            if excluded and any(any(parent.is_relative_to(root) for root in excluded)
                                for parent in (item.resolve() for item in (directory, *directory.parents))):
                continue
            directory = directory.resolve()
            if (directory == cwd or checkout is not None and directory.is_relative_to(checkout)
                    or any(directory.is_relative_to(root) for root in excluded)):
                continue
            found = shutil.which(str(directory / name))
            if not found:
                continue
            candidate = Path(found)
            if not candidate.is_absolute() or candidate.name.casefold() != name.casefold():
                continue
            if any(Path(abspath(candidate)).is_relative_to(root) for root in excluded):
                continue
            resolved = candidate.resolve(strict=True)
            if (resolved.parent == cwd or checkout is not None and resolved.is_relative_to(checkout)
                    or any(resolved.is_relative_to(root) for root in excluded)):
                continue
            if not resolved.is_file():
                continue
            if native_windows and resolved.suffix.casefold() != ".exe":
                continue
            return str(resolved)
        except (OSError, RuntimeError):
            continue
    return None


def verified(path: str | None, pin_name: str, label: str, *, release_digests: tuple[str, ...] = ()) -> tuple[list[str], str]:
    if not path:
        raise ProviderError("client_unavailable", f"Instale o binário nativo oficial de {label} e confira o PATH.")
    official = bool(release_digests)  # with published digests the local pin variable is ignored
    if not official:
        expected = os.environ.get(pin_name)
        if expected is None or not re.fullmatch(r"[0-9a-fA-F]{64}", expected):
            raise ProviderError("binary_integrity", f"Configure {pin_name} com o checksum do binário da distribuição ou do manifesto oficial verificado.")
        release_digests = (expected.lower(),)
    with Path(path).open("rb") as stream:
        header = stream.read(4)
        if os.name == "nt":
            native = header.startswith(b"MZ")
        elif sys.platform == "darwin":
            native = header in (b"\xcf\xfa\xed\xfe", b"\xfe\xed\xfa\xcf", b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf")
        else:
            native = header == b"\x7fELF"
        if not native:
            raise ProviderError("binary_integrity", f"O arquivo selecionado não é um executável nativo de {label} para esta plataforma.")
        stream.seek(0)
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    if not any(hmac.compare_digest(actual, digest) for digest in release_digests):
        if official:
            raise ProviderError("binary_integrity", f"O executável de {label} difere do checksum esperado. Só são aceitos "
                                f"os binários oficiais publicados de {label}; se o {label} se atualizou, é preciso "
                                "atualizar o ANACONDA.")
        raise ProviderError("binary_integrity", f"O executável de {label} difere do checksum esperado. Confira {pin_name} na distribuição oficial.")
    return [path], actual
