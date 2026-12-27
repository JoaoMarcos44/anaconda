"""Rich screens of /evidencias, /critico, /comparar, /tokens and /vinculos: the evidence first, then where it came from.

The plain output, the JSON and the exports keep every field of the record. Here an ID is short, as the commands accept it,
and a SHA-256 seal is left to /integridade and /exportar.
"""
from __future__ import annotations

from . import report_ui, theme
from .display import safe_text as _safe
from .i18n import tr, word
from .terminal_history import _short_attempt
from .terminal_reports import _method, _short_audit, _skip_label
from .terminal_views import _path_label, _shown_value, _when
from .theme import Field, Item, Line, Note, Spans, Title

_QUOTE = "      "
# `Field` translates these. The counts come in the order in which the record has them.
_COUNTS = {
    "input_tokens": "Tokens de entrada", "cached_input_tokens": "Tokens lidos do cache", "output_tokens": "Tokens de saída",
    "cache_creation_input_tokens": "Tokens gravados no cache", "cache_write_input_tokens": "Tokens gravados no cache",
    "reasoning_output_tokens": "Tokens de raciocínio", "provider_calls": "Chamadas ao provedor", "prompt_bytes": "Bytes do prompt",
    "elapsed_ms": "Duração em ms", "submitted_count": "Arquivos enviados", "scanned_count": "Arquivos examinados",
    "analyzed_bytes": "Bytes analisados",
}


def _record(report: dict) -> list:
    return [Field("Análise", _short_audit(report["audit_id"])), Field("Repositório", _path_label(report["repository"]))]


def _scope(value) -> str:
    return word("raiz") if value == "." else _path_label(value)


def _arrow() -> str:
    return "→" if theme.mode().unicode else "->"


def _quote(item: dict, *before) -> Spans:
    return Spans((("", _QUOTE), *before, ("muted", _safe(str(item["quote"]).strip()))), hang=6, data=True)


def _reference(item: dict) -> Spans:
    return _quote(item, ("", tr(_shown_value("role", item["role"])) + "  "), ("accent", report_ui.where(item) + "  "))


def evidence(result: dict) -> list:
    """Each quote under its place in the code, then the client and the model that produced the hypotheses."""
    rows = result["evidencias"]
    blocks = [Title("Evidências", note=str(len(rows))), *_record(result)]
    for item in report_ui.ordered(rows):
        blocks += [Line(""), Spans((("", "  "), ("muted", report_ui.short_id(item["finding_id"]) + "  "),
                                    ("accent", report_ui.where(item))), hang=12), _quote(item)]
        blocks += [_reference(reference) for reference in item.get("references", ())]
    if not rows:
        blocks += [Line(""), Note("Nenhuma evidência nesta análise.", "info")]
    if origin := result.get("provenance"):
        identity = origin["identity_status"]
        blocks += [Title("Origem", level=2), Field("Commit", _safe(origin["commit"][:12])),
                   Field("Método", tr(_method({"provider": origin["provider"], "model": origin["requested_model"]}))),
                   Field("Identidade do modelo", _shown_value("identity_status", identity),
                         tone={"matched": "ok", "mismatch": "warn"}.get(identity, ""))]
        if origin.get("attempt_id"):
            blocks.append(Field("Tentativa", _short_attempt(origin["attempt_id"])))
    return blocks + [Line("Próximo: /comparar para conferir as citações com o commit atual ou /integridade para os selos.", "muted")]


def critic(result: dict, report: dict) -> list:
    """The hypotheses with what people and reviewers recorded about them, and the questions still open."""
    findings = {item["finding_id"]: item for item in result["findings"]}
    known = report_ui.ordered(report.get("findings") or [])
    check = result["evidence_check"]
    blocks = [Title("Revisão crítica", note=str(len(known))), *_record(result),
              Note(_safe(check["notice"]), "info" if check["recorded"] else "warn") if known
              else Note("Nenhum achado nesta análise.", "info")]
    widths = report_ui._columns(known)
    states = {ident: item["state"] for ident, item in findings.items()}
    for finding in known:
        item = findings[finding["finding_id"]]
        blocks += [Line(""), report_ui.row(finding, *widths, states=states), *_recorded(item)]
    if known:
        blocks += [Title("Perguntas para cada achado", level=2), *(Item(_safe(q)) for q in findings[known[0]["finding_id"]]["questions"])]
    if result["limitations"]:
        blocks += [Title("Limitações", level=2), *(Item(tr(_safe(text))) for text in result["limitations"])]
    elif not result["limitations_recorded"]:
        blocks.append(Note("A análise não registrou limitações.", "warn"))
    coverage = result["coverage"]
    blocks.append(Title("Cobertura", level=2))
    blocks += [Field(_COUNTS[key], coverage[key]) for key in ("submitted_count", "scanned_count", "analyzed_bytes")
               if coverage[key] is not None]
    if chosen := coverage["selection_status"]:
        blocks.append(Field("Seleção de fontes", _shown_value("selection_status", chosen), tone="warn" if chosen == "partial" else ""))
    return blocks + _skipped(coverage["skipped"]) + [Line(_safe(result["notice"]), "muted")]


def _skipped(reasons: dict | None) -> list:
    """The files left out, by reason. The label of a reason is the one of the other screens."""
    return [Field("Arquivos omitidos", ", ".join(f"{_skip_label(reason)}: {count}" for reason, count in reasons.items()), tone="warn")] if reasons else []


def _record_text(record: dict) -> str:
    relation = "" if record["kind"] == "alternative" else f" ({_shown_value('relation', record['relation'])})"
    return f"{_shown_value('kind', record['kind'])}{relation} · {_safe(record['source'])}: {_safe(record['text'])}"


def _recorded(item: dict) -> list:
    """The decisions and records of a finding, one line each. Independent reviews are also records."""
    rows = [f"{_when(event['timestamp'])}  {report_ui.state(event['from'])} {_arrow()} {report_ui.state(event['to'])} · {_safe(event['note'])}"
            for event in item["human_decisions"]]
    rows += [_record_text(record) for record in item["records"]]
    if not rows:
        return [Line(_QUOTE + tr("Nenhuma decisão, registro ou revisão independente."), "muted")]
    return [Spans((("", _QUOTE), ("", row)), hang=8, data=True) for row in rows]


def links(graph: dict) -> list:
    """The evidence graph as a tree: each hypothesis with its quotes, tests, decisions and records. The seals come last."""
    nodes = {node["id"]: node for node in graph["nodes"]}
    incoming, cited = {}, {}
    for edge in graph["edges"]:
        if edge["relation"] == "cites":
            cited.setdefault(edge["from"], []).append(nodes[edge["to"]])
        else:
            incoming.setdefault(edge["to"], []).append({**nodes[edge["from"]], "relation": edge["relation"]})
    hypotheses = sorted((node for node in graph["nodes"] if node["kind"] == "hypothesis"),
                        key=lambda node: (report_ui.natural(cited[node["id"]][0]["path"]), cited[node["id"]][0]["line"]))
    blocks = [Title("Vínculos", note=str(len(hypotheses))), Field("Análise", _short_audit(graph["audit_id"])),
              Field("Commit", _safe(graph["commit"][:12]))]
    if not hypotheses:
        blocks += [Line(""), Note("Nenhum achado nesta análise.", "info")]
    for node in hypotheses:
        first, *others = cited[node["id"]]
        attached = incoming.get(node["id"], [])
        state = () if node["state"] == "HYPOTHESIS" else (("muted", f" {theme.glyph('dot', theme.mode())} {report_ui.state(node['state'])}"),)
        blocks += [Line(""), Spans((("", "  "), ("muted", report_ui.short_id(node["id"]) + "  "), ("accent", report_ui.where(first) + "  "),
                                    ("", _safe(node["text"])), *state), hang=12), _quote(first), *map(_reference, others)]
        blocks += [_coverage(item) for item in incoming.get(first["id"], ()) if item["kind"] == "imported_test_coverage"]
        blocks += _recorded({"human_decisions": [item for item in attached if item["kind"] == "human_decision"],
                             "records": [item for item in attached if item["id"].startswith("record:")]})
        for item in attached:
            blocks += [Spans((("", _QUOTE + "  "), ("", _record_text(answer))), hang=10, data=True) for answer in incoming.get(item["id"], ())]
    integrity = graph["report_integrity"]
    blocks += [Title("Selos", level=2), Field("Relatório", _shown_value("status", integrity["status"]),
                                              tone="ok" if integrity["status"] == "verified" else "warn"),
               Field("Raiz do grafo", _safe(graph["graph_seal"]["root"]))]
    return blocks + [Line("Próximo: /critico para as perguntas em aberto ou /vincular ARQUIVO_JSON para registrar uma evidência.", "muted")]


def _coverage(item: dict) -> Spans:
    """The imported test results of the line: how many tests that pass through it failed and passed."""
    return Spans((("", _QUOTE), ("", tr(f"testes importados que executam a linha: {item.get('ef')} com falha, {item.get('ep')} sem falha"))),
                 hang=8, data=True)


_TONES = {"same_line": "ok", "moved_line": "warn", "evidence_changed": "error", "ambiguous": "warn", "out_of_coverage": "warn"}


def comparison(result: dict) -> list:
    """What happened to each quote since the analysis. The list of files stays in the plain output."""
    rows = result["findings"]
    same = result["original_commit"] == result["current_commit"]
    commits = _safe(result["original_commit"][:12]) + ("" if same else f" {_arrow()} {_safe(result['current_commit'][:12])}")
    blocks = [Title("Citações no commit atual", note=str(len(rows))), *_record(result),
              Field("Commit", commits)]
    if same:
        blocks.append(Note("O commit atual é o mesmo da análise.", "info"))
    scopes = [_scope(result[key]) for key in ("original_scope", "current_scope")]
    blocks.append(Field("Escopo", scopes[0] if scopes[0] == scopes[1] else f" {_arrow()} ".join(scopes)))
    for item in sorted(rows, key=lambda row: (row["status"] == "same_line", report_ui.natural(row["path"]), row["original_line"])):
        blocks += [Line(""), _compared(item, report_ui.short_id(item["finding_id"])), _quote(item)]
        blocks += [_compared(reference, tr(_shown_value("role", reference["role"])), "      ") for reference in item.get("references", ())]
    if not rows:
        blocks += [Line(""), Note("Esta análise não tem citações para comparar.", "info")]
    blocks += [Title("Cobertura", level=2), Field("Arquivos conferidos", len(result["coverage"]["submitted"])),
               *_skipped(result["coverage"]["skipped"])]
    return blocks + [Title("Limitações", level=2), *(Item(_safe(text)) for text in result["limitations"])]


def _compared(item: dict, name: str, indent: str = "  ") -> Spans:
    lines = [line for line in item["matching_lines"] if line != item["original_line"]] if item["status"] != "same_line" else []
    more = f" {_arrow()} {', '.join(map(str, lines[:8]))}{' …' if len(lines) > 8 else ''}" if lines else ""
    glyph = {"ok": "ok", "error": "error"}.get(_TONES[item["status"]], "warn")
    return Spans((("", indent), ("muted", name + "  "), (_TONES[item["status"]], theme.glyph(glyph, theme.mode()) + " "
                  + tr(_shown_value("status", item["status"])) + "  "),
                  ("accent", f"{report_ui.where({**item, 'line': item['original_line']})}{more}")), hang=len(indent) + 10)


def usage(result: dict) -> list:
    """The counts that the provider sent. A missing one is not estimated."""
    blocks = [Title("Consumo informado"), *_record(result),
              Field("Método", tr(_method({"provider": result["provider"], "model": result["model"]})))]
    if result["provider"] == "local":
        return blocks + [Note("Análise local: nenhum token foi usado.", "info")]
    execution = result.get("provider_execution") or {}
    counts = {**result["provider_usage"], **{key: execution.get(key) for key in ("provider_calls", "prompt_bytes", "elapsed_ms")}}
    blocks += [Field(_COUNTS[key], value) for key, value in counts.items() if type(value) is int]
    if isinstance(outcome := execution.get("outcome"), str):
        blocks.append(Field("Desfecho", _shown_value("outcome", outcome)))
    if None in result["provider_usage"].values():
        blocks.append(Line("O provedor não informou todos os campos. Nada foi estimado.", "muted"))
    return blocks
