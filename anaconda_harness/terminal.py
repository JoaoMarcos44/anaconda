"""Interactive, local-first terminal for the existing ANACONDA commands."""
from __future__ import annotations

from collections.abc import Callable
from contextlib import nullcontext, redirect_stderr
from dataclasses import dataclass, field
import io
from pathlib import Path
import re
import sys

from review_ledger.models import LedgerError

from . import claude_code, cli, codex
from .architecture import module_graph
from .claims import claim_graph
from .triage import AstCache
from .commands import COMMAND_GROUPS, COMMANDS, HELP_GROUPS, command_name, parse_command, start_actions, unknown_command
from .console_ui import interactive_console
from .conversation import ChatSettings, Conversation, GitScope, SourceContext
from .display import activity, print_answer, safe_text as _safe
from .inspection import audit_markdown, export_report, history, inspect_report, repository_report, require_finding_directory
from .local_tools import benchmark, benchmark_cases, doctor
from .locking import audit_lock
from .privacy import display_path
from .provider_usage import TOTAL_INPUT, token_counts
from .ledger import classes_por_achado
from .reader import read_source
from .reporting import classes_section
from .review import DEFAULT_MODELS, DESTINATIONS, SKILLS, provider_capabilities, validate_settings
from .session_state import checkpoint, resume
from .snapshot import _scope, repository_root
from .workflow import next_states, prior_git_blobs, status, transition


def _path_label(path) -> str:
    return _safe(display_path(str(path)))


def _argument(value: str, *, with_line: bool = False) -> str | None:
    value = value.strip()
    if not value:
        return None
    if value[0] in "\"'":
        suffix = ""
        if with_line:
            path, colon, line = value.rpartition(":")
            if colon and path.endswith(value[0]) and line.isascii() and line.isdecimal():
                value, suffix = path, colon + line
        if len(value) < 2 or value[-1] != value[0]:
            raise ValueError("Feche as aspas do argumento e tente novamente.")
        unquoted = value[1:-1].strip()
        return unquoted + suffix if unquoted else None
    return value


def _read_reference(value: str) -> tuple[str, int | None]:
    path, separator, line = value.rpartition(":")
    if separator and len(path) > 1 and line.isascii() and line.isdecimal():
        if len(line) > len(str(sys.maxsize)) or int(line) > sys.maxsize:
            raise ValueError("Número de linha inválido.")
        return path, int(line)
    return value, None


def _run(args: list[str], *, ast_cache=None) -> dict | None:
    """Use the CLI's validation and services, formatting its JSON for people."""
    values, error = [], io.StringIO()
    with redirect_stderr(error):
        code = cli.main(args, ast_cache=ast_cache, on_json=values.append)
    if code == 130:
        raise KeyboardInterrupt
    if code:
        raise ValueError(error.getvalue().strip().removeprefix("ANACONDA: ") or "O comando falhou.")
    return values[0]


def _show_plan(result: dict) -> None:
    print("\nPlano offline")
    for key, label in (("repository", "Repositório"), ("commit", "Commit"),
                       ("scope", "Escopo"), ("model", "Modelo")):
        value = _path_label(result[key]) if key in {"repository", "scope"} else _safe(result[key])
        print(f"{label}: {value}")
    print(f"Provedor: {_safe(result['provider'])}")
    if result.get("serving_model_metadata") == "unavailable":
        print("Auditoria formal indisponível neste transporte Codex. A conversa e a análise local estão disponíveis.")
    if result.get("skill"):
        print(f"Foco: {_safe(result['skill'])}")
    _show_program(result["access_program_requested"] == "daybreak_blue")
    selected = result["selected"]
    print(f"Arquivos elegíveis: {result['eligible_count']} · Lidos no lote: {result['read_count']}")
    print(f"Arquivos selecionados: {len(selected)}")
    for path in selected:
        print(f"  - {_path_label(path)}")
    planning = result["planning"]
    print(f"Reserva do prompt: {planning['prompt_reserve_bytes']} de {planning['budget_tokens']} bytes UTF-8")
    if result.get("selection_status") == "partial":
        print("Seleção parcial. Consulte as omissões antes de avaliar a hipótese.")
    if context := result.get("context_selection"):
        for omission in context["omissions"]:
            print(f"  - {_path_label(omission.get('path') or omission.get('source'))} · {_safe(omission['reason'])}")
    if result.get("exhausted_budgets"):
        print("Orçamento acumulado insuficiente: " + ", ".join(result["exhausted_budgets"]))
    if result.get("capacity_blockers"):
        print("Limite de registros do caso: " + ", ".join(_safe(item) for item in result["capacity_blockers"]))
    skipped = result["skipped"]
    if skipped:
        print("Omissões: " + ", ".join(f"{_safe(reason)}: {count}" for reason, count in skipped.items()))
    else:
        print("Omissões: nenhuma registrada")


def _show_program(blue: bool) -> None:
    print(f"Programa solicitado: {'Daybreak Blue' if blue else 'padrão'}")


def _show_report(result: dict, data_dir: Path) -> None:
    print(f"\nID da auditoria: {_safe(result['audit_id'])}")
    print(audit_markdown(data_dir, result))
    labels = classes_por_achado(data_dir, [f["finding_id"] for f in result.get("findings", [])])
    if labels:
        print("\n".join(classes_section(result, labels)))


def _show_index(result: dict) -> None:
    print("\nÍndice local")
    print(f"Commit: {_safe(result['commit'])}")
    print(f"Escopo: {_path_label(result['scope'])}")
    print(f"Arquivos elegíveis: {_safe(result['eligible_count'])}")
    for item in result["files"][:60]:
        print(f"  - {_path_label(item['path'])} ({_safe(item['bytes'])} bytes, oid {_safe(item['oid'])})")
    if len(result["files"]) > 60:
        print("Exibindo os primeiros 60. Use Tab em ler para consultar os demais caminhos.")
    skipped = result["skipped"]
    if skipped:
        print("Omissões: " + ", ".join(f"{_safe(reason)}: {_safe(count)}" for reason, count in skipped.items()))
    else:
        print("Omissões: nenhuma registrada")


def _show_privacy(result: dict) -> None:
    print("\nPrivacidade local")
    print(f"Commit: {_safe(result['commit'])}")
    print(f"Escopo: {_path_label(result['scope'])}")
    print("Arquivos selecionados:")
    for path in result["selected"]:
        print(f"  - {_path_label(path)}")
    print("Sinais encontrados:")
    for flag in result["flags"]:
        location = _safe(flag["path"])
        if flag["line"] is not None:
            location += ":" + _safe(flag["line"])
        print(f"  - {location} - {_safe(flag['rule'])}")
    print(f"Permitido enviar: {'sim' if result['allowed_to_send'] else 'não'} (política, privacidade e limites)")
    if result.get("selection_status") == "partial":
        print("Seleção parcial. O plano mostra as dependências e os arquivos omitidos.")
    if result.get("exhausted_budgets"):
        print("Orçamento acumulado insuficiente: " + ", ".join(result["exhausted_budgets"]))
    if result.get("capacity_blockers"):
        print("Limite de registros do caso: " + ", ".join(_safe(item) for item in result["capacity_blockers"]))
    if result.get("serving_model_metadata") == "unavailable":
        print("O transporte Codex não informa o modelo efetivo exigido por uma auditoria formal.")


def _show_policy(result: dict) -> None:
    print("\nPolítica local")
    print(f"Repositório: {_path_label(result['repository'])}")
    policy = result["policy"]
    print(f"Configurada: {'sim' if policy['configured'] else 'não'}")
    print(f"Envio permitido pela política: {'sim' if policy['allow_send'] else 'não'}")
    for key, label in (("allow", "Permitir"), ("deny", "Negar")):
        print(f"{label}:")
        for pattern in policy[key]:
            print(f"  - {_path_label(pattern)}")


def _help(topic: str | None = None) -> None:
    group = HELP_GROUPS.get(topic.casefold()) if topic else None
    if group:
        for name in COMMAND_GROUPS[group]:
            _help(name)
        return
    if topic:
        name = command_name(topic)
        if name not in COMMANDS:
            raise unknown_command(name)
        param, description = COMMANDS[name]
        print(f"{name} {param}".rstrip() + f" — {description}")
        return
    print("\nComandos da sessão")
    for group, commands in COMMAND_GROUPS.items():
        print(f"\n{group}")
        for command in commands:
            param, description = COMMANDS[command]
            usage = f"{command} {param}".rstrip()
            print(f"  {usage:<29} {description}")
    print("\nUse /ajuda COMANDO para consultar a sintaxe ou /ajuda investigação para comandos de casos. Caminhos são relativos à raiz Git.")


def _fields(value, indent="") -> None:
    """Render small structured inspection results as indented terminal text."""
    if isinstance(value, dict):
        for key, item in value.items():
            label = _safe(key).replace("_", " ")
            if isinstance(item, (list, dict)) and item:
                print(f"{indent}{label}")
                _fields(item, indent + "  ")
            else:
                if item is None:
                    item = "indisponível"
                elif isinstance(item, (list, dict)):
                    item = "—"
                print(f"{indent}{label}: {_safe(item)}")
    elif isinstance(value, list):
        for item in value:
            _fields(item, indent)
    else:
        print(f"{indent}• {_safe(value)}")


@dataclass
class Session:
    repo: Path = field(default_factory=Path.cwd)
    scope: str = "."
    model: str = cli.DEFAULT_MODEL
    budget: int = 32_000
    data_dir: Path = field(default_factory=lambda: Path.cwd() / ".anaconda")
    paths: tuple[str, ...] = ()
    page: dict | None = None
    audit_id: str | None = None
    investigation_id: str | None = None
    blue: bool = False
    provider: str = "codex"
    skill: str | None = None
    lentes: tuple[str, ...] = ()
    use_sources: bool = False
    include_config: bool = False
    slice_line: int | None = None
    ast_cache: AstCache = field(default_factory=AstCache)
    chat: Conversation = field(default_factory=Conversation)
    clear_input_history: Callable[[], None] | None = None
    revisado: str | None = None

    def chat_settings(self) -> ChatSettings:
        return ChatSettings(self.provider, self.model, self.blue, self.skill, self.budget)

    def confirm_sources(self, context: SourceContext | None) -> bool:
        print(f"Destino da conversa: {DESTINATIONS[self.provider]} · {_safe(self.model)}")
        if context is None:
            return input("Autoriza enviar esta pergunta e o histórico da conversa? Digite ENVIAR ou sim: ").strip().casefold() in {
                "enviar", "sim"}
        revision = context.revision
        _show_program(self.blue)
        print(f"Repositório: {_path_label(revision.root)}\nCommit: {revision.commit}\nEscopo: {_path_label(revision.scope)}")
        for path in context.paths:
            role = " (referência)" if path in context.reference_paths else ""
            print(f"  - {_path_label(path)}{role}")
        excerpts = [(path, lines) for path, lines in context.lines_by_path if lines is not None]
        for path, lines in excerpts:
            where = f" em {_path_label(path)}" if len(excerpts) > 1 else ""
            print(f"Linhas da fatia{where}: " + ", ".join(map(str, lines)))
        for path, lines in context.restorable:
            print(f"Imports omitidos por estarem nas dependências, enviados se uma dependência sair, "
                  f"em {_path_label(path)}: " + ", ".join(map(str, lines)))
        if context.may_reduce:
            subset = "parte destas linhas" if excerpts else "parte do arquivo"
            print(f"O orçamento pode limitar o envio a {subset}.")
        return input("Usar estas fontes nas perguntas desta conversa? Digite ENVIAR ou sim: ").strip().casefold() in {
            "enviar", "sim"}

    def ask(self, question: str, *, authorized: bool = False):
        source = GitScope(self.repo, self.scope, self.data_dir, self.slice_line, self.include_config) if self.use_sources else None
        confirm = (lambda _: True) if authorized else self.confirm_sources
        result = self.chat.ask(question, self.chat_settings(), source, confirm=confirm, data_dir=self.data_dir)
        if result.get("provider_execution", {}).get("evaluation_status") == "inconclusive":
            print("Identidade do modelo inconclusiva nesta resposta de conversa.")
        print_answer(result["answer"])

    def show_cache(self):
        context_bytes = self.chat.context.size_bytes if self.chat.context else 0
        history_bytes = sum(len(text.encode("utf-8")) for pair in self.chat.history for text in pair)
        print(f"Limite local do prompt: {self.budget} bytes UTF-8")
        print(f"Contexto Git em memória: {context_bytes} bytes UTF-8")
        base_context = getattr(self.chat.context, "base_context", None)
        if base_context is not None:
            base_bytes = base_context.size_bytes
            print(f"Recorte-base Git em memória: {base_bytes} bytes UTF-8 (separado do contexto máximo preparado)")
        print(f"Texto do histórico em memória: {history_bytes} bytes UTF-8")
        print(f"Contextos Git preparados: {self.chat.builds} · Reutilizações: {self.chat.hits}")
        print(f"Entradas no cache de AST da sessão: {len(self.ast_cache.entries)}/{self.ast_cache.capacity}")
        size = self.chat.last_prompt_bytes
        latest = f"{size} bytes UTF-8" if size is not None else "não informado"
        print(f"Último prompt: {latest}")
        elapsed = self.chat.last_elapsed_ms
        print(f"Duração local em ms na última resposta: {elapsed if elapsed is not None else 'não informado'}")
        usage = {key: value for key, value in (self.chat.last_usage or {}).items() if type(value) is int and value >= 0}
        provider = self.chat.last_provider or self.provider
        claude = provider == "claude-code"
        input_label = "Tokens de entrada sem cache" if claude else "Tokens de entrada"
        for keys, label in ((("input_tokens",), input_label),
                            (("output_tokens",), "Tokens de saída"),
                            (("cached_input_tokens",), "Tokens lidos do cache"),
                            (("cache_creation_input_tokens", "cache_write_input_tokens"), "Tokens gravados no cache")):
            value = next((usage[key] for key in keys if key in usage), "não informado")
            print(f"{label} na última resposta: {value}")
        if claude:
            source = self.chat.last_usage_source
            total = token_counts(usage, provider)[TOTAL_INPUT] if source == "result" else None
            value = total if total is not None else "não informado"
            print(f"Tokens de entrada total na última resposta: {value}")
            if source == "assistant_message":
                print("Uso parcial informado pela mensagem do assistente.")
        elif provider == "codex" and "input_tokens" in usage:
            print("A entrada do Codex já inclui as leituras do cache.")

    def run_cli(self, args: list[str]) -> dict | None:
        return _run([*args, *(["--include-config"] if self.include_config else []), f"--ledger-dir={self.data_dir}"])

    def review_options(self, *, use_case: bool = True) -> list[str]:
        options = [f"--provider={self.provider}", f"--model={self.model}", f"--budget-tokens={self.budget}"]
        if self.skill:
            options.append(f"--skill={self.skill}")
        options.extend(f"--lente={lente}" for lente in self.lentes)
        if self.blue:
            options.append("--blue")
        if use_case and self.investigation_id:
            options.append(f"--case-id={self.investigation_id}")
        return options

    def clear_navigation(self):
        self.paths = ()
        self.page = None
        self.slice_line = None
        self.ast_cache = AstCache()

    def read_page(self, path: str, previous=None):
        self.page = None
        requested_line = None
        if previous:
            start = previous["next_line"]
        else:
            path, requested_line = _read_reference(path)
            start = requested_line if requested_line is not None else 1
        result = read_source(self.repo, self.scope, path, self.data_dir, start=start, include_config=self.include_config)
        if previous and previous["commit"] != result["commit"]:
            print("O commit mudou. Use ler CAMINHO para recomeçar a leitura.")
            return
        if requested_line is not None and not result["withheld"] and start > result["total_lines"]:
            raise ValueError("A linha solicitada ultrapassa o fim do arquivo.")
        print(f"\n{_path_label(result['path'])}  ·  {result['commit'][:12]}  ·  {result['total_lines']} linhas")
        if result["withheld"]:
            print("Arquivo ocultado pela verificação de privacidade.")
            _fields(result["flags"])
            return
        for line, content in enumerate(result["lines"], start):
            print(f"{line:>5} │ {_safe(content)}")
        if result["next_line"] is not None:
            self.page = result
            print(f"/mais continua na linha {result['next_line']}.")

    def view(self, command):
        flags = {"/indexar": "--index", "/cobertura": "--index",
                 "/privacidade": "--privacy", "/politica": "--policy"}
        options = [f"--repo={self.repo}", f"--scope={self.scope}"]
        if command == "/privacidade":
            options.extend(self.review_options())
        result = self.run_cli([*options, flags[command], "--authorized"])
        if result is None:
            if command in {"/indexar", "/cobertura"}:
                self.paths = ()
            return
        if command in {"/indexar", "/cobertura"}:
            self.paths = tuple(entry["path"] for entry in result["files"])
        if command == "/cobertura":
            old = prior_git_blobs(self.data_dir, result["repository"], self.paths)
            same = changed = legacy = 0
            for item in result["files"]:
                path = item["path"]
                if path in old:
                    if old[path] is None:
                        legacy += 1
                    elif old[path] == item["oid"]:
                        same += 1
                    else:
                        changed += 1
            print(f"\nCobertura de envio em {_safe(result['commit'][:12])}")
            print(f"Elegíveis: {len(self.paths)}   Mesmo conteúdo: {same}   Alterados: {changed}")
            print(f"Sem envio registrado: {len(self.paths) - len(old)}   Legados sem OID: {legacy}")
        else:
            {"/indexar": _show_index, "/politica": _show_policy,
             "/privacidade": _show_privacy}[command](result)

    def audit(self, command, argument, *, authorized: bool = False):
        args = [f"--repo={self.repo}", f"--scope={self.scope}", "--authorized",
                *self.review_options(use_case=command != "/comparar")]
        if command == "/plano":
            result = self.run_cli([*args, "--plan"])
            if result is not None:
                _show_plan(result)
        elif command == "/comparar":
            result = self.run_cli([*args, f"--compare={argument}"])
            if result is not None:
                _fields(result)
        else:
            if self.provider == "codex":
                codex.require_identity_transport()
            preview = self.run_cli([*args, "--privacy"])
            if preview is None:
                return
            print(f"\nDestino: {DESTINATIONS[self.provider]}\nModelo: {_safe(self.model)}")
            print(f"Repositório: {_path_label(self.repo)}\nPerfil do relatório: {_path_label(self.data_dir)}")
            _show_program(self.blue)
            if self.skill:
                print(f"Foco: {self.skill}")
            if self.lentes:
                print("Lentes: " + ", ".join(self.lentes))
            _show_privacy(preview)
            if not preview["allowed_to_send"]:
                raise ValueError("Lote bloqueado. Confira a seleção, /politica e /privacidade.")
            if not authorized and input("Autoriza este envio? Digite ENVIAR ou sim: ").strip().casefold() not in {"enviar", "sim"}:
                raise ValueError("Auditoria cancelada.")
            result = self.run_cli([*args, f"--expect-selection={preview['selection_id']}"])
            if result is not None:
                self.audit_id = result.get("audit_id")
                _show_report(result, self.data_dir)

    def configure_review(self, command, arg):
        previous = self.chat_settings()
        if command == "/provedor":
            if arg:
                provider = arg.casefold()
                if provider not in DEFAULT_MODELS:
                    raise ValueError("Escolha um provedor: " + ", ".join(DEFAULT_MODELS) + ".")
                if provider != self.provider:
                    self.provider, self.model, self.blue = provider, DEFAULT_MODELS[provider], False
                    self.chat.approved = False
            print(f"Destino: {DESTINATIONS[self.provider]} · Modelo: {_safe(self.model)}")
            capabilities = provider_capabilities(self.provider)
            for key, label in (("conversation", "Conversa"), ("formal_audit", "Auditoria formal")):
                capability = capabilities[key]
                print(f"{label}: {'disponível' if capability['supported'] else 'indisponível'}. {capability['reason']}")
        elif command == "/modelo":
            validate_settings(self.provider, arg, self.blue, self.skill)
            self.model = arg
            print(f"Modelo selecionado: {_safe(self.model)}")
        elif command == "/skill":
            if arg:
                skill = None if arg.casefold() == "off" else arg.casefold()
                validate_settings(self.provider, self.model, self.blue, skill)
                self.skill = skill
            else:
                for name, description in SKILLS.items():
                    print(f"  {name} · {description}")
            print(f"Foco da revisão: {self.skill or 'geral'}")
        elif command == "/daybreak":
            mode = (arg or "on").casefold()
            if mode not in {"on", "off", "status"}:
                raise ValueError("Use /daybreak [on|off|status].")
            if mode != "status":
                validate_settings(self.provider, self.model, mode == "on", self.skill)
                self.blue = mode == "on"
            _show_program(self.blue)
        elif command == "/orcamento":
            if arg:
                if not re.fullmatch(r"[0-9]{1,19}", arg) or int(arg) >= 2**63:
                    raise ValueError("Informe um orçamento inteiro não negativo compatível com o checkpoint.")
                self.budget = int(arg)
            print(f"Orçamento por prompt: {self.budget} unidades (bytes UTF-8).")
        if command != "/provedor" and self.chat_settings() != previous:
            self.chat.clear()

    def local_analysis(self, command, arg):
        args = [f"--repo={self.repo}", "--authorized", f"--ledger-dir={self.data_dir}"]
        if self.include_config:
            args.append("--include-config")
        if command == "/fatiar":
            if arg.casefold() == "off":
                self.slice_line = None
                self.chat.clear()
                print("Fatiamento desativado.")
                return
            if not arg.isascii() or not arg.isdecimal() or len(arg) > 12:
                raise ValueError("Use /fatiar LINHA ou /fatiar off em um arquivo Python ou Java.")
            result = _run([*args, f"--scope={self.scope}", f"--slice={arg}"])
            if result is not None:
                self.slice_line, self.use_sources = int(arg), True
                self.chat.clear()
                print(f"{_path_label(result['path'])} · {result['commit'][:12]}")
                for row in result["lines"]:
                    print(f"{row['line']:>5} │ {_safe(row['text'])}")
            return
        scope = self.scope
        if arg is not None and arg.isascii() and arg.isdecimal():
            if len(arg) > 18:
                raise ValueError("Orçamento de análise inválido.")
            args.append(f"--review-bytes={arg}")
        elif arg is not None:
            scope = _scope(arg.replace("\\", "/"))
            if self.scope != "." and scope != self.scope and not scope.startswith(self.scope + "/"):
                raise ValueError("O caminho está fora do escopo selecionado. Consulte /escopo.")
        if scope == "." and self.scope == ".":
            scope = self.repo.resolve().relative_to(repository_root(self.repo)).as_posix()
        if self.investigation_id:
            args.append(f"--case-id={self.investigation_id}")
        activity(f"Analisando {display_path(scope)} no commit local…")
        result = _run([*args, f"--scope={scope}", "--analyze"], ast_cache=self.ast_cache)
        if result is not None:
            self.audit_id = result["audit_id"]
            print(f"{result['summary']} ID {self.audit_id}")
            print("Para investigar Java ou outras linguagens, use /indexar, selecione o arquivo com /escopo "
                  "e faça a pergunta com /perguntar.")
            if result.get("selection_status") == "partial":
                print("Seleção parcial. Consulte as omissões na cobertura do relatório.")
            if result.get("omitted_findings"):
                print(f"Observações omitidas pelo limite do relatório: {result['omitted_findings']}.")
            usage, planning = result["resource_usage"], result["planning"]
            print(f"Orçamento usado: {planning['spent_bytes']}/{planning['budget_bytes']} bytes · "
                  f"ASTs preparadas: {usage['ast_parses']} · ASTs reutilizadas: {usage['ast_cache_hits']}")
            metrics = result["cyclomatic_complexity"]
            if metrics["functions"]:
                peak = metrics["functions"][0]
                print(f"Complexidade ciclomática em {metrics['total']} funções. "
                      f"Máxima de {peak['complexity']} em {_path_label(peak['path'])}:{peak['line']} "
                      f"({_safe(peak['name'])}).")
            for finding in result["findings"]:
                print(f"{finding['rule_id']}  {_path_label(finding['path'])}:{finding['line']}  {_safe(finding['observation'])}")
            print(f"Raiz Merkle {result['evidence_seal']['root']}")

    def inspect_saved(self, command, arg):
        root = repository_root(self.repo)
        if command in {"/estado", "/decidir"}:
            if command == "/decidir":
                parts = arg.split(maxsplit=2)
                if len(parts) != 3:
                    raise ValueError("Use /decidir FINDING_ID ESTADO NOTA.")
                note = _argument(parts[2])
                if not note:
                    raise ValueError("Informe uma justificativa para a decisão.")
                require_finding_directory(self.data_dir, root, parts[0], directory=self.repo)
                decision = transition(self.data_dir, parts[0], parts[1].upper(), note, repository=root)
            else:
                require_finding_directory(self.data_dir, root, arg, directory=self.repo)
                decision = status(self.data_dir, arg, repository=root)
            _fields(decision)
            print("Próximos estados: " + ", ".join(next_states(decision["state"])))
        elif command == "/historico":
            rows = history(self.data_dir, root, directory=self.repo, include_selection=True)
            if not rows:
                print("Nenhuma auditoria encontrada para este repositório.")
            for row in rows:
                selection = {"partial": "parcial", "selected_scope": "escopo selecionado"}.get(
                    row["selection_status"], "não informada")
                print(f"{_safe(row['audit_id'])}  {_safe(row['started_at'])}  "
                      f"{_path_label(row['scope'])}  {_safe(row['model'])}  seleção: {selection}")
        elif command == "/exportar":
            # Validate the ID before using it in a filename.
            parts = arg.split(maxsplit=1)
            audit_id = parts[0]
            if not re.fullmatch(r"audit_[0-9a-f]{32}", audit_id):
                raise ValueError("Identificador de auditoria inválido.")
            dest = _argument(parts[1]) if len(parts) == 2 else f"anaconda-{audit_id}.md"
            if not dest:
                raise ValueError("Informe um caminho para o relatório.")
            try:
                result = export_report(self.data_dir, root, audit_id, Path(dest).expanduser(), directory=self.repo)
            except FileExistsError:
                raise ValueError("O arquivo já existe. Use /exportar AUDIT_ID OUTRO_ARQUIVO.md.") from None
            print(f"Relatório exportado: {_path_label(result['path'])}")
        else:
            _fields(inspect_report(self.data_dir, root, arg, command[1:], directory=self.repo))
            self.audit_id = arg

    def execute(self, line: str):
        parsed = parse_command(line)
        if parsed is None:
            if line.strip():
                self.ask(line.strip())
            return
        try:
            return self.execute_command(*parsed)
        except KeyboardInterrupt:
            if parsed[0] != "/login":
                raise
            print("Login cancelado.")

    def execute_command(self, command: str, value: str, *, authorized: bool = False):
        param, _ = COMMANDS[command]
        if value and not param:
            raise ValueError(f"{command} não recebe argumentos. Veja /ajuda ou use /perguntar TEXTO.")
        if command == "/perguntar" and value:
            self.ask(value, authorized=authorized)
            return
        arg = _argument(value, with_line=command == "/ler")
        if not arg and param and (value or not param.startswith("[")):
            raise ValueError(f"Use {command} {param}.")
        if param.startswith("[AUDIT_ID") and not arg:
            arg = self.audit_id
            if not arg:
                raise ValueError(f"Use {command} AUDIT_ID. Consulte os IDs em /historico.")
        if command == "/sair":
            print("Até logo!")
            return False
        if command == "/ajuda":
            _help(arg)
        elif command == "/update":
            from .updater import update_package
            update_package()
            return False
        elif command == "/login":
            login_args = arg.casefold().split() if arg else []
            if login_args in (["entrar"], ["codex", "entrar"]):
                print("Iniciando autenticação do Codex pelo cliente oficial.")
                codex.login_chatgpt()
                print("Login local do Codex confirmado pelo ChatGPT.")
            elif login_args not in ([], ["codex"], ["claude-code"]):
                raise ValueError("Use /login [codex|claude-code], /login entrar ou /login codex entrar.")
            elif (login_args[0] if login_args else self.provider) == "claude-code":
                print("Claude Code · claude auth status")
                _fields(claude_code.authentication_status())
                print("Para entrar no Claude Code, use claude auth login no terminal.")
            elif codex.logged_in():
                print("Login local do Codex confirmado pelo ChatGPT.")
                print("Para iniciar o login, use /login entrar ou anaconda codex login.")
            else:
                raise ValueError("O Codex CLI não confirmou um login local pelo ChatGPT. "
                                 "Use /login entrar ou anaconda codex login para entrar.")
        elif command == "/tentativas":
            result = self.run_cli([f"--attempts={arg}"] if arg else ["--attempts"])
            if result is not None:
                if result["attempts"]:
                    _fields(result["attempts"])
                else:
                    print("Nenhuma tentativa encontrada neste perfil.")
        elif command in {"/casos", "/caso", "/caso-criar", "/caso-evento", "/caso-retomar", "/caso-vincular", "/caso-exportar"}:
            from .investigation_ui import handle_case
            mutating = command in {"/caso-evento", "/caso-retomar", "/caso-vincular"}
            with audit_lock(self.data_dir) if mutating else nullcontext():
                handle_case(self, command, arg, authorized=authorized, show=_fields, path_label=_path_label)
        elif command in {"/lentes", "/investigar", "/classificar"}:
            from .lens_ui import handle_classify, handle_investigate, handle_lenses
            if command == "/lentes":
                handle_lenses(self, arg)
            elif command == "/investigar":
                handle_investigate(self, arg, authorized=authorized)
            else:
                handle_classify(self, arg)
        elif command in {"/implementar", "/aplicar", "/descartar", "/patches"}:
            from .patch_ui import handle_patch
            handle_patch(self, command, arg, authorized=authorized)
        elif command == "/cache":
            self.show_cache()
        elif command == "/limpar":
            self.chat = Conversation()
            self.ast_cache = AstCache()
            if self.clear_input_history:
                self.clear_input_history()
            print("Histórico do modelo e cache de contexto descartados.")
        elif command == "/config":
            if arg and arg.casefold() not in {"on", "off"}:
                raise ValueError("Use /config [on|off].")
            if arg and self.include_config != (arg.casefold() == "on"):
                self.include_config = arg.casefold() == "on"
                self.chat.clear()
                self.clear_navigation()
            print(f"Configurações explícitas: {'ativas' if self.include_config else 'desativadas'}.")
        elif command == "/contexto":
            if arg:
                if arg.casefold() not in {"on", "off"}:
                    raise ValueError("Use /contexto [on|off].")
                enabled = arg.casefold() == "on"
                if enabled != self.use_sources:
                    self.chat.clear()
                    self.use_sources = enabled
            print(f"Fontes Git na conversa: {'ativas' if self.use_sources else 'desativadas'}.")
        elif command == "/repo":
            self.select_repository(Path(arg))
            print(f"Repositório selecionado: {_path_label(self.repo)}")
        elif command == "/escopo":
            scope = _scope(arg.replace("\\", "/"))
            try:
                root = repository_root(self.repo)
            except ValueError:
                if self.investigation_id:
                    raise ValueError("Não foi possível abrir o repositório Git indicado.") from None
            else:
                if not (root / scope).is_relative_to(self.repo.resolve()):
                    raise ValueError("O escopo ultrapassa o diretório indicado em --repo.")
            if self.scope != scope or not self.use_sources:
                self.chat.clear()
            if self.scope != scope:
                self.investigation_id = None
            self.scope = scope
            if not self.investigation_id:
                self.audit_id = None
                self.clear_navigation()
            self.use_sources = True
            print(f"Escopo selecionado: {_path_label(self.scope)}")
        elif command in {"/provedor", "/modelo", "/daybreak", "/skill", "/orcamento"}:
            self.configure_review(command, arg)
        elif command == "/ler":
            self.read_page(arg)
        elif command == "/mais":
            if self.page:
                self.read_page(self.page["path"], self.page)
            else:
                print("Nenhuma página seguinte. Use ler CAMINHO.")
        elif command in {"/indexar", "/privacidade", "/politica", "/cobertura"}:
            self.view(command)
        elif command == "/buscar":
            found = self.run_cli([f"--repo={self.repo}", f"--scope={self.scope}", "--authorized", f"--search={arg}"])
            coverage = found["coverage"]
            print(f"Commit {found['commit'][:12]} · {coverage['searchable_files']}/{coverage['eligible_files']} "
                  f"arquivos pesquisados · {coverage['returned_results']}/{coverage['candidate_results']} resultados")
            shown = 0
            for hit in found["results"]:
                print(f"{_path_label(hit['path'])}:{hit['start_line']}  {_safe(hit['snippet'])}")
                for relation in hit["relations"][:2]:
                    print(f"  chamada {_path_label(relation['source_path'])}:{relation['source_line']} -> "
                          f"{_path_label(relation['target_path'])}:{relation['target_line']}")
                    shown += 1
            print(f"Relações confirmadas: {coverage['relations']} · Exibidas: {shown} · "
                  f"Omitidas: {coverage['relations'] - shown} · Chamadas sem resolução: {coverage['unresolved_calls']}")
        elif command in {"/plano", "/auditar", "/comparar"}:
            self.audit(command, arg, authorized=authorized)
        elif command in {"/analisar", "/fatiar"}:
            self.local_analysis(command, arg)
        elif command in {"/regras", "/ochiai", "/minimizar"}:
            args = {"/regras": ["--rules"], "/ochiai": [f"--ochiai={arg}"], "/minimizar": [f"--minimize={arg}"]}
            result = self.run_cli(args[command])
            if result is not None:
                _fields(result)
        elif command in {"/vinculos", "/vincular", "/integridade"}:
            audit_id = self.audit_id if command == "/vincular" else arg
            if not audit_id:
                raise ValueError("Selecione primeiro a auditoria com /vinculos AUDIT_ID.")
            root = repository_root(self.repo)
            repository_report(self.data_dir, root, audit_id, directory=self.repo)
            graph = claim_graph(self.data_dir, audit_id, Path(arg) if command == "/vincular" else None,
                                repository=root)
            self.audit_id = audit_id
            _fields(graph["report_integrity"] if command == "/integridade" else graph)
        elif command == "/arquitetura":
            graph = module_graph(self.repo, self.scope, self.data_dir)
            print(f"\nArquitetura · {_path_label(graph['scope'])} · {_safe(graph['commit'][:12])}")
            for directory in graph["directories"]:
                print(f"  {_path_label(directory['path'])}  ({directory['direct_files']} arquivos diretos)")
            print("Dependências Python")
            for edge in graph["edges"]:
                print(f"  {_safe(edge['source'])} → {_safe(edge['target'])}")
            print("Componentes em ordem de dependência")
            _fields(graph["topology"]["dependency_order"])
            print("Dependências circulares")
            _fields(graph["topology"]["cycles"])
            _fields(graph["coverage"])
            _fields(graph["limitations"])
        elif command == "/checkpoint":
            stored = checkpoint(self.data_dir, self.repo, self.scope, self.model, self.budget,
                                audit_id=self.audit_id, blue=self.blue, provider=self.provider, skill=self.skill,
                                slice_line=self.slice_line, use_sources=self.use_sources, include_config=self.include_config,
                                investigation_id=self.investigation_id, page=self.page)
            print(f"Checkpoint salvo · {_path_label(stored['scope'])} · {_safe(stored['commit'][:12])}")
        elif command == "/retomar":
            saved = resume(self.data_dir, self.repo)
            self.investigation_id = saved.get("investigation_id")
            self.scope, self.model, self.budget = saved["scope"], saved["model"], saved["budget_tokens"]
            self.audit_id = saved["audit_id"]
            self.provider, self.blue, self.skill = saved["provider"], saved["blue"], saved["skill"]
            if self.provider == "claude":
                print("O checkpoint guarda a antiga API. Escolha /provedor claude-code ou /provedor codex antes de enviar.")
            self.clear_navigation()
            self.page = saved.get("page")
            self.slice_line = saved.get("slice_line")
            self.use_sources = saved["use_sources"]
            self.include_config = saved.get("include_config", False)
            self.chat.clear()
            print(f"Sessão retomada · {_path_label(self.scope)} · {_safe(self.model)} · orçamento {self.budget} bytes UTF-8")
            if self.page:
                print(f"Use /mais para continuar na linha {self.page['next_line']}.")
            if self.investigation_id:
                print(f"Caso: {_safe(self.investigation_id)} · status: {_safe(saved['investigation_status'])} · "
                      f"desatualizado: {'sim' if saved['investigation_stale'] else 'não'}")
                if saved["investigation_stale"]:
                    reasons = saved["investigation_stale_reasons"]
                    changed = [label for key, label in (("commit", "commit"), ("policy", "política")) if key in reasons]
                    print(f"Divergência de {' e '.join(changed)}. Confira /caso antes de usar a ação anterior.")
                elif saved["investigation_status"] == "completed":
                    print(f"Motivo da conclusão: {_safe(saved['investigation_completion_reason'] or 'Não registrado.')}")
                elif saved["investigation_status"] in {"active", "paused"}:
                    print(f"Hipótese: {_safe(saved['investigation_hypothesis'] or 'Não registrada.')}")
                    print(f"Próxima ação: {_safe(saved['investigation_next_action'] or 'Não registrada.')}")
            if self.slice_line is not None:
                print(f"Fatia de contexto na linha {self.slice_line}.")
            print(f"Destino: {DESTINATIONS[self.provider]} · Foco: {self.skill or 'geral'}")
            _show_program(self.blue)
            if saved["stale"]:
                print("O HEAD mudou desde o checkpoint. A próxima leitura usará o commit atual.")
        elif command == "/doctor":
            _fields(doctor())
        elif command == "/benchmark":
            _fields(benchmark(Path(arg)) if arg else benchmark_cases())
        elif command == "/relatorio":
            report = repository_report(self.data_dir, repository_root(self.repo), arg, directory=self.repo)
            _show_report(report, self.data_dir)
            self.audit_id = arg
        else:
            self.inspect_saved(command, arg)

    def select_repository(self, path: Path, scope: str | None = None) -> None:
        candidate = path.expanduser().resolve()
        if not candidate.is_dir():
            raise ValueError("O diretório do repositório não existe.")
        try:
            root = repository_root(candidate)
        except ValueError as exc:
            raise ValueError("Não foi possível abrir o repositório Git indicado.") from exc
        subdir = candidate.relative_to(root).as_posix()
        target = scope if scope is not None else (self.scope if candidate == self.repo else subdir)
        if scope is None and target == ".":
            target = subdir
        if not (root / target).is_relative_to(candidate):
            raise ValueError("O escopo ultrapassa o diretório indicado em --repo.")
        if (self.repo, self.scope) != (candidate, target):
            self.repo, self.scope, self.audit_id = candidate, target, None
            self.investigation_id = None
            self.clear_navigation()
            self.chat.clear()
        elif not self.use_sources:
            self.chat.clear()
        self.use_sources = True


def session(*, data_dir: Path | None = None, provider: str = "codex", model: str = cli.DEFAULT_MODEL,
            blue: bool = False, skill: str | None = None, budget: int = 32_000, scope: str | None = None,
            repo: Path | None = None, command: tuple[str, str] | None = None, keep_open: bool = False,
            authorized: bool = False, include_config: bool = False, case_id: str | None = None,
            revisado: str | None = None) -> int:
    """Run the same command dispatcher for the interactive bar and script input."""
    state = Session(data_dir=(data_dir or Path(".anaconda")).absolute(), provider=provider, model=model,
                    blue=blue, skill=skill, budget=budget, include_config=include_config, revisado=revisado)
    if scope is not None:
        scope = _scope(scope.replace("\\", "/"))
    if repo is not None:
        state.select_repository(repo, scope)
    elif scope is not None:
        state.scope, state.use_sources = scope, True
    if (repo is not None and scope is None and case_id is None and command
            and command[0] == "/caso-retomar" and command[1]):
        case_id = _argument(command[1])
    if case_id is not None:
        from .investigation_ui import select_case
        if command and command[0] == "/caso-retomar" and command[1] and _argument(command[1]) != case_id:
            raise ValueError("O ID de /caso-retomar difere de --case-id.")
        select_case(state, case_id, adopt_scope=scope is None)
    # Windows text pipelines can have a legacy encoding without box-drawing characters.
    if isinstance(sys.stdout, io.TextIOWrapper) and not sys.stdout.isatty():
        sys.stdout.reconfigure(errors="backslashreplace")
    if command is not None:
        try:
            finished = state.execute_command(*command, authorized=authorized) is False
        except EOFError:
            raise ValueError("Entrada encerrada antes da confirmação. Envio cancelado.") from None
        if authorized:
            state.chat.approved = False
        if not keep_open and command[0] == "/retomar" and state.page:
            print("Acrescente --console ao comando retomar para manter a sessão aberta.")
        if finished or not keep_open:
            return 0
    console = interactive_console({name: desc for name, (_, desc) in COMMANDS.items()})
    if console:
        state.clear_input_history = console.clear_history
        console.welcome(state.repo, state.scope, state.model, provider=state.provider)
    else:
        print("ANACONDA · Revisão defensiva")
        for name, purpose in start_actions(state.provider):
            print(f"  {name:<18} {purpose}")
        print(f"Repositório: {_path_label(state.repo)}\nEscopo: {_path_label(state.scope)}\nModelo: {_safe(state.model)}")
    try:
        while True:
            line = (console.read(state.repo, state.scope, state.model, paths=state.paths,
                                 provider=state.provider, sources=state.use_sources, blue=state.blue)
                    if console else input("\nanaconda> "))
            try:
                if state.execute(line) is False:
                    return 0
            except (LedgerError, ValueError, OSError, RuntimeError) as exc:
                print(f"ANACONDA: {_safe(exc)}")
    except EOFError:
        print("\nSessão encerrada.")
        return 0
    except KeyboardInterrupt:
        print("\nSessão interrompida.")
        return 130
