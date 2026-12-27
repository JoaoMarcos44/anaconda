"""Select what a commit, the last ones or the branch changed, when the question is about that.

The files as they are cannot answer "what changed?": the removed lines are not in them. Both versions of each file come
from Git objects and pass the same checks as any other source: policy, scope, eligible names and possible secrets. Git
only gives the numbers of the changed lines. No diff program or text conversion configured in the repository runs.
"""
from __future__ import annotations

import hashlib
import time
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from typing import NamedTuple

from . import lazy_re as re
from . import changes_impact, envelope, privacy, snapshot as snapshots
from .chat_context import SourceContext, WITHHELD_FILES
from .context_callers import _shown
from .engineering_context import is_test_path
from .question_changes import Changes
from .question_focus import definitions, enclosing, named_words
from .question_target import _Frame
from .slicing import physical_lines
from .worktree import uncommitted

_ROLE = "mudanças"
_LEGEND = "Mudanças: `+n|` = linha n nova; `-|` = linha removida; `n|` = linha n sem mudança."
_MAX_CHANGED = 300  # files read in one question
_MAX_BYTES = 6 * 1024 * 1024
_MAX_COMMITS = 100
_MESSAGES = 10
_MESSAGE_CHARS = 160
_PIECE = 12  # rows of a long change that go or stay together
_WHOLE_DEFINITION = 120
_NOTE_BYTES = 700
_LISTED = 5
_ARGUMENTS = 8_000  # characters of paths in one command, below the limit of Windows
_BASES = ("refs/remotes/origin/HEAD", "origin/main", "origin/master", "main", "master")
_HUNK = re.compile(rb"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_BARE_CR = re.compile(r"\r(?!\n)")
_INDEX = re.compile(rb"index ([0-9a-f]{40,64})\.\.([0-9a-f]{40,64})(?: |$)")
# How much surrounds a change: (the whole definition when short, its first line, lines around).
_LEVELS = ((True, True, 3), (False, True, 3), (False, False, 1))


class _Range(NamedTuple):
    base: str
    target: str
    title: str
    commits: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()


class _Commit(NamedTuple):
    parents: tuple[str, ...]
    subject: str


class _Changed(NamedTuple):
    path: str
    old_path: str
    old: snapshots.Entry | None
    new: snapshots.Entry | None


class _Piece(NamedTuple):
    at: int  # the line of the new version that comes right after the removed ones
    removed: tuple[str, ...]
    added: int


class _File(NamedTuple):
    path: str
    lines: list[str]
    pieces: list[_Piece]
    found: tuple  # definitions of the new version
    added: frozenset[int]  # every new line, also the ones of pieces left out
    before: str | None  # the previous version


class _Found(NamedTuple):
    """The changed files with content that can go, and the paths of the others by reason."""
    files: list[_File]
    deleted: list[str]
    emptied: list[str]
    endings: list[str]
    unread: list[str]
    withheld: list[str]
    beyond: list[str]
    moved: list[str]
    edited_moves: list[str]
    outside: int
    others: list[str]


class _Block(NamedTuple):
    text: str
    lines: tuple[int, ...]
    pieces: int


def _named(paths):
    shown = ", ".join(map(_shown, paths[:_LISTED]))
    return shown + (f" (+{len(paths) - _LISTED})" if len(paths) > _LISTED else "")


class _Git:
    """The few read-only commands this module needs, under one deadline."""

    def __init__(self, root: Path):
        self.root, self.env, self.deadline = root, snapshots._environment(), time.monotonic() + snapshots.TIMEOUT_SECONDS

    def run(self, *args: str, data: bytes | None = None) -> bytes:
        return snapshots._run(self.root, list(args), self.env, self.deadline, data)

    def commit(self, name: str) -> str | None:
        """The commit a name stands for, or None when there is none."""
        try:
            found = self.run("rev-parse", "--verify", "--quiet", "--end-of-options", name + "^{commit}").strip()
        except ValueError:
            return None
        return found.decode("ascii") if snapshots._OBJECT_ID.fullmatch(found) else None

    def chain(self, *args: str) -> list[str]:
        return self.run("rev-list", "--first-parent", *args, "--").decode("ascii").split()

    def read(self, commits) -> list[_Commit]:
        """Parents and first message line, read from the objects: no signature or date program runs."""
        response, offset, found = self.run("cat-file", "--batch", data="".join(c + "\n" for c in commits).encode()), 0, []
        for commit in commits:
            end = response.find(b"\n", offset)
            header = response[offset:end].split(b" ")
            if end < 0 or header[:2] != [commit.encode("ascii"), b"commit"] or len(header) != 3:
                raise ValueError("Não foi possível ler o histórico de commits.")
            body = response[end + 1:end + 1 + int(header[2])]
            offset = end + 2 + int(header[2])
            head, _, message = body.partition(b"\n\n")
            parents = [line[7:].decode("ascii") for line in head.split(b"\n") if line.startswith(b"parent ")]
            subject = message.strip().split(b"\n", 1)[0].decode("utf-8", "replace").strip()
            found.append(_Commit(tuple(parents), subject))
        return found


def _empty_tree(commit):
    return (hashlib.sha256 if len(commit) == 64 else hashlib.sha1)(b"tree 0\0").hexdigest()


def _fixed(name, head):
    """`HEAD~2` from the commit already read: one made meanwhile must not move the answer."""
    return re.sub(r"\AHEAD(?![\w./-])", head, name, flags=re.IGNORECASE)


def _last(git, head, target, count):
    """The last `count` commits up to `target`, each one against its first parent."""
    commits = git.chain(f"--max-count={count}", target)
    oldest = git.read([commits[-1]])[0]
    if not oldest.parents:
        base = _empty_tree(target)
    elif (base := git.commit(oldest.parents[0])) is None:
        raise ValueError("Este clone não tem o commit anterior, porque o histórico foi baixado só em parte. "
                         "Rode git fetch --unshallow e repita a pergunta.")
    notes = []
    if len(commits) == 1:
        title = f"só as mudanças do commit {target[:12]}, com as linhas removidas"
        if len(oldest.parents) > 1:
            notes.append("o commit é uma mesclagem, comparada com o primeiro pai dela")
        elif not oldest.parents:
            notes.append("é o primeiro commit: todos os arquivos aparecem como novos")
    else:
        title = f"só as mudanças dos últimos {len(commits)} commits até {target[:12]}, com as linhas removidas"
    if target != head:
        notes.append("o commit pedido não é o atual: as linhas e os números são da versão dele")
    return _Range(base, target, title, tuple(commits), tuple(notes))


def _since(git, head, value):
    """What the current commit has that `value` does not, or None when that name is no revision."""
    names = (value, f"origin/{value}") if value else _BASES
    name, found = next(((name, commit) for name in names if (commit := git.commit(_fixed(name, head)))), ("", None))
    if found is None:
        if value and not re.search(r"\d|/", value) and value.casefold() not in {"main", "master", "develop", "dev", "trunk"}:
            return None  # "desde ontem": a word, not a revision.
        which = value or "main"
        raise ValueError(f"Não encontrei `{which}` neste repositório. Informe uma branch, tag ou commit que exista.")
    if value:
        name = value if name == value else name
    elif name == _BASES[0]:
        with_name = git.run("rev-parse", "--abbrev-ref", "origin/HEAD").decode("utf-8", "replace").strip()
        name = with_name if with_name and with_name != "origin/HEAD" else name
    try:
        base = git.run("merge-base", found, head).decode("ascii").strip()
    except ValueError:
        raise ValueError(f"O commit atual e `{name}` não têm histórico em comum.") from None
    if base == head:
        raise ValueError(f"O commit atual não tem nada além de `{name}`. Para ver o commit mais recente, pergunte: "
                         "revise o último commit.")
    commits = git.chain(f"--max-count={_MAX_COMMITS}", f"{base}..{head}")
    return _Range(base, head, f"só as mudanças desde {envelope.escape(name)} até o commit {head[:12]}, com as linhas removidas",
                  tuple(commits))


def _untracked(git, revision):
    """New source files that no commit has yet. Only their names are listed, and only on this screen."""
    scope = [] if revision.scope == "." else ["--", revision.scope]
    try:
        listing = git.run("--literal-pathspecs", "ls-files", "--others", "--exclude-standard", "-z", "--full-name", *scope)
        paths = [path.decode("utf-8") for path in listing.split(b"\0") if path]
    except ValueError:
        return []
    return sorted(path for path in paths if not snapshots.exclusion(path, b"100644", revision.policy.includes))


def _dated(git, head, value):
    """The commits since a day of this computer's calendar: 0 is today, 1 since yesterday, "week" since Monday."""
    today = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
    start = today - timedelta(days=today.weekday() if value == "week" else min(int(value), 3650))
    day = f"{start:%Y-%m-%d}"
    commits = git.chain(f"--max-count={_MAX_COMMITS}", f"--max-age={int(start.timestamp())}", head)
    if not commits:
        raise ValueError(f"Nenhum commit desde {day}. Para ver o commit mais recente, pergunte: revise o último commit.")
    span = _last(git, head, head, len(commits))
    notes = (f"só os {_MAX_COMMITS} commits mais recentes desse período",) if len(commits) == _MAX_COMMITS else ()
    return span._replace(title=f"só as mudanças desde {day} até o commit {head[:12]}, com as linhas removidas",
                         notes=(*span.notes, *notes))


def _pending(git, revision, asked):
    """Edits without a commit are never sent: say so, or answer with the last commits when there is none."""
    index = snapshots.inventory(revision.location, revision.scope, permits=revision.policy.includes)
    changed = uncommitted(revision.root, revision.commit, [*index.entries, *index.oversized])
    if changed := changed + _untracked(git, revision):
        raise ValueError(f"As alterações sem commit não são enviadas: {_named(changed)}. O ANACONDA só lê o que está em um "
                         "commit. Faça o commit e pergunte: revise o último commit.")
    if asked.value:
        raise ValueError("Nenhum arquivo do escopo tem alterações sem commit. Para ver o commit mais recente, pergunte: "
                         "revise o último commit.")
    try:
        return _since(git, revision.commit, "")
    except ValueError:
        return _last(git, revision.commit, revision.commit, 1)


def _range(git, revision, asked: Changes):
    if asked.kind == "pending":
        return _pending(git, revision, asked)
    if asked.kind == "since":
        return _since(git, revision.commit, asked.value)
    if asked.kind == "days":
        return _dated(git, revision.commit, asked.value)
    if asked.kind == "last":
        return _last(git, revision.commit, revision.commit, min(int(asked.value), _MAX_COMMITS))
    if (target := git.commit(_fixed(asked.value, revision.commit))) is None:
        raise ValueError(f"Não encontrei o commit `{asked.value}` neste repositório.")
    return _last(git, revision.commit, target, 1)


def _records(git, span, scope):
    """(status, old mode, new mode, old id, new id, old path, new path) of each changed file."""
    command = ["--literal-pathspecs", "diff-tree", "-r", "-M", "--raw", "-z", "--no-abbrev", "--no-ext-diff", "--no-textconv",
               span.base, span.target]
    fields = git.run(*command, *(["--", scope] if scope != "." else [])).split(b"\0")
    found, position = [], 0
    while position < len(fields) and fields[position].startswith(b":"):
        header = fields[position][1:].split(b" ")
        if len(header) != 5:
            break
        paths = fields[position + 1:position + (3 if header[4][:1] in b"RC" else 2)]
        position += 1 + len(paths)
        try:
            names = [path.decode("utf-8") for path in paths]
        except UnicodeDecodeError:
            names = ["", ""]
        found.append((*header, names[0], names[-1]))
    return found


def _eligible(revision, records):
    """(files whose content may be read, names only of the deleted ones, counts and names of the others)."""
    changed, deleted, outside, names = [], [], Counter(), []
    for old_mode, new_mode, old_id, new_id, status, old_path, path in records:
        gone = status[:1] == b"D"
        reason = snapshots.exclusion(path, old_mode if gone else new_mode, revision.policy.includes) if path else "path_encoding"
        if reason:
            outside[reason] += 1
            if reason == "extension":
                names.append(path)
            continue
        if gone:
            deleted.append(path)
        elif old_id != new_id or old_path != path:
            # The former place of a moved file may be one the policy keeps out: then the file counts as new.
            known = status[:1] != b"A" and not snapshots.exclusion(old_path, old_mode, revision.policy.includes)
            changed.append((path, old_path if known else "", old_id if known else None, new_id))
    return changed, deleted, outside, names


def _sizes(git, rows):
    """{path: Entry} of the objects small enough to read, and the paths above the limit."""
    entries, _, oversized = snapshots._metadata(git.root, rows, Counter(), git.env, git.deadline)
    limit = snapshots.MAX_EXCERPT_FILE_BYTES
    return ({**entries, **{path: entry for path, entry in oversized.items() if entry.size <= limit}},
            {path for path, entry in oversized.items() if entry.size > limit})


def _read(git, changed):
    """({path: (old text or None, new text)}, {path: _Changed}, paths too large or binary, paths over the total)."""
    new, large = _sizes(git, [(path, new_id) for path, _, _, new_id in changed])
    old, old_large = _sizes(git, [(path, old_id) for path, _, old_id, _ in changed if old_id])
    unread, beyond, files, used = [], [], {}, 0
    for path, old_path, old_id, _ in changed:
        size = (new[path].size if path in new else 0) + (old[path].size if path in old else 0)
        if path in large or path in old_large:
            unread.append(path)
            continue
        if len(files) >= _MAX_CHANGED or used + size > _MAX_BYTES:
            beyond.append(path)
            continue
        used += size
        files[path] = _Changed(path, old_path, old.get(path), new[path])
    texts = {path: snapshots.text_of(data)[0] for path, data in
             snapshots.blobs(git.root, {path: item.new for path, item in files.items()}, git.deadline)}
    before = {path: snapshots.text_of(data)[0] for path, data in
              snapshots.blobs(git.root, {path: item.old for path, item in files.items() if item.old}, git.deadline)}
    readable = {path: (before.get(path), texts[path]) for path, item in files.items()
                if texts[path] is not None and (item.old is None or before[path] is not None)}
    return readable, files, unread + [path for path in files if path not in readable], beyond


def _hunks(git, span, files):
    """{(old id, new id): [(old start, old count, new start, new count)]} for the modified files."""
    batches, size = [[]], 0
    for item in files:
        cost = len(item.path) + len(item.old_path) + 2
        if batches[-1] and size + cost > _ARGUMENTS:
            batches.append([])
            size = 0
        batches[-1].append(item)
        size += cost
    found = {}
    for batch in filter(None, batches):
        paths = dict.fromkeys(path for item in batch for path in (item.path, item.old_path))
        output = git.run("--literal-pathspecs", "diff-tree", "-r", "-M", "-p", "-U0", "--inter-hunk-context=0", "--full-index",
                         "--ignore-cr-at-eol", "--text", "--no-color", "--no-ext-diff", "--no-textconv",
                         span.base, span.target, "--", *paths)
        current = None
        for line in output.split(b"\n"):  # Lines of content start with "+", "-" or "\\".
            if match := _INDEX.match(line):
                current = found.setdefault((match[1].decode(), match[2].decode()), [])
                current.clear()
            elif current is not None and (match := _HUNK.match(line)):
                current.append(tuple(int(value) if value else 1 for value in match.groups()))
    return found


def _line_distances(lines, start, end):
    """Distance to the next matching row as a cursor moves forward, consuming each position at most once."""
    positions = {}
    for n in reversed(range(start, end)):
        positions.setdefault(lines[n], []).append(n)

    def distance(text, at):
        matches = positions.get(text)
        while matches and matches[-1] < at:
            matches.pop()
        return matches[-1] - at if matches else float("inf")

    return distance


def _fallback_hunks(old, new):
    """Match physical lines in order when Git has no pair or counts bare CR as content."""
    old_end, new_end = len(old), len(new)
    while old_end and new_end and old[old_end - 1] == new[new_end - 1]:
        old_end -= 1
        new_end -= 1

    a = b = 0
    while a < old_end and b < new_end and old[a] == new[b]:
        a += 1
        b += 1
    if a < old_end and b < new_end:
        # Prefer nearby matches on either side. One repeated line must not consume an unchanged run.
        in_old = _line_distances(old, a, old_end)
        in_new = _line_distances(new, b, new_end)
        i, j = a, b
        while i < old_end and j < new_end:
            if old[i] != new[j]:
                removed, added = in_old(new[j], i), in_new(old[i], j)
                if removed <= added:
                    i += 1
                if added <= removed:
                    j += 1
                continue
            if i != a or j != b:
                yield a + 1, i - a, b + 1 if j > b else b, j - b
            i += 1
            j += 1
            a, b = i, j
    if a != old_end or b != new_end:
        yield a + 1, old_end - a, b + 1 if new_end > b else b, new_end - b


def _pieces(old, new, hunks):
    found = []
    for old_start, old_count, new_start, new_count in hunks:
        removed = old[old_start - 1:old_start - 1 + old_count] if old_count else []
        added = new[new_start - 1:new_start - 1 + new_count] if new_count else []
        if removed == added:
            continue  # Only the line ending changed.
        at = new_start if new_count else new_start + 1
        for start in range(0, len(removed), _PIECE):
            found.append(_Piece(at, tuple(removed[start:start + _PIECE]), 0))
        for start in range(0, new_count, _PIECE):
            found.append(_Piece(at + start, (), min(_PIECE, new_count - start)))
    return found


def _around(item, piece, level):
    whole, header, margin = _LEVELS[level]
    last = piece.at + piece.added - 1
    shown = set(range(piece.at - margin, last + margin + 1))
    if (whole or header) and (inside := enclosing(item.found, min(piece.at, len(item.lines)))):
        end = inside.last if whole and inside.last - inside.first < _WHOLE_DEFINITION else inside.signature_end
        shown.update(range(inside.start, end + 1))
    return shown


def _render(item, level, count=None):
    """The block of one file with its first `count` pieces."""
    pieces = item.pieces[:count]
    shown, removed = set(), {}
    for piece in pieces:
        shown |= _around(item, piece, level)
        removed.setdefault(piece.at, []).extend(piece.removed)
    shown = {n for n in shown if 1 <= n <= len(item.lines)}
    out, previous = [envelope.header(item.path, _ROLE)], None
    for n in sorted(shown | removed.keys()):
        if previous is not None and n != previous + 1:
            out.append(envelope.GAP)
        out += [f"-|{envelope.escape(line)}" for line in removed.get(n, ())]
        if n in shown:
            out.append(f"{'+' if n in item.added else ''}{n}|{envelope.escape(item.lines[n - 1])}")
        previous = n
    return _Block("\n".join(out), tuple(sorted(shown)), len(pieces))


def _size(block):
    return len(block.text.encode("utf-8")) + 1


def _partial(item, room):
    """As many first pieces as fit, or None."""
    low, high, best = 1, len(item.pieces), None
    while low <= high:
        middle = (low + high) // 2
        block = _render(item, len(_LEVELS) - 1, middle)
        if _size(block) <= room:
            best, low = block, middle + 1
        else:
            high = middle - 1
    return best


def _fit(files, room):
    """{path: block}: everything with the widest surroundings that fit, or a fair share for each file."""
    for level in range(len(_LEVELS)):
        blocks = {item.path: _render(item, level) for item in files}
        if sum(map(_size, blocks.values())) <= room:
            return blocks
    # `blocks` now has the smallest form. Small files go first and leave what they do not use to the large ones.
    # Tests get at least a quarter, and what the code does not use.
    order = sorted(files, key=lambda item: (is_test_path(item.path), _size(blocks[item.path])))
    code = [item for item in order if not is_test_path(item.path)]
    reserved = room // 4 if 0 < len(code) < len(order) else 0
    chosen = {}
    for group, kept in ((code, reserved), (order[len(code):], 0)):
        for left, item in zip(range(len(group), 0, -1), group):
            share = (room - kept) // left
            block = next((block for level in range(len(_LEVELS)) if _size(block := _render(item, level)) <= share), None)
            if block := block or _partial(item, share):
                chosen[item.path] = block
                room -= _size(block)
    for item in order:  # A first piece can be larger than a fair share and still fit in what is left.
        if item.path not in chosen and (block := _partial(item, room)):
            chosen[item.path] = block
            room -= _size(block)
    return chosen


def _cited(records, filenames, scope, question):
    """The changed files among the cited ones: a path, a file name or a folder."""
    wanted = [str(name) for name in filenames if not isinstance(name, _Frame)]
    if not wanted:
        # Other files, such as documentation, are not a target of the usual questions, but they do change.
        written = {word.strip(".,;:?!()'\"`") for word in question.split()}
        wanted = [word for word in written if "." in word and any(word in (path, path.rpartition("/")[2])
                                                                  for record in records for path in record[5:])]
    wanted = [name.replace("\\", "/").strip("/").removeprefix("./") for name in wanted]

    def matches(path):
        return any(path == name or path.endswith("/" + name) or path.startswith(name + "/")
                   or path.startswith(f"{scope}/{name}/") for name in wanted)

    return [record for record in records if matches(record[6]) or matches(record[5])] if wanted else records


def _about(files, names):
    """Only the pieces inside the named definitions, or every file and a note when no change is there."""
    leaves = {re.split(r"\.|::", name)[-1] for name in names}
    if not leaves:
        return files, ""
    found = []
    for item in files:
        inside = [piece for piece in item.pieces
                  if (home := enclosing(item.found, min(piece.at, len(item.lines)))) and (home.leaf in leaves or home.owner in leaves)
                  or any(re.search(rf"(?<![\w$]){re.escape(leaf)}(?![\w$])", line) for leaf in leaves
                         for line in (*piece.removed, *item.lines[piece.at - 1:piece.at - 1 + piece.added]))]
        if inside:
            found.append(item._replace(pieces=inside))
    named = ", ".join(sorted(leaves)[:_LISTED])
    return (found, f"só as mudanças ligadas ao nome: {named}") if found else (files, f"nenhuma linha mudada usa o nome: {named}")


def _messages(git, commits):
    subjects = [commit.subject for commit in git.read(commits[:_MESSAGES])] if commits else []
    # Checked before the cut: half of a secret would not be recognized.
    subjects = [subject[:_MESSAGE_CHARS] for subject in subjects if subject and not privacy.privacy_flags({"mensagem": subject})]
    if not subjects:
        return ""
    prefix = "mensagem do commit" if len(commits) == 1 else "mensagens dos commits"
    return f"{prefix}: " + envelope.escape("; ".join(subjects))


def _nothing(records, kept, outside, names):
    """No changed file can be sent. The answer is local: which files changed and why they stay out."""
    if not records:
        return ValueError("Nada mudou no escopo nesse intervalo. Escolha outro escopo com /escopo.")
    if not kept:
        return ValueError(f"O arquivo citado não mudou. Mudaram: {_named([record[6] for record in records if record[6]])}.")
    named = f" ({_named(names)})" if names else ""
    return ValueError(f"As mudanças pedidas não têm código que possa ser enviado: {sum(outside.values())} de {len(kept)} "
                      f"arquivos estão fora da análise{named}.")


def _collect(git, revision, span, filenames=(), question=""):
    """Both versions of each changed file, read, checked and compared."""
    # A path that the policy hides is not named or counted, not even to say that it changed.
    records = [record for record in _records(git, span, revision.scope) if not record[6] or revision.policy.includes(record[6])]
    kept = _cited(records, filenames, revision.scope, question)
    changed, deleted, outside, others = _eligible(revision, kept)
    if not changed and not deleted:
        raise _nothing(records, kept, outside, others)
    changed.sort(key=lambda row: (is_test_path(row[0]), row[0]))
    texts, items, unread, beyond = _read(git, changed)
    withheld = [path for path, versions in texts.items()
                if any(text and privacy.privacy_flags({path: text}) for text in versions)]
    for path in withheld:
        del texts[path]
    pairs = [items[path] for path, (old, new) in texts.items()
             if old is not None and items[path].old != items[path].new and not (_BARE_CR.search(old) or _BARE_CR.search(new))]
    hunks = _hunks(git, span, pairs)
    files, moved, edited_moves, emptied, endings = [], [], [], [], []
    for path, (old, new) in texts.items():
        item, lines = items[path], physical_lines(new)
        if item.old_path and item.old_path != path:
            targets = moved if item.old == item.new else edited_moves
            targets.append(f"{_shown(item.old_path)} -> {_shown(path)}")
            if item.old == item.new:
                continue
        old_lines = physical_lines(old) if old is not None else []
        ranges = hunks.get((item.old.oid, item.new.oid)) if item.old else None
        if ranges is None:
            ranges = _fallback_hunks(old_lines, lines)
        pieces = _pieces(old_lines, lines, ranges)
        if not lines:
            emptied.append(path)
        elif not pieces:
            endings.append(path)
        else:
            added = frozenset(n for piece in pieces for n in range(piece.at, piece.at + piece.added))
            files.append(_File(path, lines, pieces, _definitions(path, new), added, old))
    return _Found(files, deleted, emptied, endings, unread, withheld, beyond, moved, edited_moves, sum(outside.values()), others)


def changed_lines(source, asked: Changes) -> tuple[str, dict[str, tuple[int, ...]]]:
    """(short commit, {path: new lines}) of the files a request such as "corrija o último commit" is about."""
    revision = source.revision()
    git = _Git(revision.root)
    if (span := _range(git, revision, asked)) is None or span.target != revision.commit:
        return "", {}
    found = _collect(git, revision, span)
    return span.target[:12], {item.path: tuple(sorted(item.added)) for item in found.files}


def select(revision, budget, asked: Changes, filenames=(), names=(), question=""):
    """The context with the asked changes, or None to keep the usual selection."""
    if asked.kind == "pending" and (filenames or names):
        return None  # The usual selection says which of those files have edits without a commit.
    git = _Git(revision.root)
    if (span := _range(git, revision, asked)) is None:
        return None
    files, deleted, emptied, endings, unread, withheld, beyond, moved, edited_moves, outside, others = _collect(
        git, revision, span, filenames, question)
    if not files and withheld:
        raise ValueError(f"Envio das mudanças bloqueado pela verificação de privacidade: {_named(withheld)}. Há um possível "
                         "segredo na versão atual ou na anterior.")
    files, absent = _about(files, names or named_words(question))
    notes = [span.title, _messages(git, span.commits), *span.notes, absent]
    for label, paths in (("arquivos removidos, só o nome", deleted),
                         ("arquivos que ficaram vazios, só o nome", emptied),
                         ("mudança só no fim de linha, sem o conteúdo", endings),
                         ("arquivos mudados grandes demais ou sem texto, só o nome", unread),
                         (WITHHELD_FILES, withheld)):
        if paths:
            notes.append(f"{label}: {_named(paths)}")
    for label, pairs in (("arquivos movidos sem mudança", moved), ("arquivos movidos com alterações", edited_moves)):
        if pairs:
            extra = f" (+{len(pairs) - _LISTED})" if len(pairs) > _LISTED else ""
            notes.append(f"{label}: {', '.join(pairs[:_LISTED])}{extra}")
    if outside:
        named = f" ({_named(others)})" if others else ""
        notes.append(f"arquivos mudados fora da análise: {outside}{named}")
    notes = [note for note in notes if note]
    head = len("\n".join([*notes, _LEGEND]).encode("utf-8"))
    blocks = _fit(files, budget - head - _NOTE_BYTES) if files else {}
    if files and not blocks:
        raise ValueError("As mudanças não cabem no orçamento. Ajuste /orcamento ou cite um dos arquivos: "
                         f"{_named([item.path for item in files])}.")
    if missing := [item.path for item in files if item.path not in blocks] + beyond:
        notes.append(f"mudanças fora das fontes por falta de espaço (cite o arquivo): {_named(missing)}")
    if parts := [item for item in files if item.path in blocks and blocks[item.path].pieces < len(item.pieces)]:
        notes.append("só o começo das mudanças por falta de espaço (cite o arquivo): " + _named([item.path for item in parts]))
    chosen = [(item.path, blocks[item.path]) for item in files if item.path in blocks]
    text = "\n".join([*notes, *([_LEGEND] if chosen else []), *(block.text for _, block in chosen)])
    context = SourceContext(revision, tuple(path for path, _ in chosen), text, notes=tuple(notes),
                            lines_by_path=tuple((path, block.lines) for path, block in chosen))
    if chosen and span.target == revision.commit and changes_impact.asks_impact(question):
        return changes_impact.with_uses(context, revision, files, budget)
    return context


def _definitions(path, source):
    try:
        return tuple(definitions(path, source))
    except Exception:  # noqa: BLE001 - only the surroundings of a change depend on this reading of untrusted text
        return ()
