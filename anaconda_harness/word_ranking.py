"""Rank the files of a scope by the words of a question that names no code: "como as chaves expiram?".

A word counts at the start of a part of a name, so `port` finds `portNumber` and not `support`. Its ending does not
matter: `expired` finds `expireIfNeeded`. The usual terms of programming in Portuguese and Spanish also look for their
name in English, because most code is written in it. Everything is read locally, and only paths and scores are kept.
"""
from __future__ import annotations

import math
import re
import time
from collections import Counter
from pathlib import PurePosixPath
from typing import NamedTuple

from . import question_focus, review_order, snapshot

_SECONDS = 4.0
_MOST_BYTES = 64 * 1024 * 1024
_MOST_TERMS = 12
_LONG = 20_000  # bytes: a word says less in a file longer than this
_TIMES_LONGER = 5
_MOST_SEEN = 40
_PARTS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")
_LATIN = """amentos amento imentos imento acoes acao icoes icao coes cao oes ao mente idades idade ados adas ado ada idos idas ido ida ando endo indo aram eram
    iram ar er ir am em as os es ciones cion iones ion izar izado izada izados izadas iza a o e s""".split()
_ENGLISH_ENDINGS = "ations ation itions ition ions ion ings ing ed ments ment ity ly izes ized izing es e s".split()
_LATIN_ENDINGS, _ENDINGS = (tuple(sorted(found, key=len, reverse=True)) for found in (_LATIN, _ENGLISH_ENDINGS))
_LATIN_WORDS = re.compile(r"(?i)\b(?:como|onde|quando|qual|quais|quem|que|por|para|de|do|da|dos|das|os|as|um|uma|el|los|las|una|del|donde|cuando|cual|quien|se|na|no|em|en)\b|[ãõçáéíóúâêô]")
_CONTENT = frozenset({"loop", "import", "package", "async", "match", "type", "union", "module", "yield"})  # keywords that a question can be about
_NOISE = frozenset("""work works working worked happen happens happening make makes made done use used uses using handle handled handles take takes taken goes
    gets get got find finds found keep kept keeps give given gives need needs way part thing things there here some any each other than then more less
    funciona funcionam funcionar feito feita feitos feitas faz fazem fazer fica ficam ficar usa usado usada usam usar entra entram sai saem serve servem
    existe existem tratado tratada tratados trata tratam tratar lugar parte forma jeito maneira vai vao vem veem tem ter sido seja sejam trabalha sirve
    funcionan hecho hecha usan bug bugs buggy problema problemas problem problems issue issues risco riscos risk risks riesgo riesgos vulnerabilidade
    vulnerabilidades vulnerability vulnerabilities vulneravel vulnerable analise analisa analisar analyze analyse review reviews revise revisa revisar revisao
    audit melhorar melhore melhoria melhorias improve improvement improvements refatorar refatore refactor corrija corrigir corrige fix fixes fixed implemente
    implementar implement adicione adicionar mude mudar altere alterar change project projeto""".split())
# The root of a word in Portuguese or Spanish: the beginnings of names in English that say the same.
_ENGLISH = {foreign: tuple(names.split(",")) for foreign, _, names in (pair.partition(":") for pair in """
    chave:key senha:password,passwd,pwd contrasena:password,passwd usuari:user cliente:client,customer servidor:server requisic:request solicitac:request pedid:order,request
    resposta:response,reply respuest:response,reply mensag:message,msg mensaj:message,msg arquiv:file archiv:file pasta:folder,dir,directory carpet:folder,dir caminh:path rota:route rotas:route ruta:route
    permiss:permission,perm permis:permission,perm seguranc:security,secur segurid:security segred:secret secret:secret autentic:auth autoriz:authoriz,auth credenci:credential
    atualiz:update,upgrade,refresh actualiz:update,upgrade histor:history histori:history conversa:conversation,chat politic:policy repositor:repo banco:database,db dado:data dados:data datos:data
    tabela:table tabla:table coluna:column linha:line,row consult:query busca:search,find,lookup buscar:search,find procur:search,find ordena:sort,order ordenar:sort,order filtr:filter
    memori:memory,mem fila:queue pilha:stack lista:list lote:batch bloco:block bloque:block fluxo:stream,flow evento:event tarefa:task tare:task agend:schedul,cron trav:lock bloquei:lock,block bloquea:lock,block
    cria:create,new criar:create,new criad:create,new crear:create,new apag:delete,remove remov:remove,delete borr:delete,remove exclu:delete,remove,exclu elimin:remove,delete,evict insere:insert inser:insert
    grava:write,save,persist gravar:write,save,persist gravad:write,save,persist salv:save,store,persist guard:save,store,keep escrev:write escrit:write leitur:read ler:read lido:read lida:read lidos:read leid:read leer:read lee:read
    envi:send receb:receive,recv recib:receive carreg:load carga:load cargar:load descarreg:download,unload baix:download abr:open fech:close inici:start,init extrai:extract extraid:extract parametr:param parametro:param imagen:image,img database:database,db container:container
    execut:exec,run ejecut:exec,run rodar:run calcul:calc,comput conta:count contar:count soma:sum,total convert:convert transform:transform,convert traduz:translat traduzid:translat traduc:translat
    valid:valid verific:check,verif chec:check comprob:check conferi:check test:test compar:compar analis:pars,analy analiz:pars,analy interpret:pars,eval escolh:choose,select,pick eleg:choose,select selecion:select seleccion:select
    corta:trim,cut,truncat cortad:trim,cut,truncat limp:clean,clear,purge limpi:clean,clear quebr:break,split divid:split,divid junt:join,merge mescl:merge combin:combin,merge aplic:apply,appl instal:install configur:config,setting,option
    ajust:setting,adjust opc:option cor:color cores:color tema:theme tela:screen,view janel:window botao:button formular:form imag:image,img pagin:page,pagin fonte:source font:source idiom:locale,lang lingu:lang
    registr:record,log,regist regist:record,log,regist relator:report inform:report error:error erro:error err:error falh:fail,error fall:fail aviso:warn,notic notific:notif limite:limit limit:limit tamanh:size taman:size tempo:time tiemp:time
    expir:expir venc:expir,due valid:valid data:date,data fecha:close,date horari:time hora:hour,time prazo:deadline,due preco:price precio:price pagament:payment,pay pago:pay compr:purchase,buy vend:sale,sell produt:product estoque:stock,inventor
    carrinh:cart carrit:cart imposto:tax desconto:discount frete:shipping,freight entreg:deliver enderec:address direcc:address nome:name nombre:name numer:number idade:age sess:session cooki:cookie
    codific:encod decodific:decod criptograf:encrypt,crypt,cipher cifr:encrypt,cipher assin:sign firm:sign compact:compress,compact comprim:compress repar:repair recuper:recover,restor restaur:restor duplic:duplicat repetid:duplicat,repeat
    rede:network,net red:network conex:connection,conn conect:connect porta:port puerto:port thread:thread process:process modul:module complement:plugin,addon extens:extension,plugin rotacion:rotat,roll gir:rotat sincroniz:sync
    paralel:parallel,concurren percorr:walk,travers,iterat rapid:fast,quick lent:slow espera:wait,await tenta:retry,attempt tentativ:retry,attempt repet:repeat,retry reenvi:resend,retry
    mostra:show,display,render exib:show,display,render renderiz:render desenh:draw,render monta:build,assembl,mount montad:build,assembl constr:build,construct gera:generat,creat gerad:generat,creat
    permit:allow,permit proib:forbid,deny negad:deny,denied,forbid compil:compil imprim:print,write reaproveit:reuse,pool,recycl reutiliz:reuse,pool,recycl aloc:alloc decid:decid,choos
    amostr:sampl visit:visit usad:usage saida:output,out salid:output entrad:input,entry interno:internal grupo:group nivel:level cabecalh:header encabez:header corpo:body cuerpo:body descobert:detect,discover,resolv descobr:detect,discover detect:detect
    """.split()) if foreign}
_SHORT = {"authentic": ("auth",), "authentication": ("auth",), "database": ("db",), "configur": ("config", "conf"), "config": ("config", "conf"), "message": ("msg",), "messag": ("msg",),
          "directory": ("dir",), "connection": ("conn",), "transaction": ("txn", "tx"), "memory": ("mem",), "directories": ("dir",), "statistics": ("stats",), "parameter": ("param",),
          "paramet": ("param",), "argument": ("arg",), "environment": ("env",), "initializ": ("init",), "initial": ("init",), "synchroniz": ("sync",), "asynchronous": ("async",),
          "document": ("doc",), "command": ("cmd",), "buffer": ("buf",), "temporary": ("tmp", "temp"), "administrator": ("admin",), "password": ("passwd", "pwd"), "image": ("img",),
          "position": ("pos",), "sequence": ("seq",), "generat": ("gen",), "gener": ("gen",), "library": ("lib",), "reference": ("ref",), "referenc": ("ref",), "previous": ("prev",), "built": ("build",), "chosen": ("choos", "select"), "writt": ("writ",), "written": ("writ",), "sent": ("send",),
          "lost": ("lose",), "held": ("hold",), "caught": ("catch",), "thrown": ("throw",), "drawn": ("draw",), "stored": ("stor",), "language": ("lang", "locale")}


def _root(word, latin=False):
    """The part of a word that its forms share: `expired`, `expires` and `expiration` give `expir`."""
    for ending in _LATIN_ENDINGS if latin else _ENDINGS:
        if word.endswith(ending) and len(word) - len(ending) >= 4:
            if ending in {"a", "e", "o"}:
                return word[:-1] + "+"
            word = word[:-len(ending)]
            break
    else:
        if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
    return word[:-1] if len(word) > 4 and word[-1] == word[-2] and word[-1] not in "aeiouls" else word


def groups(question):
    """The words of a question that say what it is about, each with the beginnings of names that match it."""
    found, latin = {}, len(_LATIN_WORDS.findall(question)) > 1
    keywords = _CONTENT.intersection(re.findall(r"\w+", question.casefold()))
    for term in sorted(question_focus.focus_terms(question) - _NOISE | keywords):
        if not term.isascii() or len(term) < 3:
            continue
        root = _root(term, latin)
        names = {root, *_SHORT.get(root.removesuffix("+"), ()), *_SHORT.get(term, ())}
        for size in range(len(term), 2, -1):
            if english := _ENGLISH.get(term[:size]):
                # A short entry only matches a word of nearly its size: `cor` is not `corrigir`.
                if len(term) - size <= 2 * size - 4:
                    names.update(english)
                break
        found.setdefault(root, tuple(sorted(names)))
    return dict(list(found.items())[:_MOST_TERMS])


class Matcher:
    """Counts the words of a question in a text."""

    def __init__(self, question):
        self.names = groups(question)
        self.patterns = {root: re.compile(_pattern(names)) for root, names in self.names.items()}
        self.plain = {root: tuple(name.removesuffix("+").encode() for name in names) for root, names in self.names.items()}

    def __bool__(self):
        return bool(self.names)

    def count(self, contents):
        """{root: times} for the bytes of a text."""
        lowered = contents.lower()
        return {root: seen for root, pattern in self.patterns.items() if any(name in lowered for name in self.plain[root])
                if (seen := _seen(pattern, contents))}


def _pattern(names):
    """`expir` in `expireKey`, `isExpired` and `KEY_EXPIRED`. A final `+` asks for one more letter: `them+` finds `theme`."""
    forms = []
    for name in names:
        name, more = name.removesuffix("+"), "(?=[A-Za-z])" if name.endswith("+") else ""
        forms += [rf"(?<![A-Za-z]){name}{more}", name.capitalize() + more, rf"(?<![A-Z]){name.upper()}{more}"]
    return "|".join(forms).encode()


def _seen(pattern, contents):
    seen = 0
    for _ in pattern.finditer(contents):
        seen += 1
        if seen == _MOST_SEEN:
            break
    return seen


def _weights(frequency, number):
    """How rare each word is."""
    return {root: math.log((1 + number) / (0.5 + seen)) for root, seen in frequency.items() if seen}


def relevance(counts, weight, size, long):
    """How much a text is about the words: rare ones weigh more, repeated ones add less each time, long texts need more."""
    room = 0.7 + 0.3 * min(size / long, _TIMES_LONGER)
    return sum(weight[root] * seen * 2.2 / (seen + 1.2 * room) for root, seen in counts.items() if root in weight)


def named(matcher, weight, name):
    """How much a name says the words. A longer name says less about each one."""
    parts = len(_PARTS.findall(name)) or 1
    return sum(weight.get(root, 0) for root in matcher.count(name.encode("utf-8"))) * (1 + 1 / parts)


class Ranked(NamedTuple):
    files: list[tuple[str, float]]  # best first
    words: dict[str, frozenset[str]]  # {path: the roots that the file has}
    matcher: Matcher
    weight: dict[str, float]  # {root: how rare it is among the files}


def _title(file):
    """The name of a file, or of its folder when every folder has a file with this name."""
    return file.parent.name if file.stem in {"__init__", "index", "mod", "lib", "main"} and file.parent.name else file.stem


def ranked(index, known, question):
    """The files that a question is about. None when there is nothing to look for, or no time to read them."""
    matcher, tests = Matcher(question), re.search(r"(?i)\b(?:tests?|testes?|testad\w+|testar|specs?|pruebas?)\b", question) is not None
    if not matcher:
        return None
    own, deadline, used, entries = review_order._own_names(list(known)), time.monotonic() + _SECONDS, 0, {}
    group = {path: review_order._group(path, own) for path in known}
    for path in sorted(known, key=lambda path: (group[path], path)):
        if (used := used + known[path].size) > _MOST_BYTES:
            break
        entries[path] = known[path]
    counts, frequency = {}, Counter()
    try:
        for path, contents in snapshot.scan(index, entries, deadline):
            file = PurePosixPath(path)
            titled, around = matcher.count(_title(file).encode("utf-8")), matcher.count("/".join(file.parts[:-1]).encode("utf-8"))
            if (seen := matcher.count(contents)) or titled or around:
                counts[path] = seen, titled, around, len(contents)
                frequency.update(seen.keys() | titled.keys())
    except (ValueError, OSError):
        return None
    weight, scores = _weights(frequency, len(entries)), {}
    total = sum(weight.values()) or 1
    for path, (seen, titled, around, size) in counts.items():
        score = relevance(seen, weight, size, _LONG) + 1.5 * named(matcher, weight, _title(PurePosixPath(path)))
        score += 0.4 * sum(weight.get(root, 0) for root in around)
        covered = sum(weight.get(root, 0) for root in seen.keys() | titled.keys()) / total
        scores[path] = score * covered ** 0.25 * (1 if tests else (1, 0.6, 0.35, 0.35)[group[path]])
    return Ranked(sorted(((path, score) for path, score in scores.items() if score > 0), key=lambda item: (-item[1], item[0])),
                  {path: frozenset(seen.keys() | titled.keys()) for path, (seen, titled, _, _) in counts.items()}, matcher, weight)
