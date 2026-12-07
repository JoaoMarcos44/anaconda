"""Interactive, local-first terminal for the existing ANACONDA commands."""
from __future__ import annotations

from contextlib import redirect_stdout
from dataclasses import dataclass, field
import io
import json
from pathlib import Path
import re
import sys
import unicodedata

from review_ledger.models import LedgerError

from . import cli
from .architecture import module_graph
from .console_ui import interactive_console
from .inspection import export_report, history, inspect_report
from .local_tools import benchmark, benchmark_cases, doctor
from .reader import read_source
from .reporting import markdown
from .review import DEFAULT_MODELS, DESTINATIONS, SKILLS, validate_settings
from .session_state import checkpoint, resume
from .snapshot import _scope, repository_root
from .workflow import audit_decisions, next_states, prior_git_blobs, status, transition


_BANNER = r"""
       /^\/^\
     _|__|  o|
    /  / \__/---<
   /__/     \  \
      \      \  \__________
       \______\            \___
               \_______________\~~~~
            ANACONDA
"""

COMMANDS = {
    "/ajuda": ("", "mostrar os comandos disponíveis"),
    "/repo": ("CAMINHO", "escolher o repositório Git"),
    "/escopo": ("CAMINHO", "selecionar uma pasta ou arquivo no repositório"),
    "/indexar": ("", "listar arquivos elegíveis e completar seus caminhos com Tab"),
    "/ler": ("CAMINHO", "ler as linhas de um arquivo do commit HEAD"),
    "/mais": ("", "ler a próxima página do arquivo"),
    "/arquitetura": ("", "mapear diretórios e importações locais do Python"),
    "/cobertura": ("", "contar arquivos enviados e alterações desde o envio"),
    "/provedor": ("[codex|claude]", "consultar ou selecionar o destino da revisão"),
    "/modelo": ("NOME", "selecionar o modelo do provedor"),
    "/skill": ("[NOME|off]", "listar focos de revisão ou aplicar um deles"),
    "/daybreak": ("[on|off|status]", "ativar, desativar ou consultar o programa Daybreak Blue"),
    "/orcamento": ("[UNIDADES]", "consultar ou definir a reserva por prompt"),
    "/plano": ("", "planejar uma revisão offline"),
    "/politica": ("", "consultar a política do repositório"),
    "/privacidade": ("", "examinar o lote em busca de dados sensíveis"),
    "/auditar": ("", "enviar a seleção para revisão após confirmação"),
    "/checkpoint": ("", "salvar escopo, modelo e orçamento"),
    "/retomar": ("", "restaurar o checkpoint do repositório"),
    "/historico": ("", "listar as auditorias locais do repositório"),
    "/findings": ("[AUDIT_ID]", "consultar hipóteses de uma auditoria"),
    "/estado": ("FINDING_ID", "consultar decisões e próximos estados possíveis"),
    "/decidir": ("FINDING_ID ESTADO NOTA", "registrar uma decisão humana com justificativa"),
    "/evidencias": ("[AUDIT_ID]", "consultar citações e suas origens"),
    "/critico": ("[AUDIT_ID]", "examinar as evidências e limitações registradas"),
    "/tokens": ("[AUDIT_ID]", "consultar o consumo informado pelo provedor"),
    "/comparar": ("[AUDIT_ID]", "comparar as citações com o commit atual"),
    "/relatorio": ("[AUDIT_ID]", "ler um relatório salvo"),
    "/exportar": ("[AUDIT_ID [ARQUIVO]]", "gravar o relatório e as decisões em Markdown"),
    "/benchmark": ("[CAMINHO_JSON]", "ver casos de referência ou pontuar resultados offline"),
    "/doctor": ("", "verificar a instalação local"),
    "/sair": ("", "encerrar a sessão"),
}


def _safe(value: object) -> str:
    """Avoid interpreting terminal control characters in untrusted paths."""
    return "".join(f"\\u{ord(char):04x}" if unicodedata.category(char) in {"Cc", "Cf", "Cs"}
                   else char for char in str(value))


def _argument(value: str) -> str | None:
    value = value.strip()
    if not value:
        return None
    if value[0] in "\"'":
        if len(value) < 2 or value[-1] != value[0]:
            print("Feche as aspas do argumento e tente novamente.")
            return None
        return value[1:-1].strip() or None
    return value


def _run(args: list[str]) -> dict | None:
    """Use the CLI's validation and services, formatting its JSON for people."""
    output = io.StringIO()
    with redirect_stdout(output):
        code = cli.main(args)
    return json.loads(output.getvalue()) if code == 0 else None


def _show_plan(result: dict) -> None:
    print("\nPlano offline")
    for key, label in (("repository", "Repositório"), ("commit", "Commit"),
                       ("scope", "Escopo"), ("model", "Modelo")):
        print(f"{label}: {_safe(result[key])}")
    print(f"Provedor: {_safe(result['provider'])}")
    if result.get("skill"):
        print(f"Foco: {_safe(result['skill'])}")
    _show_program(result["access_program_requested"] == "daybreak_blue")
    selected = result["selected"]
    print(f"Arquivos elegíveis: {result['eligible_count']} · Lidos no lote: {result['read_count']}")
    print(f"Arquivos selecionados: {len(selected)}")
    for path in selected:
        print(f"  - {_safe(path)}")
    planning = result["planning"]
    print(f"Reserva do prompt: {planning['prompt_reserve_bytes']} bytes "
          f"de {planning['budget_tokens']} unidades disponíveis")
    skipped = result["skipped"]
    if skipped:
        print("Omissões: " + ", ".join(f"{_safe(reason)}: {count}" for reason, count in skipped.items()))
    else:
        print("Omissões: nenhuma registrada")


def _show_program(blue: bool) -> None:
    print(f"Programa solicitado: {'Daybreak Blue' if blue else 'padrão'}")


def _show_report(result: dict, data_dir: Path) -> None:
    print(f"\nID da auditoria: {_safe(result['audit_id'])}")
    print(markdown(result, decisions=audit_decisions(data_dir, result)))


def _show_index(result: dict) -> None:
    print("\nÍndice local")
    print(f"Commit: {_safe(result['commit'])}")
    print(f"Escopo: {_safe(result['scope'])}")
    print(f"Arquivos elegíveis: {_safe(result['eligible_count'])}")
    for item in result["files"][:60]:
        print(f"  - {_safe(item['path'])} ({_safe(item['bytes'])} bytes, oid {_safe(item['oid'])})")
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
    print(f"Escopo: {_safe(result['scope'])}")
    print("Arquivos selecionados:")
    for path in result["selected"]:
        print(f"  - {_safe(path)}")
    print("Sinais encontrados:")
    for flag in result["flags"]:
        print(f"  - {_safe(flag['path'])}:{_safe(flag['line'])} - {_safe(flag['rule'])}")
    print(f"Permitido enviar: {'sim' if result['allowed_to_send'] else 'não'}")


def _show_policy(result: dict) -> None:
    print("\nPolítica local")
    print(f"Repositório: {_safe(result['repository'])}")
    policy = result["policy"]
    print(f"Configurada: {'sim' if policy['configured'] else 'não'}")
    print(f"Envio permitido pela política: {'sim' if policy['allow_send'] else 'não'}")
    for key, label in (("allow", "Permitir"), ("deny", "Negar")):
        print(f"{label}:")
        for pattern in policy[key]:
            print(f"  - {_safe(pattern)}")


def _help() -> None:
    print("\nComandos da sessão")
    for command, (param, description) in COMMANDS.items():
        usage = f"{command} {param}".rstrip()
        print(f"  {usage:<24} {description}")
    print("\nDigite ler CAMINHO ou /ler CAMINHO. Caminhos são relativos à raiz Git.")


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
    blue: bool = False
    provider: str = "codex"
    skill: str | None = None

    def run_cli(self, args: list[str]) -> dict | None:
        return _run([*args, f"--ledger-dir={self.data_dir}"])

    def review_options(self) -> list[str]:
        options = [f"--provider={self.provider}", f"--model={self.model}", f"--budget-tokens={self.budget}"]
        if self.skill:
            options.append(f"--skill={self.skill}")
        if self.blue:
            options.append("--blue")
        return options

    def clear_navigation(self):
        self.paths = ()
        self.page = None

    def read_page(self, path: str, previous=None):
        self.page = None
        start = previous["next_line"] if previous else 1
        result = read_source(self.repo, self.scope, path, self.data_dir, start=start)
        if previous and previous["commit"] != result["commit"]:
            print("O commit mudou. Use ler CAMINHO para recomeçar a leitura.")
            return
        print(f"\n{_safe(result['path'])}  ·  {result['commit'][:12]}  ·  {result['total_lines']} linhas")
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

    def audit(self, command, argument):
        args = [f"--repo={self.repo}", f"--scope={self.scope}", "--authorized", *self.review_options()]
        if command == "/plano":
            result = self.run_cli([*args, "--plan"])
            if result is not None:
                _show_plan(result)
        elif command == "/comparar":
            result = self.run_cli([*args, f"--compare={argument}"])
            if result is not None:
                _fields(result)
        else:
            preview = self.run_cli([*args, "--privacy"])
            if preview is None:
                return
            print(f"\nDestino: {DESTINATIONS[self.provider]}\nModelo: {_safe(self.model)}")
            print(f"Repositório: {_safe(self.repo)}\nPerfil do relatório: {_safe(self.data_dir)}")
            _show_program(self.blue)
            if self.skill:
                print(f"Foco: {self.skill}")
            _show_privacy(preview)
            if not preview["allowed_to_send"]:
                print("Lote bloqueado. Confira a seleção, /politica e /privacidade.")
                return
            if input("Autoriza este envio? Digite ENVIAR ou sim: ").strip().casefold() not in {"enviar", "sim"}:
                print("Auditoria cancelada.")
                return
            result = self.run_cli([*args, f"--expect-selection={preview['selection_id']}"])
            if result is not None:
                self.audit_id = result.get("audit_id")
                _show_report(result, self.data_dir)

    def configure_review(self, command, arg):
        if command == "/provedor":
            if arg:
                provider = arg.casefold()
                if provider not in DEFAULT_MODELS:
                    raise ValueError("Escolha o provedor codex ou claude.")
                if provider != self.provider:
                    self.provider, self.model, self.blue = provider, DEFAULT_MODELS[provider], False
            print(f"Destino: {DESTINATIONS[self.provider]} · Modelo: {_safe(self.model)}")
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
                print("Use /daybreak [on|off|status].")
                return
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
                decision = transition(self.data_dir, parts[0], parts[1].upper(), note, repository=root)
            else:
                decision = status(self.data_dir, arg, repository=root)
            _fields(decision)
            print("Próximos estados: " + ", ".join(next_states(decision["state"])))
        elif command == "/historico":
            rows = history(self.data_dir, root)
            if not rows:
                print("Nenhuma auditoria encontrada para este repositório.")
            for row in rows:
                print(f"{_safe(row['audit_id'])}  {_safe(row['started_at'])}  "
                      f"{_safe(row['scope'])}  {_safe(row['model'])}")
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
                result = export_report(self.data_dir, root, audit_id, Path(dest).expanduser())
            except FileExistsError:
                print("O arquivo já existe. Use /exportar AUDIT_ID OUTRO_ARQUIVO.md.")
                return
            print(f"Relatório exportado: {_safe(result['path'])}")
        else:
            _fields(inspect_report(self.data_dir, root, arg, command[1:]))
            self.audit_id = arg

    def execute(self, line):
        parts = line.strip().split(maxsplit=1)
        if not parts:
            return
        command = "/" + parts[0].casefold().lstrip("/")
        if command not in COMMANDS:
            print("Comando desconhecido. Digite /ajuda.")
            return
        param, _ = COMMANDS[command]
        value = parts[1] if len(parts) == 2 else ""
        if value and not param:
            print(f"{command} não recebe argumentos. Veja /ajuda.")
            return
        arg = _argument(value)
        if not arg and param and (value or not param.startswith("[")):
            print(f"Use {command} {param}.")
            return
        if param.startswith("[AUDIT_ID") and not arg:
            arg = self.audit_id
            if not arg:
                print(f"Use {command} AUDIT_ID. Consulte os IDs em /historico.")
                return
        if command == "/sair":
            print("Até logo!")
            return False
        if command == "/ajuda":
            _help()
        elif command == "/repo":
            candidate = Path(arg).expanduser().resolve()
            if not candidate.is_dir():
                print("O diretório do repositório não existe.")
                return
            if self.repo != candidate:
                self.repo, self.scope, self.audit_id = candidate, ".", None
                self.clear_navigation()
            print(f"Repositório selecionado: {_safe(self.repo)}")
        elif command == "/escopo":
            self.scope = _scope(arg.replace("\\", "/"))
            self.audit_id = None
            self.clear_navigation()
            print(f"Escopo selecionado: {_safe(self.scope)}")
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
        elif command in {"/plano", "/auditar", "/comparar"}:
            self.audit(command, arg)
        elif command == "/arquitetura":
            graph = module_graph(self.repo, self.scope, self.data_dir)
            print(f"\nArquitetura · {_safe(graph['scope'])} · {_safe(graph['commit'][:12])}")
            for directory in graph["directories"]:
                print(f"  {_safe(directory['path'])}  ({directory['direct_files']} arquivos diretos)")
            print("Dependências Python")
            for edge in graph["edges"]:
                print(f"  {_safe(edge['source'])} → {_safe(edge['target'])}")
            _fields(graph["coverage"])
            _fields(graph["limitations"])
        elif command == "/checkpoint":
            stored = checkpoint(self.data_dir, self.repo, self.scope, self.model, self.budget,
                                audit_id=self.audit_id, blue=self.blue, provider=self.provider, skill=self.skill)
            print(f"Checkpoint salvo · {_safe(stored['scope'])} · {_safe(stored['commit'][:12])}")
        elif command == "/retomar":
            saved = resume(self.data_dir, self.repo)
            self.scope, self.model, self.budget = saved["scope"], saved["model"], saved["budget_tokens"]
            self.audit_id = saved["audit_id"]
            self.provider, self.blue, self.skill = saved["provider"], saved["blue"], saved["skill"]
            self.clear_navigation()
            print(f"Sessão retomada · {_safe(self.scope)} · {_safe(self.model)} · orçamento {self.budget}")
            print(f"Destino: {DESTINATIONS[self.provider]} · Foco: {self.skill or 'geral'}")
            _show_program(self.blue)
            if saved["stale"]:
                print("O HEAD mudou desde o checkpoint. A próxima leitura usará o commit atual.")
        elif command == "/doctor":
            _fields(doctor())
        elif command == "/benchmark":
            _fields(benchmark(Path(arg)) if arg else benchmark_cases())
        elif command == "/relatorio":
            result = self.run_cli([f"--report={arg}"])
            if result is not None:
                _show_report(result, self.data_dir)
        else:
            self.inspect_saved(command, arg)


def session(*, data_dir: Path | None = None, provider: str = "codex", model: str = cli.DEFAULT_MODEL,
            blue: bool = False, skill: str | None = None, budget: int = 32_000, scope: str = ".") -> int:
    """Run the same command dispatcher for the interactive bar and script input."""
    state = Session(data_dir=(data_dir or Path(".anaconda")).absolute(), provider=provider, model=model,
                    blue=blue, skill=skill, budget=budget, scope=scope)
    # Windows text pipelines can have a legacy encoding without box-drawing characters.
    if isinstance(sys.stdout, io.TextIOWrapper) and not sys.stdout.isatty():
        sys.stdout.reconfigure(errors="backslashreplace")
    console = interactive_console({name: desc for name, (_, desc) in COMMANDS.items()})
    if console:
        console.welcome(state.repo, state.scope, state.model)
    else:
        print(_BANNER)
        print("Auditoria estática local-first. Digite /ajuda para ver os comandos.")
        print(f"Repositório: {_safe(state.repo)}\nEscopo: {_safe(state.scope)}\nModelo: {_safe(state.model)}")
    try:
        while True:
            line = (console.read(state.repo, state.scope, state.model, paths=state.paths)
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
