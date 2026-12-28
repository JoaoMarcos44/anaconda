"""Local commands shared by the console, completion and conversational help."""
from difflib import get_close_matches
import keyword
import unicodedata

from . import lazy_re as re
from ._syntax import module_refs
from .i18n import language, usage
from .languages import language_for, starts_with_filter
from .review import SKILLS


COMMANDS = {
    "/ajuda": ("[COMANDO|GRUPO]", "mostrar os comandos disponíveis ou a ajuda de um comando ou grupo"),
    "/update": ("", "atualizar a instalação do ANACONDA neste ambiente Python"),
    "/perguntar": ("TEXTO", "enviar uma pergunta ao modelo, inclusive texto que começa com um comando"),
    "/privado": ("", "digitar sem eco e enviar uma pergunta sem histórico nem fontes Git. Oculte trechos com [privado]...[/privado]"),
    "/cofre": ("", "abrir o cofre local. Use /cofre sem argumentos"),
    "/contexto": ("[on|off]", "consultar ou escolher se a conversa inclui fontes Git"),
    "/config": ("[on|off]", "incluir configurações Git indicadas explicitamente"),
    "/idioma": ("[pt|en|auto]", "consultar ou escolher o idioma da interface; o modelo responde no idioma da pergunta"),
    "/cache": ("", "ver o uso do cache de contexto e os tokens de cache da última resposta"),
    "/compact": ("[preview] [keep N]", "Shorten older chat turns locally. Use /compact preview to check the savings first."),
    "/context-window": ("", "Show the local byte budget, estimated tokens and any model limits reported by the catalog."),
    "/limpar": ("", "descartar a conversa e seu contexto em memória"),
    "/repo": ("CAMINHO", "escolher o repositório Git"),
    "/escopo": ("CAMINHO", "selecionar uma pasta ou arquivo no repositório"),
    "/indexar": ("", "listar arquivos elegíveis e completar seus caminhos com Tab"),
    "/buscar": ("CONSULTA", "buscar texto e chamadas a funções no commit do escopo"),
    "/ler": ("CAMINHO", "ler um arquivo do commit HEAD desde o início, a partir de CAMINHO:LINHA ou pelo nome de uma função"),
    "/mais": ("", "ver a próxima página do arquivo ou da busca"),
    "/regras": ("", "listar as regras AST locais"),
    "/analisar": ("[CAMINHO ou BYTES]", "examinar fontes locais por linguagem e aplicar regras Python"),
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
    "/arquitetura": ("", "mapear diretórios e dependências entre os arquivos"),
    "/cobertura": ("", "contar arquivos enviados e alterações desde o envio"),
    "/provedor": ("[codex|claude-code]", "consultar ou selecionar o destino da revisão"),
    "/modelos": ("", "listar modelos do Codex com o login do ChatGPT e seus níveis de raciocínio"),
    "/modelo": ("[ID|N [NÍVEL]]", "selecionar um modelo por ID ou número e, opcionalmente, seu esforço"),
    "/esforco": ("[NÍVEL|auto]", "ver ou escolher o esforço do Codex. Persistent exige gpt-6.3-astra"),
    "/skill": ("[N|NAME|off]", "List review skills, select one or return to general assistance."),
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
    "/copiar": ("[N|patch|conversa] [ARQUIVO]", "copiar a última resposta, só o código N dela, o diff do último patch ou a conversa inteira, para a área de transferência ou um arquivo"),
    "/exportar": ("[AUDIT_ID [ARQUIVO]]", "gravar o relatório e as decisões em Markdown"),
    "/lentes": ("[auto|off|cobertura]", "listar lentes, aplicar as sugeridas pelo escopo ou ver a cobertura do catálogo"),
    "/investigar": ("CLASSE [criar]", "aplicar a lente de CWE-n, CAPEC-n, VRT ou família (off desativa); detalhes mostra o texto completo; criar registra a hipótese para um humano"),
    "/classificar": ("FINDING_ID CLASSE", "rotular um achado salvo com uma classe CWE, CAPEC ou VRT do catálogo (aceita o ID curto)"),
    "/criar": ("NOME [PEDIDO]", "criar um projeto Python em pasta nova com Git e testes. Use --previa para planejar"),
    "/implementar": ("TEXTO", "pedir um patch ao modelo (prefixo opcional --testes=CAMINHO) e validar o diff sem executá-lo"),
    "/testar": ("PATCH_ID", "revisar e testar um patch em uma cópia descartável sem aplicar no projeto"),
    "/aplicar": ("PATCH_ID", "após revisão, testar e aplicar um patch VALIDADO, com dupla confirmação e sem commit"),
    "/descartar": ("PATCH_ID", "descartar um patch VALIDADO"),
    "/patches": ("[PATCH_ID]", "listar patches ou consultar o diff e os resultados locais sem executar o código"),
    "/benchmark": ("[CAMINHO_JSON]", "ver casos de referência ou pontuar resultados offline"),
    "/doctor": ("", "verificar a instalação local"),
    "/sair": ("", "encerrar a sessão"),
}


SOURCE_PATH_COMMANDS = frozenset({"/repo", "/ler", "/escopo", "/analisar", "/fatiar", "/arquitetura"})
MAX_QUERY_CHARS = 512


def search_selector(query: str) -> tuple[str | None, str, bool, str | None]:
    """Split a symbol selector without interpreting its possibly incomplete Git path."""
    token, colon, expression = query.lstrip().partition(":")
    direction = token.casefold()
    if colon and direction == "imports":
        return module_refs.selector(expression)
    if not colon or direction not in {"calls", "callers", "defs"}:
        return None, query, False, None
    expression, separator, path = expression.partition("@")
    expression = expression.strip()
    prefix = expression.endswith("*")
    name = expression[:-1] if prefix else expression.removesuffix("()")
    if direction == "defs":
        # PowerShell verbs, web identifiers and Ruby predicate names are valid declarations.
        if "." in name and not language_for("x." + name.rpartition(".")[2]):
            name = name.replace(".", "::")  # `Type.method`, as `callers:` and a question accept it
        owner, qualifier, member = name.rpartition("::")
        owner = owner.rpartition("::")[2]  # A namespace or a module may come first.
        name = owner + qualifier + member
        if qualifier and not owner.replace("$", "_").isidentifier():
            raise ValueError("Use Tipo::método ou Tipo::* para listar os métodos.")
        identifier = member.removeprefix("#").removesuffix("?").removesuffix("!").replace("$", "_").replace("-", "_")
        if not (qualifier and prefix and not member) and (
                not identifier.isidentifier() or member.startswith("-") or (not prefix and keyword.iskeyword(name))):
            raise ValueError("Use o nome da declaração ou um prefixo seguido de *.")
    elif not name.isidentifier() or (not prefix and keyword.iskeyword(name)):
        raise ValueError("Use a Python function name or a prefix followed by *.")
    return direction, unicodedata.normalize("NFKC", name), prefix, path if separator else None


# What people read as the syntax. COMMANDS enters the model's prompt (conversation._GUIDE): it stays as it is.
_SHOWN_PARAMS = {
    "/plano": "[--da-linha=N]",
    "/privacidade": "[--da-linha=N]",
    "/auditar": "[--da-linha=N]",
    "/update": "[main]",  # The conversation guide lists the bare command, so this costs no prompt bytes.
    "/indexar": "[--linguagem=NOME] [--lote=N]",
    "/ler": "CAMINHO[:LINHA]",
    "/checkpoint": "[objetivo TEXTO|sem-objetivo]",
    "/limpar": "[manter N]",
    "/investigar": "CLASSE [criar|detalhes]",
    "/fatiar": "[CAMINHO:]LINHA|off",
    "/arquitetura": "[CAMINHO]",
    "/login": "[entrar|dispositivo|codex [entrar|dispositivo]|claude-code]",
}


# What people read as the description (help, toolbar, completion); COMMANDS keeps the model's text.
_SHOWN_DESCRIPTIONS = {
    "/ajuda": "mostrar os comandos disponíveis e exemplos de uso",
    "/benchmark": "ver casos de referência ou comparar offline precisão, recall e F1 por limiar",
    "/comparar": "conferir citações e hashes SHA-256 das fontes com o commit atual",
    "/buscar": "buscar texto, defs:NOME, defs:Tipo::método ou imports:MÓDULO. Use --lote=N para paginar. "
               "Para chamadas Python, use calls:NOME ou callers:NOME "
               "(aceita prefixo* e @CAMINHO)",
    "/ler": "ler o arquivo em HEAD ou ir direto a CAMINHO:LINHA ou a uma função",
    "/limpar": "limpar a conversa ou manter os N turnos mais recentes com o contexto (0 mantém só as fontes)",
    "/minimizar": "mostrar a menor reprodução registrada e as remoções pendentes de verificação",
    "/criar": "criar um projeto Python com Git e testes em uma pasta nova. Antes do nome, use --previa para "
              "planejar ou --novo=NOME/modulo.py para pedir um módulo adicional",
    "/implementar": "pedir um patch com testes. Use --previa para conferir localmente, --alvo=CAMINHO para editar, "
                    "--novo=CAMINHO.py para criar um módulo, --testes=CAMINHO para testar após revisão ou "
                    "--corrigir=PATCH_ID para corrigir uma proposta reprovada e manter os testes",
    "/orcamento": "limite em bytes UTF-8 ou /orcamento prever TEXTO para medir o prompt sem enviá-lo. Use /orcamento tokens TEXTO para incluir tokens",
    "/analisar": "analisar o código Python com regras locais e mapear declarações de várias linguagens. "
                 "Use /forense --linguagem=Rust,Java --lote=1 para filtrar e paginar",
    "/checkpoint": "salvar escopo, modelo e limite de tamanho, com objetivo local opcional para /retomar",
    "/estado": "estado de um achado: decisões e próximos estados possíveis (aceita o ID curto, 8+ caracteres)",
    "/fatiar": "ver o contexto de uma linha de código e usá-lo na conversa após confirmação",
    "/arquitetura": "mapear diretórios e dependências entre os arquivos. Com um CAMINHO, mostrar quem importa esse arquivo e o que ele importa",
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
    "/indexar": ("/indexar --linguagem=Rust --lote=1", "anaconda indexar --linguagem Rust --lote 1"),
    "/modelos": ("/modelos", "anaconda modelos"),
    "/modelo": ("/modelo 1", 'anaconda --model ID --prompt "Explique o contrato da função"'),
    "/esforco": ("/modelo gpt-6.3-astra persistent", "anaconda --console --model gpt-6.3-astra --effort persistent"),
    "/criar": ("/criar --previa --novo=soma/calculo.py soma Somar inteiros",
               'anaconda criar --previa soma --novo soma/calculo.py "Somar inteiros"'),
    "/testar": ("/testar PATCH_ID", "anaconda testar PATCH_ID --repo ."),
    "/patches": ("/patches PATCH_ID", "anaconda patches PATCH_ID"),
    "/benchmark": ("/benchmark benchmarks/calibracao.json", "anaconda benchmark benchmarks/calibracao.json"),
    "/buscar": ("/buscar defs:total", "anaconda buscar callers:total@src/preco.py --repo . --scope src"),
    "/minimizar": ("/minimizar benchmarks/minimizacao.json", "anaconda minimizar benchmarks/minimizacao.json"),
    "/implementar": ("/implementar --previa --alvo=src/loja.py Corrija o total",
                     'anaconda implementar --previa --repo . --scope src --alvo src/loja.py "Corrija o total"'),
    "/orcamento": ("/orcamento prever Como funciona a soma?", 'anaconda orcamento prever "Como funciona a soma?"'),
    "/analisar": ("/analisar --linguagem=Rust,Java src", "anaconda analisar src --linguagem Rust,Java"),
    "/arquitetura": ("/arquitetura src/loja.py", "anaconda arquitetura src/loja.py --repo ."),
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
    "Começar e conversar": ("/ajuda", "/doctor", "/update", "/perguntar", "/privado", "/cofre", "/contexto", "/context-window",
                            "/copiar", "/cache", "/compact", "/limpar", "/idioma", "/sair"),
    "Repositório e análise local": ("/repo", "/escopo", "/config", "/analisar", "/regras", "/indexar", "/buscar", "/ler", "/mais",
                                    "/fatiar", "/arquitetura", "/ochiai", "/minimizar", "/benchmark"),
    "Planejar e enviar": ("/plano", "/privacidade", "/politica", "/cobertura", "/auditar", "/provedor",
                           "/modelos", "/modelo", "/esforco", "/login", "/daybreak", "/skill", "/orcamento"),
    "Classes de falha": ("/lentes", "/investigar", "/classificar"),
    "Implementação com patch": ("/criar", "/implementar", "/testar", "/aplicar", "/descartar", "/patches"),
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
    ("/login sign-in", "1. Sign in to ChatGPT with Codex"),
    ("/analyze", "2. Inspect committed code locally"),
    ("/skill", "3. Choose a review skill from the list"),
    ("/help", "Browse commands and examples"),
)

HELP_EXAMPLES = (
    ("/modelos", "consultar a lista do Codex com o login do ChatGPT"),
    ("/implementar --previa TEXTO", "conferir o pedido de patch sem enviar código"),
    ("/forense --linguagem=Rust", "examinar fontes Rust do commit sem enviar código"),
    ("/escopo src/app.py", "focar um arquivo; as perguntas passam a usá-lo"),
    ("onde a senha é validada?", "uma pergunta em texto livre vai para o modelo"),
    ("revise o último commit", "só o que mudou vai para o modelo, com as linhas removidas"),
    ("/auditar", "revisão completa pelo modelo, depois de você confirmar"),
)


def first_steps(provider: str = "codex", *, effort: bool = False) -> tuple[tuple[str, str], ...]:
    """Welcome (rich and plain): the beginner path, in the order it is used."""
    if provider == "claude-code":
        return (("/login claude-code", "1. Check your Claude Code session"), *FIRST_STEPS[1:])
    if effort and provider == "codex":
        return (*FIRST_STEPS[:-1], ("/effort", "Choose a model, then its reasoning level."), FIRST_STEPS[-1])
    return FIRST_STEPS


# Portuguese names of English commands: help and completion show them first; both keep working.
PORTUGUESE_NAMES = {"/findings": "/achados", "/doctor": "/diagnostico"}

# Short labels for the menu. /help NAME all shows the complete instruction used by the model.
SKILL_HINTS = {
    "context-builder": "Find key files and missing context.",
    "threat-modeling": "Map assets, threats and safeguards.",
    "security-invariants": "Check how code enforces safeguards.",
    "code-review": "Review edge cases, errors and fixes.",
    "permission-audit": "Check who can perform each action.",
    "data-isolation": "Check that user data stays separate.",
    "path-validation": "Check paths against allowed folders.",
    "redirect-credentials": "Check credentials on redirects.",
    "evidence-review": "Match claims to supporting evidence.",
    "paired-evidence": "Compare a case with its control.",
    "false-positive-check": "Look for evidence against a finding.",
    "regression-review": "Identify behavior to keep and test.",
    "responsible-disclosure": "Draft a report for maintainers.",
}

SKILL_SUMMARIES = {
    "context-builder": "Find files",
    "threat-modeling": "Map threats",
    "security-invariants": "Verify rules",
    "code-review": "Spot bugs",
    "permission-audit": "Check access",
    "data-isolation": "Who sees what",
    "path-validation": "Check paths",
    "redirect-credentials": "Check headers",
    "evidence-review": "Verify claims",
    "paired-evidence": "Compare cases",
    "false-positive-check": "Recheck flags",
    "regression-review": "Plan tests",
    "responsible-disclosure": "Draft reports",
}
# Used only when a full command and its summary cannot share a narrow row.
SKILL_TAGS = {
    "security-invariants": "Rules",
    "permission-audit": "Who can act",
    "redirect-credentials": "Headers",
    "evidence-review": "Check claims",
    "paired-evidence": "Compare pair",
    "false-positive-check": "Recheck",
    "regression-review": "Test plan",
    "responsible-disclosure": "Write",
}
FOCUS_COMMANDS = {f"/{name}": name for name in SKILLS}

# Keep shortcuts separate from the canonical names used by the dispatcher.
ENGLISH_COMMANDS = {
    "/skills": ("/skill", *COMMANDS["/skill"]),
    "/window": ("/context-window", "", COMMANDS["/context-window"][1]),
    "/forensics": ("/analisar", "[--language=NAME] [PATH]", "Inspect committed source files locally by language."),
    **{alias: ("/skill", "", SKILL_HINTS[name]) for alias, name in FOCUS_COMMANDS.items()},
    "/ask": ("/perguntar", "TEXT", "Send an explicit question, even if it starts with a command."),
    "/private": ("/privado", "", "Type a hidden question without chat history or Git sources. Hide details with [private]...[/private]."),
    "/vault": ("/cofre", "", "Open the local vault. Use /vault without arguments."),
    "/context": ("/contexto", "[on|off]", "Show or change whether chat uses Git sources."),
    "/budget": ("/orcamento", "[BYTES]", "Show or set the UTF-8 byte limit. Use /budget preview TEXT for a local preview or /budget tokens TEXT to include a token count."),
    "/language": ("/idioma", "[pt|en|auto]", "Show or set the interface language. The model answers in the language of your question."),
    "/clear": ("/limpar", "[keep N]", "Clear the chat. In a session, /clear keep N retains the latest N turns and the context."),
    "/scope": ("/escopo", "PATH", "Select a file or directory in the repository."),
    "/index": ("/indexar", "[--language=NAME] [--batch=N]", "List eligible files and enable path completion."),
    "/read": ("/ler", "PATH[:LINE]", "Read a file at HEAD, optionally starting at a line or at a function name."),
    "/more": ("/mais", "", "Show the next page of the current file or search."),
    "/rules": ("/regras", "", "List local Python rules."),
    "/analyze": ("/analisar", "[PATH|BYTES]", "Inspect committed sources locally and run Python rules."),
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
    "/architecture": ("/arquitetura", "", "Map directories and the dependencies between files. Use /architecture PATH to see who imports one file."),
    "/coverage": ("/cobertura", "", "Show files sent and changes since the last submission."),
    "/provider": ("/provedor", "[codex|claude-code]", "Show or select the provider."),
    "/models": ("/modelos", "", "List Codex models and choose one by number."),
    "/model": ("/modelo", "[ID|N [LEVEL]]", "Select a model by ID or number and an optional effort level."),
    "/effort": ("/esforco", "[ID|N] [LEVEL|auto]", "Choose a Codex model and how much reasoning it uses."),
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
    "/copy": ("/copiar", "[N|patch|chat] [FILE]", "Copy the last answer, only its code block N, the diff of the last patch or the whole chat, to the clipboard or to a file."),
    "/export": ("/exportar", "[AUDIT_ID [FILE]]", "Export the report and decisions as Markdown."),
    "/lenses": ("/lentes", "[auto|off|coverage]", "List review lenses or show catalog coverage."),
    "/investigate": ("/investigar", "CLASS [create|details]", "Select a class or show its description."),
    "/classify": ("/classificar", "FINDING_ID CLASS", "Label a saved finding with a catalog class."),
    "/create": ("/criar", "NAME [REQUEST]", "Create a Python project with Git and tests. Use --preview to plan."),
    "/implement": ("/implementar", "[--preview] [--target=PATH] [--new-file=PATH.py] [--tests=PATH] TEXT",
                   "Preview locally or request a patch for review without applying it."),
    "/test": ("/testar", "PATCH_ID", "Test a reviewed patch in a disposable working tree without applying it."),
    "/apply": ("/aplicar", "PATCH_ID", "Test and apply a validated patch after review."),
    "/discard": ("/descartar", "PATCH_ID", "Discard a validated patch."),
}

# Commands with the same spelling in both languages and shortcuts that predate ENGLISH_COMMANDS.
ENGLISH_HELP = {
    "/help": ("[COMMAND]", "Show all commands or explain one. Try /help code-review."),
    "/login": ("[sign-in|device|codex|claude-code]", "Check login status or start Codex sign-in explicitly."),
    "/doctor": ("", "Check the local installation."),
    "/update": ("", "Update the installed ANACONDA package. Use /update main to follow main instead of stable."),
    "/repo": ("PATH", "Select a Git repository."),
    "/config": ("[on|off]", "Include explicitly selected configuration files."),
    "/cache": ("", "Inspect local caches and the last reported token usage."),
    "/search": ("QUERY", "Find text, defs:NAME or imports:MODULE. Follow Python calls:NAME or callers:NAME. "
                 "Append @PATH to a selector to limit the search."),
    "/ochiai": ("JSON_FILE", "Rank lines by their association with failing tests."),
    "/benchmark": ("[JSON_FILE]", "List reference cases or score recorded results offline."),
    "/daybreak": ("[on|off|status]", "Check or change the requested Daybreak Blue setting."),
    "/patches": ("[PATCH_ID]", "List local proposals or inspect a patch diff and its test results."),
    "/tokens": ("[AUDIT_ID]", "Show provider usage for a saved review."),
    "/findings": ("[AUDIT_ID]", "List observations from a local review."),
    "/checkpoint": ("[objective TEXT|clear-objective]", "Save the scope, model, budget and optional local objective."),
    "/exit": ("", "End this session."),
    **{key: (shown_param(key), COMMANDS[key][1]) for key in ("/skill", "/compact", "/context-window")},
    **{key: (usage, description) for key, (_, usage, description) in ENGLISH_COMMANDS.items()
       if key not in FOCUS_COMMANDS},
}

ENGLISH_TOPICS = ENGLISH_HELP.keys() | FOCUS_COMMANDS.keys()
SUGGESTION_NAMES = COMMANDS.keys() | PORTUGUESE_NAMES.values() | ENGLISH_TOPICS


def shown_english_help(name: str) -> tuple[str, str]:
    """Show local review options without spending chat context on every message."""
    param, description = ENGLISH_COMMANDS[name][1:] if name in ENGLISH_COMMANDS else ENGLISH_HELP[name]
    if name in {"/plan", "/privacy", "/audit"}:
        param = "[--from-line=N]"
    return param, description


_ENGLISH_ARGUMENTS = {
    "/budget": {"preview": "prever", "tokens": "tokens"},
    "/clear": {"keep": "manter"},
    "/lenses": {"coverage": "cobertura"},
}


def english_alias(word: str) -> str | None:
    key = "/" + word.removeprefix("/").casefold()
    return key if key in ENGLISH_COMMANDS else None


def full_help_topic(topic: str) -> str | None:
    """Only guides that have a compact version accept the trailing 'all'."""
    words = topic.casefold().split()
    if len(words) == 2 and words[1] == "all":
        key = "/" + words[0].removeprefix("/")
        name = command_name(key)
        if name == "/esforco":
            return "/effort"
        if name in {"/copiar", "/patches", "/implementar"}:
            return english_name(name)
        if key in {"/skill", "/skills"} or key in FOCUS_COMMANDS:
            return key
    return None


def _english_arguments(alias: str, value: str) -> str:
    first, *rest = value.split(maxsplit=1)
    if alias == "/investigate" and rest:
        return first + " " + {"create": "criar", "details": "detalhes"}.get(rest[0].casefold(), rest[0])
    action = _ENGLISH_ARGUMENTS.get(alias, {}).get(first.casefold())
    return " ".join([action, *rest]) if action else value


SHORTCUTS = {"/help": "/ajuda", "/search": "/buscar", "/quit": "/sair", "/exit": "/sair", "/forense": "/analisar",
             "/compactar": "/compact", "/janela": "/context-window"}
_ALIASES = {**SHORTCUTS, "-h": "/ajuda", "--help": "/ajuda",
            "--doctor": "/doctor", "/diagnóstico": "/doctor",
            **{alias: name for name, alias in PORTUGUESE_NAMES.items()},
            **{alias: row[0] for alias, row in ENGLISH_COMMANDS.items()}}


_PORTUGUESE_COMMANDS = {
    **{alias: row[0] for alias, row in ENGLISH_COMMANDS.items() if alias not in FOCUS_COMMANDS},
    **PORTUGUESE_NAMES, "/help": "/ajuda", "/search": "/buscar", "/quit": "/sair", "/exit": "/sair",
    "/forensics": "/forense", "/compact": "/compactar", "/context-window": "/janela", "/window": "/janela",
}


def portuguese_name(name: str) -> str:
    """The spelling that Portuguese screens show for a command. Every spelling keeps working."""
    return _PORTUGUESE_COMMANDS.get(name, name)


def english_name(name: str) -> str:
    """The spelling that English screens show for a command."""
    if name in ENGLISH_HELP or name in FOCUS_COMMANDS:
        return name
    target = command_name(name)
    if target == "/analisar":  # two English names share it
        return "/forensics" if name == "/forense" else "/analyze"
    return next((key for key in ENGLISH_HELP if command_name(key) == target), name)


def _without_accents(text: str) -> str:
    return "".join(char for char in unicodedata.normalize("NFD", text) if not unicodedata.combining(char))


def command_name(word: str) -> str:
    name = unicodedata.normalize("NFC", word).casefold()
    if not name.startswith(("/", "-")):
        name = "/" + name
    if name not in _ALIASES and name not in COMMANDS and not name.isascii():
        plain = _without_accents(name)  # "/orçamento" and "/histórico" are the usual Portuguese spellings.
        if plain in _ALIASES or plain in COMMANDS:
            name = plain
    return _ALIASES.get(name, name)


_PORTUGUESE_ALIASES = {*PORTUGUESE_NAMES.values(), "/diagnóstico"}
AUDIT_PREFIX = re.compile(r"(audit_[0-9a-f]{8,31})(?:…|\.{3})?")


def _bare(word: str) -> str:
    return "/" + unicodedata.normalize("NFC", word).casefold()


def effort_model_ref(value: str) -> bool:
    """Recognize a list number or Codex ID without treating ordinary words as model names."""
    return bool(re.fullmatch(r"[0-9]+|(?:(?:gpt|chatgpt|codex)-[a-z0-9]|o[1-9])[a-z0-9._-]*", value.casefold()))


def _model_shortcut(command: str, value: str) -> bool:
    """A bare model command needs a number or ID. Only effort accepts a level by itself."""
    from .codex_models import EFFORTS

    parts = value.casefold().split(maxsplit=2)
    level = parts[-1] == "auto" or parts[-1] in EFFORTS
    if len(parts) == 1:
        return effort_model_ref(parts[0]) or (command == "/esforco" and level)
    return len(parts) == 2 and level and effort_model_ref(parts[0])


# Words that also open ordinary sentences. Without a slash they stay local only with one argument.
_SENTENCE_WORDS = frozenset({"/testar", "/copiar", "/esforco", "/forense", "/compactar", "/janela", "/context-window"})
COMPACT_WORDS = {"preview": "preview", "previa": "preview", "prévia": "preview", "keep": "keep", "manter": "keep"}
_ONE_ARGUMENT = re.compile(r"""(?:--\S+(?:\s+|\Z))*(?:"[^"]*"|'[^']*'|\S*[^\s?])?""")


def _reads_as_sentence(word: str, value: str) -> bool:
    """Whether the text after a bare word is prose, such as "testar a função soma", and not its argument."""
    key = _bare(word)
    if key not in _SENTENCE_WORDS:
        return False
    if key == "/compactar":
        return value.split(maxsplit=1)[0].casefold() not in COMPACT_WORDS
    return not COMMANDS[command_name(word)][0] or not _ONE_ARGUMENT.fullmatch(value)


def explicit_command(word: str) -> str:
    """Keep a suggested or recalled verb local when the user adds an argument."""
    if not word.startswith(("/", "-")) and (_bare(word) in _PORTUGUESE_ALIASES or english_alias(word)
                                            or _bare(word) in {"/criar", "/compact", "/skill", *_SENTENCE_WORDS}):
        return "/" + word
    return word


SUGGEST_CUTOFF = 0.75  # "/analizar" -> "/analisar"; "/teclas" is not "/caso"


# What people type out of habit from other tools, and the command that does it here. It is suggested, never run.
_MEANT = {word: command for command, words in {
    "/update": "atualizar atualizacao atualização atualize upgrade",
    "/buscar": "procurar procure pesquisar pesquise achar encontrar grep find rg",
    "/ler": "abrir abra ver veja cat open view show mostrar",
    "/auditar": "revisar revise review auditoria",
    "/implementar": "corrigir corrija fix editar edit alterar mudar",
    "/repo": "repositorio repositório repositorios repositórios repositories repos projeto projetos project projects cd",
    "/indexar": "ls dir arquivos arquivo files pastas folders tree",
    "/escopo": "pasta folder directory",
    "/doctor": "versao versão version saude",
    "/limpar": "apagar reset novo nova new recomecar recomeçar",
    "/orcamento": "custo cost limite limites limits usage uso",
    "/idioma": "lingua língua lang",
    "/login": "conta account entrar signin",
    "/patches": "diff diffs patch",
    "/historico": "analises análises audits",
}.items() for word in words.split()}


def meant_command(word: str) -> str | None:
    """The command, in the interface language, for a habitual word such as `atualizar` or `grep`."""
    target = _MEANT.get(word.removeprefix("/").casefold())
    if target is None:
        return None
    return portuguese_name(target) if language() == "pt" else english_name(target)


def unknown_command(name: str, *, legacy_help: bool = False) -> ValueError:
    if meant := meant_command(name):
        return ValueError(f"Comando desconhecido. Você quis dizer {meant}? Digite /ajuda." if language() == "pt"
                          else f"Unknown command. Did you mean {meant}? Use /help for examples.")
    matches = get_close_matches(name[:64], SUGGESTION_NAMES, n=1, cutoff=SUGGEST_CUTOFF)
    if not matches and not legacy_help:
        return ValueError("Unknown command. Use /help to see commands.")
    suggestion = usage(matches[0]) if matches else ""
    if suggestion in ENGLISH_TOPICS:
        return ValueError(f"Unknown command. Did you mean {suggestion}? Use /help for examples.")
    hint = f" Você quis dizer {suggestion}?" if suggestion else ""
    return ValueError(f"Comando desconhecido.{hint} Digite /ajuda.")


def _shell_program(name: str) -> bool:
    return name.removesuffix(".exe") in {"/anaconda", "/anaconda-audit"}


def rsi_shell_action(name: str, value: str) -> str | None:
    if name != "/rsi" and not _shell_program(name):
        return None
    words = value.casefold().split(maxsplit=2)
    if name != "/rsi":
        if not words or words[0] != "rsi":
            return None
        words = words[1:]
    if words and words[0] in {"status", "ciclo", "cycle", "seal", "selar", "verify", "verificar",
                              "init", "exemplo", "check-cases", "validar-casos", "baseline", "base",
                              "evaluate-diff", "avaliar-diff"}:
        return words[0]
    return None


def choice_number(number: str, count: int) -> int | None:
    """Validate a one-based choice without converting an unbounded pasted number."""
    digits = number.lstrip("0")
    if not digits.isascii() or not digits.isdecimal() or len(digits) > len(str(count)):
        return None
    selected = int(digits)
    return selected if selected <= count else None


def numbered_choice[T](items: tuple[T, ...], number: str) -> T | None:
    selected = choice_number(number, len(items))
    return items[selected - 1] if selected else None


def _review_range(name: str, value: str) -> bool:
    """A line option distinguishes a local review command from a sentence such as “plan a trip”."""
    return (name in {"/plano", "/privacidade", "/auditar"} and value.startswith("--")
            and bool(re.search(r"(?<!\S)--(?:from-line|da-linha)(?=[=\s]|$)", value)))


def _budget_preview(name: str, value: str) -> bool:
    return bool(name == "/orcamento" and value and value.split(maxsplit=1)[0].casefold() in {"prever", "preview", "tokens"})


def _check_shell_command(value: str) -> None:
    """A pasted invocation may specify another repository. Keep it out of chat and the active scope."""
    verb, *args = value.split(maxsplit=1)
    name = command_name(verb.removeprefix("--"))
    if args and _review_range(name, args[0]):
        raise ValueError("Run this review command in your shell. Nothing was sent.")
    # Options can precede the action. A question mark can belong to a search or a budget preview.
    question = (value.endswith("?") and not re.search(r"(?<!\S)--\w", value)
                and not (args and _budget_preview(name, args[0])))
    if verb.startswith("--") or (name in COMMANDS and not question):
        raise ValueError("Use your shell for this local command. Nothing was sent.")


def parse_command(line: str) -> tuple[str, str] | None:
    """Reserve command syntax locally. Free text can still be sent with /perguntar."""
    parts = line.strip().split(maxsplit=1)
    if not parts:
        return None
    name = command_name(parts[0])
    value = parts[1] if len(parts) == 2 else ""
    if name == "/cofre" and value:
        # A bare English verb with text would otherwise become an ordinary question.
        from .prompt_privacy import SensitivePrompt
        raise SensitivePrompt()
    key = "/" + parts[0].removeprefix("/").casefold()
    if name in {"/analisar", "/indexar", "/buscar"} and starts_with_filter(value):
        return name, value
    if name == "/analisar" and value and _ONE_ARGUMENT.fullmatch(value) and language_for(value.strip("\"'")):
        return name, value
    if _budget_preview(name, value):
        return name, _english_arguments("/budget", value)
    if value and _shell_program(name):
        if name == "/anaconda" and value.casefold().split() in (["update"], ["update", "main"]):
            return "/update", " ".join(value.casefold().split()[1:])
        _check_shell_command(value)
    if key == "/help":
        if language() == "pt":  # /ajuda english still opens the English list
            return "/ajuda", value
        return "/ajuda", "english" if not value else f"english {value}"
    if name in {"/modelo", "/esforco"} and value and not parts[0].startswith("/") and _model_shortcut(name, value):
        return name, value
    if key == "/skills" and value:
        # A focus ID or isolated number stays local. "skills available?" is a question.
        first = value.split(maxsplit=1)[0].casefold()
        number = re.fullmatch(r"[+-]?(?:\d+(?:[.,]\d*)?|[.,]\d+)", value)
        if not parts[0].startswith("/") and first != "off" and first not in SKILLS and "-" not in first and not number:
            return None
        return name, value
    if name == "/login" and value.casefold() in {"sign-in", "device"}:
        return name, "entrar" if value.casefold() == "sign-in" else "dispositivo"
    if key in FOCUS_COMMANDS:
        if value:
            if not parts[0].startswith("/"):
                return None
            raise ValueError(f"Use {key} by itself, then ask a question. See /skill for examples.")
        return "/skill", FOCUS_COMMANDS[key]
    if key == "/compact" and value and not parts[0].startswith("/") and value.split()[0].casefold() not in COMPACT_WORDS:
        return None
    if name == "/criar" and value and not parts[0].startswith("/"):
        return None  # A sentence such as "criar uma calculadora" must never create a directory.
    if value and not parts[0].startswith(("/", "-")) and name in COMMANDS:
        verb = "esforco" if _bare(parts[0]) == "/esforço" else parts[0]
        if not verb.isascii() or _reads_as_sentence(verb, value):
            return None  # "histórico de vendas" and "testar a função soma" are questions.
    if _review_range(name, value):
        return name, value
    if _bare(parts[0]) == "/modelos" and value and value.split(maxsplit=1)[0].isalpha():
        return None  # "modelos disponíveis" stays a question. An explicit /modelos stays local.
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
