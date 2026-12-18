"""Command-line orchestration, evidence checks and report export."""
from __future__ import annotations

import contextlib
from contextlib import nullcontext
from datetime import datetime, timezone
from difflib import get_close_matches
from functools import partial
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys

from review_ledger.models import LedgerError

from . import claude_code, cli_views, sarif, theme
from .claims import claim_graph
from .cli_help import Parser
from .integrity import verify_seal
from .slicing import committed_slice, physical_lines
from .static_rules import BY_ID, catalog
from .triage import analyze
from .validation import minimize, ochiai
from .codex import review
from .commands import COMMANDS, ENGLISH_COMMANDS, PORTUGUESE_NAMES, command_name, english_alias, parse_command
from .conversation import ChatSettings, Conversation, GitScope
from .display import ErrorContext, human_error, kilobytes, print_answer, safe_text
from .ledger import audit_attempt, load, recent_attempts, save
from .locking import audit_lock
from .local_tools import _read_json, benchmark, benchmark_cases, doctor, package_version
from .planning import inventory_order, plan
from .policy import policy_for, set_policy
from .privacy import display_path, privacy_flags
from .inspection import audit_markdown
from .reporting import compare_evidence
from .retrieval import search_index
from .provenance import digest, finish, require_identity
from .review import AUDIT_PROVIDERS, DEFAULT_MODELS, DESTINATIONS, SKILLS, TIMEOUT_SECONDS, ProviderError, render_prompt, unique_object, validate_settings
from .snapshot import _scope, inventory, read_inventory, repository_root
from .workflow import prior_coverage, prior_git_blobs, status, transition


DEFAULT_MODEL = DEFAULT_MODELS["codex"]
_AUTHORIZE_ANALYSIS = "Para analisar outro repositório, acrescente --authorized (confirma que você pode ler esse código)."


def _choices(values) -> str:
    """Human list of argparse choices for a help text: "a, b ou c"."""
    values = list(values)
    return values[0] if len(values) == 1 else ", ".join(values[:-1]) + " ou " + values[-1]


def _build_parser() -> Parser:
    parser = Parser(prog="anaconda", allow_abbrev=False)
    parser.add_argument("--version", action="version", version="%(prog)s " + (package_version() or "(checkout local)"),
                        help="mostrar a versão e sair")
    parser.add_argument("words", nargs="*", metavar="TEXTO", help="comando da sessão ou pergunta ao modelo")

    mode = parser.section("Modos (escolha um)").add_mutually_exclusive_group()
    mode.add_argument("--console", action="store_true", help="abrir uma sessão e aplicar um comando inicial opcional")
    mode.add_argument("--doctor", action="store_true", help="conferir a instalação local")
    mode.add_argument("--skills", action="store_true", help="listar os focos de revisão disponíveis")
    mode.add_argument("--rules", action="store_true", help="listar regras AST locais")
    mode.add_argument("--attempts", nargs="?", const="", metavar="ATTEMPT_ID",
                      help="consultar as últimas 100 tentativas de revisão e recibos de conversa do perfil ou um ID")
    mode.add_argument("--report", metavar="AUDIT_ID", help="recuperar relatório salvo")
    mode.add_argument("--status", metavar="FINDING_ID", help="consultar estado e histórico")
    mode.add_argument("--transition", metavar="FINDING_ID", help="registrar decisão humana")
    mode.add_argument("--claims", metavar="AUDIT_ID", help="consultar o grafo de hipóteses: o que foi suspeitado, com quais evidências e decisões")
    mode.add_argument("--verify-evidence", metavar="AUDIT_ID", help="verificar a integridade do relatório")
    mode.add_argument("--minimize", type=Path, metavar="JSON", help="reduzir um caso com resultados registrados")
    mode.add_argument("--ochiai", type=Path, metavar="JSON", help="classificar linhas pela cobertura importada (Ochiai: quanto mais testes "
                           "reprovados passam pela linha, maior a nota)")
    mode.add_argument("--benchmark", type=Path, metavar="RESULTADOS_JSON", help="pontuar resultados offline")
    mode.add_argument("--benchmark-cases", action="store_true", help="mostrar os casos do corpus sem o gabarito")

    action = parser.section("Ações no repositório (escolha uma)").add_mutually_exclusive_group()
    action.add_argument("--plan", action="store_true", help="planejar em modo offline")
    action.add_argument("--privacy", action="store_true", help="avaliar localmente o lote que seria enviado")
    action.add_argument("--analyze", action="store_true", help="registrar uma análise AST local pelo catálogo de regras")
    action.add_argument("--index", action="store_true", help="listar o inventário autorizado sem ler o conteúdo")
    action.add_argument("--search", metavar="CONSULTA", help="search text, calls:NAME or callers:NAME in the local commit")
    action.add_argument("--compare", metavar="AUDIT_ID", help="conferir citações salvas contra HEAD")
    action.add_argument("--policy", action="store_true", help="consultar política de escopo do perfil")
    action.add_argument("--set-policy", action="store_true", help="substituir política de escopo do repositório")
    action.add_argument("--prompt", metavar="TEXTO", help="enviar uma pergunta e imprimir a resposta")

    repo = parser.section("Repositório e seleção")
    repo.add_argument("--repo", type=Path, metavar="CAMINHO", help="repositório Git da operação ou do console")
    repo.add_argument("--scope", metavar="CAMINHO", help="arquivo ou diretório relativo ao repositório em HEAD")
    repo.add_argument("--authorized", action="store_true",
                      help="confirmar autorização do escopo e, na auditoria online, do envio ao provedor")
    repo.add_argument("--include-config", action="store_true",
                      help="incluir uma configuração explícita de HEAD ou .github/workflows")
    repo.add_argument("--target", action="append", metavar="CAMINHO",
                      help="priorizar um arquivo da hipótese e suas dependências locais")
    repo.add_argument("--config-path", action="append", metavar="CAMINHO",
                      help="acrescentar uma configuração literal à seleção do commit")
    repo.add_argument("--case-id", metavar="ID", help="usar o contexto e o orçamento de uma investigação persistida")

    local = parser.section("Análise local")
    local.add_argument("--review-bytes", type=int, metavar="BYTES", help="orçamento em bytes de fonte da análise AST")
    local.add_argument("--rule", choices=BY_ID, action="append", metavar="REGRA",
                       help=f"restringir regras da análise ({_choices(BY_ID)}), repetível")
    local.add_argument("--test-results", type=Path, metavar="ARQUIVO_JSON", help="usar cobertura de testes do mesmo commit na análise")
    local.add_argument("--slice", type=int, metavar="LINHA", help="isolar o contexto de uma linha Python ou Java no escopo")

    provider = parser.section("Revisão e provedor")
    provider.add_argument("--provider", choices=DEFAULT_MODELS, default="codex", metavar="PROVEDOR",
                          help=f"provedor da revisão: {_choices(DEFAULT_MODELS)} (padrão codex)")
    provider.add_argument("--model", metavar="MODELO", help="modelo solicitado ao provedor")
    provider.add_argument("--skill", choices=SKILLS, metavar="FOCO",
                          help="foco aplicado à revisão; veja os focos disponíveis com --skills")
    provider.add_argument("--budget-bytes", "--budget-tokens", dest="budget_tokens", metavar="BYTES", type=int,
                          default=32_000, help="reserva do prompt local, uma unidade por byte UTF-8 (padrão 32000)")
    provider.add_argument("--blue", action="store_true",
                          help="solicitar o programa oficial Daybreak Blue do Codex (acesso especial da conta; "
                               "o provedor confirma a habilitação)")
    provider.add_argument("--expect-selection", metavar="SHA256",
                          help="enviar somente o lote e destino identificados pela prévia --privacy")

    lens = parser.section("Lentes")
    lens.add_argument("--lente", "--lens", action="append", metavar="ID",
                      help="aplicar a lente de uma família ou CWE à revisão, repetível")
    lens.add_argument("--lentes-auto", "--auto-lenses", action="store_true",
                      help="selecionar lentes pelos sinais do inventário autorizado")
    lens.add_argument("--cobertura", "--coverage", action="store_true", help="com lentes: mostrar a cobertura do catálogo")

    policy = parser.section("Política de envio")
    policy.add_argument("--allow-path", action="append", metavar="CAMINHO", help="caminho relativo permitido na política, repetível")
    policy.add_argument("--deny-path", action="append", metavar="CAMINHO", help="caminho relativo excluído da política, repetível")
    policy.add_argument("--send-mode", choices=("allow", "deny"), metavar="MODO",
                        help="política de envio ao provedor: allow ou deny")

    decisions = parser.section("Decisões e patches")
    decisions.add_argument("--to", metavar="ESTADO", help="estado solicitado pelo operador")
    decisions.add_argument("--note", metavar="NOTA", help="justificativa da transição")
    decisions.add_argument("--testes", "--tests", action="append", metavar="CAMINHO",
                           help="com implementar: alvo pytest extra a rodar após revisão em /aplicar, repetível")
    decisions.add_argument("--yes-i-reviewed", metavar="PATCH_ID",
                           help="com aplicar: confirmar sem terminal interativo repetindo o ID completo do patch")

    output = parser.section("Saída e dados")
    output.add_argument("--format", choices=("json", "markdown", "text", "sarif"), metavar="FORMATO",
                        help="formato de saída: json, markdown, text ou sarif")
    output.add_argument("--ledger-dir", type=Path, default=Path(".anaconda"), metavar="DIRETORIO",
                        help="pasta onde o ANACONDA guarda as análises (padrão: .anaconda no diretório atual)")
    output.add_argument("--evidence-file", type=Path, metavar="ARQUIVO_JSON", help="incluir registros de evidência em --claims")
    output.add_argument("--expected-root", metavar="RAIZ", help="comparar a raiz Merkle (impressão digital do relatório salvo) com uma cópia "
                             "independente")
    return parser


def _fail(text: str) -> None:
    """Runtime error line on stderr: the legacy text in plain mode, a red mark in rich mode."""
    if theme.mode(sys.stderr).rich:
        theme.emit(theme.Note(text, kind="error"), stream=sys.stderr)
    else:
        print(text, file=sys.stderr)


def _text(value, max_chars):
    return isinstance(value, str) and 0 < len(value) <= max_chars and bool(value.strip()) and "\0" not in value


def _public_preview(value):
    """Mask recognized tokens in display values throughout unsealed plan, index and policy JSON."""
    if isinstance(value, str):
        return display_path(value)
    if isinstance(value, list):
        return [_public_preview(item) for item in value]
    if isinstance(value, dict):
        return {key: _public_preview(item) for key, item in value.items()}
    return value


def verify(answer: dict, files: dict[str, str]) -> None:
    """Only matching source references are verified. Observations remain hypotheses."""
    if not isinstance(answer, dict) or set(answer) != {"summary", "findings", "limitations"}:
        raise ValueError("A resposta deve conter summary, findings e limitations.")
    limits = answer["limitations"]
    if (not _text(answer["summary"], 4000) or not isinstance(limits, list) or len(limits) > 16
            or not all(_text(limit, 2000) for limit in limits)):
        raise ValueError("Resumo ou limitações inválidos.")
    findings = answer["findings"]
    if not isinstance(findings, list) or len(findings) > 32:
        raise ValueError("Lista de observações inválida.")

    def citation(item):
        path, n, quote = item["path"], item["line"], item["quote"]
        if (not _text(path, 2048) or path not in files or type(n) is not int or
                not _text(quote, 2000) or len(quote.splitlines()) != 1 or "\n" in quote or "\r" in quote):
            raise ValueError("Observação sem citação válida dentro do escopo.")
        lines = physical_lines(files[path])
        if n < 1 or n > len(lines) or quote not in lines[n - 1]:
            raise ValueError("A citação não corresponde à linha indicada no commit.")
        return path, n, quote

    for item in findings:
        required = {"path", "line", "quote", "observation", "recommendation"}
        optional = {"references", "cause", "impact", "preconditions"}
        if not isinstance(item, dict) or not required <= set(item) or set(item) - required - optional:
            raise ValueError("Campos de uma observação inválidos.")
        if not _text(item["observation"], 4000) or not _text(item["recommendation"], 4000):
            raise ValueError("Observação sem citação válida dentro do escopo.")
        if any(item.get(field) is not None and not _text(item[field], 4000) for field in ("cause", "impact")):
            raise ValueError("Causa ou impacto inválido.")
        preconditions = item.get("preconditions", [])
        if (not isinstance(preconditions, list) or len(preconditions) > 8
                or not all(_text(condition, 2000) for condition in preconditions)):
            raise ValueError("Condições prévias inválidas.")
        seen = {citation(item)}
        references = item.get("references", [])
        if not isinstance(references, list) or len(references) > 8:
            raise ValueError("Lista de referências inválida.")
        for reference in references:
            if (not isinstance(reference, dict) or set(reference) != {"role", "path", "line", "quote"}
                    or reference["role"] not in ("source", "sink", "guard", "call", "definition", "context")):
                raise ValueError("Referência inválida.")
            location = citation(reference)
            if location in seen:
                raise ValueError("Referência duplicada.")
            seen.add(location)


def _select_review(repo, data_dir, index, targets, configs, budget, render):
    if targets or configs:
        from .hypothesis import selection_context
        selected, context = selection_context(repo, index, targets, configs, data_dir, budget, render)
        planning = {key: context[key] for key in ("budget_tokens", "instructions_reserve_bytes", "prompt_reserve_bytes")}
        details = {key: value for key, value in context.items() if key not in {"git_blobs", "digests"}}
        base = {"context_selection": details, "eligible_count": context["eligible_count"], "read_count": context["read_count"],
                "planning": planning}
        return selected, base, context["skipped"], context["digests"], context["git_blobs"]

    history = prior_git_blobs(data_dir, str(index.repo), index.entries)
    available = budget - len(render({}).encode("utf-8"))
    order = [path for path in inventory_order(index.entries, history) if index.entries[path].size <= available]
    snap = read_inventory(index, order)
    previous = prior_coverage(data_dir, str(index.repo), paths=list(snap.files))
    selected, planning = plan(snap.files, budget, previous, render, scope=index.scope)
    digests = planning.pop("digests")
    skipped = dict(snap.skipped)
    budget_skips = len(index.entries) - len(order) + len(snap.files) - len(selected)
    if budget_skips:
        skipped["prompt_budget"] = budget_skips
    base = {"eligible_count": len(index.entries), "read_count": len(snap.files), "planning": planning}
    return selected, base, skipped, digests, {p: index.entries[p].oid for p in selected}


def _lens_ids(values) -> list[str]:
    if not values:
        return []
    from . import lenses  # lazy: the lens catalog is large and most commands never read it
    try:
        return list(dict.fromkeys(lenses.lens(value).id for value in values or ()))
    except KeyError as exc:
        raise ValueError(exc.args[0]) from None


def _lens_selection(index) -> tuple[list[str], dict, bool]:
    """Run lens selection over the already authorized inventory, read locally from HEAD."""
    from . import lenses
    choice = lenses.select(read_inventory(index, list(index.entries)).files)
    shown = {"lentes": [{"lente": item.id, "sinais": [f"{s.path}:{s.line} ({s.role})"
                                                     for s in choice.signals_by_lens[item.id]]}
                        for item in choice.lenses],
             "omitidas": list(choice.omitted), "indice": choice.index}
    return [item.id for item in choice.lenses], shown, choice.index


def _prompt_focus(case_focus, lens_ids, use_index):
    text = ""
    if lens_ids or use_index:
        from . import lenses
        text = lenses.focus([lenses.lens(i) for i in lens_ids], index=use_index)
    focus = {**(case_focus or {}), **({"lentes": text} if text else {})}
    return focus or None


def _repository_action(args):
    if not args.authorized:
        if args.analyze:
            raise ValueError(_AUTHORIZE_ANALYSIS)
        raise ValueError("Informe --authorized para usar o repositório indicado.")
    root = repository_root(args.repo)
    if args.set_policy:
        if args.repo.resolve() != root:
            raise ValueError("Informe a raiz Git em --repo para configurar a política.")
        if not args.allow_path or args.send_mode is None:
            raise ValueError("Para substituir a política, informe --allow-path e --send-mode.")
        with audit_lock(args.ledger_dir):
            policy = set_policy(args.ledger_dir, root, args.allow_path, args.deny_path or [], args.send_mode == "allow")
        return {"repository": str(root), "policy": policy.as_dict()}

    offline = (args.analyze or args.plan or args.privacy or args.index or args.policy
               or args.compare is not None or args.search is not None)
    with nullcontext() if offline and not args.analyze else audit_lock(args.ledger_dir):
        policy = policy_for(args.ledger_dir, root)
        if args.policy:
            return {"repository": str(root), "policy": policy.as_dict()}
        if not offline and not policy.allow_send:
            raise ValueError("A política deste repositório bloqueia o envio ao provedor.")
        scope = args.scope
        authorized_repo = args.repo
        targets, configs = args.target or [], args.config_path or []
        case = None
        case_focus = None
        capacity = []
        budget = args.budget_tokens
        if args.case_id:
            from . import investigations
            case = investigations.audit_context(args.ledger_dir, args.repo, args.case_id)
            capacity = case["capacity_blockers"]["analysis" if args.analyze else "review"]
            if args.analyze and capacity:
                raise ValueError("Limite de registros do caso excedido: " + ", ".join(capacity))
            scope = _scope(scope) if scope is not None else case["scope"]
            if scope != case["scope"] and not (args.analyze and PurePosixPath(scope).is_relative_to(case["scope"])):
                raise ValueError("O escopo deve corresponder ao da investigação.")
            authorized_repo = root / case["authorized_directory"]
            targets = list(dict.fromkeys([*case["targets"], *targets]))
            configs = list(dict.fromkeys([*case["configs"], *configs]))
            case_focus = {key: case[key] for key in ("hypothesis", "contract")}
            prompt_budget = case["budget_status"]["prompt_bytes"]
            if prompt_budget["limit"] is not None:
                budget = min(budget, prompt_budget["remaining"] or 0)
        original = None
        if args.compare is not None:
            original = load(args.ledger_dir, args.compare)
            if root != Path(original["repository"]) or (scope is not None and _scope(scope) != original["scope"]):
                raise ValueError("A comparação usa o repositório e o escopo registrados na auditoria.")
            scope = original["scope"]
        if not scope:
            raise ValueError("Informe --scope para selecionar arquivos do commit.")
        if not policy.includes(scope):
            raise ValueError("O escopo solicitado está fora da política deste repositório.")
        include_config = original.get("include_config", False) if original is not None else args.include_config
        index = inventory(authorized_repo, scope, missing_ok=original is not None, permits=policy.includes,
                          include_config=include_config)
        if index.repo != root:
            raise ValueError("A raiz Git mudou durante a seleção. Repita a operação.")
        if args.search is not None:
            return search_index(index, args.search)
        stamp = {"repository": str(root), "commit": index.commit, "scope": index.scope}
        if case is not None:
            if case["commit"] != index.commit:
                raise ValueError("O commit mudou durante a seleção. Retome a investigação antes de continuar.")
            stamp["investigation_id"] = args.case_id
        if include_config:
            stamp["include_config"] = True
        if args.analyze:
            review_bytes = args.review_bytes if args.review_bytes is not None else 32000
            if case:
                allowance = case["budget_status"]["analyzed_bytes"]
                if allowance["limit"] is not None:
                    if not allowance["remaining"]:
                        raise ValueError("Orçamento acumulado indisponível ou esgotado: analyzed_bytes")
                    review_bytes = min(review_bytes, allowance["remaining"])
            local_targets = [p for p in targets if p.casefold().endswith(".py") and PurePosixPath(p).is_relative_to(scope)]
            report = analyze(index, policy, args.ledger_dir, budget=review_bytes, required=local_targets,
                             investigation_id=args.case_id, rule_ids=args.rule, results_path=args.test_results,
                             cache=args.ast_cache)
            if case:
                investigations.link_audit(args.ledger_dir, args.repo, case["id"], report["audit_id"],
                                          request_id=report["audit_id"])
            return report
        if args.index:
            return {**stamp, "mode": "offline_index", "eligible_count": len(index.entries), "skipped": index.skipped,
                    "files": [{"path": p, "oid": e.oid, "bytes": e.size} for p, e in index.entries.items()]}
        if original is not None:
            cited = {ref["path"] for finding in original["findings"]
                     for ref in (finding, *finding.get("references", []))}
            configs = original.get("context_selection", {}).get("configs", [])
            if configs:
                from .hypothesis import composite_inventory
                index, _ = composite_inventory(args.repo, index, configs, args.ledger_dir, missing_ok=True)
            snap = read_inventory(index, sorted(index.entries, key=lambda p: p not in cited))
            return compare_evidence(original, snap)
        lens_ids, lens_selection, use_index = _lens_ids(args.lente), None, False
        if args.lentes_auto:
            selected_ids, lens_selection, use_index = _lens_selection(index)
            lens_ids = list(dict.fromkeys([*lens_ids, *selected_ids]))
        prompt_focus = _prompt_focus(case_focus, lens_ids, use_index)
        review_options = {"skill": args.skill}
        if prompt_focus is not None:
            review_options["case_focus"] = prompt_focus
        render = partial(claude_code.audit_prompt if args.provider == "claude-code" else render_prompt, **review_options)
        selected, selection, skipped, digests, git_blobs = _select_review(
            authorized_repo, args.ledger_dir, index, targets, configs, budget, render)
        destination = {"provider": AUDIT_PROVIDERS[args.provider],
                       "model": args.model, "skill": args.skill,
                       "access_program_requested": "daybreak_blue" if args.blue else "default"}
        base = {**stamp, **destination, **selection, "harness": "ANACONDA"}
        partial_selection = bool(skipped or selection.get("context_selection", {}).get("omissions")
                                 or len(selected) < selection["eligible_count"])
        base["selection_status"] = "partial" if partial_selection else "selected_scope"
        if case_focus is not None:
            base["investigation_focus"] = case_focus
        if lens_ids:
            base["lenses"] = lens_ids
        if lens_selection is not None:
            base["lens_selection"] = lens_selection
        capability = {"serving_model_metadata": "unavailable" if args.provider == "codex" else "checked_on_response"}
        source_bytes = sum(len(source.encode("utf-8")) for source in selected.values())
        exhausted = []
        if case is not None:
            planned_bytes = {"source_bytes": source_bytes, "prompt_bytes": selection["planning"]["prompt_reserve_bytes"]}
            for metric, budget_state in case["budget_status"].items():
                if budget_state["limit"] is None or metric == "analyzed_bytes":
                    continue
                required = planned_bytes.get(metric, 1)
                if budget_state["remaining"] is None or budget_state["remaining"] < required:
                    exhausted.append(metric)
            base["investigation_budget"] = case["budget_status"]
        if args.plan:
            return {**base, **capability, "mode": "offline_plan", "selected": list(selected), "skipped": skipped,
                    "exhausted_budgets": exhausted, **({"capacity_blockers": capacity} if capacity else {})}
        flags = privacy_flags(selected)
        if prompt_focus:
            flags.extend(privacy_flags({"investigation.txt": "\n".join(prompt_focus.values())}))
        # Bind a preview to the exact destination, revision and ordered prompt.
        selection_id = digest([stamp, destination, policy.as_dict(), render(selected), selection.get("context_selection")])
        if args.privacy:
            return {**stamp, "repository": display_path(stamp["repository"]), "scope": display_path(index.scope),
                    **destination, **capability, "mode": "offline_privacy", "selected": [display_path(p) for p in selected],
                    "skipped": skipped, "selection_status": base["selection_status"], "exhausted_budgets": exhausted,
                    "selection_id": selection_id,
                    "flags": flags, **({"capacity_blockers": capacity} if capacity else {}),
                    "allowed_to_send": bool(selected) and policy.allow_send and not flags and not exhausted and not capacity}
        if capacity:
            raise ValueError("Limite de registros do caso excedido: " + ", ".join(capacity))
        if exhausted:
            raise ValueError("Orçamento acumulado indisponível ou esgotado: " + ", ".join(exhausted))
        if flags:
            raise ValueError("Envio bloqueado pela verificação de privacidade. Consulte --privacy ou /privacidade.")
        if not selected:
            raise ValueError("Nenhuma fonte cabe no escopo e orçamento. Omissões: " + json.dumps(skipped))
        if args.expect_selection is not None and selection_id != args.expect_selection:
            raise ValueError("O lote, o commit ou o destino mudou. Confira uma nova prévia antes de enviar.")
        started = datetime.now(timezone.utc).isoformat()
        execution = {"requested_model": args.model, "prompt_bytes": selection["planning"]["prompt_reserve_bytes"],
                     "request_configuration_sha256": digest([destination, budget, policy.as_dict()])}
        with audit_attempt(args.ledger_dir, selection_id=selection_id, commit=index.commit,
                           provider=destination["provider"], model=args.model, started_at=started, execution=execution) as attempt_id:
            if case is not None:
                investigations.register_attempt(args.ledger_dir, args.repo, args.case_id, attempt_id, request_id=attempt_id)
            if args.provider == "claude-code":
                reply = claude_code.review(selected, args.model, **review_options, authorized=args.authorized)
            else:
                reply = review(selected, args.model, args.blue, **review_options)
            finish(reply, args.model)
            usage = reply.usage
            execution.update(reply.execution, usage=usage)
            require_identity(args.model, execution)
            try:
                answer = json.loads(reply.text, object_pairs_hook=unique_object)
            except (ValueError, RecursionError):
                raise ProviderError("invalid_response", "O cliente oficial devolveu um relatório JSON inválido.") from None
            try:
                verify(answer, selected)
            except ValueError as exc:
                raise ProviderError("invalid_response", str(exc)) from None
            report = save(args.ledger_dir, {
                **base, "provider_execution": {**execution, "outcome": "completed"},
                "selection_id": selection_id, "started_at": started,
                "finished_at": datetime.now(timezone.utc).isoformat(),
                "timeout_seconds": TIMEOUT_SECONDS, "provider_usage": usage, "method": "static_inspection",
                "policy": policy.as_dict(), "evidence_check": "literal_source_line", "coverage": {
                    "submitted": list(selected), "skipped": skipped, "digests": digests,
                    "git_blobs": git_blobs,
                    "source_bytes": source_bytes,
                }, **answer,
            }, attempt_id=attempt_id)
        if case is not None:
            investigations.link_audit(args.ledger_dir, args.repo, args.case_id, report["audit_id"], request_id=report["audit_id"])
        return report


def _sent_summary(result: dict, provider: str) -> str:
    """``enviado ao Codex CLI: 2 arquivos · 4,2 KB · commit abc123def456`` (the prompt size, as sent)."""
    count = len(result["selected"])
    parts = [f"{count} {'arquivo' if count == 1 else 'arquivos'}"]
    if isinstance(result.get("prompt_bytes"), int):
        parts.append(kilobytes(result["prompt_bytes"]))
    if result.get("commit"):
        parts.append(f"commit {safe_text(result['commit'][:12])}")
    return f"enviado ao {DESTINATIONS.get(provider, provider)}: " + " · ".join(parts)


TYPO_CUTOFF = 0.75  # "analizar" -> "analisar"; "como funciona" stays a question
TYPO_MAX_WORDS = 3
_HELP_FLAGS = ("-h", "--help")


# Never offered as the fix of a typo: they send, write or change state ("explicar" is not "aplicar").
_NOT_SUGGESTED = {"perguntar", "aplicar", "descartar", "decidir", "classificar", "implementar", "update", "limpar",
                  "exportar", "vincular", "checkpoint", "retomar", "sair", "login", "caso-criar", "caso-evento",
                  "caso-retomar", "caso-vincular", "caso-exportar"}
_ID = re.compile(r"(?:audit|finding|investigation|patch|attempt)_[0-9a-f]+|[0-9]+|[0-9a-f]*[0-9][0-9a-f]*",
                 re.IGNORECASE)


def _argument_like(word: str) -> bool:
    """A path, an option or an ID: what follows a command, not the words of a question."""
    return any(mark in word for mark in "/\\.") or word.startswith("-") or bool(_ID.fullmatch(word))


def _command_typo(text: str) -> str | None:
    """The CLI command a short line probably meant, so a typo is not sent to the model as a question.

    Accept a short command with path-like arguments. A preview may contain a whole question.
    """
    words = text.split(maxsplit=TYPO_MAX_WORDS)
    if not words or words[0].startswith(("/", "-")):
        return None
    word = words[0].casefold()
    if len(words) >= 2 and words[1].casefold() in {"preview", "prever", "tokens"}:
        expected = get_close_matches(word, ["budget", "orcamento"], n=1, cutoff=0.8)
        if expected and word != expected[0]:
            return expected[0]
    if len(words) > TYPO_MAX_WORDS or "?" in text:
        return None
    if not all(_argument_like(word) for word in words[1:]):
        return None
    names = [name[1:] for name in (*COMMANDS, *PORTUGUESE_NAMES.values())]
    names.extend(alias[1:] for alias, (name, _, _) in ENGLISH_COMMANDS.items() if name[1:] not in _NOT_SUGGESTED)
    if command_name(word)[1:] in names:
        return None
    close = get_close_matches(word, [name for name in names if name not in _NOT_SUGGESTED], n=1,
                              cutoff=TYPO_CUTOFF)
    return close[0] if close else None


class _CommandTypo(ValueError):
    """A short positional line that looks like a mistyped command: nothing is sent."""


def _reject_typo(args, question: str) -> None:
    """Right before a positional line would go to the model: stop if it looks like a mistyped command."""
    if args.prompt is None and (typo := _command_typo(question)):
        raise _CommandTypo(f"Comando desconhecido: {question.split()[0]}. Você quis dizer anaconda {typo}? "
                           'Para perguntar ao modelo, use anaconda --prompt "..."')


# Git Bash (MSYS) turns "/ajuda" into "<install root>/ajuda" before Python sees it. Only the real
# install root counts (from the MSYS environment), never a folder that merely happens to be called "git".
_MSYS_ROOT_VARIABLES = ("EXEPATH", "MSYSTEM_PREFIX", "MINGW_PREFIX")
_WINDOWS_ABSOLUTE = re.compile(r"[A-Za-z]:/")
_MSYS_SUBDIRS = {"bin", "usr", "mingw32", "mingw64", "ucrt64", "clang32", "clang64", "clangarm64"}


def _msys_roots() -> tuple[str, ...]:
    """Install roots under MSYS: each variable and, for ``.../bin`` or ``.../mingw64``, its parent."""
    if not os.environ.get("MSYSTEM"):
        return ()
    roots = []
    for variable in _MSYS_ROOT_VARIABLES:
        value = os.environ.get(variable, "").replace("\\", "/").rstrip("/")
        if not _WINDOWS_ABSOLUTE.match(value):
            continue
        roots.append(value)
        parent, _, last = value.rpartition("/")
        if last.casefold() in _MSYS_SUBDIRS and len(parent) > 2:
            roots.append(parent)
    return tuple(dict.fromkeys(roots))


def _msys_name(word: str) -> str | None:
    """The name after the install root in a Git Bash conversion of ``/name``, or None."""
    word = word.replace("\\", "/")
    for root in _msys_roots():
        rest = word[len(root) + 1:]
        if word[:len(root) + 1].casefold() == root.casefold() + "/" and re.fullmatch(r"[\w-]+", rest):
            return rest
    return None


def _undo_msys_words(words: list[str]) -> list[str]:
    """The positional words with ``/command`` restored: the first word, and the topics of ``ajuda``.

    Option values never reach here (argparse already separated them). A converted path that is not a
    command is refused before anything could be sent.
    """
    if not words:
        return words
    name = _msys_name(words[0])
    if name is None:
        first = words[0]
    elif command_name(name) in COMMANDS:
        first = "/" + name
    else:
        # Never "use anaconda NAME": an unknown NAME without slash would go to the model as a question.
        typo = _command_typo(name)
        hint = f" Você quis dizer anaconda {typo}?" if typo else ""
        raise _CommandTypo(f"Comando desconhecido: /{name}.{hint} Use anaconda ajuda para ver os comandos.")
    rest = list(words[1:])
    if command_name(first) == "/ajuda":
        rest = [f"/{topic}" if (topic := _msys_name(word)) is not None and command_name(topic) in COMMANDS
                else word for word in rest]
    return [first, *rest]


def _cli_alias(words: list[str] | None) -> list[str] | None:
    """Recognize an explicit shell verb. Leave quoted sentences and option values intact."""
    if words and len(words) > 1 and not words[0].startswith(("/", "-")):
        if english_alias(words[0]) or (command_name(words[0]) in COMMANDS and all(
                _argument_like(word) for word in words[1:])):
            return ["/" + words[0], *words[1:]]
    return words


def _command_help(argv: list[str]) -> list[str]:
    """``anaconda [opções] COMANDO ... --help`` is ``anaconda ajuda COMANDO``: the command's help, not the global one.

    The flag counts anywhere after the command; before any command it stays the global help.
    """
    flags = [index for index, word in enumerate(argv) if word in _HELP_FLAGS]
    if not flags:
        return argv
    rest = [word for word in argv if word not in _HELP_FLAGS]
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            words = _build_parser().parse_known_intermixed_args(rest)[0].words
        restored = _cli_alias(_undo_msys_words(words))
        command = parse_command(" ".join(restored)) if restored else None
    except (SystemExit, ValueError):
        return argv
    if command is None or argv.index(words[0]) > flags[-1]:
        return argv
    return ["ajuda", english_alias(restored[0]) or command[0]]


def _patch_command(args, command):
    """Gates of the patch commands: nothing is sent without --authorized, apply never uses it."""
    name = command[0] if command else None
    if args.testes and name != "/implementar":
        raise ValueError("--testes se aplica somente a anaconda implementar.")
    if args.yes_i_reviewed is not None and (name != "/aplicar"
                                            or not re.fullmatch(r"patch_[0-9a-f]{32}", args.yes_i_reviewed)):
        raise ValueError("--yes-i-reviewed se aplica somente a anaconda aplicar e exige o ID completo do patch.")
    if name == "/implementar" and not args.console:
        if not args.authorized or args.repo is None or not args.scope:
            raise ValueError("Para pedir um patch pela CLI, informe --repo, --scope e --authorized. Nada foi enviado.")
        prefix = " ".join(f"--testes={target}" for target in args.testes or ())
        return name, f"{prefix} {command[1]}".strip()
    return command


def main(argv=None, *, ast_cache=None, on_json=None) -> int:
    if argv is None:  # a real start (launcher, ``-m``, ``cli:main``): fix Git Bash pipes once, here
        from .launcher import utf8_for_msys
        utf8_for_msys()
        argv = sys.argv[1:]
    if not argv:
        from .terminal import session
        return session()

    if argv[0] == "rsi":
        from .rsi import main_cli
        return main_cli(argv[1:])

    argv = _command_help(list(argv))
    parser = _build_parser()
    args = parser.parse_intermixed_args(argv)
    try:
        args.words = _cli_alias(_undo_msys_words(args.words))
        args.ast_cache = ast_cache
        if not args.analyze and any(v is not None for v in (args.rule, args.review_bytes, args.test_results)):
            raise ValueError("--rule, --review-bytes e --test-results exigem --analyze.")
        if args.review_bytes is not None and args.review_bytes < 0:
            raise ValueError("O orçamento de revisão deve ser não negativo.")
        if (args.evidence_file is not None and not args.claims
                or args.expected_root is not None and not (args.verify_evidence or args.claims)
                or args.expected_root is not None and args.evidence_file is not None):
            raise ValueError("--evidence-file exige --claims. Para conferir uma raiz em modo de leitura, "
                             "use --expected-root com --claims ou --verify-evidence.")
        repo_action = any((args.analyze, args.plan, args.compare is not None, args.search is not None,
                           args.index, args.privacy, args.policy, args.set_policy))
        if args.slice is not None and (repo_action or args.repo is None or not args.authorized or not args.scope):
            raise ValueError("--slice exige --repo, --scope e --authorized e aceita uma pergunta opcional.")
        other_mode = any((args.attempts is not None, args.rules, args.minimize, args.ochiai, args.claims is not None,
                          args.verify_evidence is not None, args.doctor, args.skills, args.benchmark is not None, args.benchmark_cases,
                          args.report is not None, args.status is not None, args.transition is not None))
        if other_mode and args.repo is not None:
            raise ValueError("Escolha uma única operação. Este comando não aceita --repo.")
        positional = " ".join(args.words) if args.words else None
        if args.prompt is not None and positional is not None:
            raise ValueError("Use uma única pergunta e escolha uma operação por vez.")
        command = parse_command(positional) if positional is not None else None
        if args.cobertura:
            if command is None or command[0] != "/lentes" or command[1]:
                raise ValueError("--cobertura se aplica somente a anaconda lentes.")
            command = ("/lentes", "--cobertura")
        if (args.lente or args.lentes_auto) and (
                args.repo is None or args.console or positional is not None or args.prompt is not None
                or args.slice is not None or args.analyze or args.index or args.search is not None
                or args.policy or args.set_policy or args.compare is not None):
            raise ValueError("--lente e --lentes-auto se aplicam a --plan, --privacy ou à auditoria "
                             "com --repo, --scope e --authorized. No console, use /lentes e /investigar.")
        question = args.prompt if args.prompt is not None else (None if command else positional)
        if args.target or args.config_path or args.case_id is not None:
            case_commands = {"/caso", "/caso-evento", "/caso-retomar", "/caso-vincular", "/caso-exportar", "/checkpoint",
                             "/plano", "/privacidade", "/auditar", "/analisar"}
            console_context = args.console or command is not None
            if (args.repo is None or other_mode or question is not None or args.case_id == ""
                    or (args.analyze and (args.target or args.config_path))
                    or args.index or args.policy or args.set_policy or args.search is not None
                    or args.compare is not None or args.slice is not None
                    or (console_context and (args.target or args.config_path or command and command[0] not in case_commands))
                    or (not console_context and not args.authorized)):
                raise ValueError("Informe --repo e selecione uma investigação, auditoria, plano ou prévia compatível. "
                                 "Use --authorized para selecionar fontes pela CLI.")
        # An explicit question has identical consent and output semantics in both shell spellings.
        if command is not None and command[0] == "/perguntar":
            if not command[1].strip():
                raise ValueError("Use /perguntar TEXTO.")
            question, command = command[1], None
            args.prompt = question  # Explicit questions may discuss a misspelled command.
        command = _patch_command(args, command)
        if args.console or command is not None:
            if (other_mode or repo_action
                    or args.slice is not None or args.expect_selection is not None
                    or args.allow_path or args.deny_path or args.send_mode or args.to or args.note):
                raise ValueError("Escolha apenas um comando ou abra a sessão com --console.")
            if args.format not in (None, "text"):
                raise ValueError("Os comandos do console usam texto. Use as opções da CLI para exportar em outro formato.")
            if not 0 <= args.budget_tokens < 2**63:
                raise ValueError("Informe um orçamento inteiro não negativo compatível com o checkpoint.")
            model = args.model if args.model is not None else DEFAULT_MODELS[args.provider]
            validate_settings(args.provider, model, args.blue, args.skill)
            if question is not None:
                if args.authorized and (args.repo is not None or args.scope is not None) and (
                        args.repo is None or not args.scope):
                    raise ValueError("Para autorizar a pergunta inicial com fontes, informe --repo e --scope.")
                _reject_typo(args, question)
                command = ("/perguntar", question)
            if command is not None and command[0] == "/auditar" and args.authorized and (args.repo is None or not (args.scope or args.case_id)):
                raise ValueError("Para dispensar a confirmação de envio, informe --repo e --scope ou --case-id.")
            from .terminal import session
            return session(data_dir=args.ledger_dir, provider=args.provider, model=model, blue=args.blue,
                           skill=args.skill, budget=args.budget_tokens, repo=args.repo, scope=args.scope,
                           command=command, keep_open=args.console, authorized=args.authorized,
                           include_config=args.include_config, case_id=args.case_id,
                           reviewed=args.yes_i_reviewed)
        if question is not None:
            if other_mode or repo_action:
                raise ValueError("Use uma única pergunta e escolha uma operação por vez.")
            if args.provider == "claude-code" and not args.authorized:
                raise ValueError("Para enviar uma pergunta ao Claude Code, informe --authorized.")
            if args.repo is not None and not args.authorized:
                raise ValueError("Para incluir o código do repositório na pergunta, acrescente --authorized "
                                 "(confirma que você pode ler esse código).")
            if args.repo is not None and not args.scope:
                raise ValueError("Para incluir fontes na pergunta, informe também --scope.")
            if args.scope is not None and args.repo is None:
                raise ValueError("Um escopo de fontes exige --repo e --authorized.")
        elif args.repo is None and not other_mode:
            raise ValueError("Informe uma pergunta ou escolha uma operação em --help.")
        human_view = args.format is None and on_json is None and theme.mode().rich
        if args.format is None:
            args.format = "text" if question is not None else "json"
        if args.format == "text" and question is None:
            raise ValueError("O formato text exige uma pergunta.")
        if repo_action and args.repo is None:
            raise ValueError("A operação solicitada exige --repo.")
        if args.expect_selection is not None and (args.repo is None or repo_action or args.slice is not None or question is not None
                or not re.fullmatch(r"[0-9a-f]{64}", args.expect_selection)):
            raise ValueError("--expect-selection exige uma auditoria e o SHA-256 da prévia --privacy.")
        if not args.set_policy and any((args.allow_path, args.deny_path, args.send_mode)):
            raise ValueError("Alterações de política exigem --set-policy.")
        if (args.to or args.note) and not args.transition:
            raise ValueError("--to e --note exigem --transition.")
        if args.format == "sarif" and not (args.analyze or args.report):
            raise ValueError("Use SARIF com --analyze ou --report.")
        if args.format == "markdown" and not args.analyze and (args.slice is not None or repo_action or question is not None or (args.repo is None and args.report is None)):
            raise ValueError("O formato Markdown se aplica ao relatório da auditoria.")
        if args.model is None:
            args.model = DEFAULT_MODELS[args.provider]
        validate_settings(args.provider, args.model, args.blue, args.skill)
        if question is not None:
            _reject_typo(args, question)
            settings = ChatSettings(args.provider, args.model, args.blue, args.skill, args.budget_tokens)
            source = GitScope(args.repo, args.scope, args.ledger_dir, args.slice, args.include_config) if args.repo is not None else None
            result = Conversation().ask(question, settings, source, confirm=lambda _: args.authorized, data_dir=args.ledger_dir)
        elif args.slice is not None:
            result = committed_slice(GitScope(args.repo, args.scope, args.ledger_dir).revision(), args.slice)
        elif args.rules:
            result = {"rules": catalog()}
        elif args.minimize is not None:
            result = minimize(args.minimize)
        elif args.ochiai is not None:
            result = ochiai(_read_json(args.ochiai))
        elif args.claims is not None:
            result = claim_graph(args.ledger_dir, args.claims, args.evidence_file, expected_root=args.expected_root)
        elif args.verify_evidence is not None:
            result = verify_seal(load(args.ledger_dir, args.verify_evidence), args.expected_root)
        elif args.doctor:
            result = doctor()
        elif args.skills:
            result = SKILLS
        elif args.benchmark_cases:
            result = benchmark_cases()
        elif args.benchmark is not None:
            result = benchmark(args.benchmark)
        elif args.attempts is not None:
            result = {"attempts": recent_attempts(args.ledger_dir, args.attempts)}
        elif args.report is not None:
            result = load(args.ledger_dir, args.report)
        elif args.status is not None:
            result = status(args.ledger_dir, args.status)
        elif args.transition is not None:
            if not args.to or not args.note:
                raise ValueError("Informe o estado em --to e a justificativa em --note.")
            result = transition(args.ledger_dir, args.transition, args.to, args.note)
        else:
            result = _repository_action(args)
        if args.format == "sarif":
            print(json.dumps(sarif.export(result), ensure_ascii=True, indent=2))
        elif args.format == "text":
            if result.get("provider_execution", {}).get("evaluation_status") == "inconclusive":
                print("ANACONDA: identidade do modelo inconclusiva nesta resposta de conversa.", file=sys.stderr)
            if args.authorized and result.get("selected"):  # what left the machine, for people (stdout unchanged)
                print("ANACONDA: " + _sent_summary(result, args.provider), file=sys.stderr)
            print_answer(result["answer"])
        elif args.format == "markdown":
            print(audit_markdown(args.ledger_dir, result))
        elif on_json is not None:
            on_json(result)
        else:
            if args.index or args.plan or args.policy or args.set_policy:
                result = _public_preview(result)
            if not human_view:
                print(json.dumps(result, ensure_ascii=True, indent=2))
            elif args.doctor:
                cli_views.print_doctor(result)
            elif args.skills:
                cli_views.print_skills(result)
            elif args.rules:
                cli_views.print_rules(result["rules"])
            else:
                cli_views.print_json(result)
        return 0
    except _CommandTypo as exc:
        _fail(f"ANACONDA: {safe_text(exc)}")
        return 2  # a usage error, like argparse's
    except (LedgerError, ValueError, OSError, RuntimeError) as exc:
        text = safe_text(exc)
        _fail(f"ANACONDA: {text if on_json is not None else human_error(text, console=False, context=ErrorContext.of(exc))}")
        return 1
    except KeyboardInterrupt:
        _fail("ANACONDA: revisão interrompida.")
        return 130
