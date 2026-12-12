"""Render untrusted text in a terminal."""
import re
import sys
import unicodedata


def safe_text(value: object, *, keep_newlines: bool = False) -> str:
    result = []
    for char in str(value):
        code = ord(char)
        if keep_newlines and char == "\n":
            result.append(char)
        elif code < 32 or 127 <= code < 160 or unicodedata.category(char) in {"Cf", "Cs", "Zl", "Zp"}:
            result.append(f"\\u{code:04x}" if code <= 0xFFFF else f"\\U{code:08x}")
        else:
            result.append(char)
    return "".join(result)


_GIT_ERRORS = {
    "Git command failed": "O Git não conseguiu ler o repositório. Confira se a pasta é um repositório Git com pelo "
                          "menos um commit (git log).",
    "Git operation timed out": "O Git demorou demais para responder. Tente de novo.",
    "Git executable not found in absolute PATH entries": "O Git não foi encontrado. Instale o Git e confira com "
                                                         "git --version.",
    "Git tree command failed": "O Git não conseguiu listar os arquivos do commit.",
    "Git tree could not be read": "O Git não conseguiu listar os arquivos do commit.",
    "O repositório ainda não tem commits; faça um commit antes de escolher a pasta.":
        "O repositório ainda não tem commits. Rode git add . e git commit -m inicial.",
}
_TOO_MANY = "O repositório tem arquivos demais para ler de uma vez (limite de {limit}). Use {scope} PASTA para focar uma parte."
_REPO_STATE = {
    ("none", True): "Esta pasta não é um repositório Git. Use /repo CAMINHO ou rode git init.",
    ("none", False): "Esta pasta não é um repositório Git. Use --repo CAMINHO ou rode git init.",
    ("empty", True): "O repositório ainda não tem commits. Rode git add . e git commit -m inicial.",
    ("empty", False): "O repositório ainda não tem commits. Rode git add . e git commit -m inicial.",
}
_HISTORY_HINT = {True: " Use /historico.", False: " Use anaconda historico --repo CAMINHO para ver os IDs."}
_FINDINGS_HINT = {True: " Use /achados para ver os IDs.",
                  False: " Use anaconda achados ID_DA_ANÁLISE --repo CAMINHO para ver os IDs."}
_SCOPE_HINT = {True: "Use um caminho dentro do repositório (ex.: src). Para outro repositório: /repo CAMINHO.",
               False: "Use um caminho dentro do repositório (ex.: src). "
                      "Para outro repositório: anaconda analisar --repo CAMINHO --authorized."}
# Validation texts of the snapshot (kept as raised; only people read these).
_SCOPE_ERRORS = ("scope must be a relative POSIX path", "scope may not traverse parents")


_UNKNOWN = re.compile(r"Comando desconhecido\.(?: Você quis dizer (/\S+)\?)? Digite /ajuda\.")


class Cancelado(ValueError):
    """A confirmation the person declined: the console shows it as information, the exit code stays an error."""


def repository_hint(repo, *, console: bool) -> str | None:
    """Why Git failed in ``repo`` when the folder says it (not Git, no commit yet); None otherwise."""
    from .snapshot import repository_state  # lazy: snapshot is heavier than this module
    return _REPO_STATE.get((repository_state(repo), console))


def human_error(text: str, *, console: bool, repo=None) -> str:
    """Presentation of an error message: Portuguese for Git's, and the next step where it was typed.

    The exception and its text stay as raised; only what people read changes. With ``repo``, a generic
    Git failure names its cause when the folder shows it.
    """
    if text == "Git command failed" and repo is not None and (hint := repository_hint(repo, console=console)):
        return hint
    if text in ("Git tree exceeds entry limit", "Git tree exceeds byte limit"):
        from .snapshot import MAX_TREE_BYTES, MAX_TREE_ENTRIES
        limit = MAX_TREE_ENTRIES if text.endswith("entry limit") else f"{MAX_TREE_BYTES // (1024 * 1024)} MB de nomes"
        return _TOO_MANY.format(limit=limit, scope="/escopo" if console else "--scope")
    text = _SCOPE_HINT[console] if text in _SCOPE_ERRORS else _GIT_ERRORS.get(text, text)
    if not console and (unknown := _UNKNOWN.fullmatch(text)):  # the shell spelling: no slash
        hint = f" Você quis dizer anaconda {unknown.group(1)[1:]}?" if unknown.group(1) else ""
        return f"Comando desconhecido.{hint} Use anaconda ajuda."
    if text.startswith("ID de análise não encontrado: ") and text.endswith(".") and "Use " not in text:
        text += _HISTORY_HINT[console]
    elif text.startswith("ID do achado não encontrado: ") and text.endswith(".") and "Use " not in text:
        text += _FINDINGS_HINT[console]
    return text


def activity(message: str) -> None:
    """Acknowledge slow commands on an interactive terminal without affecting JSON or pipes."""
    from . import motion  # lazy: motion imports theme, which imports this module
    if motion.announce(message):  # the snake on screen shows it on its own line, under its lock
        return
    if sys.stderr.isatty():
        print(safe_text(message), file=sys.stderr, flush=True)


def print_answer(answer: str) -> None:
    text = safe_text(answer, keep_newlines=True)
    encoding = getattr(sys.stdout, "encoding", None)
    if encoding and not sys.stdout.isatty():
        text = text.encode(encoding, errors="backslashreplace").decode(encoding)
    print(text)
