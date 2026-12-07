"""Bound regular-file reads on the open descriptor, including files that grow after stat."""
from contextlib import contextmanager
import os
from pathlib import Path
import stat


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


def read_limited(path: str | Path, limit: int, *, follow_symlinks: bool = True) -> bytes:
    with regular_input(path, byte_limit=limit, follow_symlinks=follow_symlinks) as stream:
        content = stream.read(limit + 1)
    if len(content) > limit:
        raise ValueError(f"input exceeds {limit} bytes")
    return content
