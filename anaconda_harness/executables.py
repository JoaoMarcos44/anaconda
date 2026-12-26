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


# `npm install -g` puts a `codex.cmd` on the PATH, and the program itself under `node_modules`. Both layouts of npm are here.
_NPM_PROGRAMS = {
    "codex.exe": tuple(f"@openai/{folder}codex-win32-{cpu}/vendor/{target}/bin/codex.exe" for cpu, target in (
        ("x64", "x86_64-pc-windows-msvc"), ("arm64", "aarch64-pc-windows-msvc")) for folder in ("codex/node_modules/@openai/", "")),
    "claude.exe": ("@anthropic-ai/claude-code/bin/claude.exe",),
}


def _npm_program(directory: Path, name: str) -> str | None:
    """The native program behind the script that npm writes on Windows. Its checksum is verified as any other."""
    if not (directory / name).with_suffix(".cmd").is_file():
        return None
    return next((str(path) for part in _NPM_PROGRAMS.get(name.casefold(), ()) if (path := directory / "node_modules" / part).is_file()), None)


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
            found = shutil.which(str(directory / name)) or (_npm_program(directory, name) if native_windows else None)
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


def install_command(label: str, newest: str = "") -> str:
    """How to install a client. On Windows, the version whose checksum this ANACONDA knows: another one needs a manual check."""
    package = "@openai/codex" if label.startswith("Codex") else "@anthropic-ai/claude-code"
    return f"npm install -g {package}" + (f"@{newest}" if newest and os.name == "nt" else "")


def node_step() -> str:
    """What comes before `npm install` on a computer without npm, or "" when npm is there."""
    if shutil.which("npm"):
        return ""
    return "Rode winget install OpenJS.NodeJS.LTS em um terminal" if os.name == "nt" else "Instale o Node.js"


def missing_npm(label: str, command: str, *, diagnosis: bool = False) -> str:
    """The prerequisite for a missing client, when npm is not on PATH."""
    if not (step := node_step()):
        return ""
    if shutil.which("node"):  # Some distributions package npm separately.
        return f"{label} e o npm não foram encontrados. Instale o npm, abra outro terminal e rode {command}."
    if diagnosis:
        return f"Faltam o Node.js, que traz o npm, e o {label}. {step}, abra outro terminal e rode {command}."
    return f"{label} não está instalado, e falta o Node.js, que traz o npm. {step}, abra outro terminal e rode {command}."


def crashed(label: str, code: int, newest: str = "") -> ProviderError | None:
    """The error for a client that the system stopped, with a signal or a Windows exception. ``None`` for an exit that the client chose."""
    if 0 <= code < 0xC0000000:
        return None
    shown = f"{code:#x}" if code > 0 else str(code)
    return ProviderError("client_crashed", f"O {label} fechou sozinho (código {shown}). Tente de novo. Se acontecer outra vez, rode {install_command(label, newest)} em um terminal.")


def verified(path: str | None, pin_name: str, label: str, *, release_digests: tuple[str, ...] = (), newest: str = "") -> tuple[list[str], str]:
    """``newest`` is the latest version among ``release_digests``."""
    if not path:
        command = install_command(label, newest)
        message = missing_npm(label, command) or f"{label} não está instalado. Rode {command} em um terminal e tente de novo."
        raise ProviderError("client_unavailable", message)
    expected = os.environ.get(pin_name)
    if expected is not None and re.fullmatch(r"[0-9a-fA-F]{64}", expected):
        release_digests = (expected.lower(),)
    elif expected is not None or not release_digests:
        release_digests = ()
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
    if not release_digests:
        if os.name == "nt":
            raise ProviderError("binary_integrity", f"O ANACONDA só usa o {label} depois que você confere o programa. Compare este SHA-256 com o manifesto oficial da versão instalada: {actual}. "
                                f"Se for igual, rode setx {pin_name} {actual} e abra o ANACONDA em um terminal novo.")
        raise ProviderError("binary_integrity", f"O ANACONDA só usa o {label} depois que você confere o programa. Compare este SHA-256 com o manifesto oficial da versão instalada: {actual}. "
                            f"Se for igual, rode export {pin_name}={actual} e abra o ANACONDA de novo.")
    if not any(hmac.compare_digest(actual, digest) for digest in release_digests):
        if expected is None and newest:
            raise ProviderError("binary_integrity", f"Este ANACONDA ainda não reconhece a versão instalada de {label}. Use /update ou rode {install_command(label, newest)} em um terminal. "
                                f"Para usar a versão instalada, confira o SHA-256 {actual} na distribuição oficial e configure {pin_name}. Nada foi enviado.")
        raise ProviderError("binary_integrity", f"O executável de {label} difere do checksum esperado. Confira {pin_name} na distribuição oficial.")
    return [path], actual
