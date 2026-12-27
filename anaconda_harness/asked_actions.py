"""What people ask the console to do and the model, which only reads and writes text, cannot: run the tests, commit, delete a file.

As a question, such a line costs a request, and the answer can even say that it was done. Here the answer is the next step, at once, and
nothing is sent. Only a line that says just that is recognized, so a question about the same subject still goes to the model.
"""
from __future__ import annotations

import os
from pathlib import Path
import shlex
import sqlite3

from review_ledger.models import LedgerError

from . import lazy_re as re
from .development_intent import _SUFFIXES
from .i18n import tr
from .question_usage import _folded
from .review import DESTINATIONS
from .terminal_views import _path_label
from .theme import Line, Note, emit

_LONGEST = 200
_LEAD = (r"\W{0,3}(?:(?:please|por favor|agora|entao|ok|certo|beleza|now|then|so)[,\s]+){0,2}"
         r"(?:(?:(?:voce|vc)\s+)?(?:pode|poderia|consegue)\s+|(?:can|could|would|will)\s+you\s+|(?:eu\s+)?(?:quero|preciso|queria)\s+(?:que\s+(?:voce|vc)\s+)?|"
         r"i\s+(?:want|need)\s+(?:you\s+)?to\s+|vamos\s+|let'?s\s+)?(?:please\s+)?(?:me\s+)?")
_TAIL = (r"(?:[\s,]+(?:por favor|pfv|pls|please|agora|now|(?:pra|para)\s+mim|for\s+me|aqui|here|de\s+novo|again|novamente|do\s+projeto|(?:of|in|on)\s+(?:the|this)\s+(?:project|repo)|"
         r"n[eo]ste\s+(?:projeto|repositorio)|n?o\s+(?:projeto|repositorio|git)|on\s+git|to\s+git)){0,3}\s*[.!?]*\s*")
_THE = r"(?:(?:o|a|os|as|um|uma|the|an?|my|this|that|meus?|minhas?|ess[ae]s?|est[ae]s?|tod[oa]s?|all|of|de|do|da|dos|das|ultim[oa]s?|last|latest|nov[oa]|new)\s+){0,4}"
_FILE = r"(?P<{0}>\"[^\"\n]+\"|'[^'\n]+'|`[^`\n]+`|[\w@+~-]*[\w./\\@+-]*[./\\][\w./\\@+-]*\w)"
_NAMED = r"(?P<{0}>\"[^\"\n]+\"|'[^'\n]+'|`[^`\n]+`|[\w./\\@+-]*\w)"
_FAILS = r"(?!.*(?<![-./\\])\b(?:tutorial|exempl\w*|examples?|explic\w*|explain\w*|help|ajuda|comandos?|commands?|duvidas?|sobre|about|it|them|this|isso|o|a|um|uma|the|em|in|no|na|do|de|to|para|falh\w*|fail\w*|erros?|errors?|quebr\w*|broke\w*|trav\w*|demor\w*|nao|not|ou|or|e|and|vs|versus|que|what|como|how|por|why|serve|faz|does|significa|means?|esta|is|deu|gives?|da)\b)"
_GIT = r"git\s+(?:status|log|diff|show|add|commit|push|pull|fetch|checkout|switch|branch|merge|rebase|stash|reset|restore|clone|init|tag|blame|revert|cherry-pick|config|remote|clean|rm|mv)"
_PROGRAM = (rf"(?:{_GIT}|gh\s+(?:pr|issue|repo|run|auth)|(?:npm|pnpm|yarn|bun)\s+(?:test|start|run|install|i|ci|add|build|init|exec|remove|update)|npx\s+\S+|"
            r"(?:python3?|py)\s+(?:-m\s+\S+|[\w./\\-]+\.py)|pip3?\s+(?:install|uninstall|list|freeze|show)|ruff\s+(?:check|format)|uv\s+(?:run|sync|add|pip)|poetry\s+(?:install|run|add)|"
            r"node\s+[\w./\\-]+\.\w+|deno\s+(?:run|test)|cargo\s+(?:test|build|run|check|clippy|fmt)|go\s+(?:test|build|run|mod|vet|get)|dotnet\s+(?:test|build|run|restore|new)|"
            r"(?:mvn|gradle|gradlew|\./gradlew|\.\\gradlew)\s+[\w:-]+|(?:docker|docker-compose|docker\s+compose)\s+(?:build|run|up|down|ps|compose)|make(?=\s*$|\s+[a-z-]+\s*$)|"
            r"(?:dart|flutter)\s+(?:test|run|pub|build)|bundle\s+(?:install|exec)|composer\s+(?:install|test|require)|php\s+artisan|sudo\s+\S+|(?:winget|choco|brew|apt|apt-get)\s+install)")
# With one of these, words after it can be a sentence: "pytest fixtures", "touch the button".
_BARE_PROGRAM = r"(?:pytest|tox|mkdir|rmdir|rm|del|mv|cp|touch|chmod)"
_ARGUMENT = r"(?:-[^\s?]*|\"[^\"\n]*\"|'[^'\n]*'|[^\s?]*[./\\:=@*~&|<>][^\s?]*|\d+)"
_CREATE, _DELETE = r"(?:cri[ae]r?|faca|faz|fazer|make|create|add|adicion[ea]r?)", r"(?:apag\w{1,3}|delet[ea]r?|exclu\w{1,3}|remov[ae]r?|remove|delete|erase)"
_RENAME, _MODEL = r"(?:renome\w{1,4}|mov[ae]r?|rename|move)", r"(?:troqu?[ea]r?|troca|mud[ea]r?|us[ea]r?|coloqu?[ea]r?|escolh[ae]r?|change|switch|select|choose)"


_PATCH_VERB = (r"(?P<one>apli(?:que|car|ca)|apply|test[ae]r?|test|descart[ae]r?|discard|"
               r"mostr[ae]r?|ver|veja|abr[ae]r?|show(?:\s+me)?|see|open)")
_PATCH_NOUN = rf"(?:diff\s+(?:do|da|of)\s+{_THE})?(?:patch|diff|proposta|proposal)"
_PATCH_ID = r"(?:patch_\w+|[0-9a-f]{6,64})"
_TWO_PATCHES = rf"patch(?:es)?\s+{_PATCH_ID}\s+(?:e|ou|and|or)\s+{_THE}(?:patch\s+)?{_PATCH_ID}"


def _pattern(text: str):
    return re.compile(_LEAD + text + _TAIL)


_ACTIONS = {name: _pattern(text) for name, text in {
    "read": rf"(?:cat|type|less|more|bat|(?:mostr[ea]r?|show)(?:\s+me)?)\s+(?:(?:o|a|the)\s+)?(?:(?:arquivo|file)\s+)?{_FILE.format('one')}(?<!/)(?<!\\)",
    "search": r"(?:(?:grep|findstr|rg)\s+|(?:procur[ea]r?|busqu?[ea]r?|busca|pesquis[ea]r?|search|look)\s+(?:por|for)\s+)(?:(?:o|a|the)\s+)?(?:(?:texto|palavra|termo|text|word|term)\s+)?(?P<one>\"[^\"\n]+\"|'[^'\n]+'|`[^`\n]+`|\w+)",
    "tests": rf"(?:rod[ae]r?|execut[ae]r?|run|execute)\s+{_THE}(?:testes?|tests?|suite)(?:\s+(?:de\s+testes|unitarios?|automatizados?))?",
    "run": rf"(?:rod[ae]r?|execut[ae]r?|inici[ae]r?|run|execute|start|launch)\s+{_THE}(?:projeto|programa|app|aplicacao|aplicativo|sistema|servidor|site|codigo|project|program|application|server|code)",
    "commit": rf"(?:(?:faca|faz|fazer|cri[ae]r?|make|do|create)\s+{_THE}commit|commit(?:ar|e|a)?)(?:\s+{_THE}(?:mudancas?|alterac(?:ao|oes)|changes?|arquivos?|files?|tudo|everything|isso|it|this))?",
    "push": rf"(?:(?:de|da|dar|faca|faz|fazer|do|make)\s+{_THE}|)(?:git\s+)?(?P<one>push|pull|fetch)(?:\s+{_THE}(?:mudancas?|alterac(?:ao|oes)|changes?|commits?|branch))?",
    "branch": rf"{_CREATE}\s+{_THE}branch(?:\s+(?:nova|new))?(?:\s+(?:chamada|named|called|com\s+o\s+nome))?(?:\s+{_NAMED.format('one')})?",
    "switch": rf"(?:mud[ae]r?|troc[ae]r?|troque|va|ir|switch|change|go|checkout)\s+(?:(?:para|pra|de|to|a|the|o)\s+){{0,2}}branch(?:\s+{_NAMED.format('one')})?",
    "pr": rf"(?:abr[ae]r?|cri[ae]r?|open|create|make|faca)\s+{_THE}(?:pull\s+request|pr|merge\s+request|mr)",
    "folder": rf"{_CREATE}\s+{_THE}(?:pasta|diretorio|folder|directory)(?:\s+(?:chamad[ao]|named|called))?\s+{_NAMED.format('one')}",
    "move": rf"{_RENAME}\s+{_THE}(?:(?:arquivo|pasta|file|folder)\s+)?{_FILE.format('one')}\s+(?:para|pra|to|as|como)\s+{_NAMED.format('two')}",
    "delete": rf"{_DELETE}\s+{_THE}(?:(?:arquivo|pasta|diretorio|file|folder|directory)\s+)?{_FILE.format('one')}",
    "uncommit": rf"(?:desfaz(?:er)?|desfaca|undo|revert[ae]?r?)\s+{_THE}commit",
    "undo": rf"(?:desfaz(?:er)?|desfaca|undo|volt[ae]r?\s+atras|revert[ae]?r?|rollback|roll\s+back)(?:\s+{_THE}(?:mudancas?|alterac(?:ao|oes)|(?P<one>patch)|changes?|aplicacao|isso|isto|that|it))?",
    "install": rf"(?:instal[ae]r?|install)\s+{_THE}(?P<one>[\w@/.-]*\w)",
    "cd": rf"(?:cd|chdir|set-location)\s+{_NAMED.format('one')}",
    "apply": rf"(?:apli(?:que|car|ca)|apply|us[ae]r?|use|coloqu?[ae]r?|coloca|ponha|put|substitu\w{{1,3}}|troqu?[ae]r?|replace|insir[ae]|insert)\s+(?:isso|isto|it|this|that|{_THE}(?:codigo|code|correcao|fix|funcao|function|mudancas?|changes?|sugest(?:ao|oes)|suggestions?)(?:\s+(?P<number>\d{{1,2}}))?(?:\s+(?:da|de|of|from)\s+(?:the\s+)?(?:resposta|answer))?)(?:\s+(?:em|no|na|in|to|at|into)\s+(?:(?:o|a|the)\s+)?(?:(?:arquivo|file)\s+)?(?:{_FILE.format('one')}|arquivo|file))?",
    "save_code": rf"(?:salv[ae]r?|grav[ae]r?|guard[ae]r?|save|write|copi[ae]r?|copy)\s+{_THE}(?:codigo|code)(?:\s+(?P<number>\d{{1,2}}))?\s+(?:em|no|na|in|to|as|como|para)\s+(?:(?:o|a|the)\s+)?(?:(?:arquivo|file)\s+)?{_FILE.format('one')}",
    "screen": r"(?:cls|(?:limp[ae]r?|clear)\s+(?:(?:a|the)\s+)?(?:tela|screen|terminal|janela))",
    "leave": r"(?:exit\(\)|quit\(\)|:q!?|q|tchau|bye(?:\s+bye)?|goodbye|adeus|ate\s+(?:mais|logo|amanha)|(?:feche|fechar|encerre|encerrar|close|end)\s+(?:(?:o|a|the)\s+)?(?:console|programa|anaconda|sessao|session|program))",
    "stop": r"(?:pare|parar|stop|cancel[ae]?r?)(?:\s+(?:isso|it|tudo|everything))?",
    "help": (r"(?:o\s+que\s+(?:voce|vc|isso|o\s+anaconda|isto)\s+(?:faz|consegue\s+fazer|pode\s+fazer|sabe\s+fazer)|what\s+can\s+(?:you|it|this)\s+do|what\s+do\s+you\s+do|(?:quais|que)\s+(?:sao\s+)?(?:os\s+)?comandos(?:\s+(?:existem|tem|ha|voce\s+tem|disponiveis|posso\s+usar))?|"
             r"(?:what|which)\s+(?:are\s+the\s+)?commands(?:\s+(?:are\s+there|exist|do\s+you\s+have|can\s+i\s+use))?|(?:list[ae]r?|mostr[ae]r?|list|show)\s+(?:(?:os|the|me)\s+){0,2}(?:comandos|commands)|"
             r"como\s+(?:(?:eu|se|que\s+eu)\s+)?us[oa]r?\s+(?:isso|isto|o\s+anaconda|esse\s+programa|este\s+programa)|how\s+do\s+i\s+use\s+(?:this|it|anaconda))"),
    "patch": rf"{_PATCH_VERB}\s+{_THE}(?:{_PATCH_NOUN}(?:\s+({_PATCH_ID}))?|(patch_\w+))",
    "latest_patch": (r"(?:(?:qual\s+(?:e|foi)|(?:what|which)\s+(?:is|was))\s+)?"
                     r"(?:(?:o|a|the)\s+)?(?:ultim[oa]|latest|last)\s+(?:patch|diff|proposta|proposal)"),
    "patches": (rf"(?:{_PATCH_VERB}|list[ae]r?|list)\s+(?:(?:ambos|ambas|both)\s+)?{_THE}"
                rf"(?:patches|diffs|propostas|proposals|{_TWO_PATCHES})"),
    "findings": rf"(?:mostr[ae]r?|ver|veja|list[ae]r?|abr[ae]r?|show|see|list|open)\s+{_THE}(?:achados?|findings?)", "report": rf"(?:mostr[ae]r?|ver|veja|abr[ae]r?|show|see|open)\s+{_THE}(?:relatorio|report)",
    "scope": rf"(?:(?:mud[ae]r?|troque|us[ae]r?|coloque|change|set|use)\s+(?:(?:o|a|the)\s+)?(?:escopo|scope)\s+(?:(?:para|pra|to|em|in)\s+)?|(?:us[ae]r?|trabalh[ae]r?|foqu?[ae]r?|fique|use|work|focus|stay)\s+(?:(?:so|apenas|somente|only|just)\s+)?(?:(?:em|no|na|in|on|a|o|the)\s+){{0,2}}(?:pasta|diretorio|folder|directory)\s+)(?:(?:a|o|the)\s+)?(?:(?:pasta|folder)\s+)?(?:{_NAMED.format('one')}|(?P<all>\.))",
    "project": rf"(?:abr[ae]r?|mud[ae]r?|troque|open|change|switch)\s+(?:(?:de|o|a|to|the|para|pra|another|outro)\s+){{0,3}}(?:projeto|repositorio|repo|project|repository)(?:\s+(?:para|pra|to)?\s*{_FILE.format('one')})?",
    "sources_on": r"(?:ligu?[ae]r?|ativ[ae]r?|turn\s+on|enable)\s+(?:(?:o|as|the)\s+)?(?:contexto|fontes|context|sources)(?:\s+git)?", "sources_off": r"(?:deslig(?:ue|ar|a)|desativ[ae]r?|turn\s+off|disable)\s+(?:(?:o|as|the)\s+)?(?:contexto|fontes|context|sources)(?:\s+git)?",
    "clear": rf"(?:(?:limp[ae]r?|clear|reset)\s+{_THE}(?:conversa|chat|conversation)|(?:(?:cri[ae]r?|comec[ae]r?|start|inici[ae]r?)\s+)?(?:(?:uma|a)\s+)?(?:nova\s+conversa|new\s+(?:chat|conversation)))",
    "again": r"(?:comec[ae]r?\s+de\s+novo|recomec[ae]r?|reinici[ae]r?|start\s+over|restart)", "logout": r"(?:logout|log\s+out|sair\s+da\s+conta|sign\s+out|(?:troc[ae]r?|troque)\s+de\s+conta|switch\s+accounts?)",
    "login": r"(?:(?:fazer|faca|faz)\s+(?:o\s+)?login|logar|entrar\s+na\s+(?:minha\s+)?conta|log\s+in|sign\s+in)", "budget": rf"(?:aument[ae]r?|diminu\w{{1,3}}|mud[ae]r?|increase|raise|reduce|change)\s+{_THE}(?:orcamento|budget|limite\s+de\s+(?:tamanho|bytes|tokens))",
    "repeat": rf"(?:repet[ae]|repita|repetir|repeat|(?:mostr[ae]r?|show)\s+{_THE}(?:resposta|answer)(?:\s+de\s+novo|\s+again)?)(?:\s+{_THE}(?:resposta|answer|isso|it|that))?",
    "who": r"(?:(?:qual|que)\s+(?:e\s+(?:o\s+)?)?(?:modelo|ia)\s+(?:(?:voce|vc|o\s+anaconda)\s+(?:usa|esta\s+usando|e)|e\s+(?:esse|este|voce)|esta\s+(?:em\s+uso|ativo|respondendo)|estou\s+usando)|(?:what|which)\s+model\s+(?:is\s+this|are\s+you(?:\s+using)?|do\s+you\s+use|am\s+i\s+using))",
    "broken": r"(?:deu\s+(?:um\s+)?erro|(?:isso\s+)?nao\s+(?:funcionou|funciona|deu\s+certo)|(?:it\s+)?(?:doesn'?t|does\s+not|didn'?t)\s+work|(?:i\s+)?got\s+an\s+error)", "lost": r"(?:me\s+ajud[ae]|ajud[ae]\s+me|preciso\s+de\s+ajuda|socorro|help\s+me|i\s+need\s+help)",
    "theme": rf"(?:(?:mud[ae]r?|troque|aument[ae]r?|diminu\w{{1,3}}|change|increase|use)\s+{_THE}(?:tema|cores|cor|fonte|letra|tamanho\s+da\s+(?:letra|fonte)|theme|colors?|font(?:\s+size)?)|(?:tema|modo)\s+(?:escuro|claro)|(?:dark|light)\s+(?:mode|theme))",
    "where_history": r"(?:onde\s+(?:fica|esta|e\s+salvo|fica\s+salvo)\s+(?:o\s+)?(?:historico|perfil)|where\s+is\s+(?:the\s+|my\s+)?history(?:\s+(?:saved|stored|kept))?)", "drop_history": rf"(?:apagu?[ae]r?|limp[ae]r?|delet[ae]r?|remov[ae]r?|clear|delete|erase)\s+{_THE}(?:historico|history)",
    "settings": r"(?:configurac(?:oes|ao)|settings|preferenc\w+|preferences|opcoes|options)", "project_new": rf"(?:(?:{_CREATE}|start|inici[ae]r?)\s+{_THE}(?:novo\s+)?|novo\s+|new\s+)(?:projeto|project)(?:\s+(?:chamado|named|called)\s+{_NAMED.format('one')})?",
    "claude": rf"{_MODEL}\s+(?:(?:para|pra|to|o|the|do|de)\s+){{0,2}}claude(?:\s+code)?",
    "codex": rf"{_MODEL}\s+(?:(?:para|pra|to|o|the|do|de)\s+){{0,2}}(?:codex|chatgpt|openai)",
    "model": rf"{_MODEL}\s+(?:(?:de|o|the|to|para|um|outro|another|a|different)\s+){{0,3}}(?:modelo|model)",
    "language": rf"(?:{_MODEL}|set|deixe?|bot[ae])\s+(?:(?:o|a|the|de|do|da)\s+){{0,2}}(?:idioma|lingua|language|interface|menus?)(?:\s+(?:do|da|of)\s+(?:the\s+)?(?:console|anaconda|programa|interface))?\s+(?:para|pra|to|em|in)\s+(?:o\s+)?(?P<one>ingles|english|portugues|portuguese)",
    "history": rf"(?:mostr[ae]r?|ver|veja|abr[ae]r?|list[ae]r?|show|list|open|see)\s+(?:me\s+)?{_THE}(?:historico|history)(?:\s+(?:de|of)\s+(?:analises|revisoes|analyses|reviews))?",
    "copy": rf"(?:copi[ae]r?|copy)\s+{_THE}(?:resposta|answer|reply)", "copy_code": rf"(?:copi[ae]r?|copy)\s+{_THE}(?:codigo|code)",
    "save": rf"(?:salv[ae]r?|export[ae]r?|guard[ae]r?|grav[ae]r?|save|export|store)\s+(?:{_THE}(?:conversa|chat|conversation|sessao|session|resposta|answer|reply)|isso|isto|it|this)",
    "usage": r"(?:quant[oa]s?\s+(?:tokens?\s+)?(?:(?:eu|ja)\s+){0,2}(?:gastei|usei|gastamos|usamos|consumi|custou|foram\s+usados)(?:\s+(?:ate\s+agora|hoje|de\s+tokens?|em\s+tokens?))?|how\s+many\s+tokens(?:\s+(?:did|have)\s+(?:i|we)\s+use[d]?)?(?:\s+so\s+far)?|how\s+much\s+(?:did|have)\s+(?:i|we)\s+(?:use[d]?|spen[dt]))",
    "update": r"(?:atualiz[ae]r?|update|upgrade)\s+(?:(?:o|a|the)\s+)?anaconda(?:\s+(?:para\s+a\s+ultima\s+versao|to\s+the\s+latest\s+version))?",
    "version": r"(?:(?:qual|que)\s+(?:e\s+)?(?:a\s+)?(?:sua\s+)?versao(?:\s+(?:do\s+anaconda|instalada|(?:e\s+essa|voce\s+(?:e|esta\s+usando)|estou\s+usando|eu\s+tenho)))?|(?:what|which)\s+(?:is\s+(?:the|your)\s+)?version(?:\s+(?:is\s+this|of\s+anaconda|are\s+you|do\s+i\s+have|is\s+installed))?)",
    "list": r"(?:quais|que|what|which)\s+(?:sao\s+|are\s+)?(?:(?:os|the)\s+)?(?:arquivos|files)(?:\s+(?:existem|tem|ha|are\s+there|exist|(?:do\s+)?(?:eu\s+)?(?:tenho|i\s+have|we\s+have)))?(?:\s+(?:aqui|here))?",
    "page": r"(?:(?:a\s+|the\s+)?(?:proxima|next)\s+(?:pagina|page)|(?:pagina|page)\s+seguinte)",
}.items()}
_SHELL = re.compile(rf"(?:\$\s+|>\s+|PS [^>\n]{{0,120}}>\s*)?(?:(?:rod[ae]r?|execut[ae]r?|run|execute)\s+)?{_FAILS}(?:{_PROGRAM}(?:\s+{_ARGUMENT}|\s+[\w-]+(?=(?:\s+{_ARGUMENT}){{0,12}}\s*$|\s+[\w-]+(?:\s+{_ARGUMENT}){{0,12}}\s*$)){{0,12}}|{_BARE_PROGRAM}(?:\s+{_ARGUMENT}){{0,12}}|(?:rm|rmdir|mkdir|del)(?:\s+-\S+){{0,3}}\s+[\w-]+)\s*", re.IGNORECASE)
_ASKS = {"latest_patch", "help", "usage", "version", "list", "who", "where_history", "lost"}  # the others are orders, as in "pode rodar os testes?", and "commit?" is not clear
_RUNS = {"patches": ("/patches", ""), "history": ("/historico", ""), "copy": ("/copiar", ""), "copy_code": ("/copiar", "codigo"), "page": ("/mais", ""), "leave": ("/sair", ""), "help": ("/ajuda", ""), "findings": ("/findings", ""),
         "report": ("/relatorio", ""), "sources_on": ("/contexto", "on"), "sources_off": ("/contexto", "off"), "clear": ("/limpar", "")}
# What the folder has at its top, and the command that usually tests such a project.
_TESTED_BY = (("package.json", "npm test"), ("go.mod", "go test ./..."), ("Cargo.toml", "cargo test"), ("pubspec.yaml", "dart test"), ("pom.xml", "mvn test"),
              ("composer.json", "composer test"), ("Gemfile", "bundle exec rake test"), ("*.sln", "dotnet test"), ("*.csproj", "dotnet test"))
_PYTHON = ("pyproject.toml", "pytest.ini", "tox.ini", "setup.py", "setup.cfg", "requirements.txt", "tests/*.py", "test_*.py")
_WHOLE = {"raiz", "root", "tudo", "everything"}  # `mude o escopo para a raiz`
# A search for one of these wants the code read, not the word found.
_READ_FOR = re.compile(r"(?:bugs?|erros?|errors?|falhas?|problemas?|problems?|issues?|vulnerab\w*|defeitos?|melhorias?|improvements?|seguranca|security|isso|isto|it|this|that|mais|more|algo|something|ajuda|help|arquivos?|files?|testes?|tests?)")


_NEW_FILE = re.compile(_LEAD + rf"{_CREATE}\s+{_THE}(?:arquivo|file|modulo|module)\s+(?:{_THE}(?:chamado|named|called|com\s+o\s+nome|em|in|at)\s+)?(?P<one>\"[^\"\n]+\"|'[^'\n]+'|`[^`\n]+`|(?:\.{{1,2}}[/\\])?[\w@+-][\w./\\@+-]*\.\w{{1,10}})(?![\w/\\])")


_NAMELESS = re.compile(_LEAD + rf"{_CREATE}\s+{_THE}(?:arquivo|file|modulo|module)\b(?![^\n]*[\w/\\]\.\w)")


def nameless_file(text: str) -> bool:
    """Whether the line asks for a new file and no path is in it."""
    return _NAMELESS.match(_folded(text[:_LONGEST * 5])) is not None


def new_file(text: str) -> str:
    """The path in `crie um arquivo web/util.ts com a função fechar`, or an empty text."""
    match = _NEW_FILE.match(_folded(text[:_LONGEST * 5]))
    return _plain(text[slice(*match.span("one"))]) if match else ""


def _plain(written: str) -> str:
    return written.strip("\"'`").replace("\\", "/").removeprefix("./")


def without_new_file(text: str, paths) -> str:
    """The question that chooses the sources: a file that is still to be created is no citation. The model gets the text as it was typed."""
    if (match := _NEW_FILE.match(_folded(text[:_LONGEST * 5]))) is None or (path := _plain(text[slice(*match.span("one"))])) in paths():
        return text
    return text if any(known.endswith(f"/{path}") for known in paths()) else text[:match.start("one")] + text[match.end("one"):]


def find(text: str) -> tuple[str, tuple[str, ...]] | None:
    """(what the line asks for, the names that it writes), or None when it is about anything else."""
    line = text.strip()
    if not line or len(line) > _LONGEST or "\n" in line or line.startswith("/"):
        return None
    folded = _folded(line)
    for name, pattern in _ACTIONS.items():
        if (match := pattern.fullmatch(folded)) is None or "?" in line and name not in _ASKS and not re.match(r"\W*(?:(?:voce|vc)\s+)?(?:pode|poderia|consegue|can|could|would|will)\b", folded):
            continue
        if name == "patch" and re.fullmatch(r"(?:aplicar|testar|descartar)\s+patch_\w+", folded):
            return None  # Keep the existing bare command, including its explicit discard.
        groups = tuple(line[slice(*match.span(number))].strip("\"'`") for number in range(1, (match.re.groups or 0) + 1) if match[number])
        if name == "search" and _READ_FOR.fullmatch(folded[slice(*match.span(1))].strip("\"'`")):
            return None
        if name == "read" and re.match(r"\W*(?:.*\s)?(?:mostr|show)", folded) and "." + groups[0].rpartition(".")[2].casefold() not in _SUFFIXES:
            return None  # `mostre loja.total` is about a method
        return name, groups
    if "?" not in line and _SHELL.fullmatch(re.sub(r"\"[^\"\n]*\"|'[^'\n]*'", lambda quoted: '"' + "x" * (len(quoted[0]) - 2) + '"', folded)):
        return "shell", (re.sub(r"^(?:\$|>|PS [^>]*>)\s*", "", line, flags=re.IGNORECASE),)
    return None


def _written(path: str) -> str:
    """One argument, as PowerShell, cmd and a POSIX shell read it."""
    return path if re.fullmatch(r"[\w./\\:@+~-]+", path) else f'"{path}"' if os.name == "nt" or '"' not in path else shlex.quote(path)


def _test_command(root: Path) -> str:
    """The usual command for the tests of the project in this folder, or an empty text."""
    commands = [command for name, command in _TESTED_BY if any(root.glob(name))]
    if any(any(root.glob(name)) for name in _PYTHON):
        commands.insert(0, "python -m pytest")
    return " / ".join(dict.fromkeys(commands[:2]))


def _there(session, path: str) -> bool:
    """Whether the project has this file or folder. `remova loja.total` is about a method."""
    try:
        return (session.repo / path.replace("\\", "/")).exists()
    except (OSError, ValueError):
        return False


def _patch(session, state: str) -> dict | None:
    """Use the current commit for a pending review, as the slash commands do."""
    from .implementation import pending_patch
    from .ledger_patches import latest_patch
    if state == "VALIDADO":
        return pending_patch(session.data_dir, session.repo)
    return latest_patch(session.data_dir, state)


def _next_step(session, name: str, words: tuple[str, ...]) -> list | None:
    """What to show, or None when the line is about something else after all."""
    one, two = (*map(_written, words), "", "")[:2]
    if name == "tests":
        from .implementation import command_id
        command = _test_command(session.repo)
        blocks: list = [Note(f"O ANACONDA não roda os testes do projeto. Rode {command} em outro terminal e cole aqui o erro, se algum falhar." if command else
                       "O ANACONDA não roda os testes do projeto. Pergunte “como eu rodo os testes?” para ver o comando.", "info")]
        try:
            ready = _patch(session, "VALIDADO")
        except (ValueError, LedgerError, OSError, sqlite3.Error):
            return blocks  # A tip about a pending patch is optional for a general test question.
        if ready:
            pid = command_id(session.data_dir, ready["id"])
            blocks.append(Line(f"Para testar o patch {pid} em uma cópia do projeto, use /testar {pid}."))
        return blocks
    if name == "undo":
        from . import apply_answer
        return [] if not words and apply_answer.undo(session) else _undo(session, explicit=bool(words))
    if name in {"delete", "move"} and not _there(session, words[0]):
        return None
    if name in {"scope", "project"} and words and name == "scope":
        return None  # not a folder of the project: the words mean something else
    if name in {"where_history", "drop_history"}:
        blocks = [Note(f"O histórico deste projeto fica na pasta {_path_label(session.data_dir)}.", "info")]
        return [*blocks, Line("Para apagar tudo, feche o console e apague essa pasta. Não há como recuperar as análises, os patches e as decisões.")] if name == "drop_history" else blocks
    if name == "who":
        message = tr("As perguntas vão para {0}, modelo {1}. Use /modelo ou /provedor para trocar.")
        return [Note(message.format(DESTINATIONS.get(session.provider, session.provider), session.model), "info")]
    if name == "cd":
        return [Note(f"Use /repo {one} para abrir outro projeto ou /escopo {one} para escolher uma pasta deste.", "info")]
    if name == "language":
        code = "en" if words[0].casefold().startswith("in") or words[0].casefold().startswith("en") else "pt"
        return [Note(f"Use /idioma {code} para a interface. O modelo responde no idioma da sua pergunta.", "info")]
    text = {
        "run": "O ANACONDA não executa o projeto. Pergunte “como eu rodo o projeto?” para ver os comandos dele.",
        "commit": "O ANACONDA não faz commits. Rode git add -A e git commit -m \"mensagem\" em outro terminal. Depois disso, as perguntas já usam o código novo.",
        "push": f"O ANACONDA não envia nem baixa commits. Rode git {one} em outro terminal.",
        "branch": f"O ANACONDA não cria branches. Rode git switch -c {one or 'NOME'} em outro terminal.",
        "switch": f"O ANACONDA não muda de branch. Rode git switch {one or 'NOME'} em outro terminal. As próximas perguntas já usam essa branch.",
        "pr": "O ANACONDA não abre pull requests. Envie a branch com git push e abra o pedido no site do repositório.",
        "folder": f"O ANACONDA não cria pastas. Rode mkdir {one} em outro terminal.",
        "move": f"O ANACONDA não move nem renomeia arquivos. Rode git mv {one} {two} em outro terminal. Para achar o que muda junto, pergunte: quem importa {one}?",
        "delete": f"O ANACONDA não apaga arquivos. Rode git rm {one} em outro terminal. Antes, confira se algo ainda usa o arquivo: quem importa {one}?",
        "uncommit": "O ANACONDA não desfaz commits. Rode git revert HEAD em outro terminal: ele cria um commit que desfaz o último.",
        "install": "O ANACONDA não instala programas nem pacotes. Pergunte “como instalo as dependências?” para ver o comando deste projeto e rode em outro terminal.",
        "shell": f"O ANACONDA não executa comandos do sistema. Rode {words[0] if words else ''} em outro terminal e cole aqui o erro, se houver.",
        "screen": "Ctrl+L limpa a tela. Para recomeçar a conversa, use /limpar.",
        "stop": "Nada está em andamento. Ctrl+C cancela uma resposta enquanto ela chega.",
        "claude": "Use /provedor claude-code para enviar as próximas perguntas ao Claude.",
        "codex": "Use /provedor codex para enviar as próximas perguntas ao Codex.",
        "model": "Use /modelo para trocar o modelo que responde. Se o pedido é sobre o código, cite o arquivo ou a função.",
        "save": "Use /copiar conversa ARQUIVO.md para gravar a conversa desta janela, ou /copiar ARQUIVO.md para gravar só a última resposta. A conversa some quando a janela fecha.",
        "usage": "Use /cache para ver os tokens da última resposta e /tentativas para os envios anteriores.",
        "project": f"Use /repo {one or 'CAMINHO'} para abrir outro projeto.", "again": "Use /limpar para recomeçar a conversa. O histórico de análises e patches continua salvo.",
        "logout": "Abra claude em outro terminal e saia da conta por lá. Depois, use /login claude-code aqui." if session.provider == "claude-code" else "Rode codex logout em outro terminal. Depois, use /login entrar aqui para entrar com outra conta.",
        "login": "Use /login claude-code para conferir a sessão do Claude Code." if session.provider == "claude-code" else "Use /login entrar para entrar no ChatGPT pelo Codex.",
        "budget": "Use /orcamento BYTES para mudar o limite de cada pergunta, como em /orcamento 64000.",
        "broken": "Cole aqui a mensagem de erro inteira. O ANACONDA acha os arquivos e as linhas dela no projeto.",
        "theme": "O ANACONDA usa as cores e a fonte do seu terminal. Mude nas configurações do terminal. Se o pedido é sobre o seu código, cite o arquivo.",
        "settings": "As opções são comandos: /modelo, /esforco, /provedor, /idioma, /orcamento, /contexto e /escopo. Use /ajuda COMANDO para ver cada uma.",
        "project_new": f"Use /criar {one or 'NOME'} para criar um projeto Python com Git e testes. Escreva o que ele deve fazer depois do nome.",
        "update": "Use /update para atualizar o ANACONDA.", "version": "Use /diagnostico para ver a versão do ANACONDA e do que ele usa.",
    }.get(name)
    return [Note(text, "info")] if text else None


def _undo(session, *, explicit: bool = False) -> list | None:
    from . import patch_ui
    from .implementation import command_id
    if (applied := _patch(session, "APLICADO")) is None:
        # Without a patch, "desfaça" after an answer is about the conversation.
        return None if not explicit and session.chat.history else [Note("Nenhum patch foi aplicado aqui, então não há o que desfazer. /descartar ID recusa uma proposta.", "info")]
    pid = command_id(session.data_dir, applied["id"])
    return [Note(f"O último patch aplicado foi o {pid}. O ANACONDA não desfaz arquivos sozinho, porque você pode ter mudado algo depois.", "info"),
            *patch_ui._undo_advice(session.repo, applied, pid)]


def _repeated(session) -> bool | None:
    if not session.last_answer:
        return None
    from .terminal_chat import _answer_blocks
    emit(*_answer_blocks({"answer": session.last_answer}, session.provider, session.model, first=False), Line("Nothing was sent.", "muted"))
    return True


def _patch_command(session, verb: str, reference: str = "") -> bool:
    """An explicit ID wins over recency. Discarding always needs a separate command."""
    from .implementation import command_id, resolve_id
    from .ledger_patches import patch_record, patches
    command = "/aplicar" if verb.startswith("appl") or verb.startswith("apli") else "/testar" if verb.startswith("test") else "/descartar" if verb.startswith(("descart", "discard")) else "/patches"
    if reference:
        if command == "/descartar":
            record = patch_record(session.data_dir, resolve_id(session.data_dir, reference))
            if record["estado"] == "VALIDADO":
                emit(Note(f"Use /discard {reference} to discard this patch.", "info"), Line("Nothing was sent.", "muted"))
                return True
            command = "/patches"
        session.execute_command(command, reference)
        return True
    newest = _patch(session, "VALIDADO") if command != "/patches" else next(iter(patches(session.data_dir, 1)), None)
    if newest is None and command == "/patches":
        session.execute_command(command, "")
    elif newest is None:
        emit(Note("Nenhum patch validado espera por isso. Use /patches para ver os que já existem ou /implementar TEXTO para pedir um.", "info"), Line("Nothing was sent.", "muted"))
    else:
        pid = command_id(session.data_dir, newest["id"])
        if command == "/descartar":
            emit(Note(f"Use /discard {pid} to discard the newest patch.", "info"), Line("Nothing was sent.", "muted"))
        else:
            session.execute_command(command, pid)
    return True


def in_shell(text: str) -> bool:
    """Whether `anaconda rode os testes` has its answer here whatever the project has, so nothing has to be authorized."""
    found = find(text)
    return found is not None and found[0] not in {"delete", "move", "undo", "copy", "copy_code", "page", "leave", "repeat", "apply", "save_code", "scope", "project", "sources_on", "sources_off", "clear", "broken", "who"}


def answered(session, line: str) -> bool | None:
    """True when the line got its answer here, False when it ends the session, and None when it goes on as a question or a request."""
    if (found := find(line)) is None:
        return None
    name, words = found
    if name in _RUNS:
        return session.execute_command(*_RUNS[name]) is not False
    if name in {"apply", "save_code"}:
        number = next((int(word) for word in words if word.isdecimal()), None)
        path = next((word for word in words if not word.isdecimal()), "")
        if name == "save_code":
            session.execute_command("/copiar", f"{number or 'codigo'} {_written(path)}")
            return True
        from . import apply_answer
        return True if apply_answer.run(session, number, path.replace("\\", "/").removeprefix("./")) else None
    if name in {"broken", "lost"} and session.chat.history:
        return None  # the model knows what the conversation was about
    if name == "lost":
        session.execute_command("/ajuda", "")
        return True
    if name == "repeat":
        return _repeated(session)
    if name in {"scope", "project"} and words and (words[0] in _WHOLE or _there(session, words[0])):
        session.execute_command("/escopo" if name == "scope" else "/repo", "." if words[0] in _WHOLE else _written(words[0]))
        return True
    if name == "latest_patch":
        return _patch_command(session, "show")
    if name == "patch":
        return _patch_command(session, _folded(words[0]), *words[1:])
    if name == "read":
        session.execute_command("/ler", _written(words[0]))
        return True
    if name == "search":
        session.execute_command("/buscar", words[0])
        return True
    if name == "list":
        from .development_flow import handle_request
        from .development_intent import Intent
        handle_request(session, "liste os arquivos", Intent("explore"))
        return True
    if (blocks := _next_step(session, name, words)) is None:
        return None
    if not blocks:
        return True
    emit(*blocks, Line("Nada foi enviado. Para perguntar mesmo assim, use /perguntar TEXTO.", "muted"))
    return True
