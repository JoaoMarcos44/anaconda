"""Cross-process exclusion for operations using a review profile."""
from contextlib import contextmanager
import os
from pathlib import Path


@contextmanager
def audit_lock(data_dir: Path):
    """One live provider invocation per ledger directory; the OS releases on exit."""
    data_dir.mkdir(parents=True, exist_ok=True)
    with (data_dir / ".anaconda.lock").open("a+b") as handle:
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
