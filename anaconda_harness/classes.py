"""Look up failure classes (CWE, CAPEC and VRT), resolve lenses and report coverage using the bundled
catalog only."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path
import re
import unicodedata

from . import lenses

CATALOG = Path(__file__).with_name("catalog-v1.json").resolve()
SCHEMAS = ("cwe", "capec", "vrt")
BUCKETS_WITH_LENS = ("estatico", "config")
HUMAN_BUCKETS = ("dinamico", "nao_aplicavel")
_NUMBERED = re.compile(r"(CWE|CAPEC)-?([1-9][0-9]{0,5})", re.IGNORECASE)
_VRT = re.compile(r"[a-z0-9_]+(?:\.[a-z0-9_]+)*")


# What people call the most common classes, in Portuguese and English, without accents or hyphens.
_NAMES = {name: target for target, names in {
    "CWE-22": ("path traversal", "directory traversal", "traversal", "travessia de diretorio", "travessia de caminho"),
    "CWE-78": ("command injection", "shell injection", "injecao de comando", "injecao de comandos", "rce"),
    "CWE-89": ("sql", "sqli", "sql injection", "injecao sql", "injecao de sql"),
    "CWE-90": ("ldap", "ldap injection"),
    "CWE-117": ("log injection", "injecao de log"),
    "CWE-307": ("brute force", "forca bruta"),
    "CWE-347": ("jwt",),
    "CWE-352": ("csrf", "xsrf"),
    "CWE-367": ("toctou",),
    "CWE-384": ("session fixation", "fixacao de sessao"),
    "CWE-416": ("use after free", "uaf"),
    "CWE-434": ("upload", "file upload", "envio de arquivo", "envio de arquivos"),
    "CWE-502": ("deserialization", "insecure deserialization", "desserializacao insegura", "pickle"),
    "CWE-601": ("open redirect", "redirect", "redirecionamento", "redirecionamento aberto"),
    "CWE-611": ("xxe", "xml external entity"),
    "CWE-639": ("idor", "bola"),
    "CWE-798": ("hardcoded credentials", "hardcoded password", "senha fixa", "credencial fixa", "senha no codigo"),
    "CWE-915": ("mass assignment", "atribuicao em massa"),
    "CWE-918": ("ssrf", "server side request forgery"),
    "CWE-942": ("cors",),
    "CWE-943": ("nosql", "nosql injection", "injecao nosql"),
    "CWE-1021": ("clickjacking",),
    "CWE-1321": ("prototype pollution", "poluicao de prototipo"),
    "CWE-1333": ("redos",),
    "CWE-1336": ("ssti", "template injection", "injecao de template"),
    "authn_sessao": ("authentication", "autenticacao", "session", "sessao"),
    "authz": ("authorization", "autorizacao", "access control", "controle de acesso", "permissao", "permissoes"),
    "concorrencia": ("race", "race condition", "race conditions", "concurrency", "condicao de corrida", "corrida"),
    "cripto": ("crypto", "cryptography", "criptografia"),
    "injecao": ("injection",),
    "memoria": ("memory", "buffer overflow", "estouro de buffer"),
    "recursos_dos": ("dos", "denial of service", "negacao de servico"),
    "segredos": ("secret", "secrets", "segredo", "senha", "senhas", "password", "passwords", "credenciais", "credentials"),
    "xss": ("cross site scripting",),
}.items() for name in names}


@dataclass(frozen=True)
class Resolution:
    target: str
    lens: lenses.Lens | None
    entry: dict | None
    family: str | None

    @property
    def human(self) -> bool:
        return self.entry is not None and self.entry["bucket"] in HUMAN_BUCKETS


@lru_cache(maxsize=1)
def _entries() -> dict[str, dict]:
    return {e["id"]: e for e in json.loads(CATALOG.read_text(encoding="utf-8"))["entradas"]}


def _families() -> set[str]:
    return {e["familia"] for e in _entries().values() if e["familia"]}


def normalize(class_name: str, schema: str | None = None) -> tuple[str, str]:
    """Return (scheme, catalog id) for 'CWE-89', '89' with scheme 'cwe', 'capec-66' or a dotted VRT id."""
    if not isinstance(class_name, str) or not class_name.strip() or len(class_name) > 256:
        raise ValueError("Informe uma classe CWE-n, CAPEC-n ou um identificador VRT.")
    if schema is not None and schema not in SCHEMAS:
        raise ValueError("Esquema de classe deve ser cwe, capec ou vrt.")
    text = class_name.strip()
    if schema in ("cwe", "capec") and text.isascii() and text.isdecimal():
        text = f"{schema}-{text}"
    numbered = _NUMBERED.fullmatch(text)
    if numbered:
        parsed, ident = numbered.group(1).lower(), f"{numbered.group(1).upper()}-{int(numbered.group(2))}"
    elif _VRT.fullmatch(text.lower()):
        parsed, ident = "vrt", text.lower()
    else:
        raise ValueError(f"Classe fora do catálogo: {text[:80]}")
    entry = _entries().get(ident)
    if entry is None or entry["fonte"] != parsed or (schema is not None and schema != parsed):
        raise ValueError(f"Classe fora do catálogo: {ident[:80]}")
    return parsed, ident


def entry_lens(entry: dict) -> lenses.Lens | None:
    """A CWE listed by a lens uses it; otherwise only static/config entries of a lens family do."""
    if entry["fonte"] == "cwe":
        try:
            return lenses.lens(entry["id"])
        except KeyError:
            pass
    if entry["bucket"] in BUCKETS_WITH_LENS and entry["familia"]:
        try:
            return lenses.lens(entry["familia"])
        except KeyError:
            return None
    return None


def _plain(name: str) -> str:
    """The name as `_NAMES` writes it: `Injeção-de_SQL` is `injecao de sql`."""
    letters = "".join(c for c in unicodedata.normalize("NFKD", name) if not unicodedata.combining(c))
    return " ".join(re.sub(r"[-_\s]+", " ", letters.casefold()).split())


def written(target: str) -> str:
    """The catalog id or the family for what the person wrote: `sql injection`, `Injeção`, `cwe 89` or `89`."""
    text = target.strip() if isinstance(target, str) else ""
    if not text or len(text) > 256 or text.casefold() in _families():
        return text
    plain = _plain(text)
    if number := re.fullmatch(r"(?:(cwe|capec) ?)?([1-9][0-9]{0,5})", plain):
        return f"{(number[1] or 'cwe').upper()}-{number[2]}"
    return _NAMES.get(plain) or (plain if plain in _families() else text)


def resolver(target: str) -> Resolution:
    """Resolve a lens id, a family, a catalog class or a common name of one to its lens, when one exists."""
    text = written(target)
    if text.casefold() in _families():
        family = text.casefold()
        try:
            return Resolution(family, lenses.lens(family), None, family)
        except KeyError:
            return Resolution(family, None, None, family)
    _, ident = normalize(text)
    entry = _entries()[ident]
    return Resolution(ident, entry_lens(entry), entry, entry["familia"] or None)


def coverage() -> list[dict]:
    """Per family: static/config catalog entries that resolve to a lens versus their total."""
    lines = {}
    for entry in _entries().values():
        if not entry["familia"] or entry["bucket"] not in BUCKETS_WITH_LENS:
            continue
        line = lines.setdefault(entry["familia"], {"familia": entry["familia"], "total": 0, "com_lente": 0})
        line["total"] += 1
        line["com_lente"] += entry_lens(entry) is not None
    ids = {l.id for l in lenses.load()}
    return [{**line, "lente": line["familia"] if line["familia"] in ids else None}
            for _, line in sorted(lines.items())]
