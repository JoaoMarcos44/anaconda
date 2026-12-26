"""Put a function of the last answer in its file, for the languages whose tests pytest cannot run.

In Python, a change is a patch with tests. For the other languages the answer brought the code, and the person had to find the place and
paste it. Here the function is found by its name in the file as it is now, the diff is shown, and only the word yes writes it. Nothing
runs. Whatever leaves a doubt, such as two functions with the name or code cut short with `// ...`, is refused with the reason.
"""
from __future__ import annotations

import difflib
from pathlib import Path, PurePosixPath
from typing import NamedTuple

from . import lazy_re as re
from . import answer_ui, console_ui, patching, question_focus, snapshot
from .bounded_io import read_limited, when_free
from .kept_files import Kept
from .languages import C_SUFFIXES, SCRIPT_SUFFIXES, language_for
from .policy import policy_for
from .question_mentions import _DEFINITION_SUFFIXES
from .slicing import physical_lines
from .theme import Line, Note, Title, emit
from .terminal_views import _path_label

_MAX_FILE = 1024 * 1024
_SUFFIXES = tuple(sorted(_DEFINITION_SUFFIXES - {".py"}))
_FAMILIES = (frozenset(SCRIPT_SUFFIXES), frozenset(C_SUFFIXES), frozenset({".kt", ".kts"}))
_TAGS = {"typescript": ".ts", "javascript": ".js", "csharp": ".cs", "c#": ".cs", "golang": ".go", "kotlin": ".kt", "rust": ".rs", "ruby": ".rb", "c++": ".cpp", "python": ".py", "python3": ".py"}
# A method alone is no declaration for a reader that expects its class around it.
_IN_A_CLASS = frozenset({".java", ".cs", ".kt", ".kts", ".php", ".dart", ".swift", *SCRIPT_SUFFIXES})
_CUT = re.compile(r"(?://|#|/\*|--|<!--)[ \t]*(?:\.{3}|…|\[?\.\.\.\]?|(?:o\s+)?(?:resto|restante)\b|rest\s+of\b|(?:existing|remaining|same|previous|other)\s+(?:code|body|logic|as)\b|c[óo]digo\s+(?:existente|anterior|original|igual)|(?:sem|no)\s+(?:mudan|altera|change)|unchanged|igual\b|como\s+antes|as\s+before)"
                  r"|^[ \t]*(?:\.{3}|…)[ \t]*$", re.IGNORECASE | re.MULTILINE)
_COMMENT = re.compile(r"[ \t]*(?://|/\*|\*|#(?!\[|include|define|if|else|end)|--)")
_ONLY_MARKS = re.compile(r"[\s{}()\[\];,]*")
_CITED = re.compile(r"(?<![\w/\\.-])[\w@+.-]*(?:[/\\][\w@+.-]+)*\.[A-Za-z]\w{0,5}(?![\w/\\])")


class Change(NamedTuple):
    path: str
    names: tuple[str, ...]  # the functions that change or are new
    left_out: tuple[str, ...]  # lines of the code that belong to no function


class _Place(NamedTuple):
    name: str
    owner: str
    first: int
    last: int


def _suffix_of(tag: str) -> str:
    tag = tag.strip().split(" ")[0].casefold().lstrip(".")
    return _TAGS.get(tag, f".{tag}" if tag and language_for(f"x.{tag}") else "")


def _related(suffix: str) -> frozenset[str]:
    return next((family for family in _FAMILIES if suffix in family), frozenset({suffix}))


def _blocks(answer: str) -> list[tuple[str, str, str]]:
    """[(suffix of its language, code, the file named just before it)] in the order that the answer numbers them."""
    found, fence, prose = [], "", ""
    codes = iter(answer_ui.codes(answer))
    for line in answer.replace("\r\n", "\n").split("\n"):
        mark = answer_ui._FENCE.fullmatch(line)
        if fence:
            fence = "" if mark and mark[2].startswith(fence) and not mark[3].strip() else fence
        elif mark:
            fence, cited = mark[2], _CITED.findall(prose)
            found.append((_suffix_of(mark[3]), next(codes, ""), cited[-1].replace("\\", "/") if cited else ""))
            prose = ""
        else:
            prose = line if line.strip() else prose
    return found


def _places(suffix: str, code: str) -> list[_Place]:
    """The functions of a piece of code, also when it is one method without its class or PHP without its tag."""
    for before, after, owned in (("", "", True), ("class Aqui {\n", "\n}\n", False)) if suffix in _IN_A_CLASS else (("", "", True),):
        tag = "<?php\n" if suffix == ".php" and "<?" not in code else ""
        shift = (tag + before).count("\n")
        found = question_focus.definitions(f"resposta{suffix}", tag + before + code + after)
        if found:
            return [_Place(item.leaf, item.owner if owned else "", item.start - shift, item.last - shift) for item in found]
    return []


def _indent(line: str) -> str:
    return line[:len(line) - len(line.lstrip(" \t"))]


def _fitted(lines: list[str], base: str, tabs: bool) -> list[str]:
    """The lines with the indentation of the place where they go."""
    own = _indent(lines[0])
    if tabs and "\t" not in "".join(map(_indent, lines)):
        steps = [len(_indent(line)) - len(own) for line in lines if line.strip()]
        unit = min((step for step in steps if step > 0), default=0)
        if unit:
            lines = [own + "\t" * max(0, (len(_indent(line)) - len(own)) // unit) + line.lstrip(" ") if line.strip() else "" for line in lines]
    return [base + (line[len(own):] if line.startswith(own) else line.lstrip(" \t")) if line.strip() else "" for line in lines]


def replaced(path: str, text: str, code: str) -> tuple[str, Change]:
    """The file with the functions of the code in the place of its own, or a ValueError that says why not."""
    suffix = PurePosixPath(path).suffix.casefold()
    shown = _path_label(path)
    if _CUT.search(code):
        raise ValueError("O código da resposta está abreviado, com partes como “...”. Peça a função inteira.")
    wanted, lines, rows = _places(suffix, code), code.split("\n"), text.split("\n")
    here = [_Place(item.leaf, item.owner, item.start, item.last) for item in question_focus.definitions(path, text)]
    if not wanted:
        raise ValueError("Esse código não tem uma função inteira para trocar.")
    pairs: list[tuple[_Place, _Place | None]] = []
    for new in wanted:
        same = [old for old in here if old.name == new.name and new.owner in ("", old.owner)]
        if len(same) > 1:
            raise ValueError(f"{shown} tem {len(same)} funções com o nome {new.name}. Troque à mão, com /copiar.")
        pairs.append((new, same[0] if same else None))
    if not any(old for _, old in pairs):
        raise ValueError(f"Nenhuma função do código da resposta existe em {shown}.")
    for place in (*(old for _, old in pairs if old), ):
        if any(other is not place and other.first <= place.last and place.first <= other.last for other in here):
            raise ValueError(f"{shown} tem outra função na mesma linha de {place.name}. Troque à mão, com /copiar.")
    tabs = sum(row.startswith("\t") for row in rows) > sum(row.startswith("  ") for row in rows)
    edits: list[tuple[int, int, list[str]]] = []  # first line, line after the last, the new lines
    last_old = next(old for _, old in pairs if old)
    for new, old in pairs:
        body = lines[new.first - 1:new.last]
        if old:
            edits.append((old.first, old.last + 1, _fitted(body, _indent(rows[old.first - 1]), tabs)))
            last_old = old
        else:
            edits.append((last_old.last + 1, last_old.last + 1, ["", *_fitted(body, _indent(rows[last_old.first - 1]), tabs)]))
    result = list(rows)
    for first, after, new_lines in sorted(edits, key=lambda edit: edit[0], reverse=True):
        result[first - 1:after - 1] = new_lines
    changed = "\n".join(result)
    kept = {(item.owner, item.leaf) for item in question_focus.definitions(path, changed)}
    if not {(place.owner, place.name) for place in here} <= kept or not {new.name for new, _ in pairs} <= {name for _, name in kept}:
        raise ValueError("O código da resposta não fecha todas as chaves. Peça a função inteira.")
    inside = {number for new, _ in pairs for number in range(new.first, new.last + 1)}
    known = {row.strip() for row in rows}
    left_out = tuple(line.strip() for number, line in enumerate(lines, 1) if number not in inside and not _ONLY_MARKS.fullmatch(line) and not _COMMENT.match(line)
                     and line.strip() not in known and line.strip() != "<?php")
    return changed, Change(path, tuple(dict.fromkeys(new.name for new, _ in pairs)), left_out)


class _File(NamedTuple):
    """A file as it is in the folder, and how to write it back."""
    path: str
    text: str
    crlf: bool
    bom: bool

    def contents(self, text: str) -> bytes:
        return (b"\xef\xbb\xbf" if self.bom else b"") + (text.replace("\n", "\r\n") if self.crlf else text).encode("utf-8")


def _opened(session, root: Path, path: str) -> _File:
    policy = policy_for(session.data_dir, root)
    target = root.joinpath(*path.split("/"))
    shown = _path_label(path)
    if snapshot.exclusion(path, b"100644", policy.includes) or patching._protected(path) or not target.resolve().is_relative_to(root.resolve()) or target.is_symlink():
        raise ValueError(f"{shown} está fora do que o ANACONDA pode mudar neste projeto.")
    try:
        data = read_limited(target, _MAX_FILE, follow_symlinks=False)
        text = data.removeprefix(b"\xef\xbb\xbf").decode("utf-8")
    except (OSError, ValueError):
        raise ValueError(f"Não foi possível ler {shown} como texto UTF-8.") from None
    crlf = text.count("\r\n") * 2 > text.count("\n")
    return _File(path, text.replace("\r\n", "\n"), crlf, data.startswith(b"\xef\xbb\xbf"))


def _edited_since(session, root: Path, file: _File, names) -> str:
    """The first function that differs in the folder from the commit that the model read, or an empty text."""
    context = session.chat.context
    commit = context.revision.commit if context else None
    if commit is None:
        return ""
    try:
        index = snapshot.inventory(root, ".", permits=policy_for(session.data_dir, root).includes)
        source = snapshot.read_inventory(index, [file.path]).files.get(file.path) if index.commit == commit else None
    except (OSError, ValueError):
        return ""
    if source is None:
        return ""

    def texts(content: str) -> dict:
        rows = physical_lines(content)
        return {(item.owner, item.leaf): [row.rstrip() for row in rows[item.start - 1:item.last]] for item in question_focus.definitions(file.path, content) if item.leaf in names}
    before, now = texts(source.replace("\r\n", "\n")), texts(file.text)
    return next((key[1] for key in now if before.get(key) != now[key]), "")


def _targets(session, root: Path, suffix: str, code: str, cited: str) -> list[str]:
    """The files of the conversation that declare a function of this code, the one named just before it first."""
    context = session.chat.context
    names = {place.name for place in _places(suffix, code)} if suffix else set()
    found = []
    for path in dict.fromkeys(filter(None, (cited, *(context.paths if context else ())))):
        kind = PurePosixPath(path).suffix.casefold()
        if kind not in _SUFFIXES or suffix and kind not in _related(suffix) or not (root / path).is_file():
            continue
        wanted = names or {place.name for place in _places(kind, code)}
        try:
            text = _opened(session, root, path).text
        except ValueError:
            continue
        if wanted & {item.leaf for item in question_focus.definitions(path, text)}:
            found.append(path)
            if path == cited:
                return found
    return found


class Planned(NamedTuple):
    files: dict[str, tuple[_File, str]]  # path -> (the file as it is, its new text)
    changes: list[Change]
    refused: list[tuple[int, str]]  # (number of the code, why it has no place)


def plan(session, number: int | None = None, path: str = "") -> Planned | None:
    """What the code of the last answer would change, or None when that is a matter for a patch in Python or there is no code."""
    blocks = _blocks(session.last_answer) if session.last_answer else []
    chosen = [(at, block) for at, block in enumerate(blocks, 1) if number in (None, at)]
    if path.casefold().endswith(".py") or not chosen or all(suffix == ".py" for _, (suffix, *_) in chosen):
        return None
    root = snapshot.repository_root(session.repo)
    planned = Planned({}, [], [])
    for at, (suffix, code, cited) in chosen:
        if suffix == ".py":
            continue
        try:
            found = [path] if path else _targets(session, root, suffix, code, cited)
            if len(found) != 1:
                raise ValueError("Mais de um arquivo tem uma função com esse nome: " + ", ".join(map(_path_label, found[:4])) + "." if found else "Nenhum arquivo desta conversa tem uma função desse código."
                                 if _places(suffix or ".ts", code) else "Esse código não tem uma função inteira para trocar.")
            file, text = planned.files.get(found[0]) or ((opened := _opened(session, root, found[0])), opened.text)
            changed, change = replaced(found[0], text, code)
            if edited := _edited_since(session, root, file, change.names):
                raise ValueError(f"{edited} mudou em {_path_label(found[0])} depois do commit que o modelo leu. Faça o commit e pergunte de novo.")
        except ValueError as reason:
            planned.refused.append((at, str(reason)))
            continue
        if changed != file.text:
            planned.files[found[0]] = (file, changed)
            planned.changes.append(change)
    context = session.chat.context
    if not planned.files and not path and (context is None or any(known.casefold().endswith(".py") for known in context.paths)):
        return None  # the conversation is about Python, or about no file
    return planned


def _diff(planned: Planned) -> str:
    parts: list = []
    for path, (file, text) in planned.files.items():
        parts += difflib.unified_diff(file.text.split("\n"), text.split("\n"), f"a/{path}", f"b/{path}", lineterm="")
    return "\n".join(parts) + "\n"


def run(session, number: int | None = None, path: str = "") -> bool:
    """Show what changes, ask and write. False when a patch or the model has to answer instead."""
    from .display import Cancelled
    from .patch_ui import _show_diff
    if (planned := plan(session, number, path)) is None:
        return False
    for at, reason in planned.refused:
        emit(Note(f"Código {at}: {reason}", "warn"))
    if not planned.files:
        emit(Line("Nada foi gravado. Use /copiar N para levar o código à área de transferência, ou /copiar N ARQUIVO para gravar um arquivo novo.", "muted"))
        return True
    emit(Title("Código da resposta"))
    _show_diff(_diff(planned))
    for change in planned.changes:
        if change.left_out:
            emit(Note(f"Ficou de fora de {_path_label(change.path)}, porque não é parte de uma função: {change.left_out[0][:120]}" + (f" (+{len(change.left_out) - 1})" if len(change.left_out) > 1 else ""), "warn"))
    names = ", ".join(map(_path_label, planned.files))
    if not console_ui.agreed(f"No test runs on this code. Write the change to {names}? Type yes to write (Enter cancels): "):
        raise Cancelled("Cancelled. Nothing was applied.")
    write(session, snapshot.repository_root(session.repo), planned)
    emit(Note(f"Alterado: {names}.", "ok"), Line("Nenhum teste rodou. Rode os testes do projeto em outro terminal. Para voltar atrás, escreva desfaça.", "muted"))
    return True


def write(session, root: Path, planned: Planned) -> None:
    """All the files or none, and only when nobody changed them while the question waited."""
    before = {path: file.contents(file.text) for path, (file, _) in planned.files.items()}
    for path in planned.files:
        if (root / path).read_bytes() != before[path]:
            raise ValueError(f"{_path_label(path)} mudou agora há pouco. Nada foi gravado. Tente de novo.")
    kept = Kept(root, list(planned.files), [])
    after = {path: file.contents(text) for path, (file, text) in planned.files.items()}
    try:
        for path, contents in after.items():
            when_free(lambda path=path, contents=contents: (root / path).write_bytes(contents))
    except BaseException:
        kept.put_back()
        raise
    session.applied_code = (root, before, after)


def undo(session) -> bool:
    """Put back the files that the last `aplique isso` changed. False when it changed none in this window."""
    if session.applied_code is None:
        return False
    root, before, after = session.applied_code
    for path, contents in after.items():
        if not (root / path).is_file() or (root / path).read_bytes() != contents:
            raise ValueError(f"{_path_label(path)} mudou depois disso, e desfazer apagaria essa mudança. Nada foi gravado.")
    for path, contents in before.items():
        when_free(lambda path=path, contents=contents: (root / path).write_bytes(contents))
    session.applied_code = None
    emit(Note(f"De volta ao que era antes: {', '.join(map(_path_label, before))}.", "ok"))
    return True


def hint(session) -> str:
    """The files that `aplique isso` would change, or an empty text."""
    try:
        planned = plan(session)
    except (OSError, ValueError):
        return ""
    return ", ".join(map(_path_label, planned.files)) if planned else ""
