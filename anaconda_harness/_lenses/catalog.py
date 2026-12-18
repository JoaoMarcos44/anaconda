"""Catalog validation and case-independent lens descriptions."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import PurePosixPath

MAX_SUMMARY = 160
LANGUAGES = {
    ".py": "python", ".pyi": "python", ".java": "java", ".rs": "rust", ".go": "go",
    **dict.fromkeys((".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs"), "typescript"),
}
CODE = frozenset(LANGUAGES.values())
CONFIG = "config"
CONFIG_SUFFIXES = frozenset((".env", ".properties", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf"))
SCOPES = ("funcao", "arquivo", "linha", "vizinhanca")
LINKS = ("todos", "nenhum")
VARIABLE_MARKER = "@v@"
ROLES = ("source", "sink", "guard", "impact", "preconditions")
_KEYS = {"id", "titulo", "resumo", "prioridade", "cwes", "checklist", "controles", "hipoteses_humanas", "sinais"}
_FORBIDDEN = re.compile(
    r"https?://|\b(?:curl|wget|powershell|bash|subprocess|execute|executar|execute-o|rode|rodar|run|"
    r"envie|enviar|dispare|disparar|conecte|payload|exploit)\b", re.IGNORECASE)
_ID = re.compile(r"[a-z][a-z_]{1,39}")


@dataclass(frozen=True)
class Item:
    role: str
    text: str


@dataclass(frozen=True)
class Neutralizer:
    """A sink hit matching `sink` is neutralized when every `controles` template matches in `escopo`,
    `veta` does not, and (with `apaga`) no sink pattern survives once the controlled text is removed.

    With `vincular`, `@v@` is bound to the sink's data: the assigned variable of the sink line, or every
    identifier argument left after `limpa` must pass ("todos"; one level of aliasing inside the function is
    followed), or no identifier may remain in the sink's first argument once `limpa` is removed ("nenhum").
    """
    sink: re.Pattern
    controls: tuple[str, ...] = ()
    vetoes: str | None = None
    scope: str = "funcao"
    deletes: re.Pattern | None = None
    link: str | None = None
    clear: re.Pattern | None = None


@dataclass(frozen=True)
class Lens:
    id: str
    title: str
    summary: str
    priority: int
    cwes: tuple[int, ...]
    checklist: tuple[Item, ...]
    controls: tuple[str, ...]
    human_hypotheses: tuple[str, ...]
    sources: tuple[tuple[str, tuple[re.Pattern, ...]], ...]
    sinks: tuple[tuple[str, tuple[re.Pattern, ...]], ...]
    compounds: tuple[tuple[str, tuple[tuple[re.Pattern, re.Pattern], ...]], ...] = ()
    neutralizers: tuple[tuple[str, tuple[Neutralizer, ...]], ...] = ()


@dataclass(frozen=True)
class Signal:
    path: str
    line: int
    role: str


@dataclass(frozen=True)
class Selection:
    lenses: tuple[Lens, ...]
    signals_by_lens: dict[str, tuple[Signal, ...]]
    omitted: tuple[str, ...]
    index: bool = False
    exhausted: bool = False  # the scan budget ran out: every lens was selected (fail open), not a real selection


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError("lenses.json inválido: " + message)


def _texts(value, field: str) -> tuple[str, ...]:
    _require(isinstance(value, list) and value and all(isinstance(t, str) and t.strip() for t in value),
            f"{field} deve ser lista não vazia de textos")
    for text in value:
        _require(not _FORBIDDEN.search(text), f"{field} contém instrução de execução ou rede")
    return tuple(value)


def _patterns(value, field: str, empty_ok: bool) -> tuple[re.Pattern, ...]:
    _require(isinstance(value, list) and (empty_ok or value) and all(isinstance(p, str) and p for p in value),
            f"{field} deve ser lista de regex")
    try:
        return tuple(re.compile(p) for p in value)
    except re.error:
        raise ValueError(f"lenses.json inválido: regex inválida em {field}") from None


def _compounds(value, field: str) -> tuple[tuple[re.Pattern, re.Pattern], ...]:
    _require(isinstance(value, list) and all(isinstance(c, dict) and set(c) == {"sink", "exige"} for c in value),
            f"{field} deve ser lista de {{sink, exige}}")
    return tuple((_patterns([c["sink"]], field, False)[0], _patterns([c["exige"]], field, False)[0]) for c in value)


def _model(text, field: str, variable: bool) -> str:
    _require(isinstance(text, str) and text, f"{field} deve ser regex")
    _require(variable or VARIABLE_MARKER not in text, f"{field}: {VARIABLE_MARKER} exige grupo (?P<v>...) no sink")
    _patterns([text.replace(VARIABLE_MARKER, "x")], field, False)
    return text


def _neutralizers(value, field: str) -> tuple[Neutralizer, ...]:
    _require(isinstance(value, list) and all(
        isinstance(n, dict) and "sink" in n
        and set(n) <= {"sink", "controle", "veta", "escopo", "apaga", "vincular", "limpa"}
        for n in value), f"{field} deve ser lista de {{sink, controle?, veta?, escopo?, apaga?, vincular?, limpa?}}")
    output = []
    for n in value:
        sink = _patterns([n["sink"]], field, False)[0]
        link = n.get("vincular")
        _require(link is None or link in LINKS, f"{field}.vincular deve ser um de {LINKS}")
        _require(not (link and "v" in sink.groupindex), f"{field}: vincular e (?P<v>...) são exclusivos")
        variable = "v" in sink.groupindex or link == "todos"
        controls = n.get("controle", [])
        _require(isinstance(controls, list), f"{field}.controle deve ser lista")
        _require(n.get("escopo", "funcao") in SCOPES, f"{field}.escopo deve ser um de {SCOPES}")
        output.append(Neutralizer(
            sink, tuple(_model(c, field, variable) for c in controls),
            _model(n["veta"], field, variable) if "veta" in n else None, n.get("escopo", "funcao"),
            _patterns([n["apaga"]], field, False)[0] if "apaga" in n else None, link,
            _patterns([n["limpa"]], field, False)[0] if "limpa" in n else None))
    return tuple(output)


def _signals(value, ident: str) -> tuple[tuple, tuple, tuple, tuple]:
    _require(isinstance(value, dict) and CODE <= set(value) <= CODE | {CONFIG}, f"{ident}: sinais por linguagem")
    sources, sinks, compounds, neutral = {}, {}, {}, {}
    for language, group in sorted(value.items()):
        if language == CONFIG:
            _require(isinstance(group, dict) and set(group) == {"sinks"}, f"{ident}.{language}: só sinks")
            sinks[language] = _patterns(group["sinks"], f"{ident}.{language}.sinks", False)
            continue
        _require(isinstance(group, dict) and {"fontes", "sinks"} <= set(group)
                <= {"fontes", "sinks", "compostos", "neutralizadores"}, f"{ident}.{language}: chaves")
        sources[language] = _patterns(group["fontes"], f"{ident}.{language}.fontes", True)
        sinks[language] = _patterns(group["sinks"], f"{ident}.{language}.sinks", False)
        compounds[language] = _compounds(group.get("compostos", []), f"{ident}.{language}.compostos")
        neutral[language] = _neutralizers(group.get("neutralizadores", []),
                                              f"{ident}.{language}.neutralizadores")
    return tuple(sources.items()), tuple(sinks.items()), tuple(compounds.items()), tuple(neutral.items())


def _checklist(value, ident: str) -> tuple[Item, ...]:
    _require(isinstance(value, list) and all(isinstance(i, dict) and set(i) == {"papel", "texto"} for i in value),
            f"{ident}: checklist")
    _require([i["papel"] for i in value] == list(ROLES), f"{ident}: checklist deve seguir {ROLES}")
    texts = _texts([i["texto"] for i in value], f"{ident}.checklist")
    return tuple(Item(i["papel"], t) for i, t in zip(value, texts))


def _lens(data) -> Lens:
    _require(isinstance(data, dict) and set(data) == _KEYS, "chaves da lente")
    ident = data["id"]
    _require(isinstance(ident, str) and _ID.fullmatch(ident) is not None, "id")
    _require(type(data["prioridade"]) is int and data["prioridade"] > 0, f"{ident}: prioridade")
    cwes = data["cwes"]
    _require(isinstance(cwes, list) and cwes and all(type(c) is int and c > 0 for c in cwes)
            and len(set(cwes)) == len(cwes), f"{ident}: cwes")
    sources, sinks, compounds, neutral = _signals(data["sinais"], ident)
    summary = _texts([data["resumo"]], f"{ident}.resumo")[0]
    _require(len(summary) <= MAX_SUMMARY, f"{ident}: resumo longo")
    return Lens(ident, _texts([data["titulo"]], f"{ident}.titulo")[0], summary, data["prioridade"], tuple(cwes),
                 _checklist(data["checklist"], ident), _texts(data["controles"], f"{ident}.controles"),
                 _texts(data["hipoteses_humanas"], f"{ident}.hipoteses_humanas"), sources, sinks, compounds,
                 neutral)


def validate(data) -> tuple[Lens, ...]:
    """Validate the strict internal schema and return lenses ordered by priority."""
    _require(isinstance(data, dict) and set(data) == {"versao", "lentes"} and data["versao"] == 1, "raiz")
    _require(isinstance(data["lentes"], list) and data["lentes"], "lentes")
    all_items = tuple(_lens(item) for item in data["lentes"])
    for field in ("id", "priority"):
        values = [getattr(l, field) for l in all_items]
        _require(len(set(values)) == len(values), f"{field} repetido")
    cwes = [c for l in all_items for c in l.cwes]
    _require(len(set(cwes)) == len(cwes), "CWE em mais de uma lente")
    return tuple(sorted(all_items, key=lambda l: (l.priority, l.id)))


def _language(path: str) -> str | None:
    file = PurePosixPath(path.replace("\\", "/"))
    if file.suffix.lower() in CONFIG_SUFFIXES or file.name.lower().startswith(".env"):
        return CONFIG
    return LANGUAGES.get(file.suffix.lower())
