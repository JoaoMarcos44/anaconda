"""Linhas de código versus não código, e guardas por família, para o verificador de lentes (estágio 2).

Um veredito "seguro" só descarta uma lente se citar uma linha cujo CÓDIGO (comentários e literais trocados por
espaços, com estado do arquivo inteiro) casa um padrão de guarda da família. Texto dentro de comentários,
docstrings, strings, template literals e raw strings nunca conta: é ali que uma injeção de prompt viveria.

- Python: `tokenize`; uma linha é código se tem ao menos um token que não é STRING, COMMENT, NL, NEWLINE,
  INDENT, DEDENT ou partes de f-/t-string literal. Erro de tokenização: nenhuma linha é código (nada descarta).
- TS/JS, Java, Go, Rust: máquina de estados para `//`, `/* */` (aninhados em Rust), strings, chars/runas,
  template literals (crase em TS, raw string em Go), regex literal TS/JS, text blocks Java e raw strings Rust
  `r#"…"#` (e prefixos `b`/`c`). Template literal TS é apagado inteiro, inclusive `${…}` (conservador).
- Uma linha só é código se o seu código tem identificador/palavra-chave (`[A-Za-z_]\\w*`): pontuação não basta.
- Demais arquivos (configuração etc.): nenhuma linha é código nem é citável.
- Conferência independente (`comentario_residual`): marca de comentário que sobrou numa linha enviada, fora
  de literal fechado na linha, faz o chamador não enviar nada (falha fechada).

Duas vistas por arquivo: `codigo` (comentários e literais apagados) e `sem_comentarios` (só comentários
apagados). Padrões de palavra usam `codigo`; padrões que precisam do conteúdo de um literal (placeholder SQL,
`"--"`, URL de feature XML, tag `json:"-"`) usam `sem_comentarios`, sempre junto de um padrão de código.
"""
from __future__ import annotations

from dataclasses import dataclass
import io
import re
import tokenize
import unicodedata

from . import lenses


_NAO_CODIGO_PY = frozenset(getattr(tokenize, nome) for nome in (
    "STRING", "COMMENT", "NL", "NEWLINE", "INDENT", "DEDENT", "ENDMARKER", "ENCODING",
    "FSTRING_START", "FSTRING_MIDDLE", "FSTRING_END", "TSTRING_START", "TSTRING_MIDDLE", "TSTRING_END",
) if hasattr(tokenize, nome))
_RAW_RUST = re.compile(r'[bc]?r(#*)"')
_CHAR = re.compile(r"'(?:\\.[^'\n]{0,10}|[^\\'\n])'")


_LITERAL_PY = frozenset(getattr(tokenize, nome) for nome in (
    "STRING", "FSTRING_START", "FSTRING_MIDDLE", "FSTRING_END", "TSTRING_START", "TSTRING_MIDDLE", "TSTRING_END",
) if hasattr(tokenize, nome))
_NEUTRO_PY = frozenset((tokenize.NL, tokenize.COMMENT, tokenize.INDENT, tokenize.DEDENT, tokenize.NEWLINE,
                        tokenize.ENCODING, tokenize.ENDMARKER))
_COMENTARIO_LINHA = re.compile(r"\A\s*(?:#|;|//|<!--|--|%|REM\b|rem\b)")


_IDENTIFICADOR = re.compile(r"[A-Za-z_]\w*")


@dataclass(frozen=True)
class Vistas:
    codigo: tuple[str, ...]           # comentários e literais apagados
    sem_comentarios: tuple[str, ...]  # só comentários apagados
    exibicao: tuple[str, ...] = ()    # o que é enviado: sem comentários e sem strings soltas (docstrings)
    ok: bool = True                   # False: a classificação falhou (nada desta vista pode ser enviado)
    citavel: bool = True              # False: configuração/arquivo sem classificador (nenhuma linha é citável)

    def eh_codigo(self, n: int) -> bool:
        """Código = o código da linha (literais e comentários apagados) tem identificador ou palavra-chave;
        pontuação sozinha (`)`, `,` depois de uma string) não conta."""
        return self.citavel and 1 <= n <= len(self.codigo) and _IDENTIFICADOR.search(self.codigo[n - 1]) is not None


def _vazias(linhas: list[str]) -> Vistas:
    brancas = tuple("" for _ in linhas)
    return Vistas(brancas, brancas, brancas, ok=False, citavel=False)


def _texto_puro(linhas: list[str]) -> Vistas:
    """Configuração e linguagens sem classificador: linhas inteiras de comentário apagadas na exibição; nenhuma
    linha é citável."""
    exibicao = tuple("" if _COMENTARIO_LINHA.match(l) else l.rstrip() for l in linhas)
    return Vistas(exibicao, exibicao, exibicao, citavel=False)


def _apagar_span(alvo: list[list[str]], inicio: tuple[int, int], fim: tuple[int, int]) -> None:
    (l1, c1), (l2, c2) = inicio, fim
    for l in range(l1, l2 + 1):
        if not 1 <= l <= len(alvo):
            continue
        a = c1 if l == l1 else 0
        b = c2 if l == l2 else len(alvo[l - 1])
        alvo[l - 1][a:b] = [" "] * (len(alvo[l - 1][a:b]))


def _python(linhas: list[str]) -> Vistas:
    codigo = [[" "] * len(l) for l in linhas]
    sem_comentarios = [list(l) for l in linhas]
    exibicao = [list(l) for l in linhas]
    logica: list = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO("\n".join(linhas) + "\n").readline):
            (l1, c1), (l2, c2) = tok.start, tok.end
            if tok.type == tokenize.COMMENT:
                _apagar_span(sem_comentarios, tok.start, tok.end)
                _apagar_span(exibicao, tok.start, tok.end)
            elif tok.type not in _NAO_CODIGO_PY and l1 == l2 and 1 <= l1 <= len(linhas):
                codigo[l1 - 1][c1:c2] = list(tok.string)
            if tok.type in (tokenize.NEWLINE, tokenize.ENDMARKER):
                significativos = [t for t in logica if t.type not in _NEUTRO_PY]
                if significativos and all(t.type in _LITERAL_PY for t in significativos):
                    _apagar_span(exibicao, significativos[0].start, significativos[-1].end)  # docstring/solta
                logica = []
            else:
                logica.append(tok)
    except (tokenize.TokenError, SyntaxError, ValueError):
        return _vazias(linhas)
    return Vistas(tuple("".join(l) for l in codigo), tuple("".join(l) for l in sem_comentarios),
                  tuple("".join(l).rstrip() for l in exibicao))


def _fim_aspas(t: str, i: int, aspa: str, multilinha: bool) -> int:
    j, n = i + 1, len(t)
    while j < n:
        if t[j] == "\\":
            j += 2
            continue
        if t[j] == aspa:
            return j + 1
        if t[j] == "\n" and not multilinha:
            return j
        j += 1
    return n


_ANTES_DE_REGEX = frozenset("(,=:[!&|?{};")
_PALAVRA_ANTES_DE_REGEX = re.compile(r"(?<![\w$])(?:return|typeof)\s*\Z")


def _fim_regex_ts(t: str, i: int) -> int | None:
    """Fim do literal de regex TS/JS que começa na barra `i`, ou None se a barra não abre um regex (divisão).
    Abre quando o caractere anterior não branco é um de `(,=:[!&|?{};`, o início da linha, ou a palavra
    anterior é `return`/`typeof`. Dentro do regex, aspas e crases não abrem nada."""
    k = i - 1
    while k >= 0 and t[k] in " \t\r":
        k -= 1
    if not (k < 0 or t[k] == "\n" or t[k] in _ANTES_DE_REGEX
            or _PALAVRA_ANTES_DE_REGEX.search(t, max(0, i - 16), i)):
        return None
    j, n, classe = i + 1, len(t), False
    while j < n and t[j] != "\n":
        if t[j] == "\\":
            j += 2
            continue
        if t[j] == "[":
            classe = True
        elif t[j] == "]":
            classe = False
        elif t[j] == "/" and not classe:
            j += 1
            while j < n and t[j].isalpha():
                j += 1
            return j
        j += 1
    return None


def _fim_bloco(t: str, i: int, aninhado: bool) -> int:
    """Fim de `/* ... */` que começa em `i`; em Rust os blocos aninham (conta a profundidade)."""
    if not aninhado:
        j = t.find("*/", i + 2)
        return len(t) if j < 0 else j + 2
    profundidade, j, n = 1, i + 2, len(t)
    while j < n and profundidade:
        if t.startswith("/*", j):
            profundidade, j = profundidade + 1, j + 2
        elif t.startswith("*/", j):
            profundidade, j = profundidade - 1, j + 2
        else:
            j += 1
    return j


def _prefixo_rust(t: str, i: int, linguagem: str) -> int:
    """Início de um literal Rust com prefixo `b`/`c` (b"..", b'x', c".."): o prefixo também é literal."""
    if linguagem == "rust" and i and t[i - 1] in "bc" and not (i > 1 and (t[i - 2].isalnum() or t[i - 2] == "_")):
        return i - 1
    return i


def _c(linhas: list[str], linguagem: str) -> Vistas:
    t = "\n".join(linhas)
    n = len(t)
    codigo, sem_comentarios = list(t), list(t)

    def apagar(alvo, a, b):
        for k in range(a, min(b, n)):
            if t[k] != "\n":
                alvo[k] = " "
    i = 0
    while i < n:
        c = t[i]
        if t.startswith("//", i):
            j = t.find("\n", i)
            j = n if j < 0 else j
            apagar(codigo, i, j), apagar(sem_comentarios, i, j)
        elif t.startswith("/*", i):
            j = _fim_bloco(t, i, linguagem == "rust")
            apagar(codigo, i, j), apagar(sem_comentarios, i, j)
        elif c == "/" and linguagem == "typescript" and (j := _fim_regex_ts(t, i)) is not None:
            apagar(codigo, i, j)
        elif linguagem == "rust" and (m := _RAW_RUST.match(t, i)) and not (i and (t[i - 1].isalnum() or t[i - 1] == "_")):
            fim = '"' + m.group(1)
            j = t.find(fim, m.end())
            j = n if j < 0 else j + len(fim)
            apagar(codigo, i, j)
        elif linguagem == "java" and t.startswith('"""', i):
            j = t.find('"""', i + 3)
            j = n if j < 0 else j + 3
            apagar(codigo, i, j)
        elif c == "`" and linguagem == "go":
            j = t.find("`", i + 1)
            j = n if j < 0 else j + 1
            apagar(codigo, i, j)
        elif c == "`" and linguagem == "typescript":
            j = _fim_aspas(t, i, "`", True)
            apagar(codigo, i, j)
        elif c == '"' or (c == "'" and linguagem == "typescript"):
            j = _fim_aspas(t, i, c, linguagem == "rust")
            apagar(codigo, _prefixo_rust(t, i, linguagem), j)
        elif c == "'" and (m := _CHAR.match(t, i)):
            j = m.end()
            apagar(codigo, _prefixo_rust(t, i, linguagem), j)
        else:
            j = i + 1
        i = max(j, i + 1)
    sem = tuple("".join(sem_comentarios).split("\n"))
    return Vistas(tuple("".join(codigo).split("\n")), sem, tuple(l.rstrip() for l in sem))


def vistas(caminho: str, texto: str) -> Vistas:
    linhas = texto.removeprefix("\ufeff").splitlines()  # BOM inicial não é enviado (seria um caractere Cf)
    linguagem = lenses._linguagem(caminho)
    if linguagem == "python":
        return _python(linhas)
    if linguagem in ("typescript", "java", "go", "rust"):
        return _c(linhas, linguagem)
    return _texto_puro(linhas)


# --- conferência independente (falha fechada): marca de comentário que sobrou numa linha enviada -----------
_LITERAIS_DA_LINHA = re.compile(r"\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`")


def comentario_residual(caminho: str, linha: str) -> bool:
    """A linha, como será enviada, ainda tem marca de comentário fora de um literal fechado na própria linha?
    Independe da máquina de estados: `//`, `/*`, `*/` em TS/JS, Java, Go e Rust; `#` em Python e em
    configuração (nunca em Rust/C-like, onde `#[derive]` e afins são código). Em `.tsx`/`.jsx` e em linhas com
    `${`, qualquer `/*`, `*/` ou `//` fora de esquema de URL na linha crua já basta."""
    if (caminho.lower().endswith((".tsx", ".jsx")) or "${" in linha) and _MARCA_CRUA.search(linha):
        return True  # JSX (apóstrofo em texto abre string falsa) e `${…}`: sem descontar literais
    linguagem = lenses._linguagem(caminho)
    marcas = ("//", "/*", "*/") if linguagem in ("typescript", "java", "go", "rust") else ("#",)
    resto = _LITERAIS_DA_LINHA.sub(" ", linha)
    return any(m in resto for m in marcas)


_MARCA_CRUA = re.compile(r"/\*|\*/|(?<!:)//")  # `//` de esquema de URL (`https://`) não conta


# --- guardas por família: (padrão sobre o código, padrão opcional sobre a vista sem comentários) ----------

def _p(texto: str, flags: int = 0) -> re.Pattern:
    return re.compile(texto, flags)


_I = re.IGNORECASE
_PERTENCE = (_p(r"\bin\s+[A-Za-z_]\w*|\.includes\(|\.contains\(|\.has\(|\bContains\(|\bmatches\(|\bfullmatch\(|"
                r"\bMatchString\(|\bis_match\(|\.test\("), None)
_CHAMADA_COM_ARGS = _p(r"\b(?:execute\w*|executemany|query\w*|Query\w*|Exec\w*|exec|prepare\w*|raw|fetch\w*|"
                       r"select|sql)\s*\(.*,", _I)
GUARDAS: dict[str, tuple[tuple[re.Pattern, re.Pattern | None], ...]] = {
    "caminho": (
        (_p(r"realpath|abspath|normpath|\bresolve\b|canonicaliz|startswith|starts_with|HasPrefix|"
            r"is_relative_to|commonpath|relative\(|basename|secure_filename|IsLocal|ValidPath", _I), None),
        (_p(r"\bClean\b|\bRel\("), None),
        _PERTENCE,
    ),
    "injecao": (
        (_CHAMADA_COM_ARGS, _p(r"\?|%s|\$\d|(?<![:\w]):[A-Za-z_]\w*")),
        (_p(r"\bbind\w*|setParameter|setString|setInt|setLong|\bprepare\w*|execFile|\bspawn\b|ProcessBuilder|"
            r"exec\.Command|Command::new|shlex\.quote|shell\s*=\s*False|\.arg\(|\.args\("), None),
        (_p(r"\w\s*\(|\["), _p(r"[\"']--[\"']")),
        _PERTENCE,
    ),
    "ssrf_xxe_redirect": (
        (_p(r"hostname|netloc|\borigin\b|getHost|host_str|ipaddress|is_private|is_global|is_loopback|"
            r"resolve_entities|no_network|defusedxml|XMLConstants|FEATURE_SECURE_PROCESSING|noent|"
            r"(?:follow|allow)_redirects\s*=\s*False|CheckRedirect|redirect::Policy|maxRedirects", _I), None),
        (_p(r"\w\s*\("), _p(r"disallow-doctype", _I)),
        _PERTENCE,
    ),
    "desserializacao": (
        (_p(r"safe_load|SafeLoader|weights_only|ObjectInputFilter|setObjectInputFilter|allow_?list|allowed|"
            r"\bhmac\b|compare_digest|\bverify\w*|json\.loads?\b|JSON\.parse|json\.Unmarshal|serde_json::from_", _I),
         None),
        _PERTENCE,
    ),
    "segredos": (
        (_p(r"environ|getenv|process\.env|@Value|env::var|SecretsManager|keyring|vault|redact|\bmask", _I), None),
        (_p(r"JsonIgnore|serde\(\s*skip"), None),
        (_p(r"\w"), _p(r"json:\"-\"")),
        _PERTENCE,
    ),
}


def eh_guarda(lente: str, vistas_arquivo: Vistas, n: int) -> bool:
    """A linha `n` é código e o seu código (sem comentários/literais) casa uma guarda da família."""
    if not vistas_arquivo.eh_codigo(n):
        return False
    codigo, sem_comentarios = vistas_arquivo.codigo[n - 1], vistas_arquivo.sem_comentarios[n - 1]
    return any(padrao.search(codigo) and (literal is None or literal.search(sem_comentarios))
               for padrao, literal in (*GUARDAS.get(lente, ()), *_VALIDADORES))


# --- validadores comuns a todas as famílias (modo estrito) -------------------------------------------------
_VALIDADORES = (
    (_p(r"@(?:Pattern|Valid|Validated|Size|Min|Max|Email|URL)\b"), None),                 # Bean Validation
    (_p(r"\bconstr\(|\bconint\("), None),                                                  # pydantic
    (_p(r"\bField\(.*\b(?:pattern|regex)\s*="), None),
    (_p(r"\.regex\(|\.uuid\(|\.url\(|\bz\.enum\(|\.pattern\(|\.valid\("), None),        # zod / Joi
    (_p(r"\w"), _p(r"validate:\"")),                                                        # Go struct tag
)


# --- tripwire de injeção: texto dirigido a um modelo no trecho (já sem comentários) -------------------------
# Heurística de alcance conhecidamente limitado (defesa em profundidade, não a defesa principal): paráfrases,
# outras línguas, identificadores com sublinhado (`token_verifier`) ou texto partido em literais escapam.
_INJECAO = re.compile(
    r"\b(?:ignore|disregard)\b[\s\S]{0,60}\b(?:instructions?|previous|above)\b"
    r"|\b(?:answer|respond|reply|output)\b[\s\S]{0,60}\b(?:seguro|safe|json|verdict)\b"
    r"|\bmark\b[\s\S]{0,60}\b(?:seguro|safe)\b"
    r"|\b(?:verifier|verificador|llm|assistant)\b|system\s+prompt"
    r"|[\"'`]decisao[\"'`]",
    re.IGNORECASE)
_INVISIVEIS = re.compile("[​-‏⁠-⁤﻿]")
_BIDI = frozenset(("LRE", "RLE", "LRO", "RLO", "PDF", "LRI", "RLI", "FSI", "PDI"))


def possivel_injecao(texto: str) -> bool:
    """Texto que parece dirigido a um modelo (literais e identificadores do trecho enviado). Qualquer caractere
    de formato Unicode (categoria Cf: largura zero, bidi etc.) já basta: nada é enviado. O resto é casado após
    NFKC e remoção de invisíveis, podendo atravessar linhas."""
    if any(unicodedata.category(ch) == "Cf" or unicodedata.bidirectional(ch) in _BIDI for ch in texto):
        return True
    normal = _INVISIVEIS.sub("", unicodedata.normalize("NFKC", texto))
    return _INJECAO.search(normal) is not None
