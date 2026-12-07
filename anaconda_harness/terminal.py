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
from .local_tools import benchmark, doctor
from .reader import read_source
from .reporting import markdown
from .session_state import checkpoint, resume
from .snapshot import _scope, repository_root
from .workflow import prior_git_blobs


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
    "/modelo": ("NOME", "selecionar o modelo do Codex"),
    "/orcamento": ("[UNIDADES]", "consultar ou definir a reserva por prompt"),
    "/plano": ("", "planejar uma revisão offline"),
    "/politica": ("", "consultar a política do repositório"),
    "/privacidade": ("", "examinar o lote em busca de dados sensíveis"),
    "/auditar": ("", "enviar a seleção para revisão após confirmação"),
    "/checkpoint": ("", "salvar escopo, modelo e orçamento"),
    "/retomar": ("", "restaurar o checkpoint do repositório"),
    "/historico": ("", "listar as auditorias locais do repositório"),
    "/findings": ("AUDIT_ID", "consultar hipóteses de uma auditoria"),
    "/evidencias": ("AUDIT_ID", "consultar citações e suas origens"),
    "/critico": ("AUDIT_ID", "examinar as evidências e limitações registradas"),
    "/tokens": ("AUDIT_ID", "consultar o consumo informado pelo provedor"),
    "/comparar": ("AUDIT_ID", "comparar as citações com o commit atual"),
    "/relatorio": ("AUDIT_ID", "ler um relatório salvo"),
    "/exportar": ("AUDIT_ID", "gravar o relatório em Markdown"),
    "/benchmark": ("CAMINHO_JSON", "pontuar resultados rotulados offline"),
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
    selected = result["selected"]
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


def _show_report(result: dict) -> None:
    print(f"\nID da auditoria: {_safe(result['audit_id'])}")
    print(markdown(result))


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
        if command == "/privacidade" and self.budget != 32_000:
            options.append(f"--budget-tokens={self.budget}")
        result = _run([*options, flags[command], "--authorized"])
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
        args = [f"--repo={self.repo}", f"--scope={self.scope}", f"--model={self.model}",
                f"--budget-tokens={self.budget}", "--authorized"]
        if command == "/plano":
            result = _run([*args, "--plan"])
            if result is not None:
                _show_plan(result)
        elif command == "/comparar":
            result = _run([*args, f"--compare={argument}"])
            if result is not None:
                _fields(result)
        else:
            print("\nA auditoria enviará ao Codex o conteúdo dos arquivos selecionados "
                  "do commit HEAD dentro do escopo. O relatório será salvo em .anaconda "
                  "no diretório em que a sessão foi iniciada.")
            print(f"Repositório: {_safe(self.repo)}\nEscopo: {_safe(self.scope)}\nModelo: {_safe(self.model)}")
            if input("Autoriza este envio? Digite ENVIAR ou sim: ").strip().casefold() not in {"enviar", "sim"}:
                print("Auditoria cancelada.")
                return
            result = _run(args)
            if result is not None:
                self.audit_id = result.get("audit_id")
                _show_report(result)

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
        elif command == "/modelo":
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}", arg):
                raise ValueError("Identificador de modelo inválido.")
            self.model = arg
            print(f"Modelo selecionado: {_safe(self.model)}")
        elif command == "/orcamento":
            if arg:
                if not re.fullmatch(r"[0-9]{1,19}", arg) or int(arg) >= 2**63:
                    raise ValueError("Informe um orçamento inteiro não negativo compatível com o checkpoint.")
                self.budget = int(arg)
            print(f"Orçamento por prompt: {self.budget} unidades (bytes UTF-8).")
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
                                audit_id=self.audit_id)
            print(f"Checkpoint salvo · {_safe(stored['scope'])} · {_safe(stored['commit'][:12])}")
        elif command == "/retomar":
            saved = resume(self.data_dir, self.repo)
            self.scope, self.model, self.budget = saved["scope"], saved["model"], saved["budget_tokens"]
            self.audit_id = saved["audit_id"]
            self.clear_navigation()
            print(f"Sessão retomada · {_safe(self.scope)} · {_safe(self.model)} · orçamento {self.budget}")
            if saved["stale"]:
                print("O HEAD mudou desde o checkpoint. A próxima leitura usará o commit atual.")
        elif command == "/doctor":
            _fields(doctor())
        elif command == "/benchmark":
            _fields(benchmark(Path(arg)))
        elif command == "/relatorio":
            result = _run([f"--report={arg}"])
            if result is not None:
                _show_report(result)
        else:
            root = repository_root(self.repo)
            if command == "/historico":
                rows = history(self.data_dir, root)
                if not rows:
                    print("Nenhuma auditoria encontrada para este repositório.")
                for row in rows:
                    print(f"{_safe(row['audit_id'])}  {_safe(row['started_at'])}  "
                          f"{_safe(row['scope'])}  {_safe(row['model'])}")
            elif command == "/exportar":
                # Validate the ID before using it in a filename.
                if not re.fullmatch(r"audit_[0-9a-f]{32}", arg):
                    raise ValueError("Identificador de auditoria inválido.")
                dest = Path.cwd() / f"anaconda-{arg}.md"
                result = export_report(self.data_dir, root, arg, dest)
                print(f"Relatório exportado: {_safe(result['path'])}")
            else:
                _fields(inspect_report(self.data_dir, root, arg, command[1:]))


def session() -> int:
    """Run the same command dispatcher for the interactive bar and script input."""
    state = Session()
    # Windows text pipelines can have a legacy encoding without box-drawing characters.
    if isinstance(sys.stdout, io.TextIOWrapper) and not sys.stdout.isatty():
        sys.stdout.reconfigure(errors="backslashreplace")
    console = interactive_console({name: desc for name, (_, desc) in COMMANDS.items()})
    if console:
        console.welcome(state.repo, state.scope, state.model)
    else:
        print(_BANNER)
        print("Auditoria estática local-first. Digite /ajuda para ver os comandos.")
        print(f"Repositório: {_safe(state.repo)}\nEscopo: {state.scope}\nModelo: {state.model}")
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
