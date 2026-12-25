"""Console commands for fault-class lenses: list, select, investigate and label. Local only."""
from __future__ import annotations

import re

from . import classes, console_ui, investigations, lenses, report_ui, theme
from .display import Cancelled, safe_text as _safe
from .i18n import language, tr, word
from .inspection import require_finding_directory
from .ledger import classify_finding
from .review_order import is_test
from .snapshot import repository_root
from .terminal_views import _path_label
from .theme import Field, Line, Note, Spans, Title, emit
from .workflow import resolve_finding_id

_QUESTION_CASE = "Registrar este caso local? Digite sim para registrar (Enter cancela): "
_CONTRACT = ("Somente leitura estática do escopo autorizado. A confirmação em execução fica com uma pessoa, "
             "fora do ANACONDA, em ambiente autorizado; o modelo não executa nem envia nada.")


def _active(session) -> str:
    return ", ".join(session.lenses) or word("nenhuma")


def _displayed_active(session) -> str:
    """Rich: the lens titles people read (the IDs stay in the plain text and in /lentes)."""
    return ", ".join(tr(_safe(_lens_title(ident))) for ident in session.lenses) or word("nenhuma")


def _rich() -> bool:
    return theme.mode().rich


def _rich_list(session) -> None:
    """One card per lens: ID column, title on the same line, CWEs (muted) and summary below, a blank line between."""
    items = lenses.load()
    column = max((theme.cells(item.id) for item in items), default=0)
    indent = 2 + column + 2
    push = theme.mode().width - indent < 30  # narrow: the ID alone, the rest below at 4
    blocks = [Title("Lentes", note=str(len(items)))]
    for number, item in enumerate(items):
        if number:
            blocks.append(Line(""))
        cwes = ", ".join(f"CWE-{c}" for c in item.cwes)
        marker = ("accent", theme.glyph("diamond", theme.mode()) + " ") if item.id in session.lenses else ("", "  ")
        if push:
            indent = 4
            blocks += [Spans((marker, ("accent", item.id))),
                       Spans((("", "    "), ("title", tr(_safe(item.title)))), hang=4)]
        else:
            blocks.append(Spans((marker, ("accent", item.id + " " * (column - theme.cells(item.id) + 2)),
                                 ("title", tr(_safe(item.title)))), hang=indent))
        blocks += [Spans((("", " " * indent), ("muted", cwes)), hang=indent),
                   Spans((("", " " * indent), ("", tr(_safe(item.summary)))), hang=indent)]
    emit(*blocks, Line(""), Field("Lentes ativas", _active(session)))


def _list(session) -> None:
    if _rich():
        _rich_list(session)
        return
    blocks = []
    for item in lenses.load():
        cwes = ", ".join(f"CWE-{c}" for c in item.cwes)
        blocks.append(Spans((("", "  "), ("accent", item.id), ("muted", " · "), ("title", tr(_safe(item.title))),
                             ("muted", f" · {cwes}")), hang=6))
        blocks.append(Spans((("", "      "), ("", tr(_safe(item.summary)))), hang=6))
    emit(*blocks, Field("Lentes ativas", _active(session)))


_SLASH = 10  # cells of the rich coverage bar


def _slash(covered: int, total: int, m) -> tuple:
    """Rich only: the share with a lens as a short bar, its filled cells in the ``scales`` gradient."""
    full = round(_SLASH * covered / total) if total else 0
    colors = theme.scales(_SLASH)
    return (*((colors[i], theme.glyph("meter.full", m)) for i in range(full)),
            ("muted", theme.glyph("meter.empty", m) * (_SLASH - full)))


def _rich_coverage() -> None:
    lines = classes.coverage()
    column = max((theme.cells(line["familia"]) for line in lines), default=0)
    m = theme.mode()
    ok = theme.glyph("ok", m)
    blocks = [Title("Cobertura do catálogo", note="com lente/total", lead=False)]
    for line in lines:
        if line["lente"] == line["familia"]:
            lens = (("ok", ok),)
        elif line["lente"]:
            lens = (("ok", ok + " "), ("accent", line["lente"]))
        else:
            lens = (("muted", "sem lente"),)
        blocks.append(Spans((("", "  " + line["familia"] + " " * (column - theme.cells(line["familia"]))),
                             ("ok" if line["com_lente"] else "muted", f"{line['com_lente']}/{line['total']}".rjust(7)),
                             ("", " "), *_slash(line["com_lente"], line["total"], m), ("", "  "), *lens), hang=4))
    emit(*blocks)


def _coverage() -> None:
    if _rich():
        _rich_coverage()
        return
    blocks = [Title("Cobertura do catálogo (entradas estáticas e de configuração com lente/total)", lead=False)]
    for line in classes.coverage():
        lens = line["lente"] or "sem lente"
        blocks.append(Spans((("", f"  {line['familia']:<22} "),
                             ("ok" if line["com_lente"] else "muted", f"{line['com_lente']}/{line['total']}".rjust(7)),
                             ("", "  "), ("accent" if line["lente"] else "muted", lens)), hang=4))
    emit(*blocks)


# Signal roles recorded by the lens selection (the JSON keeps the English keys; people read these).
_ROLES = {"sink": "chamada perigosa", "wrapper": "função envolvente", "guard": "proteção", "source": "origem de dados"}
_SIGNAL = re.compile(r"(?P<caminho>.+):(?P<linha>\d+) \((?P<papel>[^()]*)\)")
_FILES = 8  # files per lens in the rich view
_LINES = 12  # lines per file in the rich view
_OMITTED = 5  # kinds of unsupported file named before "e mais N"


def _role(name: str) -> str:
    return word(_ROLES[name]) if name in _ROLES else _safe(name)


def _signal(text: str) -> str:
    """``app/db.py:4 (sink)`` -> ``app/db.py:4 (chamada perigosa)``."""
    finding = _SIGNAL.fullmatch(text)
    if finding is None:
        return _safe(text)
    return f"{_path_label(finding['caminho'])}:{finding['linha']} ({_role(finding['papel'])})"


def _by_file(signals) -> dict[str, tuple[list[int], list[str]]]:
    """Lines and roles of each file, in the order the selection listed them."""
    groups: dict[str, tuple[list[int], list[str]]] = {}
    for text in signals:
        finding = _SIGNAL.fullmatch(text)
        if finding is None:
            groups.setdefault(text, ([], []))
            continue
        lines, roles = groups.setdefault(finding["caminho"], ([], []))
        if int(finding["linha"]) not in lines:
            lines.append(int(finding["linha"]))
        role = _role(finding["papel"])
        if role not in roles:
            roles.append(role)
    return groups


def _lens_title(ident: str) -> str:
    try:
        return lenses.lens(ident).title
    except (KeyError, ValueError):
        return ident


def _omitted(kinds: dict) -> str:
    """The kinds of file without a lens, the most common first: ``.c (401), .h (210) … e mais 3``."""
    names = ", ".join(f"{_safe(kind)} ({number})" for kind, number in list(kinds.items())[:_OMITTED])
    return names + (tr(f" … e mais {len(kinds) - _OMITTED}") if len(kinds) > _OMITTED else "")


def _auto(session) -> None:
    """Show the signals of the whole scope, and activate the lenses of the files that the next review reads."""
    settings = session.review_settings() | {"lenses": ()}
    from .terminal import _working
    with _working("Procurando sinais das lentes"):
        batch = session.repository_action("plan", **settings, auto_lenses=True)["lens_selection"]
        found = session.repository_action("lenses")
    if _rich():
        _rich_auto(found)
    else:
        for item in found["lentes"]:
            print(f"  {item['lente']}")
            for signal in sorted(item["sinais"], key=lambda text: not text.endswith("(sink)"))[:20]:
                print(f"    {_signal(signal)}")
            if len(item["sinais"]) > 20:
                print(tr(f"    … e mais {len(item['sinais']) - 20} sinais"))
    session.lenses = tuple(item["lente"] for item in batch["lentes"])
    one_shot = getattr(session, "one_shot", False)
    emit(*_coverage_notes(found, one_shot), *_next_review(session, found, batch, one_shot))


def _coverage_notes(found: dict, one_shot: bool = False) -> list:
    """How much of the scope was looked into. "No signal" in a part of it proves nothing about the rest."""
    read, total = found["arquivos"]["lidos"], found["arquivos"]["total"]
    files, notes = f"{total} {'arquivo' if total == 1 else 'arquivos'}", []
    if read < total or not found["completo"]:
        notes.append(Note(f"Busca parcial: {read} de {total} arquivos lidos. Repita com --scope PASTA para ver o resto." if one_shot else
                          f"Busca parcial: {read} de {total} arquivos lidos. Use /escopo PASTA e repita /lentes auto para ver o resto.", "warn"))
    elif not found["lentes"] and total:
        notes.append(Note(f"Nenhum sinal das lentes em {files}.", "info"))
    elif total:
        notes.append(Line(f"Sinais procurados em {files}. Um sinal é uma pista para conferir, e não um defeito confirmado.", "muted"))
    if found["sem_lente"]:
        notes.append(Note("Arquivos sem linguagem suportada: " + _omitted(found["sem_lente"]), "warn"))
    return notes


def _next_review(session, found: dict, batch: dict, one_shot: bool = False) -> list:
    """The lenses of the next batch, and the ones whose files stay out of it."""
    blocks = [Line("")] if _rich() else []
    if batch["indice"]:
        blocks.append(Note("Nenhum sinal específico nos arquivos da próxima revisão, que usará o índice compacto das lentes.", "info"))
    blocks.append(Field("Lentes ativas", _displayed_active(session) if _rich() else _active(session)))
    others = [item["lente"] for item in found["lentes"] if item["lente"] not in session.lenses]
    if others:
        names = ", ".join(tr(_safe(_lens_title(ident))) if _rich() else ident for ident in others)
        size = f"{batch['arquivos']} {'arquivo' if batch['arquivos'] == 1 else 'arquivos'}"
        blocks.append(Note(f"A próxima revisão lê {size}, sem sinal de: {names}. Para revisar um dos arquivos acima, use --scope CAMINHO."
                           if one_shot else
                           f"A próxima revisão lê {size}, sem sinal de: {names}. Para revisar um dos arquivos acima, "
                           "use /escopo CAMINHO e repita /lentes auto.", "info"))
    return blocks


def _rich_auto(found: dict) -> None:
    """One subtitle per lens (its Portuguese title), its signals grouped by file: ``• caminho  linhas 4, 5``."""
    blocks = [Title("Sinais das lentes no escopo", note=str(len(found["lentes"])))]
    for item in found["lentes"]:
        signals = item["sinais"]
        note = f"{_safe(item['lente'])} · {len(signals)} {'sinal' if len(signals) == 1 else 'sinais'}"
        blocks.append(Title(_safe(_lens_title(item["lente"])), note=note, level=2))
        groups = sorted(((path, (sorted(lines), roles)) for path, (lines, roles) in _by_file(signals).items()),
                        key=lambda group: (is_test(group[0]), report_ui.natural(group[0])))
        for path, (lines, roles) in groups[:_FILES]:
            rest = f" … +{len(lines) - _LINES}" if len(lines) > _LINES else ""
            where = tr(f"linha {lines[0]}" if len(lines) == 1 else "linhas " + ", ".join(map(str, lines[:_LINES]))) + rest if lines else ""
            blocks.append(Spans((("", "  "), ("muted", theme.glyph("bullet", theme.mode()) + " "),
                                 ("accent", _path_label(path)), ("", f"  {where}" if where else ""),
                                 ("muted", f"  ({', '.join(roles)})" if roles else "")), hang=4))
        if len(groups) > _FILES:
            remaining = len(groups) - _FILES
            blocks.append(Line(f"  … e mais {remaining} {'arquivo' if remaining == 1 else 'arquivos'}", "muted"))
    emit(*blocks)


def handle_lenses(session, arg: str | None) -> None:
    mode = (arg or "").casefold()
    if mode in {"", "lista"}:
        _list(session)
    elif mode in {"cobertura", "--cobertura"}:
        _coverage()
    elif mode == "auto":
        _auto(session)
    elif mode == "off":
        session.lenses = ()
        emit(Field("Lentes ativas", _active(session)))
    else:
        try:
            classes.resolver(mode)
        except ValueError:
            raise ValueError("Use /lentes, /lentes auto, /lentes off ou /lentes --cobertura.") from None
        raise ValueError(f"Para aplicar a lente de uma classe, use /investigar {_safe(mode)}.")


# Catalog values on screen (the catalog and the JSON keep their keys).
_SOURCES = {"cwe": "CWE", "capec": "CAPEC", "vrt": "VRT"}
_TYPES = {"estatico": "estático", "dinamico": "dinâmico", "config": "configuração", "nao_aplicavel": "não aplicável",
          "organizacional": "organizacional"}
_FAMILIES = {"concorrencia": "concorrência", "injecao": "injeção", "desserializacao": "desserialização",
             "authn_sessao": "autenticação e sessão", "numerica_logica": "numérica e lógica",
             "recursos_dos": "recursos e DoS", "config_deps": "configuração e dependências"}


def _class_title(entry: dict) -> str:
    """The catalog has the official English name of each class and a Portuguese title for most of them."""
    return entry["nome"] if language() == "en" else entry.get("titulo_pt") or entry["nome"]


def _record(entry: dict) -> None:
    title = _class_title(entry)
    if _rich():
        family = entry["familia"]
        emit(Title(_safe(entry["id"]), note=_safe(title), lead=False),
             Field("Fonte", _SOURCES.get(entry["fonte"], _safe(entry["fonte"])), indent="  "),
             Field("Tipo", _TYPES.get(entry["bucket"], _safe(entry["bucket"])), indent="  "),
             Field("Família", _FAMILIES.get(family, _safe(family)) if family else "sem família", indent="  "))
        return
    emit(Spans((("accent", _safe(entry["id"])), ("muted", " · "), ("title", _safe(title)))),
         Line(f"  Fonte: {entry['fonte']} · bucket: {entry['bucket']} · "
              f"família: {entry['familia'] or 'sem família'}", "muted"))


def _summary(session, resolution) -> None:
    """The lens in one human sentence; the text sent to the model stays behind ``detalhes``."""
    lens, entry = resolution.lens, resolution.entry
    target = _safe(entry["id"] if entry else resolution.target)
    title = _safe(_class_title(entry) if entry else tr(lens.title))
    emit(Spans((("accent", target), ("muted", " · "), ("title", title))),
         Line(f"Lente {lens.id}: {tr(_safe(lens.summary))}"),
         Note(f"Lente {lens.id} ativada. Ativas agora: {_active(session)}. /plano e /auditar vão usá-las.", "ok"),
         Line(f"Para ver o texto completo da lente, use /investigar {target} detalhes.", "muted"))


def _create_hypothesis(session, entry: dict, *, authorized: bool) -> None:
    from .investigation_ui import _set_case
    if not authorized and not console_ui.agreed(_QUESTION_CASE):
        raise Cancelled("Cancelado. Nada foi registrado.")
    hypothesis = (f"Classe {entry['id']} ({entry['nome']}), bucket {entry['bucket']}: hipótese para "
                "verificação humana; a revisão estática não a confirma.")
    state = investigations.create(session.data_dir, session.repo, session.scope, authorized=True,
                                  hypothesis=hypothesis, contract=_CONTRACT)
    _set_case(session, state)
    emit(Note(f"Caso criado: {state['id']} · {_safe(hypothesis)}", "ok"))


def handle_investigate(session, arg: str, *, authorized: bool = False) -> None:
    parts = arg.split()
    if parts == ["off"]:
        session.lenses = ()
        emit(Field("Lentes ativas", _active(session)))
        return
    option = parts.pop().casefold() if len(parts) > 1 and parts[-1].casefold() in {"criar", "detalhes"} else ""
    if not parts:
        raise ValueError("Use /investigar CWE-n|CAPEC-n|VRT|FAMÍLIA [criar|detalhes] ou /investigar off.")
    details, asked = option == "detalhes", " ".join(parts)  # A name may have more words, such as `sql injection`.
    try:
        resolution = classes.resolver(asked)
    except ValueError:
        raise ValueError(f"Classe fora do catálogo: {_safe(asked)[:80]}. Use CWE-n, CAPEC-n, um nome comum, como sql injection, ou uma família: "
                         f"{', '.join(sorted(classes._families()))}.") from None
    if resolution.lens is not None:
        if option and not details:
            raise ValueError(f"Esta classe tem lente. Para ativá-la, use /investigar {_safe(asked)}. "
                             "Para registrar um caso, use /caso-criar ARQUIVO_JSON.")
        if details:  # reading the text never changes what /plano and /auditar send
            if resolution.entry is not None:
                _record(resolution.entry)
            print(lenses.focus([resolution.lens]))
            lens = resolution.lens.id
            if lens in session.lenses:
                emit(Note(f"Lente {lens} já está ativa.", "info"))
            else:
                emit(Note(f"Lente {lens} não foi ativada. Para ativá-la: /investigar {_safe(asked)}.", "info"))
            return
        session.lenses = tuple(dict.fromkeys([*session.lenses, resolution.lens.id]))
        _summary(session, resolution)
        return
    if details:
        raise ValueError("Esta classe não tem lente nesta versão; use /investigar CLASSE sem detalhes.")
    if resolution.entry is not None:
        _record(resolution.entry)
    emit(Note(f"{_safe(resolution.target)}: sem lente nesta versão.", "warn"))
    if resolution.human:
        if not option:
            emit(Note("Esta classe depende de execução ou de contexto externo: vira hipótese para verificação humana. "
                      "Use /investigar " + _safe(resolution.target) + " criar para registrar um caso local.", "info"))
        else:
            _create_hypothesis(session, resolution.entry, authorized=authorized)
    elif option:
        raise ValueError("Somente classes dinâmicas ou não aplicáveis viram caso de hipótese. "
                         "Para registrar outro caso, use /caso-criar ARQUIVO_JSON.")
    else:
        line = next((l for l in classes.coverage() if l["familia"] == resolution.family), None)
        if line is not None:
            emit(Field("Cobertura da família", f"{line['familia']} {line['com_lente']}/{line['total']} com lente."))
        emit(Note("Só referência (nenhuma lente foi ativada; as lentes ativas não mudam):", "info"))
        print(lenses.text_index())


def handle_classify(session, arg: str) -> None:
    finding_id, _, class_name = arg.strip().partition(" ")
    if not class_name.strip():
        raise ValueError("Use /classificar ID_DO_ACHADO CLASSE.")
    schema, ident = classes.normalize(classes.written(class_name))
    root = repository_root(session.repo)
    finding_id = resolve_finding_id(session.data_dir, finding_id, repository=root)  # screens show the short ID
    require_finding_directory(session.data_dir, root, finding_id, directory=session.repo)
    record = classify_finding(session.data_dir, finding_id, schema, ident, "humano")
    name = report_ui.short_id(record["finding_id"]) if _rich() else _safe(record["finding_id"])
    emit(Note(f"{name} · {record['class_id']} ({word(record['origin']) if _rich() else record['origin']})", "ok"))
