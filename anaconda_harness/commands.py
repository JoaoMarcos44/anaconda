"""Local commands shared by the console, completion and conversational help."""
from difflib import get_close_matches
import re
import unicodedata


COMMANDS = {
    "/ajuda": ("[COMANDO|GRUPO]", "mostrar os comandos disponíveis ou a ajuda de um comando ou grupo"),
    "/update": ("", "atualizar a instalação do ANACONDA neste ambiente Python"),
    "/perguntar": ("TEXTO", "enviar uma pergunta ao modelo, inclusive texto que começa com um comando"),
    "/contexto": ("[on|off]", "consultar ou escolher se a conversa inclui fontes Git"),
    "/config": ("[on|off]", "incluir configurações Git indicadas explicitamente"),
    "/cache": ("", "ver o uso do cache de contexto e os tokens de cache da última resposta"),
    "/limpar": ("", "descartar a conversa e seu contexto em memória"),
    "/repo": ("CAMINHO", "escolher o repositório Git"),
    "/escopo": ("CAMINHO", "selecionar uma pasta ou arquivo no repositório"),
    "/indexar": ("", "listar arquivos elegíveis e completar seus caminhos com Tab"),
    "/buscar": ("CONSULTA", "buscar texto e chamadas a funções no commit do escopo"),
    "/ler": ("CAMINHO", "ler um arquivo do commit HEAD desde o início ou a partir de CAMINHO:LINHA"),
    "/mais": ("", "ler a próxima página do arquivo"),
    "/regras": ("", "listar as regras AST locais"),
    "/analisar": ("[CAMINHO ou BYTES]", "analisar o código Python de um caminho ou aplicar um orçamento ao escopo atual"),
    "/fatiar": ("LINHA|off", "ver e usar na conversa a fatia de uma linha do arquivo em /escopo"),
    "/ochiai": ("ARQUIVO_JSON", "ordenar linhas por associação com testes reprovados"),
    "/minimizar": ("ARQUIVO_JSON", "reduzir um caso funcional a partir de resultados registrados"),
    "/casos": ("", "listar investigações locais do repositório"),
    "/caso": ("[ID|off]", "consultar, selecionar ou desvincular uma investigação"),
    "/caso-criar": ("ARQUIVO_JSON", "criar investigação local com hipótese, contrato e orçamento"),
    "/caso-evento": ("ARQUIVO_JSON", "registrar progresso, pausa ou revisão da investigação ativa"),
    "/caso-retomar": ("[ID]", "retomar explicitamente o caso selecionado ou o ID informado"),
    "/caso-vincular": ("AUDIT_ID", "associar uma análise local compatível ao caso ativo"),
    "/caso-exportar": ("[ARQUIVO]", "exportar progresso ou dossiê da investigação ativa"),
    "/vinculos": ("[AUDIT_ID]", "ver hipóteses, alternativas, evidências e decisões de uma análise"),
    "/vincular": ("ARQUIVO_JSON", "registrar vínculos de evidência na análise selecionada"),
    "/integridade": ("[AUDIT_ID]", "conferir o selo de evidências da análise"),
    "/arquitetura": ("", "mapear diretórios e importações locais do Python"),
    "/cobertura": ("", "contar arquivos enviados e alterações desde o envio"),
    "/provedor": ("[codex|claude-code]", "consultar ou selecionar o destino da revisão"),
    "/modelo": ("NOME", "selecionar o modelo do provedor"),
    "/skill": ("[NOME|off]", "listar focos de revisão ou aplicar um deles"),
    "/daybreak": ("[on|off|status]", "consultar (sem argumento), ativar ou desativar o programa Daybreak Blue"),
    "/login": ("[entrar|codex [entrar]|claude-code]", "consultar autenticação ou iniciar login do Codex"),
    "/orcamento": ("[BYTES]", "limite de tamanho do envio em bytes UTF-8 (32000 = 32 KB); sem valor, consultar"),
    "/plano": ("", "planejar uma revisão offline"),
    "/politica": ("", "consultar a política do repositório"),
    "/privacidade": ("", "examinar o lote em busca de dados sensíveis"),
    "/tentativas": ("[ID]", "consultar tentativas de revisão e recibos de conversa do histórico local"),
    "/auditar": ("", "enviar a seleção para revisão pelo modelo após confirmação"),
    "/checkpoint": ("", "salvar escopo, modelo e orçamento"),
    "/retomar": ("", "restaurar o checkpoint do repositório"),
    "/historico": ("", "listar as análises locais do repositório"),
    "/findings": ("[AUDIT_ID]", "consultar hipóteses de uma análise"),
    "/estado": ("FINDING_ID", "estado de um achado: decisões e próximos estados possíveis"),
    "/decidir": ("FINDING_ID ESTADO NOTA", "registrar uma decisão humana com justificativa"),
    "/evidencias": ("[AUDIT_ID]", "consultar citações e suas origens"),
    "/critico": ("[AUDIT_ID]", "examinar as evidências e limitações registradas"),
    "/tokens": ("[AUDIT_ID]", "consultar o consumo informado pelo provedor"),
    "/comparar": ("[AUDIT_ID]", "comparar as citações com o commit atual"),
    "/relatorio": ("[AUDIT_ID]", "ler um relatório salvo"),
    "/exportar": ("[AUDIT_ID [ARQUIVO]]", "gravar o relatório e as decisões em Markdown"),
    "/lentes": ("[auto|off|cobertura]", "listar lentes, aplicar as sugeridas pelo escopo ou ver a cobertura do catálogo"),
    "/investigar": ("CLASSE [criar]", "aplicar a lente de CWE-n, CAPEC-n, VRT ou família (off desativa); detalhes mostra o texto completo; criar registra a hipótese para um humano"),
    "/classificar": ("FINDING_ID CLASSE", "rotular um achado salvo com uma classe CWE, CAPEC ou VRT do catálogo"),
    "/implementar": ("TEXTO", "pedir um patch ao modelo (prefixo opcional --testes=CAMINHO) e validar o diff sem executá-lo"),
    "/aplicar": ("PATCH_ID", "após revisão, testar e aplicar um patch VALIDADO, com dupla confirmação e sem commit"),
    "/descartar": ("PATCH_ID", "descartar um patch VALIDADO"),
    "/patches": ("", "listar os patches registrados no histórico local"),
    "/benchmark": ("[CAMINHO_JSON]", "ver casos de referência ou pontuar resultados offline"),
    "/doctor": ("", "verificar a instalação local"),
    "/sair": ("", "encerrar a sessão"),
}


SOURCE_PATH_COMMANDS = frozenset({"/repo", "/ler", "/escopo", "/analisar", "/fatiar"})


# What people read as the syntax. COMMANDS enters the model's prompt (conversation._GUIDE): it stays as it is.
_SHOWN_PARAMS = {
    "/ler": "CAMINHO[:LINHA]",
    "/checkpoint": "[objetivo TEXTO|sem-objetivo]",
    "/limpar": "[manter N]",
    "/investigar": "CLASSE [criar|detalhes]",
    "/fatiar": "[CAMINHO:]LINHA|off",
    "/login": "[entrar|dispositivo|codex [entrar|dispositivo]|claude-code]",
}


# What people read as the description (help, toolbar, completion); COMMANDS keeps the model's text.
_SHOWN_DESCRIPTIONS = {
    "/ajuda": "mostrar os comandos disponíveis e exemplos de uso",
    "/buscar": "buscar texto ou chamadas Python com calls:NOME ou callers:NOME (aceita prefixo*)",
    "/ler": "ler o arquivo em HEAD ou ir direto a CAMINHO:LINHA",
    "/limpar": "limpar a conversa ou manter os N turnos mais recentes com o contexto (0 mantém só as fontes)",
    "/orcamento": "limite em bytes UTF-8 ou /orcamento prever TEXTO para medir o prompt sem enviá-lo. Use /orcamento tokens TEXTO para incluir tokens",
    "/analisar": "analisar o código Python por caminho ou limite em bytes",
    "/checkpoint": "salvar escopo, modelo e limite de tamanho, com objetivo local opcional para /retomar",
    "/estado": "estado de um achado: decisões e próximos estados possíveis (aceita o ID curto, 8+ caracteres)",
    "/fatiar": "ver a fatia de uma linha em um arquivo Python ou Java e usá-la na conversa",
    "/login": "consultar a sessão ou entrar com ChatGPT pelo Codex no navegador ou com código de dispositivo",
    "/decidir": "registrar uma decisão humana com justificativa (aceita o ID curto, 8+ caracteres, e o estado "
                "em português, ex.: em-revisao)",
}


def shown_description(name: str) -> str:
    return _SHOWN_DESCRIPTIONS.get(name, COMMANDS[name][1])


def shown_param(name: str) -> str:
    """The syntax of a command in help, toolbar and error hints (IDs named as in the glossary)."""
    param = _SHOWN_PARAMS.get(name, COMMANDS[name][0])
    return param.replace("AUDIT_ID", "ID_DA_ANÁLISE").replace("FINDING_ID", "ID_DO_ACHADO")


# One concrete example per main command: (in the console, from the shell).
COMMAND_EXAMPLES = {
    "/buscar": ("/buscar callers:total", "anaconda buscar calls:checkout --repo . --scope src"),
    "/orcamento": ("/orcamento prever Como funciona a soma?", 'anaconda orcamento prever "Como funciona a soma?"'),
    "/analisar": ("/analisar src", "anaconda analisar ."),
    "/lentes": ("/lentes auto", "anaconda lentes auto"),
    "/investigar": ("/investigar CWE-89", "anaconda investigar CWE-89"),
    "/plano": ("/plano", "anaconda plano --repo . --scope src"),
    "/privacidade": ("/privacidade", "anaconda privacidade --repo . --scope src"),
    "/auditar": ("/auditar", "anaconda auditar --repo . --scope src --provider claude-code"),
    "/historico": ("/historico", "anaconda historico --repo ."),
    "/login": ("/login dispositivo", "anaconda login dispositivo"),
    "/ajuda": ("/ajuda lentes", "anaconda ajuda lentes"),
}

# The command specifications above also drive completion, validation and the model's help.
COMMAND_GROUPS = {
    "Começar e conversar": ("/ajuda", "/doctor", "/update", "/perguntar", "/contexto", "/cache", "/limpar", "/sair"),
    "Repositório e análise local": ("/repo", "/escopo", "/config", "/analisar", "/regras", "/indexar", "/buscar", "/ler", "/mais",
                                    "/fatiar", "/arquitetura", "/ochiai", "/minimizar", "/benchmark"),
    "Planejar e enviar": ("/plano", "/privacidade", "/politica", "/cobertura", "/auditar", "/provedor",
                           "/modelo", "/login", "/daybreak", "/skill", "/orcamento"),
    "Classes de falha": ("/lentes", "/investigar", "/classificar"),
    "Implementação com patch": ("/implementar", "/aplicar", "/descartar", "/patches"),
    "Investigações": ("/casos", "/caso", "/caso-criar", "/caso-evento", "/caso-retomar", "/caso-vincular", "/caso-exportar"),
    "Evidências e sessão": ("/tentativas", "/historico", "/findings", "/estado", "/decidir", "/evidencias",
                            "/critico", "/vinculos", "/vincular", "/integridade", "/comparar", "/relatorio",
                            "/tokens", "/exportar", "/checkpoint", "/retomar"),
}


HELP_GROUPS = {"investigação": "Investigações", "investigacao": "Investigações",
               "investigações": "Investigações", "investigacoes": "Investigações"}
HELP_GROUPS.update({
    topic: group for group in COMMAND_GROUPS
    for topic in (group.casefold(), "".join(char for char in unicodedata.normalize("NFD", group.casefold())
                                          if not unicodedata.combining(char)))
})

# Help topics that are not command groups: shown by the console's /ajuda TÓPICO.
KEYS_TOPIC = "Teclas e acessibilidade"
HELP_GROUPS["teclas"] = KEYS_TOPIC
KEYS_HELP = (
    "Tab completa · ↑/↓ comandos recentes · Ctrl+C limpa a linha ou cancela · Ctrl+C duas vezes ou Ctrl+D sai"
    " · Ctrl+L limpa a tela",
    "Sem animação: ANACONDA_REDUCED_MOTION=1 · Sem cores: NO_COLOR=1",
)


FIRST_STEPS = (
    ("/login entrar", "1. entre no ChatGPT pelo Codex (só na primeira vez)"),
    ("/analisar", "2. procure erros no código Python sem enviar nada"),
    ("/perguntar TEXTO", "3. ou digite a pergunta sem usar o comando"),
    ("/ajuda", "ver todos os comandos, com exemplos"),
)

HELP_EXAMPLES = (
    ("/analisar src", "examinar a pasta src localmente"),
    ("/escopo src/app.py", "focar um arquivo; as perguntas passam a usá-lo"),
    ("onde a senha é validada?", "uma pergunta em texto livre vai para o modelo"),
    ("/auditar", "revisão completa pelo modelo, depois de você confirmar"),
)


def first_steps(provider: str = "codex") -> tuple[tuple[str, str], ...]:
    """Welcome (rich and plain): the beginner path, in the order it is used."""
    if provider == "claude-code":
        return (("/login claude-code", "1. confira se o Claude Code já está conectado"), *FIRST_STEPS[1:])
    return FIRST_STEPS


# Portuguese names of English commands: help and completion show them first; both keep working.
PORTUGUESE_NAMES = {"/findings": "/achados", "/doctor": "/diagnostico"}

# Keep aliases out of COMMANDS. The provider guide is built from the canonical
# names and should not grow when a local shortcut is added.
ENGLISH_COMMANDS = {
    "/ask": ("/perguntar", "TEXT", "Send an explicit question, even if it starts with a command."),
    "/context": ("/contexto", "[on|off]", "Show or change whether chat uses Git sources."),
    "/budget": ("/orcamento", "[BYTES]", "Show or set the UTF-8 byte limit. Use /budget preview TEXT for a local preview or /budget tokens TEXT to include a token count."),
    "/clear": ("/limpar", "[keep N]", "Clear the chat. In a session, /clear keep N retains the latest N turns and the context."),
    "/scope": ("/escopo", "PATH", "Select a file or directory in the repository."),
    "/index": ("/indexar", "", "List eligible files and enable path completion."),
    "/read": ("/ler", "PATH[:LINE]", "Read a file at HEAD, optionally starting at a line."),
    "/more": ("/mais", "", "Read the next page of the current file."),
    "/rules": ("/regras", "", "List local Python rules."),
    "/analyze": ("/analisar", "[PATH|BYTES]", "Run the local Python analysis on a path or with a byte limit."),
    "/slice": ("/fatiar", "[PATH:]LINE|off", "Select the lines needed to explain a source line."),
    "/minimize": ("/minimizar", "JSON_FILE", "Reduce a case using recorded outcomes."),
    "/cases": ("/casos", "", "List local investigations."),
    "/case": ("/caso", "[ID|off]", "Show, select or detach an investigation."),
    "/case-create": ("/caso-criar", "JSON_FILE", "Create an investigation."),
    "/case-event": ("/caso-evento", "JSON_FILE", "Record progress, a pause or a review."),
    "/case-resume": ("/caso-retomar", "[ID]", "Resume a local investigation."),
    "/case-link": ("/caso-vincular", "AUDIT_ID", "Attach a local analysis to the current case."),
    "/case-export": ("/caso-exportar", "[FILE]", "Export the current investigation."),
    "/links": ("/vinculos", "[AUDIT_ID]", "Show the evidence and decisions behind a review."),
    "/link": ("/vincular", "JSON_FILE", "Record evidence links for the selected review."),
    "/integrity": ("/integridade", "[AUDIT_ID]", "Verify the evidence seal."),
    "/architecture": ("/arquitetura", "", "Map directories and local Python imports."),
    "/coverage": ("/cobertura", "", "Show files sent and changes since the last submission."),
    "/provider": ("/provedor", "[codex|claude-code]", "Show or select the provider."),
    "/model": ("/modelo", "NAME", "Select the provider model."),
    "/plan": ("/plano", "", "Plan a review locally."),
    "/policy": ("/politica", "", "Show the repository policy."),
    "/privacy": ("/privacidade", "", "Check the selected batch locally for sensitive data."),
    "/attempts": ("/tentativas", "[ID]", "Show review attempts and conversation receipts."),
    "/audit": ("/auditar", "", "Request a model review of the selected sources."),
    "/resume": ("/retomar", "", "Restore the repository checkpoint."),
    "/history": ("/historico", "", "List saved analyses for this repository."),
    "/status": ("/estado", "FINDING_ID", "Show the state of a finding and possible next steps."),
    "/decide": ("/decidir", "FINDING_ID STATE NOTE", "Record a human decision and its reason."),
    "/evidence": ("/evidencias", "[AUDIT_ID]", "Show citations and where they came from."),
    "/critic": ("/critico", "[AUDIT_ID]", "Review the recorded evidence and limitations."),
    "/compare": ("/comparar", "[AUDIT_ID]", "Compare citations with the current commit."),
    "/report": ("/relatorio", "[AUDIT_ID]", "Read a saved report."),
    "/export": ("/exportar", "[AUDIT_ID [FILE]]", "Export the report and decisions as Markdown."),
    "/lenses": ("/lentes", "[auto|off|coverage]", "List review lenses or show catalog coverage."),
    "/investigate": ("/investigar", "CLASS [create|details]", "Select a class or show its description."),
    "/classify": ("/classificar", "FINDING_ID CLASS", "Label a saved finding with a catalog class."),
    "/implement": ("/implementar", "[--tests=PATH] TEXT", "Request a patch for review without applying it."),
    "/apply": ("/aplicar", "PATCH_ID", "Test and apply a validated patch after review."),
    "/discard": ("/descartar", "PATCH_ID", "Discard a validated patch."),
}

_ENGLISH_ARGUMENTS = {
    "/budget": {"preview": "prever", "tokens": "tokens"},
    "/clear": {"keep": "manter"},
    "/lenses": {"coverage": "cobertura"},
}


def english_alias(word: str) -> str | None:
    key = "/" + word.removeprefix("/").casefold()
    return key if key in ENGLISH_COMMANDS else None


def _english_arguments(alias: str, value: str) -> str:
    first, *rest = value.split(maxsplit=1)
    if alias == "/investigate" and rest:
        return first + " " + {"create": "criar", "details": "detalhes"}.get(rest[0].casefold(), rest[0])
    action = _ENGLISH_ARGUMENTS.get(alias, {}).get(first.casefold())
    return " ".join([action, *rest]) if action else value


SHORTCUTS = {"/help": "/ajuda", "/search": "/buscar", "/quit": "/sair", "/exit": "/sair"}
_ALIASES = {**SHORTCUTS, "-h": "/ajuda", "--help": "/ajuda",
            "--doctor": "/doctor", "/diagnóstico": "/doctor",
            **{alias: name for name, alias in PORTUGUESE_NAMES.items()},
            **{alias: row[0] for alias, row in ENGLISH_COMMANDS.items()}}


def command_name(word: str) -> str:
    name = unicodedata.normalize("NFC", word).casefold()
    if not name.startswith(("/", "-")):
        name = "/" + name
    return _ALIASES.get(name, name)


_PORTUGUESE_ALIASES = {*PORTUGUESE_NAMES.values(), "/diagnóstico"}
AUDIT_PREFIX = re.compile(r"(audit_[0-9a-f]{8,31})(?:…|\.{3})?")


def _bare(word: str) -> str:
    return "/" + unicodedata.normalize("NFC", word).casefold()


def explicit_command(word: str) -> str:
    """Keep a suggested or recalled verb local when the user adds an argument."""
    if not word.startswith(("/", "-")) and (_bare(word) in _PORTUGUESE_ALIASES or english_alias(word)):
        return "/" + word
    return word


SUGGEST_CUTOFF = 0.75  # "/analizar" -> "/analisar"; "/teclas" is not "/caso"


def unknown_command(name: str) -> ValueError:
    matches = get_close_matches(name[:64], [*COMMANDS, *PORTUGUESE_NAMES.values()], n=1,
                                cutoff=SUGGEST_CUTOFF)
    hint = f" Você quis dizer {matches[0]}?" if matches else ""
    return ValueError(f"Comando desconhecido.{hint} Digite /ajuda.")


def rsi_shell_action(name: str, value: str) -> str | None:
    if name not in {"/rsi", "/anaconda"}:
        return None
    words = value.casefold().split(maxsplit=2)
    if name == "/anaconda":
        if not words or words[0] != "rsi":
            return None
        words = words[1:]
    if words and words[0] in {"status", "ciclo", "cycle"}:
        return words[0]
    return None


def parse_command(line: str) -> tuple[str, str] | None:
    """Reserve command syntax locally. Free text can still be sent with /perguntar."""
    parts = line.strip().split(maxsplit=1)
    if not parts:
        return None
    name = command_name(parts[0])
    value = parts[1] if len(parts) == 2 else ""
    if name == "/anaconda" and value.casefold() == "update":
        # A pasted shell command is local. Questions about the command stay questions.
        return "/update", ""
    if value and not parts[0].startswith(("/", "-")) and _bare(parts[0]) in _PORTUGUESE_ALIASES:
        # A copied analysis ID is unambiguous. "achados importantes no app.py?" is a question.
        if name != "/findings" or not (AUDIT_PREFIX.fullmatch(value) or re.fullmatch(r"audit_[0-9a-f]{32}", value)):
            return None
    if value and (alias := english_alias(parts[0])):
        if not parts[0].startswith("/") and value.split(maxsplit=1)[0].casefold() not in _ENGLISH_ARGUMENTS.get(alias, {}):
            return None  # Keep sentences like "read the next file" as conversation.
        value = _english_arguments(alias, value)
    if action := rsi_shell_action(name, value):
        raise ValueError(f"Use anaconda rsi {action} no terminal. Coloque as opções depois da ação.")
    codex_args = value.casefold().split() if name == "/codex" else []
    if codex_args[:1] == ["logout"]:
        raise ValueError("Use codex login para entrar ou codex login status para consultar a sessão.")
    if codex_args[:1] == ["login"]:
        if codex_args == ["login"]:
            return "/login", "codex entrar"
        if codex_args == ["login", "status"]:
            return "/login", "codex"
        raise ValueError("Use codex login para entrar ou codex login status para consultar a sessão.")
    if name in COMMANDS:
        return name, value
    if parts[0].startswith(("/", "-")):
        raise unknown_command(name)
    return None
