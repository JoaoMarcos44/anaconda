"""Build the argument parser and normalize shell and command aliases."""
from __future__ import annotations

import contextlib
import io
import os
import re
from difflib import get_close_matches
from pathlib import Path

from .cli_help import Parser
from .commands import (COMMANDS, ENGLISH_COMMANDS, PORTUGUESE_NAMES, SOURCE_PATH_COMMANDS, command_name,
                       english_alias, parse_command)
from .local_tools import package_version
from .review import DEFAULT_MODELS, SKILLS
from .static_rules import BY_ID

DEFAULT_MODEL = DEFAULT_MODELS["codex"]
_AUTHORIZE_ANALYSIS = "Para analisar outro repositório, acrescente --authorized (confirma que você pode ler esse código)."


def _choices(values) -> str:
    """Human list of argparse choices for a help text: "a, b ou c"."""
    values = list(values)
    return values[0] if len(values) == 1 else ", ".join(values[:-1]) + " ou " + values[-1]


def _build_parser() -> Parser:
    parser = Parser(prog="anaconda", allow_abbrev=False)
    parser.add_argument("--version", action="version", version="%(prog)s " + (package_version() or "(checkout local)"),
                        help="mostrar a versão e sair")
    parser.add_argument("words", nargs="*", metavar="TEXTO", help="comando da sessão ou pergunta ao modelo")

    mode = parser.section("Modos (escolha um)").add_mutually_exclusive_group()
    mode.add_argument("--console", action="store_true", help="abrir uma sessão e aplicar um comando inicial opcional")
    mode.add_argument("--doctor", action="store_true", help="conferir a instalação local")
    mode.add_argument("--skills", action="store_true", help="listar os focos de revisão disponíveis")
    mode.add_argument("--rules", action="store_true", help="listar regras AST locais")
    mode.add_argument("--attempts", nargs="?", const="", metavar="ATTEMPT_ID",
                      help="consultar as últimas 100 tentativas de revisão e recibos de conversa do perfil ou um ID")
    mode.add_argument("--report", metavar="AUDIT_ID", help="recuperar relatório salvo")
    mode.add_argument("--status", metavar="FINDING_ID", help="consultar estado e histórico")
    mode.add_argument("--transition", metavar="FINDING_ID", help="registrar decisão humana")
    mode.add_argument("--claims", metavar="AUDIT_ID", help="consultar o grafo de hipóteses: o que foi suspeitado, com quais evidências e decisões")
    mode.add_argument("--verify-evidence", metavar="AUDIT_ID", help="verificar a integridade do relatório")
    mode.add_argument("--minimize", type=Path, metavar="JSON", help="reduzir um caso com resultados registrados")
    mode.add_argument("--ochiai", type=Path, metavar="JSON", help="classificar linhas pela cobertura importada (Ochiai: quanto mais testes "
                           "reprovados passam pela linha, maior a nota)")
    mode.add_argument("--benchmark", type=Path, metavar="RESULTADOS_JSON", help="pontuar resultados offline")
    mode.add_argument("--benchmark-cases", action="store_true", help="mostrar os casos do corpus sem o gabarito")

    action = parser.section("Ações no repositório (escolha uma)").add_mutually_exclusive_group()
    action.add_argument("--plan", action="store_true", help="planejar em modo offline")
    action.add_argument("--privacy", action="store_true", help="avaliar localmente o lote que seria enviado")
    action.add_argument("--analyze", action="store_true", help="registrar uma análise AST local pelo catálogo de regras")
    action.add_argument("--index", action="store_true", help="listar o inventário autorizado sem ler o conteúdo")
    action.add_argument("--search", metavar="CONSULTA", help="search text, calls:NAME or callers:NAME in the local commit")
    action.add_argument("--compare", metavar="AUDIT_ID", help="conferir citações salvas contra HEAD")
    action.add_argument("--policy", action="store_true", help="consultar política de escopo do perfil")
    action.add_argument("--set-policy", action="store_true", help="substituir política de escopo do repositório")
    action.add_argument("--prompt", metavar="TEXTO", help="enviar uma pergunta e imprimir a resposta")

    repo = parser.section("Repositório e seleção")
    repo.add_argument("--repo", type=Path, metavar="CAMINHO", help="repositório Git da operação ou do console")
    repo.add_argument("--scope", metavar="CAMINHO", help="arquivo ou diretório relativo ao repositório em HEAD")
    repo.add_argument("--authorized", action="store_true",
                      help="confirmar autorização do escopo e, na auditoria online, do envio ao provedor")
    repo.add_argument("--include-config", action="store_true",
                      help="incluir uma configuração explícita de HEAD ou .github/workflows")
    repo.add_argument("--target", action="append", metavar="CAMINHO",
                      help="priorizar um arquivo da hipótese e suas dependências locais")
    repo.add_argument("--config-path", action="append", metavar="CAMINHO",
                      help="acrescentar uma configuração literal à seleção do commit")
    repo.add_argument("--case-id", metavar="ID", help="usar o contexto e o orçamento de uma investigação persistida")

    local = parser.section("Análise local")
    local.add_argument("--review-bytes", type=int, metavar="BYTES", help="orçamento em bytes de fonte da análise AST")
    local.add_argument("--rule", choices=BY_ID, action="append", metavar="REGRA",
                       help=f"restringir regras da análise ({_choices(BY_ID)}), repetível")
    local.add_argument("--test-results", type=Path, metavar="ARQUIVO_JSON", help="usar cobertura de testes do mesmo commit na análise")
    local.add_argument("--slice", type=int, metavar="LINHA", help="isolar o contexto de uma linha Python ou Java no escopo")

    provider = parser.section("Revisão e provedor")
    provider.add_argument("--provider", choices=DEFAULT_MODELS, default="codex", metavar="PROVEDOR",
                          help=f"provedor da revisão: {_choices(DEFAULT_MODELS)} (padrão codex)")
    provider.add_argument("--model", metavar="MODELO", help="modelo solicitado ao provedor")
    provider.add_argument("--skill", choices=SKILLS, metavar="FOCO",
                          help="foco aplicado à revisão; veja os focos disponíveis com --skills")
    provider.add_argument("--budget-bytes", "--budget-tokens", dest="budget_tokens", metavar="BYTES", type=int,
                          default=32_000, help="reserva do prompt local, uma unidade por byte UTF-8 (padrão 32000)")
    provider.add_argument("--blue", action="store_true",
                          help="solicitar o programa oficial Daybreak Blue do Codex (acesso especial da conta; "
                               "o provedor confirma a habilitação)")
    provider.add_argument("--expect-selection", metavar="SHA256",
                          help="enviar somente o lote e destino identificados pela prévia --privacy")

    lens = parser.section("Lentes")
    lens.add_argument("--lente", "--lens", action="append", metavar="ID",
                      help="aplicar a lente de uma família ou CWE à revisão, repetível")
    lens.add_argument("--lentes-auto", "--auto-lenses", action="store_true",
                      help="selecionar lentes pelos sinais do inventário autorizado")
    lens.add_argument("--cobertura", "--coverage", action="store_true", help="com lentes: mostrar a cobertura do catálogo")

    policy = parser.section("Política de envio")
    policy.add_argument("--allow-path", action="append", metavar="CAMINHO", help="caminho relativo permitido na política, repetível")
    policy.add_argument("--deny-path", action="append", metavar="CAMINHO", help="caminho relativo excluído da política, repetível")
    policy.add_argument("--send-mode", choices=("allow", "deny"), metavar="MODO",
                        help="política de envio ao provedor: allow ou deny")

    decisions = parser.section("Decisões e patches")
    decisions.add_argument("--to", metavar="ESTADO", help="estado solicitado pelo operador")
    decisions.add_argument("--note", metavar="NOTA", help="justificativa da transição")
    decisions.add_argument("--testes", "--tests", action="append", metavar="CAMINHO",
                           help="com implementar: alvo pytest extra a rodar após revisão em /aplicar, repetível")
    decisions.add_argument("--yes-i-reviewed", metavar="PATCH_ID",
                           help="com aplicar: confirmar sem terminal interativo repetindo o ID completo do patch")

    output = parser.section("Saída e dados")
    output.add_argument("--format", choices=("json", "markdown", "text", "sarif", "compact"), metavar="FORMATO",
                        help="json, markdown, text ou sarif. Use compact com --search para ver só as localizações")
    output.add_argument("--ledger-dir", type=Path, default=Path(".anaconda"), metavar="DIRETORIO",
                        help="pasta onde o ANACONDA guarda as análises (padrão: .anaconda no diretório atual)")
    output.add_argument("--evidence-file", type=Path, metavar="ARQUIVO_JSON", help="incluir registros de evidência em --claims")
    output.add_argument("--expected-root", metavar="RAIZ", help="comparar a raiz Merkle (impressão digital do relatório salvo) com uma cópia "
                             "independente")
    return parser


TYPO_CUTOFF = 0.75  # "analizar" -> "analisar"; "como funciona" stays a question
TYPO_MAX_WORDS = 3
_HELP_FLAGS = ("-h", "--help")

# Never offered as the fix of a typo: they send, write or change state ("explicar" is not "aplicar").
_NOT_SUGGESTED = {"perguntar", "aplicar", "descartar", "decidir", "classificar", "implementar", "update", "limpar",
                  "exportar", "vincular", "checkpoint", "retomar", "sair", "login", "caso-criar", "caso-evento",
                  "caso-retomar", "caso-vincular", "caso-exportar"}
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
            return expected[0]
    if len(words) > TYPO_MAX_WORDS or "?" in text:
        return None
    if not all(_argument_like(word) for word in words[1:]):
        return None
    names = [name[1:] for name in (*COMMANDS, *PORTUGUESE_NAMES.values())]
    names.extend(alias[1:] for alias, (name, _, _) in ENGLISH_COMMANDS.items() if name[1:] not in _NOT_SUGGESTED)
    if command_name(word)[1:] in names:
        return None
    close = get_close_matches(word, [name for name in names if name not in _NOT_SUGGESTED], n=1,
                              cutoff=TYPO_CUTOFF)
    return close[0] if close else None


class _CommandTypo(ValueError):
    """A short positional line that looks like a mistyped command: nothing is sent."""


def _reject_typo(args, question: str) -> None:
    """Right before a positional line would go to the model: stop if it looks like a mistyped command."""
    if args.prompt is None and (typo := _command_typo(question)):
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
        hint = f" Você quis dizer anaconda {typo}?" if typo else ""
        raise _CommandTypo(f"Comando desconhecido: /{name}.{hint} Use anaconda ajuda para ver os comandos.")
    rest = list(words[1:])
    if command_name(first) == "/ajuda":
        rest = [f"/{topic}" if (topic := _msys_name(word)) is not None and command_name(topic) in COMMANDS
                else word for word in rest]
    return [first, *rest]


def _cli_alias(words: list[str] | None) -> list[str] | None:
    """Recognize an explicit shell verb. Leave quoted sentences and option values intact."""
    # Joining positional words for the console parser would strip significant path whitespace.
    if (words and len(words) == 2 and words[1] != words[1].strip()
            and command_name(words[0]) in SOURCE_PATH_COMMANDS):
        words = [words[0], f'"{words[1]}"']
    if words and len(words) > 1 and not words[0].startswith(("/", "-")):
        if english_alias(words[0]) or (command_name(words[0]) in COMMANDS and all(
                _argument_like(word) for word in words[1:])):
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
    if command is None or argv.index(words[0]) > flags[-1]:
        return argv
    return ["ajuda", english_alias(restored[0]) or command[0]]
