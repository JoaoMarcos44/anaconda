"""Classes de falha (CWE, CAPEC, VRT): consulta ao catálogo, resolução da lente e cobertura.

Somente leitura do catalog-v1.json empacotado; nada aqui lê o repositório nem usa a rede.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path
import re

from . import lenses

CATALOGO = Path(__file__).with_name("catalog-v1.json").resolve()
ESQUEMAS = ("cwe", "capec", "vrt")
BUCKETS_COM_LENTE = ("estatico", "config")
BUCKETS_HUMANOS = ("dinamico", "nao_aplicavel")
_NUMERADA = re.compile(r"(CWE|CAPEC)-?([1-9][0-9]{0,5})", re.IGNORECASE)
_VRT = re.compile(r"[a-z0-9_]+(?:\.[a-z0-9_]+)*")


@dataclass(frozen=True)
class Resolucao:
    alvo: str
    lente: lenses.Lente | None
    entrada: dict | None
    familia: str | None

    @property
    def humana(self) -> bool:
        return self.entrada is not None and self.entrada["bucket"] in BUCKETS_HUMANOS


@lru_cache(maxsize=1)
def _entradas() -> dict[str, dict]:
    return {e["id"]: e for e in json.loads(CATALOGO.read_text(encoding="utf-8"))["entradas"]}


def _familias() -> set[str]:
    return {e["familia"] for e in _entradas().values() if e["familia"]}


def normalizar(classe: str, esquema: str | None = None) -> tuple[str, str]:
    """Return (scheme, catalog id) for 'CWE-89', '89' with scheme 'cwe', 'capec-66' or a dotted VRT id."""
    if not isinstance(classe, str) or not classe.strip() or len(classe) > 256:
        raise ValueError("Informe uma classe CWE-n, CAPEC-n ou um identificador VRT.")
    if esquema is not None and esquema not in ESQUEMAS:
        raise ValueError("Esquema de classe deve ser cwe, capec ou vrt.")
    texto = classe.strip()
    if esquema in ("cwe", "capec") and texto.isascii() and texto.isdecimal():
        texto = f"{esquema}-{texto}"
    numerada = _NUMERADA.fullmatch(texto)
    if numerada:
        lido, ident = numerada.group(1).lower(), f"{numerada.group(1).upper()}-{int(numerada.group(2))}"
    elif _VRT.fullmatch(texto.lower()):
        lido, ident = "vrt", texto.lower()
    else:
        raise ValueError(f"Classe fora do catálogo: {texto[:80]}")
    entrada = _entradas().get(ident)
    if entrada is None or entrada["fonte"] != lido or (esquema is not None and esquema != lido):
        raise ValueError(f"Classe fora do catálogo: {ident[:80]}")
    return lido, ident


def lente_da_entrada(entrada: dict) -> lenses.Lente | None:
    """A CWE listed by a lens uses it; otherwise only static/config entries of a lens family do."""
    if entrada["fonte"] == "cwe":
        try:
            return lenses.lente(entrada["id"])
        except KeyError:
            pass
    if entrada["bucket"] in BUCKETS_COM_LENTE and entrada["familia"]:
        try:
            return lenses.lente(entrada["familia"])
        except KeyError:
            return None
    return None


def resolver(alvo: str) -> Resolucao:
    """Resolve a lens id/family name or a catalog class to its lens, when one exists."""
    texto = alvo.strip() if isinstance(alvo, str) else ""
    if texto.casefold() in _familias():
        familia = texto.casefold()
        try:
            return Resolucao(familia, lenses.lente(familia), None, familia)
        except KeyError:
            return Resolucao(familia, None, None, familia)
    _, ident = normalizar(texto)
    entrada = _entradas()[ident]
    return Resolucao(ident, lente_da_entrada(entrada), entrada, entrada["familia"] or None)


def cobertura() -> list[dict]:
    """Per family: static/config catalog entries that resolve to a lens versus their total."""
    linhas = {}
    for entrada in _entradas().values():
        if not entrada["familia"] or entrada["bucket"] not in BUCKETS_COM_LENTE:
            continue
        linha = linhas.setdefault(entrada["familia"], {"familia": entrada["familia"], "total": 0, "com_lente": 0})
        linha["total"] += 1
        linha["com_lente"] += lente_da_entrada(entrada) is not None
    ids = {l.id for l in lenses.carregar()}
    return [{**linha, "lente": linha["familia"] if linha["familia"] in ids else None}
            for _, linha in sorted(linhas.items())]
