"""Cross-process exclusion for operations using a review profile."""
from contextlib import contextmanager
import os
from pathlib import Path
import stat
import tempfile


def _open_lock(path: Path) -> int:
    flags = os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    try:
        info = path.lstat()
    except FileNotFoundError:
        if os.name == "nt":
            # The Windows CRT can follow a dangling symlink with O_CREAT|O_EXCL.
            # On Windows rename refuses an existing name, including a reparse point.
            with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".anaconda-lock-", delete=False) as stream:
                temporary = Path(stream.name)
            try:
                temporary.rename(path)
            except FileExistsError:
                pass
            finally:
                temporary.unlink(missing_ok=True)
        else:
            try:
                return os.open(path, flags | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                pass
        info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("O bloqueio do Ledger exige um arquivo regular privado.")
    return os.open(path, flags)


def _ignore_default_profile(data_dir: Path) -> None:
    """The default ``.anaconda/`` folder holds local history: keep it out of Git (never overwrite a file)."""
    if data_dir.name != ".anaconda":
        return
    try:
        with (data_dir / ".gitignore").open("x", encoding="utf-8", newline="\n") as handle:
            handle.write("*\n")
    except OSError:  # already there (kept as is) or not writable: the history itself is what matters
        pass


@contextmanager
def audit_lock(data_dir: Path):
    """One live provider invocation per ledger directory; the OS releases on exit."""
    if data_dir.is_symlink() or data_dir.is_junction():
        raise ValueError("O diretório do Ledger não pode ser um link simbólico ou uma junção.")
    data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    _ignore_default_profile(data_dir)
    path = data_dir / ".anaconda.lock"
    with os.fdopen(_open_lock(path), "r+b") as handle:
        opened = os.fstat(handle.fileno())
        if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1 or not os.path.samestat(opened, path.lstat()):
            raise ValueError("O arquivo de bloqueio do Ledger mudou.")
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError("Não foi possível obter o bloqueio exclusivo do Ledger. "
                             "Confira se já há uma auditoria em andamento.") from exc
        yield
