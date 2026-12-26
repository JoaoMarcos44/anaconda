"""Bound regular-file reads on the open descriptor, including files that grow after stat, and publish files that are new."""
from contextlib import contextmanager, suppress
import errno
import io
import os
from os import open as open_descriptor
from pathlib import Path
import stat
import time


@contextmanager
def private_file_errors():
    """Mask both path operands of an I/O error without changing its type or error number."""
    try:
        yield
    except OSError as error:
        from .privacy import display_path
        for field in ("filename", "filename2"):
            path = getattr(error, field, None)
            if path is not None and (shown := display_path(str(path))) != str(path):
                setattr(error, field, shown)
        raise


def write_complete(stream, data: bytes) -> None:
    if stream.write(data) != len(data):
        raise OSError("A gravação do arquivo ficou incompleta.")


@contextmanager
def regular_input(path: str | Path, *, byte_limit: int | None = None, follow_symlinks: bool = True):
    def check(info: os.stat_result) -> None:
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("input must be a regular file")
        if byte_limit is not None and info.st_size > byte_limit:
            raise ValueError(f"input exceeds {byte_limit} bytes")

    original = os.stat(path, follow_symlinks=follow_symlinks)
    check(original)
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    if not follow_symlinks:
        flags |= getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags)
    try:
        opened = os.fstat(descriptor)
        check(opened)
        if not follow_symlinks and not os.path.samestat(original, opened):
            raise ValueError("input changed while opening")
        with os.fdopen(descriptor, "rb") as stream:
            descriptor = None
            yield stream
    finally:
        if descriptor is not None:
            os.close(descriptor)


# What exFAT, FAT32, ReFS and some network folders answer to a hard link: Windows gives EINVAL, Linux EPERM.
_WITHOUT_LINKS = {errno.EINVAL, errno.EPERM, errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP}


_HELD_TRIES = 6


def when_free(action):
    """Run it again for a moment on Windows, where an antivirus, OneDrive or the indexer can hold a file that was just written."""
    for attempt in range(1, _HELD_TRIES + 1):
        try:
            return action()
        except PermissionError:
            if os.name != "nt" or attempt == _HELD_TRIES:
                raise
            time.sleep(0.05 * attempt)


def discard(temporary: str | Path) -> None:
    """Remove a temporary file. One that stays does not undo what was done with it."""
    with suppress(OSError):
        when_free(lambda: Path(temporary).unlink(missing_ok=True))


def publish_new(temporary: Path, target: Path) -> None:
    """Give a complete temporary file its name, or raise FileExistsError. The caller removes the temporary name."""
    try:
        when_free(lambda: os.link(temporary, target))
    except OSError as error:
        if error.errno not in _WITHOUT_LINKS:
            raise
        if os.name == "nt":
            when_free(lambda: os.rename(temporary, target))  # Windows never replaces with it
            return
        # Match the private mode of mkstemp from the first byte, even with a permissive umask.
        output = io.open(target, "xb", opener=lambda path, flags: open_descriptor(path, flags, 0o600))
        try:
            with output as stream:
                write_complete(stream, temporary.read_bytes())
                stream.flush()
                os.fsync(stream.fileno())
        except BaseException:
            target.unlink(missing_ok=True)
            raise


def read_limited(path: str | Path, limit: int, *, follow_symlinks: bool = True) -> bytes:
    with regular_input(path, byte_limit=limit, follow_symlinks=follow_symlinks) as stream:
        content = stream.read(limit + 1)
    if len(content) > limit:
        raise ValueError(f"input exceeds {limit} bytes")
    return content
