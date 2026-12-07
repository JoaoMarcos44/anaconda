"""Cross-process exclusion for operations using a review profile."""
from contextlib import contextmanager
import os
from pathlib import Path
import stat


@contextmanager
def audit_lock(data_dir: Path):
    """One live provider invocation per ledger directory; the OS releases on exit."""
    if data_dir.is_symlink():
        raise ValueError("O diretório do Ledger não pode ser um link simbólico.")
    data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = data_dir / ".anaconda.lock"
    flags = os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("O bloqueio do Ledger exige um arquivo regular privado.")
        fd = os.open(path, flags)
    with os.fdopen(fd, "r+b") as handle:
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
