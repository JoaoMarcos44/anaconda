"""Read complete development sets and publish a manifest only after the new copy is durable."""
from __future__ import annotations

from hashlib import sha256
import os
from pathlib import Path
import stat
import tempfile

from .bounded_io import discard, when_free


MANIFEST = "MANIFESTO.sha256"
_BROKEN = "Selo do conjunto quebrado: arquivos divergem do MANIFESTO.sha256."


class IntegrityViolation(ValueError):
    """Abort RSI on a dataset seal, evaluator hash or journal chain mismatch."""


def dataset_files(folder: Path, *, pending: Path | None = None) -> dict[str, str]:
    """Unlike rglob, propagate incomplete listings instead of treating a failed read as an empty folder."""
    directories, paths = [folder], []
    try:
        while directories:
            for path in directories.pop().iterdir():
                if path == folder / MANIFEST or path == pending:
                    continue
                mode = path.lstat().st_mode
                if stat.S_ISREG(mode):
                    paths.append(path)
                elif stat.S_ISDIR(mode) and not path.is_junction():
                    directories.append(path)
                else:
                    raise IntegrityViolation("O conjunto aceita apenas arquivos e pastas regulares.")
        return {path.relative_to(folder).as_posix(): sha256(path.read_bytes()).hexdigest() for path in sorted(paths)}
    except (OSError, UnicodeError):
        raise IntegrityViolation("Não foi possível ler todos os arquivos do conjunto.") from None


def _manifest_state(path: Path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise IntegrityViolation("O manifesto precisa ser um arquivo regular sem vínculos.")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def publish_manifest(folder: Path, files: dict[str, str]) -> Path:
    """Reseal using a sibling temporary file so a failed write leaves the previous manifest intact."""
    if any("\r" in name or "\n" in name for name in files):
        raise IntegrityViolation("Caminho com CR ou LF no conjunto.")
    destination = folder / MANIFEST
    pending = None
    try:
        original = _manifest_state(destination)
        # A new, empty development folder can be initialized. It cannot replace
        # an existing set of records or supply an evaluation baseline.
        if not files and original and destination.read_bytes().strip():
            raise IntegrityViolation("O conjunto de desenvolvimento está vazio.")
        lines = (f"{digest}  {name}" for name, digest in files.items())
        data = (os.linesep.join(lines) + os.linesep).encode()
        with tempfile.NamedTemporaryFile(dir=folder, prefix=".manifest-", delete=False) as output:
            pending = folder / Path(output.name).name
            if output.write(data) != len(data):
                raise OSError
            output.flush()
            os.fsync(output.fileno())
        if dataset_files(folder, pending=pending) != files or _manifest_state(destination) != original:
            raise IntegrityViolation("O conjunto mudou durante a gravação do manifesto.")
        when_free(lambda: os.replace(pending, destination))
        pending = None
        return destination
    except (OSError, UnicodeError):
        raise IntegrityViolation("Não foi possível gravar o manifesto do conjunto.") from None
    finally:
        if pending is not None:
            discard(pending)


def verify_seal(folder: Path) -> str:
    """Verify every file and return the digest of the exact manifest that was checked."""
    folder = Path(folder)
    manifest = folder / MANIFEST
    try:
        if _manifest_state(manifest) is None:
            raise IntegrityViolation("Conjunto sem MANIFESTO.sha256: selo ausente.")
        data = manifest.read_bytes()
        if not data.strip():
            raise IntegrityViolation("O conjunto de desenvolvimento está vazio.")
        expected = {}
        for line in data.splitlines():
            digest, _, name = line.decode("utf-8").partition("  ")
            if name in expected:
                raise IntegrityViolation("Caminhos duplicados não são permitidos.")
            expected[name] = digest
        if expected != dataset_files(folder) or _manifest_state(manifest) is None or manifest.read_bytes() != data:
            raise IntegrityViolation(_BROKEN)
    except (OSError, UnicodeError):
        raise IntegrityViolation("Não foi possível conferir o selo do conjunto.") from None
    return sha256(data).hexdigest()
