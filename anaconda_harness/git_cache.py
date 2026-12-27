"""What one console session already read from Git, so a question does not start the same program again and again.

Starting `git` takes about 3 ms on Linux and from 30 to 100 ms on Windows, and a question about the code used to start it up
to 23 times. The names and sizes of a commit never change, so they stay for the session. The contents only stay until the
command ends or the prompt is ready. Standalone questions and previews share reads only while selecting their sources.
Other reads outside the console start Git as before.

The parsers of the other languages are programs too. What they answered about a source, line numbers and names by the hash of
that source, also stays for the session.
"""
from __future__ import annotations

import os
import time
from collections import OrderedDict
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

_MOST_TREES, _MOST_TREE_BYTES = 6, 32 * 1024 * 1024
_MOST_SIZES = 400_000
_MOST_TEXT_BYTES, _LONGEST_TEXT = 64 * 1024 * 1024, 1024 * 1024
_MOST_HEADS = 16
_MOST_ANSWERS, _MOST_ANSWER_ITEMS = 2_000, 1_000_000
# A file written in the same instant as the reading keeps its date, so a date this recent proves nothing. Git has the same rule.
_SETTLED_NS = 2_000_000_000


class GitCache:
    def __init__(self):
        self.trees: OrderedDict[tuple, tuple[bytes, ...]] = OrderedDict()
        self.tree_bytes = 0
        self.sizes: dict[bytes, int] = {}
        self.texts: dict[bytes, bytes] = {}
        self.text_bytes = 0
        self.heads: OrderedDict[str, tuple] = OrderedDict()
        self.untracked: dict[tuple[str, str], tuple] = {}  # a path that neither the index nor the commit has
        self.answers: OrderedDict[tuple, tuple] = OrderedDict()  # of a parser, never the text of a source
        self.answer_items = 0
        self.programs: dict[tuple, str] = {}  # where `git` is for a repository, with this PATH and folder

    # ---------------------------------------------------------------- names and sizes, by the identity of the commit

    def tree(self, key):
        if (records := self.trees.get(key)) is not None:
            self.trees.move_to_end(key)
        return records

    def keep_tree(self, key, records):
        size = sum(map(len, records))
        if size > _MOST_TREE_BYTES or key in self.trees:
            return
        self.trees[key] = tuple(records)
        self.tree_bytes += size
        while len(self.trees) > _MOST_TREES or self.tree_bytes > _MOST_TREE_BYTES:
            self.tree_bytes -= sum(map(len, self.trees.popitem(last=False)[1]))

    def keep_sizes(self, sizes):
        if len(self.sizes) + len(sizes) > _MOST_SIZES:
            self.sizes.clear()
        if len(sizes) <= _MOST_SIZES:
            self.sizes.update(sizes)

    # ---------------------------------------------------------------- contents, by their own identity

    def keep_text(self, oid, contents):
        if oid not in self.texts and len(contents) <= _LONGEST_TEXT and self.text_bytes + len(contents) <= _MOST_TEXT_BYTES:
            self.texts[oid] = contents
            self.text_bytes += len(contents)

    def forget_texts(self):
        self.texts.clear()
        self.text_bytes = 0

    # ---------------------------------------------------------------- what a parser answered, by the hash of the source

    def answer(self, key):
        """The kept answer, a tuple that never changes, or None."""
        if (kept := self.answers.get(key)) is None:
            return None
        self.answers.move_to_end(key)
        return kept[0]

    def keep_answer(self, key, answer: tuple, items: int):
        """`items` is how many lines and names the answer has."""
        if key in self.answers or items > _MOST_ANSWER_ITEMS:
            return
        self.answers[key] = answer, items
        self.answer_items += items
        while len(self.answers) > _MOST_ANSWERS or self.answer_items > _MOST_ANSWER_ITEMS:
            self.answer_items -= self.answers.popitem(last=False)[1][1]

    # ---------------------------------------------------------------- the current commit, while the files that name it are the same

    def head(self, location: Path):
        """{"root": …, "commit": …} from the last readings, empty when a file of Git changed since or cannot prove it."""
        kept = self.heads.get(str(location))
        return kept[1] if kept is not None and kept[0] == head_state(location) else {}

    def keep_head(self, location: Path, state, **found):
        """`state` comes from before Git was asked."""
        if state is None or state != head_state(location):
            return
        kept = self.heads.get(str(location))
        self.heads[str(location)] = state, {**(kept[1] if kept is not None and kept[0] == state else {}), **found}
        while len(self.heads) > _MOST_HEADS:
            self.heads.popitem(last=False)

    # ---------------------------------------------------------------- a file outside Git, while the index and the commit are the same

    def is_untracked(self, repository: str, path: str) -> bool:
        kept = self.untracked.get((repository, path))
        return kept is not None and kept == head_state(Path(repository), index=True)

    def keep_untracked(self, repository: str, path: str, state) -> None:
        """`state` comes from before Git was asked."""
        if state is not None and state == head_state(Path(repository), index=True):
            if len(self.untracked) >= _MOST_HEADS:
                self.untracked.clear()
            self.untracked[repository, path] = state


def head_state(location: Path, *, index: bool = False):
    """What identifies the files that decide the root and the commit of a folder, or None when their dates prove nothing.

    With `index`, also the file with the paths that the next commit has.
    """
    try:
        folder = next((parent for parent in (location, *location.parents) if os.path.lexists(parent / ".git")), None)
        git = folder and folder / ".git"
        if git is None or git.is_symlink() or not git.is_dir() or (git / "commondir").exists() or (git / "reftable").exists():
            return None  # a linked worktree, a submodule or another storage: only Git knows
        head = (git / "HEAD").read_bytes()
        files = [git / "HEAD", git / "config", git / "packed-refs", git / "config.worktree"]
        files += [git / "index"] if index else []
        if b"include" in (git / "config").read_bytes().lower():
            return None
        if head.startswith(b"ref: refs/"):
            name = head[5:].strip().decode("utf-8")
            if ".." in name.split("/") or "\\" in name:
                return None
            files.append(git / name)
            if (git / name).is_file() and (git / name).read_bytes()[:4] == b"ref:":
                return None  # another name for a branch: a commit writes the file of the other one
        state, newest = [str(folder), head], 0
        for path in files:
            try:
                info = os.stat(path)
            except FileNotFoundError:
                state.append(None)
                continue
            newest = max(newest, info.st_mtime_ns)
            state.append((info.st_mtime_ns, info.st_ctime_ns, info.st_size, info.st_ino))
        return tuple(state) if newest < time.time_ns() - _SETTLED_NS else None
    except (OSError, ValueError):
        return None


_CURRENT: ContextVar[Callable[[], GitCache | None]] = ContextVar("anaconda_git_cache", default=lambda: None)


def current() -> GitCache | None:
    return _CURRENT.get()()


def forget_texts() -> None:
    if (cache := current()) is not None:
        cache.forget_texts()


@contextmanager
def during(cache: GitCache):
    """Use the cache in one command. The contents go away with it, also when it fails."""
    active: GitCache | None = cache
    token = _CURRENT.set(lambda: active)
    try:
        yield cache
    finally:
        active = None  # A copied Context must not reach this cache during a later command.
        _CURRENT.reset(token)
        cache.forget_texts()
