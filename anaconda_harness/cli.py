"""Command-line orchestration, evidence checks and report export."""
from __future__ import annotations

from contextlib import nullcontext
import json
import re
import sys
from pathlib import Path

from review_ledger.models import LedgerError

from . import asked_actions, cli_views, profile_cli, prompt_privacy, providers, repository_actions, sarif, source_offer, theme
from .claims import claim_graph
from .commands import command_name, effort_model_ref, parse_command
from .conversation import ChatSettings, Conversation, GitScope
from .development_intent import request_intent
from .display import ErrorContext, human_error, kilobytes, print_answer, safe_text
from .i18n import tr
from .inspection import audit_markdown
from .integrity import verify_seal
from .ledger import load, recent_attempts
from .local_tools import _read_json, benchmark, benchmark_cases, doctor
from .locking import patient
from .privacy import display_path, path_token, public_preview, unaccented
from .repository_actions import RepositoryRequest, verify as verify
from .review import DEFAULT_MODELS, DESTINATIONS, SKILLS, validate_settings
from .slicing import committed_slice
from .languages import language_selection
from .snapshot import repository_root
from .worktree import uncommitted
from .static_rules import catalog
from .validation import minimize, ochiai
from .workflow import status, transition

from .cli_arguments import (
    DEFAULT_MODEL as DEFAULT_MODEL, TYPO_CUTOFF as TYPO_CUTOFF, TYPO_MAX_WORDS as TYPO_MAX_WORDS,
    _CommandTypo, _build_parser, _cli_alias, _command_help, _msys_name,
    _reject_typo, _undo_msys_words,
)


def _fail(text: str) -> None:
    """Runtime error line on stderr: the legacy text in plain mode, a red mark in rich mode."""
    if theme.mode(sys.stderr).rich:
        theme.emit(theme.Note(text, kind="error"), stream=sys.stderr)
    else:
        print(text, file=sys.stderr)


def _commit_paths(args) -> None:
    """The paths of the options as the commit has them. Tab in PowerShell writes `.\\src\\a.py`, and an editor copies `C:\\loja\\src\\a.py`."""
    from .path_spelling import literal_scope, typed_scope
    where = args.repo if args.repo is not None else Path.cwd()
    if args.scope:
        args.scope = typed_scope(where, args.scope)
    for name in ("target", "config_path"):
        if paths := getattr(args, name, None):
            setattr(args, name, [typed_scope(where, path) for path in paths])
    # A policy outlives HEAD. An existing file with a similar name is a different permission.
    for name in ("allow_path", "deny_path"):
        if paths := getattr(args, name, None):
            setattr(args, name, [literal_scope(where, path) for path in paths])


def _request(args) -> RepositoryRequest:
    """The one repository operation of the parsed options. Without a flag, it is an audit."""
    chosen = (("set_policy", args.set_policy), ("policy", args.policy), ("search", args.search is not None),
              ("analyze", args.analyze), ("index", args.index), ("compare", args.compare is not None),
              ("plan", args.plan), ("privacy", args.privacy))
    return RepositoryRequest(
        action=next((name for name, selected in chosen if selected), "audit"),
        repo=args.repo, profile=args.ledger_dir, authorized=args.authorized, scope=args.scope,
        include_config=args.include_config, languages=tuple(args.language or ()), batch=args.batch,
        provider=args.provider, model=args.model, blue=args.blue, skill=args.skill, budget=args.budget_tokens,
        lenses=tuple(args.lente or ()), auto_lenses=args.lentes_auto, targets=tuple(args.target or ()),
        configs=tuple(args.config_path or ()), case_id=args.case_id, expected_selection=args.expect_selection, from_line=args.from_line,
        query=args.search, locations_only=args.format == "compact", review_bytes=args.review_bytes,
        rules=tuple(args.rule or ()), test_results=args.test_results, audit_id=args.compare,
        allow_paths=tuple(args.allow_path or ()), deny_paths=tuple(args.deny_path or ()), send_mode=args.send_mode)


def _sent_summary(result: dict, provider: str) -> str:
    """``enviado ao Codex CLI: 2 arquivos · 4,2 KB · commit abc123def456`` (the prompt size, as sent)."""
    count = len(result["selected"])
    parts = [f"{count} {'arquivo' if count == 1 else 'arquivos'}"]
    if isinstance(result.get("prompt_bytes"), int):
        parts.append(kilobytes(result["prompt_bytes"]))
    if result.get("commit"):
        parts.append(f"commit {safe_text(result['commit'][:12])}")
    return f"enviado ao {DESTINATIONS.get(provider, provider)}: " + " · ".join(parts)


def _patch_command(args, command):
    """Gates of the patch commands: nothing is sent without --authorized, apply never uses it."""
    name = command[0] if command else None
    if args.testes and name != "/implementar":
        raise ValueError("--testes se aplica somente a anaconda implementar.")
    if args.alvo and name != "/implementar":
        raise ValueError("--alvo exige anaconda implementar e um pedido.")
    if args.corrigir and (name != "/implementar" or len(args.corrigir) != 1
                          or not re.fullmatch(r"(?:patch_[0-9a-f]{32}|[0-9a-f]{8})", args.corrigir[0])):
        raise ValueError("Use implementar --corrigir PATCH_ID PEDIDO com um ID completo ou curto.")
    if (args.novo or args.previa) and name not in {"/criar", "/implementar"}:
        raise ValueError("--previa e --novo exigem anaconda criar ou implementar.")
    if args.yes_i_reviewed is not None and (name not in {"/aplicar", "/testar"}
                                            or not re.fullmatch(r"patch_[0-9a-f]{32}", args.yes_i_reviewed)):
        raise ValueError("--yes-i-reviewed exige testar ou aplicar e o ID completo do patch.")
    if name == "/criar":
        if args.scope is not None or args.include_config:
            raise ValueError("Use criar com uma pasta pai em --repo, sem --scope nem --include-config.")
    elif name == "/implementar":
        if not args.previa and ((not args.console and not args.authorized)
                                or (args.authorized and (args.repo is None or not args.scope))):
            raise ValueError("Requesting a patch requires --repo, --scope and --authorized. "
                             "Use anaconda implement --preview TEXT for a local preview. Nothing was sent.")
        if any(re.search(r"\s", target) for target in args.testes or ()):
            raise ValueError("Alvo de teste inválido: espaços em branco não são permitidos.")
    if name in {"/criar", "/implementar"}:
        options = ["--previa"] if args.previa else []
        if args.corrigir:
            options.append(f"--corrigir={args.corrigir[0]}")
        for flag, paths in (("alvo", args.alvo), ("novo", args.novo)):
            for path in paths or ():
                if not path.strip() or '"' in path or not path.isprintable():
                    raise ValueError(f"Caminho inválido em --{flag}.")
                options.append(f'--{flag}="{path}"')
        options.extend(f"--testes={target}" for target in args.testes or ())
        prefix = " ".join(options)
        if prefix:
            return name, f"{prefix} {command[1]}"
    return command


def main(argv=None, *, ast_cache=None, on_json=None) -> int:
    # Somebody who watches the terminal can wait for another window of the same project. A script gets its answer at once.
    with patient() if _attended() else nullcontext():
        return _run(argv, ast_cache=ast_cache, on_json=on_json)


def _attended() -> bool:
    try:
        return sys.stderr.isatty()
    except (AttributeError, OSError, ValueError):  # closed, or replaced by a program that embeds this one
        return False


_PRIVATE_ALIAS = re.compile(r"(?:^|[=\\/]\s*)(?:private|privado|cofre|vault)(?=[:=\s]|$)", re.I)
_GIT_PATHS = {"repo", "scope", "config_path", "target", "allow_path", "deny_path"}


def _private_argument(word: str) -> bool:
    # A shell can quote the command and its argument as one word, including an MSYS path.
    return bool(_PRIVATE_ALIAS.search(unaccented(word.strip().removeprefix("--"))))


def _explicit_private(text: str) -> bool:
    # In a question, bare "private" can be code. Preserve that distinction for both ask and --prompt.
    text = unaccented(text.strip())
    match = _PRIVATE_ALIAS.search(text)
    if not match:
        return False
    tail = text[match.end():].lstrip()
    if not match.start() and command_name(match[0]) == "/cofre":
        return bool(tail)
    return bool(tail and ((not match.start() and (text.startswith("/") or tail.startswith((":", "="))))
                          or _msys_name(text[:match.end()])))


def _argument_value(word: str) -> str:
    # Keep a leading field name such as "password=" on standalone arguments.
    if word.startswith("--") and "=" in word:
        return word.partition("=")[2]
    return word


def _sensitive_rsi(argv: list[str]) -> bool:
    # RSI uses an independent parser whose errors can include any of the original words.
    if prompt_privacy.sensitive_entry(" ".join(argv)):
        return True
    for index, word in enumerate(argv):
        if word.startswith("--") and _private_argument(word.partition("=")[0]):
            return True
        value = _argument_value(word)
        if _explicit_private(value) or prompt_privacy.sensitive_entry(value):
            return True
        # Do not confuse --ledger-dir private or --target private with a private command.
        if (0 < index < len(argv) - 1 and not argv[index - 1].startswith("--")
                and command_name(_msys_name(word) or word) in {"/privado", "/cofre"}):
            return True
    return False


def _sensitive_option(dest: str, value: str) -> bool:
    if _explicit_private(value):
        return True
    # Git paths containing known provider tokens already have a redacted local preview.
    if dest in _GIT_PATHS and path_token(value):
        return False
    # "private" can start a code sample in prose, but a report ID cannot be a private command.
    return prompt_privacy.sensitive(value, entry=dest not in {"prompt", "note", "search"})


def _invalid_vault_options(argv: list[str], words: list[str]) -> bool:
    """Only the profile location may carry a value into a vault session."""
    if not words or command_name(_msys_name(words[0]) or words[0].strip()) != "/cofre":
        return False
    if len(words) != 1:
        return True
    options = [word for word in argv if word not in {"--console", "--authorized"}]
    options.remove(words[0])
    match options:
        case []:
            return False
        case [word]:
            return not word.startswith("--ledger-dir=") or word == "--ledger-dir="
        case ["--ledger-dir", path]:
            return not path
        case _:
            return True


def _run(argv, *, ast_cache, on_json) -> int:
    if argv is None:  # Configure Windows and MSYS pipes only at a real CLI entry point.
        from .launcher import replace_what_the_encoding_lacks, utf8_for_msys
        utf8_for_msys()
        replace_what_the_encoding_lacks(sys.stdout)
        argv = sys.argv[1:]
    if not argv:
        argv = ["--console"]
    if profile_cli.invalid_options(argv):
        _fail("ANACONDA: " + tr(profile_cli.USAGE))
        return 2

    if argv[0] == "rsi":
        if _sensitive_rsi(argv[1:]):
            _fail("ANACONDA: " + human_error(prompt_privacy.BLOCKED, console=False))
            return 1
        from .rsi import main_cli
        return main_cli(argv[1:])

    argv = _command_help(list(argv))
    parser = _build_parser()
    # Argparse can quote a value without the label or the private command next to it.
    # Keep only the decision. A Git path flagged here still gets its normal local preview.
    hide = (prompt_privacy.sensitive(" ".join(argv))
            or any(_private_argument(word) or prompt_privacy.sensitive_entry(_argument_value(word))
                   for word in argv))
    args, blocked = parser.parse_checked(argv, hide_arguments=hide, check_option=_sensitive_option)
    # argparse treats an unknown --option with embedded spaces as a positional word.
    if any(word.startswith("--") and _private_argument(word) for word in args.words or ()):
        parser.error(prompt_privacy.BLOCKED)
    command = question = None
    try:
        # A Git scope has its own redacted local preview. It isn't operator prose.
        if (blocked or _invalid_vault_options(argv, args.words) or (args.words and _explicit_private(args.words[0]))
                or prompt_privacy.sensitive_entry(" ".join(args.words or ()))):
            raise prompt_privacy.SensitivePrompt()
        if args.encrypt_profile:
            return profile_cli.protect(args.ledger_dir)
        args.words = _cli_alias(_undo_msys_words(args.words))
        if args.format == "compact" and args.search is None:
            raise ValueError("O formato compact exige --search.")
        if not args.analyze and any(v is not None for v in (args.rule, args.review_bytes, args.test_results)):
            raise ValueError("--rule, --review-bytes e --test-results exigem --analyze.")
        if args.review_bytes is not None and args.review_bytes < 0:
            raise ValueError("O orçamento de revisão deve ser não negativo.")
        if (args.evidence_file is not None and not args.claims
                or args.expected_root is not None and not (args.verify_evidence or args.claims)
                or args.expected_root is not None and args.evidence_file is not None):
            raise ValueError("--evidence-file exige --claims. Para conferir uma raiz em modo de leitura, "
                             "use --expected-root com --claims ou --verify-evidence.")
        repo_action = any((args.analyze, args.plan, args.compare is not None, args.search is not None,
                           args.index, args.privacy, args.policy, args.set_policy))
        if args.models and (args.provider != "codex" or args.blue or args.model is not None
                            or args.scope is not None or repo_action):
            raise ValueError("--models consulta o catálogo do Codex. Use sem seleção de modelo ou escopo.")
        if args.slice is not None and (repo_action or args.repo is None or not args.authorized or not args.scope):
            raise ValueError("--slice exige --repo, --scope e --authorized e aceita uma pergunta opcional.")
        other_mode = any((args.attempts is not None, args.rules, args.minimize, args.ochiai, args.claims is not None,
                          args.verify_evidence is not None, args.doctor, args.models, args.skills,
                          args.benchmark is not None, args.benchmark_cases,
                          args.report is not None, args.status is not None, args.transition is not None))
        if other_mode and args.repo is not None:
            raise ValueError("Escolha uma única operação. Este comando não aceita --repo.")
        if not other_mode:
            _commit_paths(args)
        positional = " ".join(args.words) if args.words else None
        if args.prompt is not None and positional is not None:
            raise ValueError("Use uma única pergunta e escolha uma operação por vez.")
        command = parse_command(positional) if positional is not None and not (" " in positional and asked_actions.in_shell(positional)) else None
        if command and _explicit_private(command[1]):
            raise prompt_privacy.SensitivePrompt()
        if positional is not None and request_intent(positional, command):
            command = ("_development", positional)
        if args.from_line is not None:
            if command and command[0] in {"/plano", "/privacidade", "/auditar"} and not command[1]:
                command = (command[0], f"--from-line={args.from_line}")
            elif (command or args.console or other_mode or args.prompt is not None or positional or args.slice is not None
                  or not (args.plan or args.privacy) and (repo_action or args.repo is None)):
                raise ValueError("A linha inicial só se aplica a um plano, uma prévia ou uma auditoria.")
        if args.batch is not None:
            if args.batch < 1:
                raise ValueError("The first batch number is 1.")
            if command and command[0] in {"/analisar", "/buscar", "/indexar"}:
                command = (command[0], f"--lote={args.batch} {command[1]}".rstrip())
            elif not (args.analyze or args.index or args.search is not None):
                raise ValueError("Use --batch with --forensic, --search or --index.")
        if args.language:
            args.language = language_selection(args.language)
            if command and command[0] in {"/analisar", "/buscar", "/indexar"}:
                labels = ",".join(args.language).replace(" ", "_")
                command = (command[0], f"--linguagem={labels} {command[1]}".rstrip())
            elif not (args.analyze or args.index or args.search is not None):
                raise ValueError("Use --language with --forensic, --search or --index.")
            if args.rule and args.language != ("Python",):
                raise ValueError("Local rules require --language=Python.")
        if args.cobertura:
            if command is None or command[0] != "/lentes" or command[1]:
                raise ValueError("--cobertura se aplica somente a anaconda lentes.")
            command = ("/lentes", "--cobertura")
        if (args.lente or args.lentes_auto) and (
                args.repo is None or args.console or positional is not None or args.prompt is not None
                or args.slice is not None or args.analyze or args.index or args.search is not None
                or args.policy or args.set_policy or args.compare is not None):
            raise ValueError("--lente e --lentes-auto se aplicam a --plan, --privacy ou à auditoria "
                             "com --repo, --scope e --authorized. No console, use /lentes e /investigar.")
        question = args.prompt if args.prompt is not None else (None if command else positional)
        if command is None and args.prompt is None and positional and asked_actions.in_shell(positional):
            question, command = None, ("_action", positional)  # `anaconda rode os testes`: the next step, and nothing to send
        if command and command[0] == "/implementar" and args.target:
            args.alvo = [*(args.alvo or ()), *args.target]
            args.target = None
        if args.target or args.config_path or args.case_id is not None:
            case_commands = {"/caso", "/caso-evento", "/caso-retomar", "/caso-vincular", "/caso-exportar", "/checkpoint",
                             "/plano", "/privacidade", "/auditar", "/analisar"}
            console_context = args.console or command is not None
            if (args.repo is None or other_mode or question is not None or args.case_id == ""
                    or (args.analyze and (args.target or args.config_path))
                    or args.index or args.policy or args.set_policy or args.search is not None
                    or args.compare is not None or args.slice is not None
                    or (console_context and (args.target or args.config_path or command and command[0] not in case_commands))
                    or (not console_context and not args.authorized)):
                raise ValueError("Informe --repo e selecione uma investigação, auditoria, plano ou prévia compatível. "
                                 "Use --authorized para selecionar fontes pela CLI.")
        # An explicit question has identical consent and output semantics in both shell spellings.
        if command is not None and command[0] == "/perguntar":
            if not command[1].strip():
                raise ValueError("Use anaconda ask TEXT.")
            question, command = command[1], None
            args.prompt = question  # Explicit questions may discuss a misspelled command.
        command = _patch_command(args, command)
        if args.effort is not None:
            if not (args.console or question is not None
                    or command and command[0] in {"/implementar", "/criar", "_development", "/privado"}):
                raise ValueError("Use --effort with a question, --console, create or implement.")
            # The console can restore a saved model before validating an explicit level.
            if not args.console or args.model is not None:
                from .codex_models import validate_effort
                validate_effort(args.provider, args.model or DEFAULT_MODELS[args.provider], args.effort)
        if args.console or command is not None:
            if (other_mode or repo_action
                    or args.slice is not None or args.expect_selection is not None
                    or args.allow_path or args.deny_path or args.send_mode or args.to or args.note):
                raise ValueError("Escolha apenas um comando ou abra a sessão com --console.")
            if args.format not in (None, "text"):
                raise ValueError("Os comandos do console usam texto. Use as opções da CLI para exportar em outro formato.")
            if not 0 <= args.budget_tokens < 2**63:
                raise ValueError("Informe um orçamento inteiro não negativo compatível com o checkpoint.")
            model = args.model if args.model is not None else DEFAULT_MODELS[args.provider]
            validate_settings(args.provider, model, args.blue, args.skill)
            if question is not None:
                if args.authorized and (args.repo is not None or args.scope is not None) and (
                        args.repo is None or not args.scope):
                    raise ValueError("Para autorizar a pergunta inicial com fontes, informe --repo e --scope.")
                _reject_typo(args, question)
                command = ("/perguntar", question)
            if command is not None and command[0] == "/auditar" and args.authorized and (args.repo is None or not (args.scope or args.case_id)):
                raise ValueError("Para dispensar a confirmação de envio, informe --repo e --scope ou --case-id.")
            keep_open = args.console
            if args.format is None and command and (
                    command[0] == "_development" or command == ("/skill", "") or
                    args.provider == "codex" and (
                        command in (("/modelos", ""), ("/modelo", ""), ("/esforco", "")) or
                        command[0] == "/esforco" and effort_model_ref(command[1]))):
                # A terminal can accept a choice. Redirected listings and --models must exit.
                from .console_ui import interactive_terminal
                keep_open = keep_open or interactive_terminal()
            from .terminal import session
            standalone = not keep_open and command and command[0] in {
                "/ajuda", "/login", "/doctor", "/sair", "/benchmark", "/minimizar", "/ochiai", "/modelos",
                "/modelo", "/esforco", "/skill", "/compact", "/context-window", "/regras", "/update", "/idioma",
            }
            with nullcontext() if standalone else profile_cli.unlocked(args.ledger_dir):
                return session(data_dir=args.ledger_dir, provider=args.provider, model=args.model, blue=args.blue,
                               skill=args.skill, budget=args.budget_tokens, repo=args.repo, scope=args.scope,
                               command=command, keep_open=keep_open, authorized=args.authorized,
                               include_config=args.include_config, case_id=args.case_id,
                               reviewed=args.yes_i_reviewed, effort=args.effort)
        if question is not None:
            if other_mode or repo_action:
                raise ValueError("Use uma única pergunta e escolha uma operação por vez.")
            if providers.get(args.provider).needs_consent and not args.authorized:
                raise ValueError(f"Para enviar uma pergunta ao {providers.get(args.provider).label}, informe --authorized.")
            if args.repo is not None and not args.authorized:
                raise ValueError("Para incluir o código do repositório na pergunta, acrescente --authorized "
                                 "(confirma que você pode ler esse código).")
            if args.repo is not None and not args.scope:
                raise ValueError("Para incluir fontes na pergunta, informe também --scope.")
            if args.scope is not None and args.repo is None:
                raise ValueError("Um escopo de fontes exige --repo e --authorized. Na pasta do projeto, acrescente --repo . "
                                 "--authorized.")
        elif args.repo is None and not other_mode and not repo_action:
            raise ValueError("Informe uma pergunta ou escolha uma operação em --help.")
        human_view = args.format is None and on_json is None and theme.mode().rich
        if args.format is None:
            args.format = "text" if question is not None else "json"
        if args.format == "text" and question is None:
            raise ValueError("O formato text vale para perguntas. Com --search, use --format compact. Nas outras operações, use json.")
        if repo_action and args.repo is None:
            raise ValueError("A operação solicitada exige --repo. Na pasta do projeto, acrescente --repo . --scope . --authorized.")
        if args.expect_selection is not None and (args.repo is None or repo_action or args.slice is not None or question is not None
                or not re.fullmatch(r"[0-9a-f]{64}", args.expect_selection)):
            raise ValueError("--expect-selection exige uma auditoria e o SHA-256 da prévia --privacy.")
        if not args.set_policy and any((args.allow_path, args.deny_path, args.send_mode)):
            raise ValueError("Alterações de política exigem --set-policy.")
        if (args.to or args.note) and not args.transition:
            raise ValueError("--to e --note exigem --transition.")
        if args.format == "sarif" and not (args.analyze or args.report):
            raise ValueError("Use SARIF com --analyze ou --report.")
        if args.format == "markdown" and not args.analyze and (args.slice is not None or repo_action or question is not None or (args.repo is None and args.report is None)):
            raise ValueError("O formato Markdown se aplica ao relatório da auditoria.")
        if args.model is None:
            args.model = DEFAULT_MODELS[args.provider]
        validate_settings(args.provider, args.model, args.blue, args.skill)
        if question is not None:
            _reject_typo(args, question)
        return _execute(args, question, human_view=human_view, ast_cache=ast_cache, on_json=on_json)
    except _CommandTypo as exc:
        _fail(f"ANACONDA: {tr(safe_text(exc))}")
        return 2  # a usage error, like argparse's
    except (LedgerError, ValueError, OSError, RuntimeError) as exc:
        from .launcher import PIPE_CLOSED, reader_left
        if isinstance(exc, BrokenPipeError) and reader_left():
            return PIPE_CLOSED
        text = safe_text(exc)
        _fail(f"ANACONDA: {text if on_json is not None else human_error(text, console=False, repo=args.repo or Path.cwd(), context=ErrorContext.of(exc))}")
        return 1
    except KeyboardInterrupt as exc:
        from .terminal_views import _cancelled
        stopped = _cancelled("/perguntar" if question is not None else command[0] if command else "", exc)
        _fail(f"ANACONDA: {tr(stopped)}" if stopped else tr("ANACONDA: comando interrompido."))
        return 130


def _execute(args, question, *, human_view, ast_cache, on_json) -> int:
    standalone = (args.rules or args.minimize is not None or args.ochiai is not None or args.doctor or args.models
                  or args.skills or args.benchmark_cases or args.benchmark is not None)
    with nullcontext() if standalone else profile_cli.unlocked(args.ledger_dir):
        if question is not None:
            settings = ChatSettings(args.provider, args.model, args.blue, args.skill, args.budget_tokens, args.effort)
            source = GitScope(args.repo, args.scope, args.ledger_dir, args.slice, args.include_config) if args.repo is not None else None
            result = Conversation().ask(question, settings, source, confirm=lambda _: args.authorized, data_dir=args.ledger_dir)
        elif args.slice is not None:
            result = committed_slice(GitScope(args.repo, args.scope, args.ledger_dir).revision(), args.slice)
        elif args.rules:
            result = {"rules": catalog()}
        elif args.minimize is not None:
            result = minimize(args.minimize)
        elif args.ochiai is not None:
            result = ochiai(_read_json(args.ochiai))
        elif args.claims is not None:
            result = claim_graph(args.ledger_dir, args.claims, args.evidence_file, expected_root=args.expected_root)
        elif args.verify_evidence is not None:
            result = verify_seal(load(args.ledger_dir, args.verify_evidence), args.expected_root)
        elif args.doctor:
            result = doctor()
        elif args.models:
            from .codex_models import catalog as codex_catalog
            result = codex_catalog()
        elif args.skills:
            result = SKILLS
        elif args.benchmark_cases:
            result = benchmark_cases()
        elif args.benchmark is not None:
            result = benchmark(args.benchmark)
        elif args.attempts is not None:
            result = {"attempts": recent_attempts(args.ledger_dir, args.attempts)}
        elif args.report is not None:
            result = load(args.ledger_dir, args.report)
        elif args.status is not None:
            result = status(args.ledger_dir, args.status)
        elif args.transition is not None:
            if not args.to or not args.note:
                raise ValueError("Informe o estado em --to e a justificativa em --note.")
            result = transition(args.ledger_dir, args.transition, args.to, args.note)
        else:
            result = repository_actions.run(_request(args), ast_cache=ast_cache)
        if args.format == "sarif":
            print(json.dumps(sarif.export(result), ensure_ascii=True, indent=2))
        elif args.format == "text":
            if result.get("provider_execution", {}).get("evaluation_status") == "inconclusive":
                print("ANACONDA: identidade do modelo inconclusiva nesta resposta de conversa.", file=sys.stderr)
            if args.authorized and result.get("selected"):  # what left the machine, for people (stdout unchanged)
                print("ANACONDA: " + _sent_summary(result, args.provider), file=sys.stderr)
                if changed := uncommitted(repository_root(args.repo), result["commit"], result["selected"]):
                    print("ANACONDA: " + tr(f"alterações sem commit que não foram enviadas: {', '.join(map(display_path, changed[:5]))}"),
                          file=sys.stderr)
            print_answer(result["answer"])
            if reason := result.get("provider_execution", {}).get("receipt_error"):
                print("ANACONDA: " + tr(f"A resposta está completa, mas o recibo dela não foi gravado: {reason}."), file=sys.stderr)
            if question is not None and args.repo is None and source_offer.about_the_code(
                    GitScope(Path.cwd(), ".", args.ledger_dir), question):
                print("ANACONDA: " + tr("O código não foi com a pergunta. Para incluí-lo, acrescente --repo . --scope . --authorized."),
                      file=sys.stderr)
        elif args.format == "markdown":
            print(audit_markdown(args.ledger_dir, result))
        elif on_json is not None:
            on_json(result)
        elif args.format == "compact":
            print(json.dumps(result, ensure_ascii=True, separators=(",", ":"), allow_nan=False))
        else:
            if args.index or args.plan or args.policy or args.set_policy:
                result = public_preview(result)
            if not human_view:
                print(json.dumps(result, ensure_ascii=True, indent=2))
            elif args.doctor:
                cli_views.print_doctor(result)
            elif args.skills:
                cli_views.print_skills(result)
            elif args.rules:
                cli_views.print_rules(result["rules"])
            else:
                cli_views.print_json(result)
        return 0
