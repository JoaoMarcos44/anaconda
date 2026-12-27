"""Put a function of the last answer in its file, for the languages whose tests pytest cannot run.

In Python, a change is a patch with tests. Elsewhere a replacement is found by name and an insertion needs one clear
destination. Nothing runs. The diff comes first and only a yes writes it.
"""
from __future__ import annotations

from collections import Counter
from contextlib import ExitStack
import difflib
import errno
from pathlib import Path, PurePosixPath
import time
from typing import NamedTuple

from . import lazy_re as re
from . import answer_ui, console_ui, patching, prompt_privacy, question_focus, script_definitions, snapshot
from .bounded_io import when_free
from .contained_files import regular_file
from .languages import C_SUFFIXES, SCRIPT_SUFFIXES, language_for
from .policy import policy_for
from .question_mentions import _DEFINITION_SUFFIXES, _TYPE_HEADER, _brace_span
from .question_target import _QUOTED_REFERENCE, _SOURCE_SUFFIXES
from .slicing import physical_lines
from .source_layout import _masked
from .theme import Line, Note, Title, emit
from .terminal_views import _path_label

_MAX_FILE = 1024 * 1024
_SUFFIXES = tuple(sorted(_DEFINITION_SUFFIXES - {".py"}))
_FAMILIES = (frozenset({".ts", ".tsx", ".cts", ".mts"}), frozenset({".js", ".jsx", ".cjs", ".mjs"}),
             frozenset(C_SUFFIXES), frozenset({".kt", ".kts"}))
_TAGS = {"typescript": ".ts", "javascript": ".js", "csharp": ".cs", "c#": ".cs", "golang": ".go", "kotlin": ".kt", "rust": ".rs", "ruby": ".rb", "c++": ".cpp", "python": ".py", "python3": ".py"}
# A method alone is no declaration for a reader that expects its class around it.
_IN_A_CLASS = frozenset({".java", ".cs", ".kt", ".kts", ".php", ".dart", ".swift", *SCRIPT_SUFFIXES})
_CUT = re.compile(r"(?://|#|/\*|--|<!--)[ \t]*(?:\.{3}|…|\[?\.\.\.\]?|(?:o\s+)?(?:resto|restante)\b|rest\s+of\b|(?:existing|remaining|same|previous|other)\s+(?:code|body|logic|as)\b|c[óo]digo\s+(?:existente|anterior|original|igual)|(?:sem|no)\s+(?:mudan|altera|change)|unchanged|igual\b|como\s+antes|as\s+before)"
                  r"|^[ \t]*(?:\.{3}|…)[ \t]*$", re.IGNORECASE | re.MULTILINE)
_COMMENT = re.compile(r"[ \t]*(?://|/\*|\*|#(?!\[|include|define|if|else|end)|--)")
_ONLY_MARKS = re.compile(r"[\s{}()\[\];,]*")
_CITED = re.compile(_QUOTED_REFERENCE.pattern + r"|(?<![\w/\\@+.-])(?:[A-Za-z]:)?[\w/\\@+.-]*\.[A-Za-z]\w{0,5}(?![\w/\\@+-])")
_LOCATION = re.compile(r"(?::\d+(?::\d+)?|#L\d+(?:-L?\d+)?)$")


class Change(NamedTuple):
    path: str
    symbols: tuple[tuple[str, str], ...]  # owner and name at the actual destination
    left_out: tuple[str, ...]  # lines of the code that belong to no function
    inserted: tuple[tuple[str, str], ...] = ()

    @property
    def names(self):
        return tuple(dict.fromkeys(name for _, name in self.symbols))

    @property
    def inserts(self):
        return bool(self.inserted)


class _Place(NamedTuple):
    name: str
    owner: str
    first: int
    last: int
    member: bool
    shared: bool


def _suffix_of(tag: str) -> str:
    tag = tag.strip().split(" ")[0].casefold().lstrip(".")
    return _TAGS.get(tag, f".{tag}" if tag and language_for(f"x.{tag}") else "")


def _related(suffix: str) -> frozenset[str]:
    return next((family for family in _FAMILIES if suffix in family), frozenset({suffix}))


def _cited_file(prose: str) -> str:
    """Keep a quoted filename whole, including spaces and any drive or parent prefix."""
    cited = ""
    for match in _CITED.finditer(prose):
        name = _LOCATION.sub("", match[match.lastindex]) if match.lastindex else match[0]
        name = name.replace("\\", "/").removeprefix("./")
        if PurePosixPath(name).suffix.casefold() in _SOURCE_SUFFIXES:
            cited = name
    return cited


def _blocks(answer: str, *, complete: bool = False) -> list[tuple[str, str, str]]:
    """[(suffix of its language, code, the file named just before it)] in the order that the answer numbers them."""
    found, fence, prose = [], "", ""
    codes = iter(answer_ui.codes(answer))
    for line in answer.replace("\r\n", "\n").split("\n"):
        mark = answer_ui._FENCE.fullmatch(line)
        if fence:
            fence = "" if mark and mark[2].startswith(fence) and not mark[3].strip() else fence
        elif mark:
            fence = mark[2]
            found.append((_suffix_of(mark[3]), next(codes, ""), _cited_file(prose)))
            prose = ""
        else:
            prose = line if line.strip() else prose
    if fence and complete:
        suffix, _, cited = found[-1]
        found[-1] = (suffix, "", cited)
    return found


def _rust_receiver(masked, item):
    """A Rust method takes self as its first parameter. A path like self::value is not a receiver."""
    header = list(masked[item.first - 1:item.signature_end])
    if not header:
        return False
    if item.body_columns:
        header[-1] = header[-1][:item.body_columns[0]]
    return bool(re.search(r"\(\s*(?:&\s*(?:'\w+\s+)?)?(?:mut\s+)?self\b(?!\s*::)", "\n".join(header)))


def _places(suffix: str, code: str, *, whole: bool = False) -> list[_Place]:
    """The functions of a piece of code, also when it is one method without its class or PHP without its tag."""
    for before, after in (("", ""), ("class Aqui {\n", "\n}\n")) if suffix in _IN_A_CLASS and not whole else (("", ""),):
        tag = "<?php\n" if suffix == ".php" and "<?" not in code and not whole else ""
        shift = (tag + before).count("\n")
        found = question_focus.definitions(f"resposta{suffix}", tag + before + code + after)
        if found:
            rows, places = code.split("\n"), []
            rust = _masked(suffix, code) if suffix == ".rs" and not whole else None
            for item in found:
                start, end = item.start - shift, item.last - shift
                if start < 1 or end > len(rows):
                    return []  # the closing brace of the artificial class is not part of the answer
                tail = rows[end - 1][item.body_columns[1]:] if item.body_columns else ""
                shared = not re.fullmatch(r"\}?[ \t]*[;,]?[ \t]*(?://.*|/\*.*\*/)?", tail)
                header = rows[item.first - shift - 1]
                member = bool(before or suffix in {".cs", ".java"}
                              or suffix == ".php" and re.match(r"\s*(?:public|private|protected|static|final)\b", header)
                              or rust and _rust_receiver(rust, item))
                places.append(_Place(item.leaf, "" if before else item.owner, start, end, member, shared))
            return places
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


def _first_method(suffix, masked, rows, header, owner):
    """A class without a method has no anchor. Keep the closing brace and existing fields intact."""
    span = _brace_span(masked, script_definitions.bracket_pairs(masked), header)
    if not span:
        return None
    (opening, _), (last, column) = span
    if opening >= last or rows[last - 1][:column].strip():
        return None
    base = _indent(rows[header - 1])
    indent = next((_indent(row) for row in rows[opening:last - 1] if row.strip() and len(_indent(row)) > len(base)), None)
    if indent is None:
        unit = "\t" if any(row.startswith("\t") for row in rows) else "  " if suffix in SCRIPT_SUFFIXES else "    "
        indent = base + unit
    return last - 1, indent, owner


def _method_slot(suffix, text, rows, here, new):
    """Only a class can accept a bare method. Object literals need commas, for example."""
    header = None
    if suffix in SCRIPT_SUFFIXES or suffix in {".cs", ".java", ".php"}:
        masked = _masked(suffix, text) or ()
        declarations = [(number, match) for number, row in enumerate(masked, 1) for match in _TYPE_HEADER.finditer(row)
                        if not new.owner or new.owner == match[1]]
        if len(declarations) != 1:
            return None
        header, declaration = declarations[0]
        if not declaration[0].startswith("class"):
            return None
        owner = declaration[1]
    else:
        owners = {old.owner for old in here if old.owner}
        owner = new.owner or (next(iter(owners)) if len(owners) == 1 else "")
        if not owner:
            return None
    for old in reversed(here):
        if old.owner == owner:
            return None if old.shared else (old.last, _indent(rows[old.first - 1]), owner)
    return _first_method(suffix, masked, rows, header, owner) if header else None


def _insertion(suffix, text, rows, here, new, previous, body):
    """Return the line after which to insert, the indentation and the required owner of the new definition."""
    standalone = suffix == ".go" or suffix in C_SUFFIXES and "::" in body[0]
    if not standalone and (new.owner or new.member):
        if slot := _method_slot(suffix, text, rows, here, new):
            return slot
        raise ValueError(f"Não encontrei uma única classe para inserir {new.name}. Indique a classe no código da resposta.")
    if suffix in SCRIPT_SUFFIXES:
        binding = re.compile(rf"^\s*(?:export\s+)?(?:const|let|var|class|enum)\s+{re.escape(new.name)}(?![\w$])")
        depth = 0
        for row in _masked(suffix, text) or ():
            if not depth and binding.match(row):
                raise ValueError(f"O nome {new.name} já está em uso no arquivo. Escolha outro nome.")
            depth += row.count("{") - row.count("}")
    if previous and previous.owner == new.owner:
        return previous.last, _indent(rows[previous.first - 1]), new.owner
    if suffix == ".php" and ("<?" not in text or "?>" in text):
        raise ValueError("Não encontrei um ponto de inserção seguro no bloco PHP.")
    return len(rows) - int(rows[-1] == ""), "", new.owner


def _lf(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _splice(original, rows, edits):
    """Edit physical rows and their separators together. Never rewrite unrelated line endings."""
    result = list(rows)
    endings = re.findall(r"\r\n?|\n", original) if "\r" in original else []
    for first, after, new_lines in sorted(edits, key=lambda edit: edit[:2], reverse=True):
        start, stop = first - 1, after - 1
        result[start:stop] = new_lines
        if not endings:
            continue
        if start == stop:
            # Inherit the style of the line that anchors this insertion.
            anchor = min(start, len(endings))
            separator = endings[anchor - 1] if anchor else endings[0]
            endings[start:start] = [separator] * len(new_lines)
        else:
            # Keep the separator after a replacement, even when the function shrinks.
            needed = len(new_lines) - 1
            kept = endings[start:min(stop - 1, start + needed)]
            separator = endings[min(start, len(endings) - 1)]
            endings[start:stop - 1] = kept + [separator] * (needed - len(kept))
    if not endings:
        return "\n".join(result)
    # CR followed by a newly blank LF line would be read as a single CRLF.
    for pos in range(1, len(endings)):
        if not result[pos] and endings[pos - 1] == "\r" and endings[pos] == "\n":
            endings[pos] = "\r\n"
    endings.append("")
    return "".join(line + ending for line, ending in zip(result, endings, strict=True))


def replaced(path: str, text: str, code: str, *, allow_insert: bool = False) -> tuple[str, Change]:
    """The file with the functions of the code in the place of its own, or a ValueError that says why not."""
    suffix = PurePosixPath(path).suffix.casefold()
    shown = _path_label(path)
    original, text, code = text, _lf(text), _lf(code)
    if _CUT.search(code):
        raise ValueError("O código da resposta está abreviado, com partes como “...”. Peça a função inteira.")
    wanted, lines, rows = _places(suffix, code), code.split("\n"), text.split("\n")
    here = _places(suffix, text, whole=True)
    if not wanted:
        raise ValueError("Esse código não tem uma função inteira para trocar.")
    pairs: list[tuple[_Place, _Place | None]] = []
    for new in wanted:
        same = [old for old in here if old.name == new.name and new.owner in ("", old.owner)]
        if not new.owner and (suffix in SCRIPT_SUFFIXES or suffix in {".go", ".rs"}):
            same = [old for old in same if bool(old.owner) == new.member]
        if len(same) > 1:
            raise ValueError(f"{shown} tem {len(same)} funções com o nome {new.name}. Troque à mão, com /copiar.")
        pairs.append((new, same[0] if same else None))
    if not allow_insert and not any(old for _, old in pairs):
        raise ValueError(f"Nenhuma função do código da resposta existe em {shown}.")
    for new, place in pairs:
        if new.shared:
            raise ValueError(f"Há mais código na última linha de {new.name}. Peça a função em linhas separadas.")
        if place and (place.shared or any(other is not place and other.first <= place.last and place.first <= other.last for other in here)):
            raise ValueError(f"{shown} tem outra função na mesma linha de {place.name}. Troque à mão, com /copiar.")
    tabs = sum(row.startswith("\t") for row in rows) > sum(row.startswith("  ") for row in rows)
    edits: list[tuple[int, int, list[str]]] = []  # first line, line after the last, the new lines
    additions: dict[int, list[str]] = {}
    inserted, symbols = [], []
    expected = Counter((old.owner, old.name) for old in here)
    last_old = next((old for _, old in pairs if old), None)
    for new, old in pairs:
        body = lines[new.first - 1:new.last]
        if old:
            owner = old.owner
            edits.append((old.first, old.last + 1, _fitted(body, _indent(rows[old.first - 1]), tabs)))
            last_old = old
        else:
            at, indent, owner = _insertion(suffix, text, rows, here, new, last_old, body)
            extra = additions.setdefault(at, [])
            if extra or at and rows[at - 1].strip() and not rows[at - 1].rstrip().endswith("{"):
                extra.append("")
            extra.extend(_fitted(body, indent, tabs))
            expected[owner, new.name] += 1
            inserted.append((owner, new.name))
        symbols.append((owner, new.name))
    if len(set(symbols)) != len(symbols):
        raise ValueError("Há funções repetidas no código da resposta. Peça uma versão única de cada função.")
    edits.extend((at + 1, at + 1, lines) for at, lines in additions.items())
    changed = _splice(original, rows, edits)
    kept = Counter((item.owner, item.leaf) for item in question_focus.definitions(path, _lf(changed)))
    if expected != kept:
        raise ValueError("O código da resposta não fecha todas as chaves. Peça a função inteira.")
    inside = {number for new, _ in pairs for number in range(new.first, new.last + 1)}
    known = {row.strip() for row in rows}
    left_out = tuple(line.strip() for number, line in enumerate(lines, 1) if number not in inside and not _ONLY_MARKS.fullmatch(line) and not _COMMENT.match(line)
                     and line.strip() not in known and line.strip() != "<?php")
    return changed, Change(path, tuple(symbols), left_out, tuple(inserted))


class _File(NamedTuple):
    """A file as it is in the folder, and how to write it back."""
    path: str
    text: str
    bom: bool

    def contents(self, text: str) -> bytes:
        return text.encode("utf-8-sig" if self.bom else "utf-8")


def _target(session, root: Path, path: str) -> Path:
    policy = policy_for(session.data_dir, root)
    if patching._invalid_path(path) or snapshot.exclusion(path, b"100644", policy.includes) or patching._protected(path):
        raise ValueError(f"{_path_label(path)} está fora do que o ANACONDA pode mudar neste projeto.")
    return root.resolve() / path


def _opened(session, root: Path, path: str) -> _File:
    target = _target(session, root, path)
    try:
        with regular_file(target, single_link=True) as stream:
            data = stream.read(_MAX_FILE + 1)
        if len(data) > _MAX_FILE or b"\0" in data:
            raise ValueError
        text = data.removeprefix(b"\xef\xbb\xbf").decode("utf-8")
    except (OSError, ValueError):
        raise ValueError(f"Não foi possível ler {_path_label(path)} como texto UTF-8.") from None
    return _File(path, text, data.startswith(b"\xef\xbb\xbf"))


def _answer_text(session, root: Path, path: str, *, required: bool = False) -> str | None:
    """Read the file at the revision of the answer. Local edits must not change target selection."""
    context = session.answer_sources
    if context is None:
        return None
    try:
        index = snapshot.inventory(root, path, missing_ok=True, permits=policy_for(session.data_dir, root).includes)
    except (OSError, ValueError):
        index = None
    if index is not None and (index.repo, index.commit) != context.revision:
        raise ValueError("O contexto mudou. Repita a pergunta para conferir a nova seleção.")
    source = None
    if index is not None:
        try:
            if path in index.oversized:
                source, _ = snapshot.oversized_text(index, path, snapshot.MAX_EXCERPT_FILE_BYTES)
            else:
                source = snapshot.read_inventory(index, [path]).files.get(path)
        except (OSError, ValueError):
            pass
    if source is None and (required or path in context.paths):
        raise ValueError(f"Não consegui comparar {_path_label(path)} com o commit da conversa. Pergunte de novo.")
    return source


def _edited_since(session, root: Path, file: _File, change: Change, code: str) -> str:
    """Refuse edits to the target or a change in the set of declarations that could match."""
    # An explicitly named draft may receive new code. Replacing any function needs a baseline.
    source = _answer_text(session, root, file.path, required=change.symbols != change.inserted)
    if source is None:
        return ""
    original, current = _lf(source.removeprefix("\ufeff")), _lf(file.text)
    if original == current:
        return ""
    names, symbols = set(change.names), set(change.symbols)

    def texts(content: str) -> dict:
        rows = physical_lines(content)
        matches = {}
        for item in question_focus.definitions(file.path, content):
            if item.leaf in names:
                key = item.owner, item.leaf
                # Keep every overload. An unrelated class's method counts but its body may change.
                body = rows[item.start - 1:item.last] if key in symbols else None
                matches.setdefault(key, []).append(body)
        return matches
    before, now = texts(original), texts(current)
    edited = next((key[1] for key in (*now, *before) if before.get(key) != now.get(key)), "")
    if not edited and any(owner for owner, _ in change.inserted):
        # A bare method must resolve to the same class before and after the local edit.
        _, previous = replaced(file.path, original, code, allow_insert=True)
        edited = next((name for owner, name in change.inserted if (owner, name) not in previous.inserted), "")
    return edited


def _targets(session, root: Path, suffix: str, code: str, cited: str, number: int) -> list[str]:
    """Respect a citation. Without one, prefer a known declaration to a possible insertion."""
    context = session.answer_sources
    paths = context.paths if context else ()
    found, possible = [], []
    compatible = False
    candidates = (cited,) if cited else dict.fromkeys(paths)
    for path in candidates:
        kind = PurePosixPath(path).suffix.casefold()
        if kind not in _SUFFIXES or suffix and kind not in _related(suffix):
            continue
        if cited and path in paths:
            return [path]
        compatible = True
        if not (wanted := {place.name for place in _places(kind, code)}):
            continue
        if cited:
            try:
                text = _opened(session, root, path).text
            except ValueError:
                continue
        else:
            text = _answer_text(session, root, path)
        if wanted & {item.leaf for item in question_focus.definitions(path, _lf(text.removeprefix("\ufeff")))}:
            found.append(path)
        if not cited:
            possible.append(path)
    if found:
        return found
    if cited:
        raise ValueError(f"Não consegui usar o arquivo citado. Indique o destino com aplique o código {number} em ARQUIVO.")
    if compatible and suffix and not possible:
        raise ValueError("Esse código não tem uma função inteira para trocar.")
    if len(possible) > 1:
        raise ValueError(f"Para inserir a função, indique o arquivo com aplique o código {number} em ARQUIVO.")
    return possible


class Planned(NamedTuple):
    files: dict[str, tuple[_File, str]]  # path -> (the file as it is, its new text)
    changes: list[Change]
    refused: list[tuple[int, str]]  # (number of the code, why it has no place)
    revision: tuple[Path, str]


def _check_insertions(root, path, text, changes):
    """Every later block must preserve the insertions already included in this file's preview."""
    suffix = PurePosixPath(path).suffix.casefold()
    inserted = tuple(symbol for item in changes for symbol in item.inserted)
    if inserted and (suffix in SCRIPT_SUFFIXES or suffix in {".go", ".rs", ".java"}):
        from .typescript_context import insertion_status
        status = insertion_status(root, suffix, _lf(text), inserted)
        if status == "syntax":
            raise ValueError("O arquivo ficaria com um erro de sintaxe. Confira o código e peça a função inteira.")
        if status == "conflict":
            raise ValueError("Não foi possível confirmar um nome único para cada função nova. Confira os nomes e as importações.")
        if status != "ok":
            raise ValueError(f"Não consegui verificar a inserção com o parser de {language_for(path)}. Use /copiar para conferir o código.")


def plan(session, number: int | None = None, path: str = "") -> Planned | None:
    """What the code of the last answer would change, or None when that is a matter for a patch in Python or there is no code."""
    if not session.last_answer:
        return None
    prompt_privacy.check(session.last_answer)
    blocks = _blocks(session.last_answer, complete=True)
    chosen = [(at, block) for at, block in enumerate(blocks, 1) if number in (None, at)]
    kind = PurePosixPath(path).suffix.casefold()
    if not chosen or (kind == ".py" and any(suffix in {"", ".py"} for _, (suffix, *_) in chosen)):
        return None
    if not path and all(suffix == ".py" for _, (suffix, *_) in chosen):
        return None
    root, commit = snapshot.repository_revision(session.repo)
    planned = Planned({}, [], [], (root, commit))
    context = session.answer_sources
    if context and context.revision != planned.revision:
        planned.refused.extend((at, "O contexto mudou. Repita a pergunta para conferir a nova seleção.")
                               for at, (suffix, _, _) in chosen if suffix != ".py")
        return planned
    has_target = bool(path)
    conflicts = set()
    for at, (suffix, code, cited) in chosen:
        if suffix == ".py" and not path:
            continue
        try:
            if path and (kind not in _SUFFIXES or suffix and kind not in _related(suffix)):
                raise ValueError("A linguagem do código não corresponde à do arquivo.")
            try:
                found = [path] if path else _targets(session, root, suffix, code, cited, at)
            except ValueError:
                # A refusal or a choice of file is local even when a Python file is also in scope.
                has_target = True
                raise
            has_target = has_target or bool(found)
            if len(found) != 1:
                raise ValueError("Mais de um arquivo tem uma função com esse nome: " + ", ".join(map(_path_label, found[:4])) + "." if found else "Nenhum arquivo desta conversa tem uma função desse código."
                                 if _places(suffix or ".ts", code) else "Esse código não tem uma função inteira para trocar.")
            file, text = planned.files.get(found[0]) or ((opened := _opened(session, root, found[0])), opened.text)
            changed, change = replaced(found[0], text, code, allow_insert=True)
            if changed == text:
                continue
            prior = [item for item in planned.changes if item.path == change.path]
            if any(set(change.symbols).intersection(item.symbols) for item in prior):
                conflicts.add(change.path)
                raise ValueError(f"A resposta traz mais de uma versão da função. Escolha um bloco com aplique o código {at}.")
            if len(file.contents(changed)) > _MAX_FILE:
                raise ValueError("O arquivo ficaria maior que 1 MiB. Nada foi gravado.")
            _check_insertions(root, change.path, changed, [*prior, change])
            if edited := _edited_since(session, root, file, change, code):
                raise ValueError(f"{edited} mudou em {_path_label(found[0])} depois do commit que o modelo leu. Faça o commit e pergunte de novo.")
        except ValueError as reason:
            planned.refused.append((at, str(reason)))
            continue
        planned.files[found[0]] = (file, changed)
        planned.changes.append(change)
    if conflicts:
        # Each block builds on the preceding diff. Do not keep the first version or edits based on it.
        for target in conflicts:
            del planned.files[target]
        planned.changes[:] = [change for change in planned.changes if change.path not in conflicts]
    if not planned.files and not has_target and (context is None or any(known.casefold().endswith(".py") for known in context.paths)):
        return None  # the conversation is about Python, or about no file
    return planned


def _diff(planned: Planned) -> str:
    parts: list = []
    for path, (file, text) in planned.files.items():
        parts += difflib.unified_diff(_lf(file.text).split("\n"), _lf(text).split("\n"), f"a/{path}", f"b/{path}", lineterm="")
    return "\n".join(parts) + "\n"


def run(session, number: int | None = None, path: str = "") -> bool:
    """Show what changes, ask and write. False when a patch or the model has to answer instead."""
    from .display import Cancelled
    from .patch_ui import _show_diff
    if (planned := plan(session, number, path)) is None:
        if number is not None:
            count = len(answer_ui.codes(session.last_answer))
            if not 1 <= number <= count:
                from .terminal_chat import missing_block
                emit(Note(missing_block(count), "warn"))
                return True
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


def _replace(stream, contents):
    stream.seek(0)
    remaining = memoryview(contents)
    while remaining:
        if not (written := stream.write(remaining)):
            raise OSError(errno.EIO, "short write")
        remaining = remaining[written:]
    stream.truncate()


def _restore(stream, contents) -> bool:
    """Retry on the same handle if Ctrl+C or a temporary write error interrupts rollback."""
    for attempt in range(5):
        try:
            if attempt:
                time.sleep(0.05 * attempt)
            _replace(stream, contents)
            return True
        except (KeyboardInterrupt, OSError):
            continue
    return False


def _exchange(session, root: Path, before, after, *, undoing=False):
    """Read, compare, write and, on failure, restore on the same checked file handles."""
    with ExitStack() as opened:
        streams, touched = {}, []
        for path, contents in before.items():
            target = _target(session, root, path)
            try:
                stream = opened.enter_context(regular_file(target, single_link=True, update=True))
                if stream.read(len(contents) + 1) == contents:
                    streams[path] = stream
                    continue
            except (FileNotFoundError, NotADirectoryError):
                pass
            except OSError as error:
                if error.errno != errno.ELOOP:
                    raise
                raise ValueError(f"{_path_label(path)} está fora do que o ANACONDA pode mudar neste projeto.") from None
            if undoing:
                raise ValueError(f"{_path_label(path)} mudou depois disso, e desfazer apagaria essa mudança. Nada foi gravado.")
            raise ValueError(f"{_path_label(path)} mudou agora há pouco. Nada foi gravado. Tente de novo.")
        try:
            for path, contents in after.items():
                touched.append(path)
                when_free(lambda: _replace(streams[path], contents))
        except BaseException:
            failures = [path for path in reversed(touched) if not _restore(streams[path], before[path])]
            if failures:
                names = ", ".join(map(_path_label, failures))
                raise RuntimeError(f"Não consegui restaurar {names} após a falha de gravação. Confira os arquivos antes de continuar.")
            raise


def write(session, root: Path, planned: Planned) -> None:
    """All the files or none, and only when nobody changed them while the question waited."""
    if root != planned.revision[0] or snapshot.repository_revision(session.repo) != planned.revision:
        raise ValueError("O repositório ou o commit mudou depois da prévia. Nada foi gravado. Confira o código de novo.")
    before = {path: file.contents(file.text) for path, (file, _) in planned.files.items()}
    after = {path: file.contents(text) for path, (file, text) in planned.files.items()}
    _exchange(session, root, before, after)
    session.applied_code = (root, before, after)


def undo(session) -> bool:
    """Put back the files that the last `aplique isso` changed. False when it changed none in this window."""
    if session.applied_code is None:
        return False
    root, before, after = session.applied_code
    if snapshot.repository_root(session.repo) != root:
        raise ValueError("A última alteração foi feita em outro repositório. Volte a ele para desfazer.")
    _exchange(session, root, after, before, undoing=True)
    session.applied_code = None
    emit(Note(f"De volta ao que era antes: {', '.join(map(_path_label, before))}.", "ok"))
    return True


def hint(session) -> str:
    """Offer the operation that would actually be previewed."""
    try:
        planned = plan(session)
    except (OSError, ValueError):
        return ""
    if not planned or not planned.files:
        return ""
    files = ", ".join(map(_path_label, planned.files))
    if any(change.inserts for change in planned.changes):
        return f"Para inserir o código em {files}, escreva aplique isso. O diff aparece antes."
    return f"Para trocar a função em {files}, escreva aplique isso. O diff aparece antes."
