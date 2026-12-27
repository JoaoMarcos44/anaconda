"""Render untrusted text in a terminal."""
from dataclasses import dataclass
import errno
import os
import sys
import unicodedata

from . import lazy_re as re
from .i18n import language, tr


def whole_characters(line: str, *, strict: bool = False) -> str:
    """Join UTF-16 pairs split across Windows input events. Private input rejects lone halves."""
    if line.isascii() or not re.search(r"[\ud800-\udfff]", line):
        return line
    return line.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "strict" if strict else "replace")


def safe_text(value: object, *, keep_newlines: bool = False) -> str:
    text = str(value)
    # Printable strings cannot contain any of the controls escaped below.
    # Keep the precise existing policy for other whitespace and private-use characters.
    if type(text) is str and text.isprintable():
        return text
    result = []
    for char in text:
        code = ord(char)
        if keep_newlines and char == "\n":
            result.append(char)
        elif code < 32 or 127 <= code < 160 or unicodedata.category(char) in {"Cf", "Cs", "Zl", "Zp"}:
            result.append(f"\\u{code:04x}" if code <= 0xFFFF else f"\\U{code:08x}")
        else:
            result.append(char)
    return "".join(result)


def readable(value: object) -> str:
    """Text people read (answers, /ler, diffs): CRLF as LF and tabs as spaces, before ``safe_text``.

    A loose ``\\r`` and every other control stay for ``safe_text`` to escape.
    """
    return str(value).replace("\r\n", "\n").expandtabs(4)


def kilobytes(number: int) -> str:
    """``4,2 KB``, ``4.2 KB`` in English (``32 KB`` when round); below 1000, ``N bytes``."""
    if number < 1000:
        return f"{number} bytes"
    shown = f"{number / 1000:.1f}".removesuffix(".0")
    return f"{shown if language() == 'en' else shown.replace('.', ',')} KB"


_GIT_ERRORS = {
    "Git command failed": "O Git não conseguiu ler o repositório. Confira se a pasta é um repositório Git com pelo "
                          "menos um commit (git log).",
    "Git operation timed out": "O Git demorou demais para responder. Tente de novo.",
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
    **{("partial", console): "Este clone é parcial e não tem todos os arquivos deste commit ou dos anteriores. Rode git fetch --refetch --no-filter e tente de novo." for console in (True, False)},
    **{("bare", console): "Este é um repositório bare, só com o histórico. Clone-o em outra pasta com git clone e abra o ANACONDA lá." for console in (True, False)},
}
_HISTORY_HINT = {True: " Use /history.", False: " Use anaconda history --repo PATH to see the available IDs."}
_FINDINGS_HINT = {True: " Use /achados para ver os IDs.",
                  False: " Use anaconda achados ID_DA_ANÁLISE --repo CAMINHO para ver os IDs."}
_SCOPE_HINT = {True: "Use um caminho dentro do repositório (ex.: src). Para outro repositório: /repo CAMINHO.",
               False: "Use um caminho dentro do repositório (ex.: src). "
                      "Para outro repositório: anaconda analisar --repo CAMINHO --authorized."}
# Validation texts of the snapshot (kept as raised; only people read these).
_SCOPE_ERRORS = ("scope must be a relative POSIX path", "scope may not traverse parents")


_UNKNOWN = re.compile(r"Comando desconhecido\.(?: Você quis dizer (/\S+)\?)? Digite /ajuda\.")
_UNKNOWN_ENGLISH = re.compile(r"Unknown command\. Did you mean /([\w-]+)\? Use /help for examples\.")

# Case and checkpoint errors are raised in English by the ledger; people read them in Portuguese (key: console).
_STALE = "O caso está desatualizado (commit ou política mudou). Confira {case}."
_CASE_ERRORS = {
    "unknown investigation ID": {True: "ID de caso não encontrado. Use /casos para ver os IDs.",
                                 False: "ID de caso não encontrado. Use anaconda casos --repo CAMINHO para ver os IDs."},
    "no session checkpoint for this repository": {
        True: "Nenhum checkpoint neste repositório. Salve um com /checkpoint.",
        False: "Nenhum checkpoint neste repositório. Salve um com anaconda checkpoint --repo CAMINHO."},
    "investigation is paused": {True: "O caso está pausado. Use /caso-retomar ID.",
                                False: "O caso está pausado. Use anaconda caso-retomar ID --repo CAMINHO."},
    "investigation is completed": {True: "O caso está concluído. Use /caso-retomar ID para reabri-lo.",
                                   False: "O caso está concluído. Use anaconda caso-retomar ID --repo CAMINHO."},
    "investigation is completed; resume it first": {
        True: "O caso está concluído. Use /caso-retomar ID antes de pausá-lo.",
        False: "O caso está concluído. Use anaconda caso-retomar ID --repo CAMINHO antes de pausá-lo."},
    **{text: {True: _STALE.format(case="/caso"), False: _STALE.format(case="anaconda caso ID --repo CAMINHO")}
       for text in ("stale investigation: commit or policy changed; explicitly rebase first",
                    "stale investigation must be rebased before resuming",
                    "stale investigation cannot start an attempt",
                    "stale investigation cannot reuse evidence or paths")},
    "investigation revision limit exceeded": {flag: "O caso atingiu o limite de revisões registradas."
                                              for flag in (True, False)},
    "audit link limit exceeded": {flag: "O caso atingiu o limite de auditorias vinculadas." for flag in (True, False)},
    "attempt link limit exceeded": {flag: "O caso atingiu o limite de tentativas vinculadas." for flag in (True, False)},
    "audit belongs to a different investigation": {flag: "A auditoria pertence a outro caso." for flag in (True, False)},
    "audit repository or scope differs": {flag: "A auditoria é de outro repositório ou escopo."
                                          for flag in (True, False)},
    "repository differs from investigation": {True: "O caso é de outro repositório. Use /repo com o repositório do caso.",
                                              False: "O caso é de outro repositório. Use --repo com o repositório do caso."},
    "investigation scope differs from checkpoint scope": {flag: "O escopo do caso difere do escopo do checkpoint."
                                                          for flag in (True, False)},
    "request ID already used for a different event": {
        flag: "Este request_id já foi usado em outro evento. Use um novo." for flag in (True, False)},
    "invalid investigation event": {flag: "Evento de caso inválido. Confira type e os campos do evento: set (fields), pause (stop_reason, next_action), "
              "complete (reason), resume ou rebase (authorized)."
                                    for flag in (True, False)},
}
# Provider failures (codex.py, processes.py, executables.py keep their text; only the reading changes).
_TIMEOUT = re.compile(r"(Codex|Claude Code) excedeu o limite de execução\.")
# Only the request itself (the prompt was being sent) gets the hint to send less; a check gets a neutral one.
_TIMEOUT_HINT = {
    (True, True): " Nada entrou na conversa. ↑ recupera a pergunta; para enviar menos, use /escopo ou /orcamento.",
    (True, False): " Para enviar menos, use /escopo ou /orcamento.",
    (False, True): " Para enviar menos, use --scope ou --budget-tokens.",
    (False, False): " Para enviar menos, use --scope ou --budget-tokens.",
}
_TIMEOUT_NEUTRAL = {True: " Tente de novo; veja /diagnostico.", False: " Tente de novo; veja anaconda diagnostico."}
# An answer that did not arrive whole. The exact reason stays in the exception, and it does not help who asked.
_NO_WHOLE_ANSWER = {
    **dict.fromkeys(("Evento JSONL inválido do Codex.", "Sequência de eventos inválida do Codex.", "Evento sem tipo textual do Codex.", "Evento fora do protocolo documentado de codex exec.",
                     "O Codex não confirmou o fim da revisão no fluxo JSONL.", "Resposta final do Codex ausente, inválida ou grande demais.", "A resposta final do Codex contém UTF-8 inválido.",
                     "Resposta final do Codex vazia."), "Codex"),
    **dict.fromkeys(("Evento JSON inválido do Claude Code.", "Fluxo de eventos inválido do Claude Code.", "Evento adicional após o resultado do Claude Code.", "Mensagem inválida do Claude Code.",
                     "Blocos inválidos na mensagem do Claude Code.", "Tipo de bloco desconhecido do Claude Code.", "Bloco textual inválido do Claude Code.", "Evento fora da revisão textual do Claude Code.",
                     "O Claude Code encerrou sem um resultado final.", "O Claude Code não concluiu a revisão textual."), "Claude Code"),
}
# What a failure of the client suggests in the console, and the same step in the shell.
_IN_SHELL = (("Use /modelo ", "Use --model "), ("use /provedor claude-code.", "use --provider claude-code."), ("Use /modelos para", "Use anaconda modelos para"),
             ("Use /limpar para recomeçar a conversa ou diminua /orcamento.", "Diminua --budget-bytes."),
             ("Use /login sign-in to try again.", "Run anaconda login sign-in again."), ("Use /login device to try again.", "Run anaconda login device again."),
             ("Try again with /login sign-in, or use /login device to sign in with a code.", "Run anaconda login sign-in again, or anaconda login device to sign in with a code."))
_LOGIN_HINT = re.compile(r"Use /login entrar[^.]*\.")
_CHECKSUM = "O executável de Codex difere do checksum esperado."
_CHECKSUM_NOTE = " Comum após atualizar o Codex. Nada foi enviado."
_CHECKSUM_HINT = {True: _CHECKSUM_NOTE + " Veja /diagnostico.", False: _CHECKSUM_NOTE + " Veja anaconda diagnostico."}


@dataclass(frozen=True)
class ErrorContext:
    """Where an error is shown: a conversation question, the doctor screen, and a timeout's own deadline.

    ``timeout_seconds``/``timeout_stage`` come from ``processes.capture`` (``request`` or ``check``).
    """
    conversation: bool = False
    in_doctor: bool = False
    timeout_seconds: int | None = None
    timeout_stage: str | None = None
    read_refusal: str | None = None  # reader: control, encoding, type or size

    @classmethod
    def of(cls, exc, **kwargs) -> "ErrorContext":
        return cls(conversation=getattr(exc, "during_conversation", False),
                   timeout_seconds=getattr(exc, "timeout_seconds", None),
                   timeout_stage=getattr(exc, "timeout_stage", None),
                   read_refusal=getattr(exc, "read_refusal", None), **kwargs)


_READ_REFUSALS = {
    "control": {flag: "Arquivo recusado: contém caracteres de controle que poderiam alterar o terminal."
                for flag in (True, False)},
    "encoding": {flag: "Arquivo recusado: o conteúdo não está em UTF-8." for flag in (True, False)},
    "type": {True: "Tipo de arquivo não legível por /ler (aceitos: código-fonte como .py, .js, .go, .java; "
                   ".json, .toml e .yaml com /config on e o arquivo como escopo).",
             False: "Tipo de arquivo não legível por anaconda ler (aceitos: código-fonte como .py, .js, .go, .java; "
                    ".json, .toml e .yaml com --include-config e o arquivo como escopo)."},
}


def _provider_error(text: str, *, console: bool, context: ErrorContext) -> str:
    conversation = context.conversation
    if timeout := _TIMEOUT.fullmatch(text):
        seconds = context.timeout_seconds
        waited = f"em {seconds} s" if isinstance(seconds, int) and seconds > 0 else "no prazo"
        hint = (_TIMEOUT_HINT[(console, conversation)] if context.timeout_stage == "request"
                else _TIMEOUT_NEUTRAL[console])
        return f"O {timeout.group(1)} não respondeu {waited}." + hint
    if client := _NO_WHOLE_ANSWER.get(text):
        if console:
            return f"O {client} terminou sem uma resposta completa. Tente de novo. Se continuar, veja /diagnostico."
        return f"O {client} terminou sem uma resposta completa. Tente de novo. Se continuar, veja anaconda diagnostico."
    if conversation:  # the same failure, told as a conversation (not a review or an audit)
        text = text.replace("falha durante a revisão.", "falha durante a conversa.")
    if text.startswith(_CHECKSUM):
        text += _CHECKSUM_NOTE if context.in_doctor else _CHECKSUM_HINT[console]
    if not console:
        text = _LOGIN_HINT.sub("Rode anaconda login entrar.", text).replace("Use /update ", "Use anaconda update ")
        for typed, option in _IN_SHELL:
            text = text.replace(typed, option)
        text = text.replace("Use /provedor claude-code para", "Use --provider claude-code para").replace(", /analisar para as regras", ", anaconda analisar para as regras")
    return text


class Cancelled(ValueError):
    """A confirmation the person declined: the console shows it as information, the exit code stays an error."""


class InterruptedRecovery(KeyboardInterrupt):
    """A cancelled attempt to finish writing a patch that is already partially present."""


def repository_hint(repo, *, console: bool) -> str | None:
    """Why Git failed in ``repo`` when the folder says it (not Git, no commit yet, not all the files); None otherwise."""
    from .snapshot import incomplete_kind, repository_state  # lazy: snapshot is heavier than this module
    state = repository_state(repo)
    return _REPO_STATE.get((incomplete_kind(repo, state) or state, console))


_FILE_ERROR = re.compile(r"""\[(?:Errno|WinError) (\d+)\] ([^:]+)(?:: (?:'|")(.+)(?:'|"))?""")
_FILE_ERRORS = {errno.ENOENT: "File not found", errno.EACCES: "Permission denied", errno.EISDIR: "This is a folder, not a file",
                errno.ENOTDIR: "A part of this path is not a folder", errno.ENOSPC: "The disk is full", errno.EROFS: "The disk is read-only"}
_WINDOWS_ERRORS = {2: "File not found", 3: "File not found", 5: "Permission denied", 19: "The disk is read-only", 32: "Another program is using this file",
                   33: "Another program is using this file", 39: "The disk is full", 112: "The disk is full", 206: "This path is too long for Windows"}


def human_error(text: str, **options) -> str:
    """The message people read for an error, in the interface language (see ``source_error``)."""
    from . import shell_hints
    shown = tr(source_error(text, **options))
    return shown if options["console"] else shell_hints.spelled(shown)


def source_error(text: str, *, console: bool, repo=None, conversation: bool = False, in_doctor: bool = False,
                 context: ErrorContext | None = None) -> str:
    """Presentation of an error message: Portuguese for Git's, and the next step where it was typed.

    The exception and its text stay as raised; only what people read changes. With ``repo``, a generic
    Git failure names its cause when the folder shows it; ``conversation`` tells a provider failure as one of
    the conversation; ``context`` (``ErrorContext.of(exc)``) adds what the exception carries for display.
    """
    if context is None:
        context = ErrorContext(conversation=conversation, in_doctor=in_doctor)
    if match := re.fullmatch(r"A pergunta excede o orçamento de (\d+) bytes UTF-8\.", text):
        return f"Question exceeds the limit of {match[1]} UTF-8 bytes. Shorten the question and try again."
    if text == "O prompt excede o orçamento. Reduza a pergunta ou ajuste /orcamento.":
        budget_hint = "adjust /budget" if console else "check anaconda budget and set --budget-bytes"
        return f"Prompt exceeds the local budget. Shorten the question or {budget_hint}."
    if text == "Uma mensagem contém um possível segredo. Edite a pergunta ou use /limpar.":
        return "Possible sensitive data in a message. Edit the question" + (" or use /clear." if console else ".")
    if text == "Git executable not found in absolute PATH entries":
        return ("O Git não foi encontrado. Rode winget install --id Git.Git em um terminal, abra outro terminal e tente de novo." if os.name == "nt" else
                "O Git não foi encontrado. Instale o Git e confira com git --version.")
    if text == "Cancelado. Nada foi enviado.":
        return "Cancelled. Nothing was sent."
    if text == "Arquivo indisponível no escopo permitido.":
        if context.read_refusal == "size":
            from .reader import MAX_READ_BYTES
            return f"O arquivo excede o limite de {MAX_READ_BYTES // 1024} KiB da leitura local."
        if context.read_refusal in _READ_REFUSALS:
            return _READ_REFUSALS[context.read_refusal][console]
        return text + " Use /indexar para listar os arquivos."
    if text in _CASE_ERRORS:
        return _CASE_ERRORS[text][console]
    if text == "Git command failed" and repo is not None and (hint := repository_hint(repo, console=console)):
        return hint
    if text in ("Git tree exceeds entry limit", "Git tree exceeds byte limit"):
        from .snapshot import MAX_TREE_BYTES, MAX_TREE_ENTRIES
        limit = MAX_TREE_ENTRIES if text.endswith("entry limit") else f"{MAX_TREE_BYTES // (1024 * 1024)} MB de nomes"
        return _TOO_MANY.format(limit=limit, scope="/escopo" if console else "--scope")
    if (match := _FILE_ERROR.fullmatch(text)) and (known := (_WINDOWS_ERRORS if text.startswith("[Win") else _FILE_ERRORS).get(int(match[1]))):
        return f"{known}: {match[3]}" if match[3] else f"{known}."
    text = _SCOPE_HINT[console] if text in _SCOPE_ERRORS else _GIT_ERRORS.get(text, text)
    text = _provider_error(text, console=console, context=context)
    if not console and text == "Unknown command. Use /help to see commands.":
        return "Unknown command. Use anaconda help to see commands."
    if not console and (match := _UNKNOWN_ENGLISH.fullmatch(text)):
        return f"Unknown command. Did you mean anaconda {match[1]}? Use anaconda help."
    if not console and (unknown := _UNKNOWN.fullmatch(text)):  # the shell spelling: no slash
        hint = f" Você quis dizer anaconda {unknown.group(1)[1:]}?" if unknown.group(1) else ""
        return f"Comando desconhecido.{hint} Use anaconda ajuda."
    if text.startswith("ID de análise não encontrado: ") and text.endswith(".") and "Use " not in text:
        text = text.replace("ID de análise não encontrado: ", "Analysis ID not found: ", 1) + _HISTORY_HINT[console]
    elif text.startswith("ID do achado não encontrado: ") and text.endswith(".") and "Use " not in text:
        text += _FINDINGS_HINT[console]
    return text


def activity(message: str) -> None:
    """Acknowledge slow commands on an interactive terminal without affecting JSON or pipes."""
    from . import motion  # lazy: motion imports theme, which imports this module
    if motion.announce(message):  # the active progress line shows the message under its lock
        return
    if sys.stderr.isatty():
        print(safe_text(tr(message)), file=sys.stderr, flush=True)


def print_answer(answer: str) -> None:
    text = safe_text(readable(answer), keep_newlines=True)
    encoding = getattr(sys.stdout, "encoding", None)
    if encoding and not sys.stdout.isatty():
        text = text.encode(encoding, errors="backslashreplace").decode(encoding)
    print(text)
