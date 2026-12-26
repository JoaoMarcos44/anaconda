"""Share a Git object reader only while selecting the sources of one question."""
from __future__ import annotations

from contextlib import contextmanager, nullcontext, suppress
from contextvars import ContextVar
import hashlib
import re
import subprocess
from threading import get_ident
import time

from . import git_cache

CHECK = "--batch-check=%(objectname) %(objecttype) %(objectsize)"
OBJECT_ID = re.compile(rb"[0-9a-f]{40}(?:[0-9a-f]{24})?\Z")
_CURRENT = ContextVar("anaconda_question_git", default=None)


class ReadInterrupted(ValueError):
    """A Git process or pipe stopped before replying, distinct from invalid object data."""


def blob_id(data: bytes, committed: str | bytes) -> str:
    """Identify the exact blob bytes using the repository's Git object format."""
    digest = hashlib.sha256 if len(committed) == 64 else hashlib.sha1
    check = digest(b"blob %d\0" % len(data))
    check.update(data)
    return check.hexdigest()


@contextmanager
def for_question():
    """Nested selectors share the reader. Release it before confirmation, including on cancellation."""
    if _current() is not None:
        yield
        return
    reader = _Reader()
    token = _CURRENT.set(reader)
    try:
        with git_cache.during(git_cache.GitCache()) if git_cache.current() is None else nullcontext():
            yield
            reader.finish()
    except BaseException:
        git_cache.forget_texts()  # An outer console command may still own the cache.
        raise
    finally:
        _CURRENT.reset(token)
        reader.stop()


def _current():
    reader = _CURRENT.get()
    if reader is not None and reader.owner == get_ident():
        return reader
    return None


def read(command, args, data, env, deadline):
    """None delegates to the ordinary one-shot command, including for Git before 2.36."""
    reader = _current()
    if reader is None or not data or args not in (["cat-file", CHECK], ["cat-file", "--batch"]):
        return None
    contents = args[1] == "--batch"
    if reader.key is not None and reader.key != (command, env):
        return None
    if contents and reader.process is None:  # A warm inventory may need just one ordinary batch.
        return None
    ids = data.removesuffix(b"\n").split(b"\n")
    if not all(map(OBJECT_ID.fullmatch, ids)):
        raise ValueError("invalid Git tree object")
    # The inventory already checked the size for each requested object. Never prefetch a body.
    sizes = None
    if contents:
        cache = git_cache.current()
        if cache is None:
            return None
        try:
            sizes = {oid: cache.sizes[oid] for oid in ids}
        except KeyError:
            return None
    try:
        return reader.exchange(command, env, deadline, ids, sizes)
    except BaseException:
        reader.stop()  # A selector can catch a failure and try another route.
        raise


class _Reader:
    def __init__(self):
        self.owner = get_ident()
        self.key = self.process = self.worker = None
        self.pending_sizes = []

    def exchange(self, command, env, deadline, ids, sizes):
        first = self.process is None
        if time.monotonic() >= deadline:
            raise ValueError("Git operation timed out")
        if first:
            from concurrent.futures import ThreadPoolExecutor
            self.key = command, env.copy()
            self.process = subprocess.Popen(
                [*command, "cat-file", "--batch-command", "--buffer"], env=env,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            self.worker = ThreadPoolExecutor(max_workers=1)
        answer = self._timed(deadline, _exchange, ids, sizes, first)
        if answer is None:
            self.stop()
        elif sizes is None:
            self.pending_sizes.extend(ids)
        return answer

    def _timed(self, deadline, operation, *args):
        # Bound both writes and reads, including a child that never drains its input pipe.
        try:
            future = self.worker.submit(operation, self.process, *args)
            return future.result(timeout=deadline - time.monotonic())
        except TimeoutError:
            raise ValueError("Git operation timed out") from None
        except OSError:
            raise ReadInterrupted("Git command failed") from None

    def finish(self):
        if self.process is not None:
            self._timed(time.monotonic() + 2, _finish)
            self.pending_sizes.clear()

    def stop(self):
        self.owner = self.key = None  # Do not leave a live reader in a copied context.
        # Only missing sizes were requested. Forget this reader's entries if it never finished cleanly.
        if self.pending_sizes and (cache := git_cache.current()) is not None:
            for oid in self.pending_sizes:
                cache.sizes.pop(oid, None)
        self.pending_sizes.clear()
        process = self.process
        if process is not None:
            if process.poll() is None:
                process.kill()
            process.wait()
            if self.worker is not None:
                self.worker.shutdown()
            with suppress(OSError):
                process.stdin.close()
            process.stdout.close()
            self.process = self.worker = None


def _finish(process):
    process.stdin.close()
    if process.stdout.read(1) or process.wait() != 0:
        raise ValueError("Git command failed")


def _exchange(process, ids, sizes, first):
    try:
        return _request(process, ids, sizes)
    except (BrokenPipeError, EOFError):
        # An unrecognized option exits with 129 before answering the first request.
        if first and process.wait() == 129:
            return None
        raise ReadInterrupted("Git command failed") from None


def _request(process, ids, sizes):
    verb = b"contents " if sizes is not None else b"info "
    result = bytearray()
    for start in range(0, len(ids), 256):
        group = ids[start:start + 256]
        try:
            process.stdin.write(b"".join(verb + oid + b"\n" for oid in group) + b"flush\n")
            process.stdin.flush()
        except BrokenPipeError:
            if result:
                raise ValueError("Git command failed") from None
            raise
        for oid in group:
            header = process.stdout.readline(128)
            if not header and not result:
                raise EOFError
            if not header.endswith(b"\n") or header == oid + b" missing\n":
                raise ValueError("Git command failed")
            result.extend(header)
            if sizes is not None:
                size = sizes[oid]
                if header != oid + b" blob " + str(size).encode("ascii") + b"\n":
                    raise ValueError("invalid Git blob response")
                body = process.stdout.read(size + 1)
                if len(body) != size + 1 or body[-1:] != b"\n":
                    raise ValueError("invalid Git blob response")
                result.extend(body)
    return bytes(result)
