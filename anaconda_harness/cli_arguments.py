"""Build the argument parser and normalize shell and command aliases."""
from __future__ import annotations

import contextlib
import io
import os
import re
from difflib import get_close_matches
from pathlib import Path

from ._version import version_label
from .cli_help import Parser
from .commands import (COMMANDS, ENGLISH_TOPICS, SOURCE_PATH_COMMANDS, SUGGESTION_NAMES, command_name, meant_command,
                       english_alias, parse_command)
from .i18n import usage
from .review import DEFAULT_MODELS, SKILLS
from .static_rules import BY_ID

DEFAULT_MODEL = DEFAULT_MODELS["codex"]


def _choices(values) -> str:
    """Human list of argparse choices for a help text: "a, b or c"."""
    values = list(values)
    return values[0] if len(values) == 1 else ", ".join(values[:-1]) + " or " + values[-1]


def _build_parser() -> Parser:
    parser = Parser(prog="anaconda", allow_abbrev=False)
    parser.add_argument("--version", action="version", version="%(prog)s " + version_label(),
                        help="show the version and exit")
    parser.add_argument("words", nargs="*", metavar="TEXT", help="session command or question for the model")

    mode = parser.section("Modes (choose one)").add_mutually_exclusive_group()
    mode.add_argument("--console", action="store_true", help="open a session and apply an optional initial command")
    mode.add_argument("--encrypt-profile", action="store_true",
                      help="encrypt the profile database with an interactive password. Lost passwords cannot be recovered")
    mode.add_argument("--doctor", action="store_true", help="check the local installation")
    mode.add_argument("--models", action="store_true", help="list Codex models as JSON for ChatGPT login")
    mode.add_argument("--skills", action="store_true", help="list the available review focuses")
    mode.add_argument("--rules", action="store_true", help="list local AST rules")
    mode.add_argument("--attempts", nargs="?", const="", metavar="ATTEMPT_ID",
                      help="view the profile's last 100 review attempts and conversation receipts, or one ID")
    mode.add_argument("--report", metavar="AUDIT_ID", help="retrieve a saved report")
    mode.add_argument("--status", metavar="FINDING_ID", help="view status and history")
    mode.add_argument("--transition", metavar="FINDING_ID", help="record a human decision")
    mode.add_argument("--claims", metavar="AUDIT_ID", help="view the hypothesis graph: suspicions, evidence, and decisions")
    mode.add_argument("--verify-evidence", metavar="AUDIT_ID", help="verify report integrity")
    mode.add_argument("--minimize", type=Path, metavar="JSON", help="minimize a case with recorded results")
    mode.add_argument("--ochiai", type=Path, metavar="JSON", help="rank lines by imported coverage (Ochiai: the more failed tests "
                           "pass through a line, the higher the score)")
    mode.add_argument("--benchmark", type=Path, metavar="RESULTS_JSON", help="score results offline")
    mode.add_argument("--benchmark-cases", action="store_true", help="show corpus cases without the answer key")

    action = parser.section("Repository actions (choose one)").add_mutually_exclusive_group()
    action.add_argument("--plan", action="store_true", help="plan offline")
    action.add_argument("--privacy", action="store_true", help="evaluate locally the batch that would be sent")
    action.add_argument("--analyze", "--forense", "--forensic", action="store_true",
                        help="record a local source analysis and apply AST rules to Python files")
    action.add_argument("--index", action="store_true", help="list the authorized inventory without reading content")
    action.add_argument("--search", metavar="QUERY",
                        help="search text, defs:NAME@PATH or imports:MODULE in the commit. calls:NAME and callers:NAME use Python")
    action.add_argument("--compare", metavar="AUDIT_ID", help="check local source citations and hashes against HEAD")
    action.add_argument("--policy", action="store_true", help="view the profile's scope policy")
    action.add_argument("--set-policy", action="store_true", help="replace the repository scope policy")
    action.add_argument("--prompt", metavar="TEXT", help="send a question and print the answer. For hidden input, use anaconda private")

    repo = parser.section("Repository and selection")
    repo.add_argument("--repo", type=Path, metavar="PATH", help="Git repository for the operation or console")
    repo.add_argument("--scope", metavar="PATH", help="file or directory relative to the repository at HEAD")
    repo.add_argument("--authorized", action="store_true",
                      help="confirm authorization for the scope and, for online audits, sending to the provider")
    repo.add_argument("--include-config", action="store_true",
                      help="include an explicit configuration from HEAD or .github/workflows")
    repo.add_argument("--target", action="append", metavar="PATH",
                      help="prioritize a hypothesis file and its local dependencies. With implement, equivalent to --alvo")
    repo.add_argument("--config-path", action="append", metavar="PATH",
                      help="add a literal configuration to the commit selection")
    repo.add_argument("--case-id", metavar="ID", help="use the context and budget of a saved investigation")

    local = parser.section("Local analysis")
    local.add_argument("--language", "--linguagem", action="append", metavar="NAME",
                       help="filter --forensic, --search, or --index by languages or extensions, such as Rust,Java or .ts")
    local.add_argument("--batch", "--lote", type=int, metavar="N",
                       help="select a source batch for --forensic, --search, or --index, starting at 1")
    local.add_argument("--review-bytes", type=int, metavar="BYTES", help="local analysis byte budget")
    local.add_argument("--rule", choices=BY_ID, action="append", metavar="RULE",
                       help=f"restrict analysis rules ({_choices(BY_ID)}), repeatable")
    local.add_argument("--test-results", type=Path, metavar="JSON_FILE", help="use test coverage from the same commit in the analysis")
    local.add_argument("--slice", type=int, metavar="LINE", help="isolate context around a source line in scope")

    provider = parser.section("Review and provider")
    provider.add_argument("--provider", choices=DEFAULT_MODELS, default="codex", metavar="PROVIDER",
                          help=f"review provider: {_choices(DEFAULT_MODELS)} (default: codex)")
    provider.add_argument("--model", metavar="MODEL", help="model requested from the provider")
    provider.add_argument("--effort", "--esforco", metavar="LEVEL",
                          help="Codex effort advertised in /models. Persistent requires gpt-6.3-astra")
    provider.add_argument("--skill", choices=SKILLS, metavar="FOCUS",
                          help="review focus to apply. See --skills for available focuses")
    provider.add_argument("--budget-bytes", "--budget-tokens", dest="budget_tokens", metavar="BYTES", type=int,
                          default=32_000, help="local prompt budget, one unit per UTF-8 byte (default: 32000)")
    provider.add_argument("--blue", action="store_true",
                          help="request the official Codex Daybreak Blue program (special account access required). "
                               "The provider confirms enablement")
    provider.add_argument("--expect-selection", metavar="SHA256",
                          help="send only the batch and destination identified by the --privacy preview")
    provider.add_argument("--from-line", "--da-linha", type=int, metavar="N",
                          help="start the review excerpt at line N of a single source file")

    lens = parser.section("Lenses")
    lens.add_argument("--lente", "--lens", action="append", metavar="ID",
                      help="apply a family or CWE lens to the review, repeatable")
    lens.add_argument("--lentes-auto", "--auto-lenses", action="store_true",
                      help="select lenses using signals from the authorized inventory")
    lens.add_argument("--cobertura", "--coverage", action="store_true", help="with lenses: show catalog coverage")

    policy = parser.section("Send policy")
    policy.add_argument("--allow-path", action="append", metavar="PATH", help="relative path allowed by the policy, repeatable")
    policy.add_argument("--deny-path", action="append", metavar="PATH", help="relative path excluded by the policy, repeatable")
    policy.add_argument("--send-mode", choices=("allow", "deny"), metavar="MODE",
                        help="provider send policy: allow or deny")

    decisions = parser.section("Decisions and patches")
    decisions.add_argument("--to", metavar="STATE", help="state requested by the operator")
    decisions.add_argument("--note", metavar="NOTE", help="reason for the transition")
    decisions.add_argument("--previa", "--preview", action="store_true",
                           help="with create or implement, plan locally without creating files or sending the request")
    decisions.add_argument("--alvo", action="append", metavar="PATH",
                           help="with implement: limit edits to an existing file in scope, repeatable")
    decisions.add_argument("--novo", "--new-file", action="append", metavar="PATH.py",
                           help="with create or implement, request a new Python module in scope, repeatable")
    decisions.add_argument("--corrigir", "--repair", action="append", metavar="PATCH_ID",
                           help="with implement, repair a rejected proposal while preserving the reviewed tests")
    decisions.add_argument("--testes", "--tests", action="append", metavar="PATH",
                           help="with implement, extra pytest target to test or apply after review, repeatable")
    decisions.add_argument("--yes-i-reviewed", metavar="PATCH_ID",
                           help="with test or apply, confirm the review by repeating the full patch ID")

    output = parser.section("Output and data")
    output.add_argument("--format", choices=("json", "markdown", "text", "sarif", "compact"), metavar="FORMAT",
                        help="json, markdown, text or sarif. Use compact with --search to show only locations")
    output.add_argument("--ledger-dir", type=Path, default=Path(".anaconda"), metavar="DIRECTORY",
                        help="directory where ANACONDA stores reviews (default: .anaconda in the current directory)")
    output.add_argument("--evidence-file", type=Path, metavar="JSON_FILE", help="include evidence records in --claims")
    output.add_argument("--expected-root", metavar="ROOT", help="compare the Merkle root (saved report's fingerprint) with an "
                             "independent copy")
    return parser


TYPO_CUTOFF = 0.75  # "analizar" -> "analisar"; "como funciona" stays a question
TYPO_MAX_WORDS = 3
_HELP_FLAGS = ("-h", "--help")

# Never offered as the fix of a typo: they send, write or change state ("explicar" is not "aplicar").
_NOT_SUGGESTED = {"perguntar", "aplicar", "descartar", "decidir", "classificar", "implementar", "update", "limpar",
                  "exportar", "vincular", "checkpoint", "retomar", "sair", "login", "caso-criar", "caso-evento",
                  "caso-retomar", "caso-vincular", "caso-exportar", "cofre"}
_ID = re.compile(r"(?:audit|finding|investigation|patch|attempt)_[0-9a-f]+|[0-9]+|[0-9a-f]*[0-9][0-9a-f]*",
                 re.IGNORECASE)


def _argument_like(word: str) -> bool:
    """A path, an option or an ID: what follows a command, not the words of a question."""
    return any(mark in word for mark in "/\\.") or word.startswith("-") or bool(_ID.fullmatch(word))


def _command_typo(text: str) -> str | None:
    """The CLI command a short line probably meant, so a typo is not sent to the model as a question.

    Accept a short command with path-like arguments. A preview may contain a whole question.
    """
    words = text.split(maxsplit=TYPO_MAX_WORDS)
    if not words or words[0].startswith(("/", "-")):
        return None
    word = words[0].casefold()
    if len(words) >= 2 and words[1].casefold() in {"preview", "prever", "tokens"}:
        expected = get_close_matches(word, ["budget", "orcamento"], n=1, cutoff=0.8)
        if expected and word != expected[0]:
            return usage("/" + expected[0])[1:]
    if len(words) > TYPO_MAX_WORDS or "?" in text:
        return None
    if not all(_argument_like(word) for word in words[1:]):
        return None
    if command_name(word) in COMMANDS:
        return None
    if len(words) == 1 and (meant := meant_command(word)):
        return meant[1:]
    allowed = [name[1:] for name in SUGGESTION_NAMES if command_name(name)[1:] not in _NOT_SUGGESTED]
    close = get_close_matches(word, allowed, n=1, cutoff=TYPO_CUTOFF)
    return usage("/" + close[0])[1:] if close else None


class _CommandTypo(ValueError):
    """A short positional line that looks like a mistyped command: nothing is sent."""


def _reject_typo(args, question: str) -> None:
    """Right before a positional line would go to the model: stop if it looks like a mistyped command."""
    if args.prompt is None and (typo := _command_typo(question)):
        if "/" + typo in ENGLISH_TOPICS:
            raise _CommandTypo(f"Unknown command: {question.split()[0]}. Did you mean anaconda {typo}? "
                               'To ask the model, use anaconda --prompt "..."')
        raise _CommandTypo(f"Comando desconhecido: {question.split()[0]}. Você quis dizer anaconda {typo}? "
                           'Para perguntar ao modelo, use anaconda --prompt "..."')


# Git Bash (MSYS) turns "/ajuda" into "<install root>/ajuda" before Python sees it. Only the real
# install root counts (from the MSYS environment), never a folder that merely happens to be called "git".
_MSYS_ROOT_VARIABLES = ("EXEPATH", "MSYSTEM_PREFIX", "MINGW_PREFIX")
_WINDOWS_ABSOLUTE = re.compile(r"[A-Za-z]:/")
_MSYS_SUBDIRS = {"bin", "usr", "mingw32", "mingw64", "ucrt64", "clang32", "clang64", "clangarm64"}


def _msys_roots() -> tuple[str, ...]:
    """Install roots under MSYS: each variable and, for ``.../bin`` or ``.../mingw64``, its parent."""
    if not os.environ.get("MSYSTEM"):
        return ()
    roots = []
    for variable in _MSYS_ROOT_VARIABLES:
        value = os.environ.get(variable, "").replace("\\", "/").rstrip("/")
        if not _WINDOWS_ABSOLUTE.match(value):
            continue
        roots.append(value)
        parent, _, last = value.rpartition("/")
        if last.casefold() in _MSYS_SUBDIRS and len(parent) > 2:
            roots.append(parent)
    return tuple(dict.fromkeys(roots))


def _msys_name(word: str) -> str | None:
    """The name after the install root in a Git Bash conversion of ``/name``, or None."""
    word = word.replace("\\", "/")
    for root in _msys_roots():
        rest = word[len(root) + 1:]
        if word[:len(root) + 1].casefold() == root.casefold() + "/" and re.fullmatch(r"[\w-]+", rest):
            return rest
    return None


def _undo_msys_words(words: list[str]) -> list[str]:
    """The positional words with ``/command`` restored: the first word, and the topics of ``ajuda``.

    Option values never reach here (argparse already separated them). A converted path that is not a
    command is refused before anything could be sent.
    """
    if not words:
        return words
    name = _msys_name(words[0])
    if name is None:
        first = words[0]
    elif command_name(name) in COMMANDS:
        first = "/" + name
    else:
        # Never "use anaconda NAME": an unknown NAME without slash would go to the model as a question.
        typo = _command_typo(name)
        if not typo:
            raise _CommandTypo(f"Unknown command: /{name}. Use anaconda help to see commands.")
        if "/" + typo in ENGLISH_TOPICS:
            raise _CommandTypo(f"Unknown command: /{name}. Did you mean anaconda {typo}? Use anaconda help.")
        hint = f" Você quis dizer anaconda {typo}?"
        raise _CommandTypo(f"Comando desconhecido: /{name}.{hint} Use anaconda ajuda para ver os comandos.")
    rest = list(words[1:])
    if command_name(first) == "/ajuda":
        rest = [f"/{topic}" if (topic := _msys_name(word)) is not None and command_name(topic) in COMMANDS
                else word for word in rest]
    return [first, *rest]


def _cli_alias(words: list[str] | None) -> list[str] | None:
    """Recognize an explicit shell verb. Leave quoted sentences and option values intact."""
    # Joining positional words for the console parser would strip significant path whitespace.
    if words and len(words) == 2 and command_name(words[0]) in SOURCE_PATH_COMMANDS:
        value = words[1]
        if value != value.strip() or value.startswith("'") and not value.endswith("'") and "':" not in value:
            words = [words[0], f'"{value}"']
    if words and len(words) > 1 and not words[0].startswith(("/", "-")):
        # Let the console parser distinguish "skills off" from "skills available for testing?".
        if english_alias(words[0]) == "/skills" and not _argument_like(words[1]):
            return words
        if (english_alias(words[0]) or command_name(words[0]) in {"/criar", "/implementar", "/buscar"}
                or (command_name(words[0]) == "/analisar" and len(words) == 2)
                or (command_name(words[0]) in COMMANDS and all(_argument_like(word) for word in words[1:]))):
            return ["/" + words[0], *words[1:]]
    return words


def _command_help(argv: list[str]) -> list[str]:
    """``anaconda [opções] COMANDO ... --help`` is ``anaconda ajuda COMANDO``: the command's help, not the global one.

    The flag counts anywhere after the command; before any command it stays the global help.
    """
    flags = [index for index, word in enumerate(argv) if word in _HELP_FLAGS]
    if not flags:
        return argv
    rest = [word for word in argv if word not in _HELP_FLAGS]
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            words = _build_parser().parse_known_intermixed_args(rest)[0].words
        restored = _cli_alias(_undo_msys_words(words))
        command = parse_command(" ".join(restored)) if restored else None
    except (SystemExit, ValueError):
        return argv
    if not restored or command is None or argv.index(words[0]) > flags[-1]:
        return argv
    if "/" + restored[0].removeprefix("/").casefold() in ENGLISH_TOPICS:
        return ["help", restored[0]]
    return ["ajuda", command[0]]
