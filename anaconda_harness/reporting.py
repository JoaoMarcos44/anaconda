"""Local, static exports of audit observations and their literal evidence."""
from __future__ import annotations

import hashlib
import html
import json
import ntpath
import os
import re
import unicodedata

from . import i18n, ledger_privacy
from .integrity import LOCAL_METHODS
from .privacy import privacy_flags
from .snapshot import _scope
from .slicing import physical_lines


_MARKDOWN = re.compile(r"([\\`*_{}\[\]()#+.!|~=>:\-])")


def visit_report_paths(report, check):
    """Visit the Git paths in evidence, coverage and selection metadata."""
    def paths(value):
        if not isinstance(value, list):
            raise ValueError("Caminhos da auditoria inválidos.")
        for path in value:
            check(path)

    check(report.get("scope"))
    coverage = report.get("coverage") or {}
    context = report.get("context_selection") or {}
    if not isinstance(coverage, dict) or not isinstance(context, dict):
        raise ValueError("Contexto da auditoria inválido.")
    for key in ("submitted", "scanned"):
        if key in coverage:
            paths(coverage[key])
    for key in ("digests", "git_blobs", "scanned_git_blobs"):
        if key in coverage:
            if not isinstance(coverage[key], dict):
                raise ValueError("Caminhos da auditoria inválidos.")
            paths(list(coverage[key]))
    if "forensics" in report:
        evidence = report["forensics"]
        if not isinstance(evidence, dict) or not isinstance(evidence.get("files"), list):
            raise ValueError("Inventário de fontes inválido.")
        for row in evidence["files"]:
            if not isinstance(row, dict) or not isinstance(row.get("path"), str):
                raise ValueError("Referência de fonte inválida.")
            check(row["path"])
    for key in ("targets", "configs", "selected"):
        if key in context:
            paths(context[key])
    for key in ("origins", "dependencies", "omissions"):
        if key in context:
            if not isinstance(context[key], list):
                raise ValueError("Contexto da auditoria inválido.")
            for item in context[key]:
                if not isinstance(item, dict):
                    raise ValueError("Contexto da auditoria inválido.")
                for field in ("path", "source", "target"):
                    if field in item:
                        check(item[field])
    for finding in report["findings"]:
        check(finding["path"])
        for reference in finding.get("references", []):
            check(reference["path"])


def _literal(value) -> str:
    """Keep untrusted text out of Markdown/HTML structure and autolinks."""
    if value is None:
        return "não informado"
    text = str(value).replace("\r\n", "\n")
    text = "".join(
        " ⏎ " if char in "\r\n\v\f\x1c\x1d\x1e\x85\u2028\u2029"
        else " ⇥ " if char == "\t"
        else f"\\u{ord(char):04x}" if unicodedata.category(char) in {"Cc", "Cf", "Cs"}
        else char
        for char in text
    )
    return _MARKDOWN.sub(r"\\\1", html.escape(text, quote=False))


def _item(value) -> str:
    """Literal text that opens a line or list item, where leading spaces start a code block or change the nesting."""
    text = _literal(value)
    return "&#32;" + text[1:] if text.startswith(" ") else text


def symbol_label(span):
    name = span.get("name") or "method"
    return f"{span['owner']}::{name}" if span.get("owner") else name


def source_mode(item):
    modes = {"tree_sitter": "Tree-sitter", "java_methods": "Java methods", "python_ast": "Python AST"}
    if item.get("mode") in modes:
        return modes[item["mode"]]
    return {"parser_unavailable": "text (parser unavailable)",
            "parse_error": "text (structure unconfirmed)"}.get(item.get("reason"), "text")


def _source_inventory(files, *, english=False):
    label = i18n.tr if english else str
    line_word, lines_word = ("line", "lines") if english else ("linha", "linhas")
    lines = ["", label("## Fontes do commit"), label("Os hashes SHA-256 usam os bytes originais de cada arquivo lido.")]
    for item in files:
        lines.append(f"- {_item(item['path'])} · {_literal(item['language'])} · {_literal(source_mode(item))}"
                     f" · {_literal(item['lines'])} {line_word if item['lines'] == 1 else lines_word}"
                     f" · {_literal(item['bytes'])} {'byte' if item['bytes'] == 1 else 'bytes'}")
        lines.append(f"  - SHA-256 {_literal(item['sha256'])}")
        if references := item.get("imports"):
            lines.append(label("  - Importações declaradas, sem resolução dos destinos"))
            for ref in references:
                lines.append(f"    - {_item(ref['module'])} · {line_word} {_literal(ref['line'])}")
            if item.get("omitted_imports"):
                lines.append(f"    - {label('Outras referências omitidas por limite de exibição')}: {_literal(item['omitted_imports'])}")
        for span in item["spans"]:
            shared = label(" · linha compartilhada") if span.get("isolated") is False else ""
            lines.append(f"  - {_item(symbol_label(span))} ({_literal(span['kind'])}) · "
                         f"{lines_word} {_literal(span['line'])}–{_literal(span['end_line'])}{shared}")
        if item["omitted_spans"]:
            lines.append(f"  - {label('Outros intervalos omitidos por limite de exibição')}: {_literal(item['omitted_spans'])}")
    return lines


def _citation(value):
    if isinstance(value, str) and any(unicodedata.category(char) in {"Cc", "Cf", "Cs", "Zl", "Zp"}
                                      for char in value):
        return "Citação literal (JSON)", _literal(json.dumps(value, ensure_ascii=True))
    return "Citação literal", _literal(value)


_DATA_LABELS = {
    "status": "Estado declarado", "reason": "Motivo declarado", "procedure": "Procedimento declarado",
    "preconditions": "Pré-condições declaradas", "examined_commit": "Commit examinado declarado",
    "expected": "Esperado declarado", "observed": "Observado declarado", "artifacts": "Artefatos declarados",
    "reference": "Referência declarada", "sha256": "SHA-256 declarado", "negative_control": "Controle negativo",
    "comparison": "Comparação pré/pós", "case_sha256": "SHA-256 do caso declarado", "before": "Antes", "after": "Depois",
    "commit": "Commit declarado", "source_sha256": "SHA-256 da cobertura importada",
    "finding_id": "Achado associado", "source_id": "Referência citada",
}


def _data_lines(value, indent="", *, labels=None, english=False):
    """Render JSON data as inert text without opening declared references."""
    try:
        data = json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False))
    except (TypeError, ValueError, RecursionError):
        raise ValueError("Dados do dossiê precisam ser JSON válido.") from None
    # A supplied case can include extra fields and typed receipts. Inspect the JSON values before escaping.
    checked = set()
    receipts = data.get("provider_receipts") if isinstance(data, dict) else None
    if isinstance(receipts, list) and all(isinstance(item, dict) for item in receipts):
        for item in data.pop("provider_receipts"):
            ledger_privacy.check_receipt(item, checked=checked)
    ledger_privacy.check_payload(data, checked=checked)
    lines = []
    pending = [(value, indent, None)]
    while pending:
        current, level, label = pending.pop()
        if label is not None:
            prefix = f"{level}- {_item(label)}"
            if not isinstance(current, (dict, list)):
                lines.append(f"{prefix}: " + ("not reported" if english and current is None else _literal(current)))
                continue
            lines.append(prefix + (":" if current else ": no records" if english else ": nenhum registro"))
            level += "  "
        if isinstance(current, dict):
            if any(not isinstance(key, str) for key in current):
                raise ValueError("Campos do dossiê precisam ter nomes textuais.")
            for key, item in reversed(list(current.items())):
                name = i18n.tr(labels[key]) if english and labels and key in labels else (labels or {}).get(key, key)
                pending.append((item, level, name))
        elif isinstance(current, list):
            for index in range(len(current) - 1, -1, -1):
                pending.append((current[index], level, f"Item {index + 1}"))
        else:
            lines.append(f"{level}- {_item(current)}")
    return lines


def classes_section(report: dict, classes: dict[str, list[dict]], *, screen=False) -> list[str]:
    """Markdown lines with the CWE/CAPEC/VRT labels of each finding in report order."""
    findings = report.get("findings") if isinstance(report, dict) else None
    labeled = [f["finding_id"] for f in (findings if isinstance(findings, list) else [])
                 if isinstance(f, dict) and classes.get(f.get("finding_id"))]
    if not labeled:
        return []
    lines = ["", "## Failure classes" if screen and i18n.language() == "en" else "## Classes de falha"]
    for finding_id in labeled:
        labels = ", ".join(f"{_literal(c['class_id'])} ({_literal(c['origin'])})" for c in classes[finding_id])
        lines.append(f"- {_item(finding_id)}: {labels}")
    return lines


def investigation_sections(investigation: dict) -> tuple[str, str]:
    """Keep the operator's question and conclusions ahead of the technical history."""
    if not isinstance(investigation, dict):
        raise ValueError("A investigação deve ser um objeto.")
    labels = {"hypothesis": "Hipótese", "contract": "Contrato esperado", "status": "Estado",
              "next_action": "Próxima ação", "completion_reason": "Motivo da conclusão",
              "stop_reason": "Motivo de parada", "controls": "Controles", "alternatives": "Explicações alternativas",
              "dependencies": "Dependências pendentes", "id": "Investigação", "commit": "Commit", "scope": "Escopo"}
    overview = {key: investigation[key] for key in labels if investigation.get(key)}
    lines = ["# ANACONDA — Registro de investigação", "",
             "Origem: registro de investigação fornecido. A exportação não executa testes, "
             "não abre referências e não verifica as declarações.", ""]
    lines.extend(_data_lines(overview, labels=labels))
    history = {key: value for key, value in investigation.items() if key not in labels}
    appendix = ["## Histórico e procedência do caso", "", *_data_lines(history)] if history else []
    return "\n".join(lines) + "\n", "\n".join(appendix)


def investigation_markdown(investigation: dict) -> str:
    overview, history = investigation_sections(investigation)
    return overview + "\n" + history + "\n"


def markdown(report: dict, *, decisions: dict[str, dict] | None = None,
             graph: dict | None = None, investigation: dict | None = None,
             classes: dict[str, list[dict]] | None = None, screen: bool = False) -> str:
    """Render a maintainer-facing report as inert Markdown; do not publish it."""
    if not isinstance(report, dict):
        raise ValueError("report must be an object")

    # Translate only our own labels and local rule messages, before inserting any operator or repository data.
    english = screen and i18n.language() == "en"
    say = i18n.tr if english else str

    def value(data):
        return "not reported" if english and data is None else _literal(data)

    def row(key, data):
        return f"- {say(key)}: {value(data)}"

    evidence_notice = ("A correspondência literal foi registrada na auditoria; esta exportação não a repetiu."
                       if report.get("evidence_check") == "literal_source_line" else
                       "Não há registro de verificação literal da fonte nesta auditoria.")
    lines = [
        say("# ANACONDA — Relatório de revisão estática"),
        "",
        say(evidence_notice) + " " + say("As observações são hipóteses para revisão humana. A exportação não executa o código."),
        "",
        say("## Metadados"),
    ]
    for field, label in (
        ("audit_id", "Auditoria"), ("repository", "Repositório"),
        ("commit", "Commit original"), ("scope", "Escopo solicitado"),
        ("provider", "Provedor"), ("model", "Modelo"),
        ("access_program_requested", "Programa solicitado"),
        ("started_at", "Início"), ("finished_at", "Término"),
        ("timeout_seconds", "Limite em segundos"), ("method", "Método"),
        ("evidence_check", "Verificação da evidência"),
    ):
        lines.append(row(label, report.get(field)))
    execution = report.get("provider_execution")
    if isinstance(execution, dict):
        for field, label in (("reported_model", "Modelo informado pelo provedor"), ("cli_version", "Versão da CLI"),
                             ("auth_method", "Modalidade de login"), ("auth_provider", "Rota do cliente"),
                             ("auth_route_compatible", "Rota compatível"), ("binary_sha256", "SHA-256 do cliente"),
                             ("elapsed_ms", "Duração local em ms"), ("outcome", "Resultado da execução"),
                             ("identity_status", "Identidade do modelo"), ("evaluation_status", "Avaliação"),
                             ("provider_session_id", "Sessão da CLI"), ("invocation_id", "Execução local"),
                             ("configuration_sha256", "SHA-256 da configuração"), ("response_sha256", "SHA-256 da resposta")):
            lines.append(row(label, execution.get(field)))
    if report.get("skill"):
        lines.append(row("Foco de revisão", report["skill"]))

    coverage = report.get("coverage")
    coverage = coverage if isinstance(coverage, dict) else {}
    local = report.get("method") in LOCAL_METHODS
    submitted = coverage.get("scanned" if local else "submitted")
    lines.extend(["", say("## Escopo e cobertura"), say("Arquivos analisados localmente:" if local else "Arquivos enviados para inspeção:")])
    if isinstance(submitted, list):
        lines.extend(f"- {_item(path)}" for path in submitted)
        if not submitted:
            lines.append(say("- Nenhum arquivo registrado."))
    else:
        lines.append(say("- Não informado."))
    if local:
        lines.append(row("Bytes analisados localmente", coverage.get("analyzed_bytes")))
        lines.append(row("Raiz Merkle do relatório", report.get("evidence_seal", {}).get("root")))
    else:
        lines.append(row("Bytes de fonte enviados", coverage.get("source_bytes")))
        part = report.get("source_excerpt")
        if isinstance(part, dict) and all(type(part.get(key)) is int for key in ("first_line", "last_line", "total_lines")):
            lines.append("- " + say(f"Revisão parcial das linhas {part['first_line']}–{part['last_line']} de {part['total_lines']}."))
    for field, label in (("eligible_count", "Arquivos elegíveis"), ("read_count", "Arquivos lidos no lote")):
        if field in report:
            lines.append(row(label, report[field]))
    if report.get("selection_status") == "partial":
        lines.append(say("- Seleção parcial. Os arquivos e dependências omitidos limitam as conclusões."))
    context = report.get("context_selection")
    if isinstance(context, dict):
        for field, label in (("targets", "Alvos"), ("configs", "Configurações adicionais")):
            if context.get(field):
                lines.append(f"- {say(label)}: " + ", ".join(_literal(path) for path in context[field]))
        for omission in context.get("omissions", []):
            where = omission.get("path") or omission.get("source")
            if omission.get("line") is not None:
                where = f"{where}:{omission['line']}"
            lines.append(f"- {say('Contexto omitido')}: {value(where)} · {value(omission['reason'])}")
        if context.get("omitted_details"):
            lines.append(row("Outras omissões sem detalhe individual", context["omitted_details"]))
    planning = report.get("planning") or {}
    if "prompt_reserve_bytes" in planning:
        lines.append(f"- Prompt: {_literal(planning['prompt_reserve_bytes'])} bytes UTF-8")
    usage = report.get("provider_usage")
    usage = usage if isinstance(usage, dict) else {}
    fields = ("input_tokens", "output_tokens", "cached_input_tokens", "cache_creation_input_tokens",
              "cache_write_input_tokens", "reasoning_output_tokens")
    values = {key: usage.get(key) if type(usage.get(key)) is int and usage[key] >= 0 else None for key in fields}
    lines.append(f"- {say('Tokens informados pelo provedor: entrada')} {value(values['input_tokens'])}, "
                 f"{'output' if english else 'saída'} {value(values['output_tokens'])}")
    for key, label in (("cached_input_tokens", "Tokens lidos do cache"),
                       ("cache_creation_input_tokens", "Tokens de criação do cache"),
                       ("cache_write_input_tokens", "Tokens gravados no cache"),
                       ("reasoning_output_tokens", "Tokens de raciocínio de saída")):
        lines.append(row(label, values[key]))
    skipped = coverage.get("skipped")
    if isinstance(skipped, dict):
        lines.append(say("Omissões registradas:"))
        lines.extend(f"- {_item(reason)}: {_literal(count)}" for reason, count in
                     sorted(skipped.items(), key=lambda item: str(item[0])))
        if not skipped:
            lines.append(say("- Nenhuma omissão registrada."))
    else:
        lines.append(say("Omissões: não informadas."))

    summary = report.get("summary")
    if english and local and (counts := re.fullmatch(r"(\d+) observações de regras em (\d+) arquivos Python\.", str(summary))):
        found, checked = counts.groups()
        summary = f"{found} rule finding{'' if found == '1' else 's'} in {checked} Python file{'' if checked == '1' else 's'}."
    elif screen and report.get("method") == "static_source" and isinstance(summary, str):
        summary = i18n.tr(summary)
    lines.extend(["", say("## Resumo"), _item(summary)])
    if batch := coverage.get("source_batch"):
        lines.append(say(f"Lote {int(batch['number'])} de {int(batch['count'])} · {int(batch['files'])} de "
                         f"{int(batch['eligible_files'])} fontes elegíveis antes da leitura."))
    evidence = report.get("forensics")
    if local and evidence and evidence["files"]:
        lines.extend(_source_inventory(evidence["files"], english=english))
    complexity = report.get("cyclomatic_complexity")
    if local and isinstance(complexity, dict) and (report.get("method") == "static_ast" or report.get("rule_ids")):
        lines.extend([
            "", say("## Complexidade ciclomática"),
            say("Origem: AST local dos arquivos selecionados, sem execução do código."),
            row("Convenção", complexity.get("convention")),
            row("Funções analisadas", complexity.get("total")),
            row("Funções omitidas", complexity.get("omitted")),
            row("Limite de funções exibidas", complexity.get("limit")),
        ])
        functions = complexity.get("functions")
        if not isinstance(functions, list):
            lines.append(say("- Funções não informadas."))
        elif not functions:
            lines.append(say("- Nenhuma função registrada."))
        else:
            for function in functions:
                if not isinstance(function, dict):
                    raise ValueError("each complexity function must be an object")
                truncated = say(" (nome truncado)") if function.get("name_truncated") is True else ""
                lines.append(f"{row('Função', function.get('name'))}{truncated} · "
                             f"{value(function.get('path'))}:{value(function.get('line'))}–"
                             f"{value(function.get('end_line'))} · {say('linhas físicas')}: "
                             f"{value(function.get('physical_lines'))} · {'complexity' if english else 'complexidade'}: "
                             f"{value(function.get('complexity'))}")

    lines.extend(["", say("## Fontes, hipóteses e recomendações")])
    findings = report.get("findings")
    if not isinstance(findings, list):
        lines.append(say("Observações não informadas."))
    elif not findings:
        lines.append(say("Nenhuma observação registrada. A ausência de observações não comprova segurança."))
    else:
        for index, finding in enumerate(findings, 1):
            if not isinstance(finding, dict):
                raise ValueError("each finding must be an object")
            citation_label, citation_text = _citation(finding.get("quote"))
            observation, recommendation = finding.get("observation"), finding.get("recommendation")
            if local and english and finding.get("rule_id"):
                observation, recommendation = say(observation), say(recommendation)
            lines.extend([
                "", f"### {say('Observação')} {index}",
                row("Identificador", finding.get("finding_id")),
                row("Fonte", finding.get("path")),
                row("Linha original", finding.get("line")),
                f"- {say(citation_label)}: {citation_text}",
                row("Hipótese", observation), row("Recomendação", recommendation),
            ])
            preconditions = finding.get("preconditions", [])
            if isinstance(preconditions, list) and preconditions:
                lines.append(say("- Condições prévias declaradas:"))
                lines.extend(f"  - {_item(condition)}" for condition in preconditions)
            references = finding.get("references", [])
            if not isinstance(references, list):
                raise ValueError("finding references must be a list")
            if references:
                lines.append(say("- Referências adicionais:"))
                for reference in references:
                    if not isinstance(reference, dict):
                        raise ValueError("each finding reference must be an object")
                    citation_label, citation_text = _citation(reference.get("quote"))
                    lines.append(f"  {row('Papel', reference.get('role'))} · "
                                 f"{say('Fonte')}: {value(reference.get('path'))} · "
                                 f"{say('Linha')}: {value(reference.get('line'))} · "
                                 f"{say(citation_label)}: {citation_text}")
            if finding.get("partial_evidence"):
                lines.append(say("- Evidência parcial. Confira o trecho completo no commit."))
            if finding.get("rule_id"):
                lines.append(f"{row('Regra e severidade', finding['rule_id'])} · {value(finding.get('severity'))}")
            if decisions is not None and decisions[finding["finding_id"]]["history"]:
                decision = decisions[finding["finding_id"]]
                lines.append(row("Estado manual na exportação", decision['state']))
                for event in decision["history"]:
                    lines.append(f"  - {_item(event['timestamp'])} · {_literal(event['from'])} → "
                                 f"{_literal(event['to'])} · {_literal(event['note'])}")

    details = [finding for finding in (findings if isinstance(findings, list) else []) if isinstance(finding, dict)
               and (finding.get("cause") or finding.get("impact"))]
    if details:
        lines.extend(["", say("## Causas e impactos registrados")])
        for finding in details:
            lines.append(row("Achado", finding.get("finding_id")))
            if finding.get("cause"):
                lines.append("  " + row("Causa declarada", finding["cause"]))
            if finding.get("impact"):
                lines.append("  " + row("Impacto declarado", finding["impact"]))

    if classes:
        lines.extend(classes_section(report, classes, screen=screen))

    seal = report.get("evidence_seal")
    if not local and isinstance(seal, dict):
        lines.extend(["", say("## Integridade do relatório"), row("Raiz Merkle registrada", seal.get("root"))])
    if graph is not None:
        if not isinstance(graph, dict) or not isinstance(graph.get("nodes"), list) or not isinstance(graph.get("edges"), list):
            raise ValueError("Grafo de evidências inválido.")
        nodes = graph["nodes"]
        records = [node for node in nodes if isinstance(node, dict) and str(node.get("id", "")).startswith("record:")]
        lines.extend(["", say("## Grafo de evidências e recibos importados"),
                      say("Origem: registros do Ledger. Os vínculos, resultados e SHAs de artefatos são declarações; "
                          "a exportação não executa o alvo, não abre referências e não verifica os artefatos."),
                      say("A raiz do grafo é calculada localmente; uma cópia externa permite detectar mudanças, "
                          "mas o selo não confirma a origem ou a veracidade dos registros."),
                      row("Raiz Merkle do grafo", (graph.get("graph_seal") or {}).get("root")),
                      row("Integridade local do relatório", (graph.get("report_integrity") or {}).get("status"))])
        coverage_nodes = [node for node in nodes if isinstance(node, dict) and node.get("kind") == "imported_test_coverage"]
        citation_owners = {edge.get("to"): edge.get("from") for edge in graph["edges"]
                           if isinstance(edge, dict) and edge.get("relation") == "cites"}
        covered_sources = {edge.get("from"): edge.get("to") for edge in graph["edges"]
                           if isinstance(edge, dict) and edge.get("relation") == "covers"}
        if coverage_nodes:
            lines.extend(["", say("### Coberturas de teste importadas"),
                          say("Origem: dados de cobertura fornecidos; não comprovam a hipótese.")])
            for node in coverage_nodes:
                source_id = covered_sources.get(node.get("id"))
                data = {**{key: value for key, value in node.items() if key not in {"id", "kind", "audit_id"}},
                        "finding_id": citation_owners.get(source_id), "source_id": source_id,
                        "commit": report.get("commit"), "source_sha256": report.get("test_results_sha256")}
                lines.extend(_data_lines(data, labels=_DATA_LABELS, english=english))
        spectrum = report.get("test_spectrum")
        ranking = spectrum.get("ranking", []) if isinstance(spectrum, dict) else []
        locations = {}
        if isinstance(ranking, list):
            for item in ranking:
                if isinstance(item, dict) and isinstance(item.get("path"), str) and type(item.get("line")) is int:
                    locations[item["path"], item["line"]] = item
        additional = []
        for node in nodes:
            if (isinstance(node, dict) and node.get("kind") == "source_quote" and node.get("role")
                    and node.get("id") in citation_owners):
                item = locations.get((node.get("path"), node.get("line")))
                if item is not None:
                    additional.append((node, item))
        if additional:
            lines.extend(["", say("### Cobertura de referências adicionais"),
                          say("Relação calculada pelo caminho e pela linha da citação a partir do relatório; "
                              "não altera a raiz do grafo. Confira a integridade do relatório na seção do grafo. "
                              "Cobertura não comprova a hipótese.")])
            for node, item in additional:
                data = {**item, "finding_id": citation_owners[node["id"]], "source_id": node["id"],
                        "commit": report.get("commit"), "source_sha256": report.get("test_results_sha256")}
                lines.extend(_data_lines(data, labels=_DATA_LABELS, english=english))
        relations = {edge.get("from"): edge for edge in graph["edges"] if isinstance(edge, dict)}
        finding_ids = {finding.get("finding_id") for finding in findings if isinstance(finding, dict)
                       and isinstance(finding.get("finding_id"), str)} if isinstance(findings, list) else set()
        alternative_owners = {edge.get("from"): edge.get("to") for edge in graph["edges"]
                              if isinstance(edge, dict) and edge.get("relation") == "alternative_to"
                              and edge.get("to") in finding_ids}
        for node in records:
            relation = relations.get(node["id"], {})
            target = relation.get("to")
            owner = target if target in finding_ids else alternative_owners.get(target)
            lines.extend(["", f"### {say('Registro')} {value(node['id'])}",
                          row("Tipo", node.get("kind")), row("Origem declarada", node.get("source")),
                          row("Relação", relation.get("relation")), row("Destino", target),
                          row("Achado associado", owner), row("Declaração", node.get("text"))])
            if "tested_commit" in node:
                lines.append(row("Commit pós-correção declarado", node["tested_commit"]))
            if "receipt" in node:
                lines.append(say("- Recibo importado:"))
                lines.extend(_data_lines(node["receipt"], "  ", labels=_DATA_LABELS, english=english))
            else:
                lines.append(say("- Recibo estruturado: não informado."))
    if investigation is not None:
        if not isinstance(investigation, dict):
            raise ValueError("A investigação deve ser um objeto.")
        lines.extend(["", say("## Contexto de investigação"), say("Origem: registro fornecido da investigação; "
                      "esta exportação não verifica suas declarações.")])
        lines.extend(_data_lines(investigation, english=english))

    lines.extend(["", say("## Limitações"), say("- Inspeção estática e parcial; registros importados não comprovam por si só comportamento ou risco.")])
    limitations = report.get("limitations")
    if isinstance(limitations, list):
        lines.extend(f"- {_item(i18n.tr(limit) if local and screen else limit)}" for limit in limitations)
        if not limitations:
            lines.append(say("- Nenhuma limitação adicional registrada."))
    else:
        lines.append(say("- Limitações adicionais não informadas."))
    return "\n".join(lines) + "\n"


def _within_scope(path: str, scope: str) -> bool:
    return scope == "." or path == scope or path.startswith(scope + "/")


def _valid_path(path) -> bool:
    return (isinstance(path, str) and bool(path) and "\\" not in path and "\0" not in path
            and not path.startswith("/") and not ntpath.splitdrive(path)[0]
            and all(part not in {"", ".", ".."} for part in path.split("/")))


def source_digests(report):
    """Read a sealed local manifest without trusting it to authorize new paths."""
    if report.get("provider") != "local" or report.get("method") not in LOCAL_METHODS or "forensics" not in report:
        return None
    evidence = report["forensics"]
    if not isinstance(evidence, dict) or not isinstance(evidence.get("files"), list):
        raise ValueError("Inventário de fontes inválido.")
    scope = _scope(report.get("scope"))
    originals = {}
    for item in evidence["files"]:
        if not isinstance(item, dict):
            raise ValueError("Referência de fonte inválida.")
        path, digest = item.get("path"), item.get("sha256")
        if (not _valid_path(path) or not _within_scope(path, scope) or path in originals
                or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)):
            raise ValueError("Caminho ou SHA-256 inválido na análise local.")
        originals[path] = digest
    return originals


def _compare_sources(originals, files):
    rows = []
    for path in sorted(originals.keys() & files.keys()):
        current = hashlib.sha256(files[path].encode("utf-8")).hexdigest()
        status = "unchanged" if current == originals[path] else "changed"
        rows.append({"path": path, "status": status, "original_sha256": originals[path], "current_sha256": current})
    changed = sum(row["status"] == "changed" for row in rows)
    return {"files": rows, "unchanged": len(rows) - changed, "changed": changed,
            "unavailable": len(originals) - len(rows)}


def compare_evidence(report: dict, snapshot) -> dict:
    """Compare recorded quotes with a supplied snapshot, without I/O or state changes.

    A unique literal occurrence is located on its original or a different line.
    Multiple occurrences are ambiguous, including overlaps and repetitions on the
    original line. Missing files are outside coverage; absent quotes are only
    changed evidence, never a verdict on the underlying observation.
    """
    if not isinstance(report, dict):
        raise ValueError("report must be an object")
    repository = report.get("repository")
    try:
        current_repository = os.fspath(snapshot.repo)
        current_commit = snapshot.commit
        current_scope = _scope(snapshot.scope)
        files = snapshot.files
        skipped = snapshot.skipped
    except (AttributeError, TypeError):
        raise ValueError("invalid snapshot") from None
    if (not isinstance(repository, str) or not os.path.isabs(repository)
            or not isinstance(current_repository, str) or not os.path.isabs(current_repository)
            or os.path.normcase(os.path.normpath(repository)) != os.path.normcase(os.path.normpath(current_repository))):
        raise ValueError("snapshot repository differs from report repository")
    original_commit = report.get("commit")
    original_scope = _scope(report.get("scope"))
    if not isinstance(original_commit, str) or not original_commit or not isinstance(current_commit, str) or not current_commit:
        raise ValueError("both commits must be recorded")
    if (not isinstance(files, dict) or not all(_valid_path(path) and isinstance(text, str) for path, text in files.items())
            or not isinstance(skipped, dict) or not all(isinstance(key, str) and type(count) is int and count >= 0
                                                       for key, count in skipped.items())):
        raise ValueError("invalid snapshot coverage")
    findings = report.get("findings")
    if not isinstance(findings, list):
        raise ValueError("findings must be a list")

    context = report.get("context_selection")
    configs = context.get("configs", []) if isinstance(context, dict) else []
    configs = {path for path in configs if _valid_path(path)} if isinstance(configs, list) else set()

    def covered(path):
        return _within_scope(path, current_scope) or path in configs

    # The local AST records physical source lines; extra references keep their existing rules.
    local_ast = report.get("provider") == "local" and report.get("method") in LOCAL_METHODS
    originals = source_digests(report)
    # A current source can become private even if the saved review only recorded quotes.
    skipped = dict(skipped)
    visible = {}
    for path, source in files.items():
        if not covered(path) or originals is not None and path not in originals:
            continue
        if privacy_flags({path: source}):
            skipped["privacy"] = skipped.get("privacy", 0) + 1
        else:
            visible[path] = source
    files = visible

    def compare_quote(evidence, *, local_primary=False):
        path, line, quote = evidence.get("path"), evidence.get("line"), evidence.get("quote")
        if (not _valid_path(path) or type(line) is not int or line < 1 or not isinstance(quote, str)
                or not quote.strip() or "\0" in quote or (not local_primary and len(quote.splitlines()) != 1)
                or "\n" in quote or "\r" in quote):
            raise ValueError("invalid finding evidence")
        matching_lines = []
        occurrences = 0
        if not covered(path) or path not in files:
            status = "out_of_coverage"
        else:
            for number, source_line in enumerate(physical_lines(files[path]), 1):
                position = source_line.find(quote)
                if position < 0:
                    continue
                matching_lines.append(number)
                while position >= 0:
                    occurrences += 1
                    position = source_line.find(quote, position + 1)
            if occurrences > 1:
                status = "ambiguous"
            elif occurrences == 0:
                status = "evidence_changed"
            elif matching_lines[0] == line:
                status = "same_line"
            else:
                status = "moved_line"
        return {"path": path, "original_line": line, "quote": quote, "status": status,
                "matching_lines": matching_lines, "matching_occurrences": occurrences}

    compared = []
    for finding in findings:
        if not isinstance(finding, dict):
            raise ValueError("each finding must be an object")
        item = {"finding_id": finding.get("finding_id"), **compare_quote(finding, local_primary=local_ast)}
        if "references" in finding:
            references = finding["references"]
            if not isinstance(references, list) or len(references) > 8:
                raise ValueError("invalid finding references")
            item["references"] = []
            seen = {(finding["path"], finding["line"], finding["quote"])}
            for reference in references:
                if (not isinstance(reference, dict) or set(reference) != {"role", "path", "line", "quote"}
                        or reference["role"] not in ("source", "sink", "guard", "call", "definition", "context")):
                    raise ValueError("invalid finding reference")
                result = compare_quote(reference)
                location = (result["path"], result["original_line"], result["quote"])
                if location in seen:
                    raise ValueError("duplicate finding reference")
                seen.add(location)
                item["references"].append({"role": reference["role"], **result})
        compared.append(item)

    return {
        "audit_id": report.get("audit_id"), "repository": repository,
        "original_commit": original_commit, "current_commit": current_commit,
        "original_scope": original_scope, "current_scope": current_scope,
        **({"source_comparison": _compare_sources(originals, files)} if originals is not None else {}),
        "coverage": {"submitted": sorted(files),
                     "skipped": dict(sorted(skipped.items()))},
        "limitations": [
            *(["Os hashes cobrem apenas os arquivos originais disponíveis e autorizados em HEAD. "
               "Indisponibilidade não confirma remoção."] if originals is not None else []),
            "A comparação verifica apenas a presença literal no snapshot fornecido, sem executar o alvo.",
            "Evidência alterada ou fora da cobertura não demonstra correção da hipótese.",
            "Ocorrências repetidas impedem associar a citação a uma única localização.",
        ],
        "findings": compared,
    }
