"""Read complete development sets and publish a manifest only after the new copy is durable."""
from __future__ import annotations

import errno
from hashlib import sha256
import os
from pathlib import Path
import re
import stat
import tempfile

from .bounded_io import discard, when_free


MANIFEST = "MANIFESTO.sha256"
_BROKEN = "Selo do conjunto quebrado: arquivos divergem do MANIFESTO.sha256."
_CHANGED = "O conjunto mudou durante a gravação do manifesto."
_UNSPECIFIED = object()
_PUBLICATION_LOCK = ".manifest-publication-lock"


class IntegrityViolation(ValueError):
    """Abort RSI on a dataset seal, evaluator hash or journal chain mismatch."""


def valid_sha256(value: object) -> bool:
    return type(value) is str and re.fullmatch(r"[0-9a-fA-F]{64}", value) is not None


def _file_digest(path: Path) -> str:
    digest = sha256()
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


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
        return {path.relative_to(folder).as_posix(): _file_digest(path) for path in sorted(paths)}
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


def publish_manifest(folder: Path, files: dict[str, str], *, expected_state=_UNSPECIFIED,
                     portable: bool = False) -> Path:
    """Reseal using a sibling temporary file so a failed write leaves the previous manifest intact."""
    if any("\r" in name or "\n" in name for name in files):
        raise IntegrityViolation("Caminho com CR ou LF no conjunto.")
    destination = folder / MANIFEST
    reservation = folder / _PUBLICATION_LOCK
    pending = None
    reserved = False
    reservation_identity = None
    try:
        original = _manifest_state(destination)
        if expected_state is not _UNSPECIFIED and original != expected_state:
            raise IntegrityViolation(_CHANGED)
        try:
            reservation.mkdir()
        except FileExistsError:
            raise IntegrityViolation("Não foi possível adquirir a reserva de publicação do manifesto.") from None
        reserved = True
        info = reservation.lstat()
        reservation_identity = info.st_dev, info.st_ino
        if _manifest_state(destination) != original:
            raise IntegrityViolation(_CHANGED)
        # A new, empty development folder can be initialized. It cannot replace
        # an existing set of records or supply an evaluation baseline.
        if not files and original and destination.read_bytes().strip():
            raise IntegrityViolation("O conjunto de desenvolvimento está vazio.")
        # Native Path ordering and line endings vary by platform. Keep the legacy
        # seal_dataset format, but make new CLI seals reproducible from identical files.
        items = sorted(files.items()) if portable else files.items()
        ending = "\n" if portable else os.linesep
        lines = (f"{digest}  {name}" for name, digest in items)
        data = (ending.join(lines) + ending).encode("utf-8")
        with tempfile.NamedTemporaryFile(dir=folder, prefix=".manifest-", delete=False) as output:
            pending = folder / Path(output.name).name
            if output.write(data) != len(data):
                raise OSError
            output.flush()
            os.fsync(output.fileno())
        def publish():
            if dataset_files(folder, pending=pending) != files or _manifest_state(destination) != original:
                raise IntegrityViolation(_CHANGED)
            try:
                if expected_state is not None:
                    os.replace(pending, destination)
                elif os.name == "nt":
                    os.rename(pending, destination)
                else:
                    try:
                        os.link(pending, destination)
                    except OSError as error:
                        if error.errno in {errno.EPERM, errno.EINVAL, errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP}:
                            raise IntegrityViolation("O sistema de arquivos não permite publicar o manifesto com exclusividade.") from None
                        raise
            except FileExistsError:
                raise IntegrityViolation(_CHANGED) from None

        when_free(publish)
        if expected_state is None and os.name != "nt":
            when_free(pending.unlink)
        pending = None
        return destination
    except (OSError, UnicodeError):
        raise IntegrityViolation("Não foi possível gravar o manifesto do conjunto.") from None
    finally:
        if pending is not None:
            discard(pending)
        if reserved:
            try:
                info = reservation.lstat()
                if ((info.st_dev, info.st_ino) != reservation_identity
                        or not stat.S_ISDIR(info.st_mode) or reservation.is_junction()):
                    raise IntegrityViolation("Não foi possível liberar a reserva de publicação do manifesto.")
                when_free(reservation.rmdir)
            except OSError:
                raise IntegrityViolation("Não foi possível liberar a reserva de publicação do manifesto.") from None


def validate_dataset_root(folder: Path) -> None:
    """Reject non-directory roots and links without resolving the supplied path."""
    folder = Path(folder)
    try:
        if stat.S_ISDIR(folder.lstat().st_mode) and not folder.is_junction():
            return
    except OSError:
        pass
    raise IntegrityViolation("A pasta do conjunto precisa ser um diretório sem links ou junções.")


def prepare_dataset(folder: Path, *, replace: bool = False) -> str:
    """Prepare a non-empty dataset and return the digest of its verified manifest."""
    folder = Path(folder)
    validate_dataset_root(folder)
    try:
        original = _manifest_state(folder / MANIFEST)
    except OSError:
        raise IntegrityViolation("Não foi possível conferir o selo do conjunto.") from None
    if original is not None and not replace:
        try:
            return verify_seal(folder)
        except IntegrityViolation:
            if not dataset_files(folder):
                raise IntegrityViolation("O conjunto de desenvolvimento está vazio.") from None
            raise IntegrityViolation("Selo existente inválido. Use --replace para substituí-lo.") from None
    files = dataset_files(folder)
    if not files:
        raise IntegrityViolation("O conjunto de desenvolvimento está vazio.")
    validate_dataset_root(folder)
    publish_manifest(folder, files, expected_state=original, portable=True)
    return verify_seal(folder)


def _parse_manifest(data: bytes) -> dict[str, str]:
    if not data.strip():
        raise IntegrityViolation("O conjunto de desenvolvimento está vazio.")
    # Split bytes so Unicode separators in file names remain ordinary characters.
    expected = {}
    for line in data.splitlines():
        digest, separator, name = line.decode("utf-8").partition("  ")
        if (not separator or not re.fullmatch(r"[0-9a-f]{64}", digest) or name == MANIFEST
                or "\x00" in name or any(part in {"", ".", ".."} for part in name.split("/"))):
            raise IntegrityViolation("Manifesto do conjunto inválido.")
        if name in expected:
            raise IntegrityViolation("Caminhos duplicados não são permitidos.")
        expected[name] = digest
    return expected


def _read_seal(folder: Path) -> tuple[str, dict[str, str], dict[str, str]]:
    """Read the manifest and the files, checking for a concurrent publication."""
    folder = Path(folder)
    validate_dataset_root(folder)
    manifest = folder / MANIFEST
    try:
        original = _manifest_state(manifest)
        if original is None:
            raise IntegrityViolation("Conjunto sem MANIFESTO.sha256: selo ausente.")
        data = manifest.read_bytes()
        expected = _parse_manifest(data)
        current = dataset_files(folder)
        validate_dataset_root(folder)
        if (_manifest_state(manifest) != original or manifest.read_bytes() != data
                or _manifest_state(manifest) != original):
            raise IntegrityViolation("O manifesto mudou durante a conferência do conjunto.")
        validate_dataset_root(folder)
    except (OSError, UnicodeError):
        raise IntegrityViolation("Não foi possível conferir o selo do conjunto.") from None
    return sha256(data).hexdigest(), expected, current


def inspect_dataset(folder: Path) -> dict[str, str | int]:
    """Describe changes since the manifest without returning paths or changing files."""
    digest, expected, current = _read_seal(folder)
    common = sum(name in current for name in expected)
    unchanged = sum(current.get(name) == value for name, value in expected.items())
    return {
        "manifest_sha256": digest, "files": len(current),
        "unchanged": unchanged, "added": len(current) - common,
        "removed": len(expected) - common, "modified": common - unchanged,
    }


def verify_seal(folder: Path) -> str:
    """Verify every file and return the digest of the exact manifest that was checked."""
    digest, expected, current = _read_seal(folder)
    if expected != current:
        raise IntegrityViolation(_BROKEN)
    return digest
