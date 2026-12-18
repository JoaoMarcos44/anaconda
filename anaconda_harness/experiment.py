"""Paired, bounded experiments on packaged synthetic contracts. All model calls are explicit."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
import random
import statistics
import sys
import tempfile
import time
from uuid import uuid4

from review_ledger.models import LedgerError

from .codex import require_identity_transport as require_codex_identity
from .audit_evaluation import create_fixture as create_audit_fixture, evaluate as evaluate_audits
from .experiment_context import CONTEXTS, INSTRUCTIONS, context, prepare
from .experiment_data import BASELINE, PROTOCOL, SCHEMA, case_repository, cases, digest, labels
from .experiment_models import api_inventory, catalog, codex_version, submit
from .experiment_offline import offline
from .experiment_resources import measured, peak_rss
from .experiment_score import LEGACY_TOKEN_FIELDS, adjudicate, summarize
from .integrity import merkle
from .bounded_io import regular_input
from .local_tools import MAX_BENCHMARK_BYTES, _read_json, package_version
from .provenance import Reply, begin, failure_category, finish, identity, require_identity
from .provider_usage import ESTIMATED_COST, TOKEN_FIELDS
from .purple_scenarios import SUITE_NAMES as PURPLE_SUITES
from .review import AUDIT_PROVIDERS, ProviderError, unique_object


CONTEXT_VERSION = "whole-function-v1"
METRICS_VERSION = "provider-usage-v2"
ARMS = ("conventional", "anaconda")
MAX_JOURNAL_BYTES = 64 * 1024 * 1024


def plan(inventory, requested, split, repetitions, seed, budget, *, context_ablations=False):
    if not 1 <= repetitions <= 100 or budget < 0:
        raise ValueError("Use 1 a 100 repetições e um orçamento de fonte não negativo.")
    available = {v["model"]: v["transport"] for v in inventory["entries"] if v["status"] == "eligible" and v["transport"] in {"codex", "claude-code"}}
    names = sorted(set(requested) if requested else available)
    if set(names) - available.keys():
        raise ValueError("Um modelo solicitado está ausente ou reservado no inventário.")
    inputs = cases(split)
    arms = list(CONTEXTS) if context_ablations else list(ARMS)
    design = {
        "protocol": PROTOCOL,
        "context_version": CONTEXT_VERSION,
        "metrics_version": METRICS_VERSION,
        "baseline": BASELINE,
        "version": package_version(),
        "split": split,
        "inputs_sha256": digest(inputs),
        "oracle_sha256": digest(labels(split)),
        "instructions_sha256": digest(INSTRUCTIONS),
        "schema_sha256": digest(_read_json(SCHEMA)),
        "cases": sorted(inputs),
        "repetitions": repetitions,
        "seed": seed,
        "source_budget_bytes": budget,
        "models": {n: available[n] for n in names},
        "arms": arms,
        "catalog": inventory,
        "planned_trials": len(inputs) * repetitions * len(names) * len(arms),
    }
    return {**design, "design_sha256": digest(design)}


def schedule(design):
    arms = design["arms"]
    rng = random.Random(design["seed"])
    for rep in range(1, design["repetitions"] + 1):
        pairs = [
            (case, model, (i + j + rep + design["seed"]) % len(arms))
            for i, case in enumerate(design["cases"])
            for j, model in enumerate(design["models"])
        ]
        rng.shuffle(pairs)
        for case, model, offset in pairs:
            for arm in arms[offset:] + arms[:offset]:
                yield {"case": case, "model": model, "arm": arm, "repetition": rep}


def _contrast(arms, finished, reference, count, *, legacy):
    keys = finished[reference].keys() & finished["anaconda"].keys()
    mismatches = sum(
        finished[reference][key].get("reported_model") != finished["anaconda"][key].get("reported_model")
        for key in keys
    )
    delta = None
    if len(keys) == count and not mismatches:
        baseline, treatment = arms[reference], arms["anaconda"]
        delta = {}
        for field in ("precision", "recall", "f1", "fp", "correct_with_evidence_rate"):
            left, right = baseline["metrics"][field], treatment["metrics"][field]
            delta[field] = right - left if left is not None and right is not None else None
        for field in LEGACY_TOKEN_FIELDS if legacy else TOKEN_FIELDS:
            left, right = baseline["tokens"][field]["total"], treatment["tokens"][field]["total"]
            delta[field] = right - left if left is not None and right is not None else None
        if not legacy:
            left, right = baseline[ESTIMATED_COST]["total"], treatment[ESTIMATED_COST]["total"]
            delta[ESTIMATED_COST] = right - left if left is not None and right is not None else None
    return {
        "complete_pairs": len(keys),
        "reported_model_mismatches": mismatches,
        "anaconda_minus_" + reference: delta,
    }


def trial_seal(row):
    return merkle([{"kind": "native-trial-v1"}, {k: v for k, v in row.items() if k not in {"type", "trial_integrity"}}])


def results(design, rows, *, legacy=False):
    if design.get("design_sha256") != digest({key: value for key, value in design.items() if key != "design_sha256"}):
        raise ValueError("O digest do protocolo experimental não corresponde ao seu conteúdo.")
    if design.get("metrics_version", METRICS_VERSION) != METRICS_VERSION:
        raise ValueError("Versão de métricas experimentais desconhecida.")
    seen, trial_ids, invocations, sessions = set(), set(), set(), set()
    origin = None
    for row in rows:
        if row.get("trial_integrity") != trial_seal(row):
            raise ValueError("O selo da avaliação diverge dos dados registrados.")
        slot = (row["model"], row["case"], row["arm"], row["repetition"])
        current = (row["run_id"], row["fixture_commit"], row["mode"])
        if origin is None:
            origin = current
        receipt = row.get("provider_execution") or {}
        client = AUDIT_PROVIDERS.get(row["transport"])
        invocation = receipt.get("invocation_id")
        session = (client, receipt.get("provider_session_id"))
        if (row["design_sha256"] != design["design_sha256"] or row["split"] != design["split"]
                or design["models"].get(row["model"]) != row["transport"] or row["case"] not in design["cases"]
                or row["arm"] not in design["arms"] or not 1 <= row["repetition"] <= design["repetitions"]
                or row["mode"] not in {"live", "synthetic_transport"} or current != origin or slot in seen or not row["trial_id"] or row["trial_id"] in trial_ids
                or (invocation and invocation in invocations) or (session[1] and session in sessions)):
            raise ValueError("Não combine ensaios, provedores ou repetições distintos na mesma comparação.")
        if row["status"] == "scored" and (
                not invocation or receipt.get("client") != client or receipt.get("requested_model") != row["model"]
                or identity(row["model"], row.get("reported_model")) != "matched"
                or receipt.get("reported_model") != row["reported_model"] or not row.get("response_sha256")
                or receipt.get("response_sha256") != row["response_sha256"]):
            raise ValueError("Uma avaliação pontuada exige identidade e procedência verificadas.")
        seen.add(slot)
        trial_ids.add(row["trial_id"])
        if invocation:
            invocations.add(invocation)
        if session[1]:
            sessions.add(session)
    groups, paired = {}, {}
    count = len(design["cases"]) * design["repetitions"]
    for model in design["models"]:
        arms = {}
        finished = {}
        for arm in design["arms"]:
            group = [row for row in rows if row["model"] == model and row["arm"] == arm]
            arms[arm] = summarize(group, count, legacy=legacy)
            elapsed = [r["provider_elapsed_ms"] for r in group if r["status"] == "scored"]
            arms[arm]["median_scored_provider_ms"] = statistics.median(elapsed) if elapsed else None
            finished[arm] = {(r["case"], r["repetition"]): r for r in group if r["status"] == "scored"}
        groups[model] = arms
        paired[model] = _contrast(arms, finished, "conventional", count, legacy=legacy)
        if "without_slice" in arms:
            paired[model]["ablations"] = {
                name: _contrast(arms, finished, name, count, legacy=legacy)
                for name in ("without_slice", "without_planning")
            }
    return {"groups": groups, "paired": paired}


def _journal_root(record_digests, summary):
    fields = {k: v for k, v in summary.items() if k not in {"type", "run_integrity"}}
    return merkle([{"kind": "native-run-v1"}, *record_digests, digest(fields)])


def verify_journal(path, expected_root=None, *, max_bytes=MAX_JOURNAL_BYTES):
    """Check the recorded experiment offline, including incomplete or mixed journal detection."""
    manifest = pending = summary = None
    rows, hashes = [], []
    if type(max_bytes) is not int or max_bytes <= 0:
        raise ValueError("O limite do diário deve ser positivo.")
    remaining = max_bytes
    with regular_input(path, byte_limit=max_bytes) as stream:
        while line := stream.readline(min(MAX_BENCHMARK_BYTES, remaining) + 1):
            remaining -= len(line)
            if remaining < 0:
                raise ValueError("O diário excede o limite de leitura.")
            if len(line) > MAX_BENCHMARK_BYTES:
                raise ValueError("Registro de ensaio grande demais.")
            record = json.loads(line, object_pairs_hook=unique_object)
            kind = record.get("type") if isinstance(record, dict) else None
            if summary is not None or (manifest is None and kind != "manifest"):
                raise ValueError("Diário experimental incompleto ou fora de ordem.")
            if kind == "manifest" and manifest is None:
                manifest = record
            elif kind == "context" and pending is None:
                pass
            elif kind == "trial_started" and pending is None and record.get("trial_id"):
                pending = record
            elif kind == "trial_finished" and pending is not None:
                keys = ("run_id", "mode", "fixture_commit", "trial_id", "design_sha256", "configuration_sha256",
                        "prompt_sha256", "transport", "model", "case", "arm", "split", "repetition")
                if any(record.get(k) != pending.get(k) for k in keys):
                    raise ValueError("A conclusão da avaliação não corresponde à tentativa iniciada.")
                rows.append(record)
                pending = None
            elif kind == "summary" and pending is None:
                summary = record
                continue
            else:
                raise ValueError("Evento inválido ou fora de ordem no diário experimental.")
            hashes.append(digest(record))
    if summary is None or manifest is None or not isinstance(manifest.get("design"), dict):
        raise ValueError("O diário experimental está incompleto.")
    design = manifest["design"]
    seal = _journal_root(hashes, summary)
    if seal != summary.get("run_integrity") or (expected_root is not None and expected_root != seal["root"]):
        raise ValueError("O selo do ensaio diverge dos registros ou da raiz externa.")
    try:
        if (design["protocol"] != PROTOCOL or summary["run_id"] != manifest["run_id"]
                or summary["mode"] != manifest["mode"] or summary["attempted"] != len(rows)
                or summary["planned"] != design["planned_trials"] or summary["unattempted"] != summary["planned"] - len(rows)
                or any(row[key] != manifest[key] for row in rows for key in ("mode", "run_id", "fixture_commit"))):
            raise ValueError("Os registros pertencem a outro ensaio ou protocolo.")
        if design.get("context_version") == CONTEXT_VERSION:
            if any(type(row.get("transport_invoked")) is not bool for row in rows):
                raise ValueError("O diário omitiu quais avaliações invocaram o transporte.")
            calls = sum(row["transport_invoked"] for row in rows)
            if calls != summary.get("transport_calls") or calls > manifest["max_calls"]:
                raise ValueError("A contagem de chamadas diverge do diário ou excede o limite.")
        groups = results(design, rows, legacy="metrics_version" not in design)
    except (KeyError, TypeError, AttributeError):
        raise ValueError("O diário não contém os metadados exigidos pelo protocolo.") from None
    if any(summary.get(key) != value for key, value in groups.items()):
        raise ValueError("O resumo diverge das avaliações verificadas.")
    return {"status": "verified", "run_id": manifest["run_id"], "mode": manifest["mode"],
            "attempted": len(rows), "run_integrity": seal}


def run(design, folder, journal, limit, *, transport=submit):
    if design.get("context_version") != CONTEXT_VERSION:
        raise ValueError("Para executar o protocolo atual, gere um novo plano de contexto.")
    if design.get("metrics_version", METRICS_VERSION) != METRICS_VERSION:
        raise ValueError("Versão de métricas experimentais desconhecida.")
    if limit <= 0 or not design["models"]:
        raise ValueError("O ensaio exige ao menos um modelo elegível e um limite de chamadas positivo.")
    if transport is submit and "codex" in design["models"].values():
        require_codex_identity()
    inputs, oracle = cases(design["split"]), labels(design["split"])
    repo, profile = folder / "repo", folder / "profile"
    fixture = case_repository(repo, inputs)
    prepared, case_views, rows, disabled = {}, {}, [], set()
    state = "completed"
    mode = "live" if transport is submit else "synthetic_transport"
    run_id = str(uuid4())
    record_digests = []
    transport_calls = 0
    with journal.open("x", encoding="utf-8", newline="\n") as stream:

        def record(kind, data):
            item = {"type": kind, **data}
            if kind != "summary":
                record_digests.append(digest(item))
            stream.write(json.dumps(item, ensure_ascii=True, allow_nan=False) + "\n")
            stream.flush()
            os.fsync(stream.fileno())

        record(
            "manifest",
            {
                "mode": mode, "run_id": run_id,
                "design": design,
                "fixture_commit": fixture,
                "max_calls": limit,
                "python": platform.python_version(),
                "os": platform.system(),
                "codex_cli": codex_version() if mode == "live" and "codex" in design["models"].values() else None,
            },
        )
        for trial in schedule(design):
            key, model, arm = trial["case"], trial["model"], trial["arm"]
            if model in disabled:
                continue
            if transport_calls >= limit:
                state = "call_limit"
                break
            if key not in case_views:
                case_views[key] = prepare(repo, key, inputs[key], profile, design["source_budget_bytes"])
            if (key, arm) not in prepared:
                view, costs = measured(context, case_views[key], **CONTEXTS[arm])
                prepared[key, arm] = view
                record(
                    "context",
                    {
                        "case": key,
                        "arm": arm,
                        "selected": view["selected"], "coverage": view["coverage"], "source_bytes": view["source_bytes"],
                        "prompt_bytes": view["prompt_bytes"],
                        "prompt_sha256": view["prompt_sha256"],
                        **costs,
                    },
                )
            view = prepared[key, arm]
            row = {
                **trial, "mode": mode, "run_id": run_id, "trial_id": str(uuid4()), "split": design["split"],
                "design_sha256": design["design_sha256"], "fixture_commit": fixture,
                "configuration_sha256": digest([design["design_sha256"], trial, view["prompt_sha256"]]),
                "transport": design["models"][model],
                "started_at": datetime.now(timezone.utc).isoformat(),
                "prompt_sha256": view["prompt_sha256"],
                "usage": None,
                "reported_model": None,
            }
            record("trial_started", row)
            row["transport_invoked"] = False
            start = time.perf_counter()
            try:
                try:
                    if not view["coverage"]["target_complete"]:
                        raise ProviderError("context_incomplete", "O contrato completo não cabe no orçamento de fontes.")
                    row["transport_invoked"] = True
                    reply = transport(model, row["transport"], view["prompt"])
                    if not isinstance(reply, Reply):
                        if mode == "live":
                            raise ProviderError("invalid_response", "O transporte nativo não forneceu um recibo.")
                        # Synthetic inputs may use the historical tuple contract.
                        text, usage, observed = reply
                        metadata = begin(AUDIT_PROVIDERS[row["transport"]], model, {"design": design["design_sha256"], "arm": arm})
                        metadata["reported_model"] = observed
                        reply = Reply(text, usage, metadata)
                    finish(reply, model)
                    text, row["usage"] = reply.text, reply.usage
                    row.update(reported_model=reply.execution.get("reported_model"), provider_execution=reply.execution,
                               response_sha256=reply.execution["response_sha256"])
                    require_identity(model, reply.execution)
                except ProviderError as exc:
                    if exc.kind == "circuit_open":
                        row["transport_invoked"] = False
                    raise
                finally:
                    if row["transport_invoked"]:
                        transport_calls += 1
                    row["provider_elapsed_ms"] = (round((time.perf_counter() - start) * 1000, 3)
                                                  if row["transport_invoked"] else None)
                try:
                    row["score"] = adjudicate(text, view["lines"], oracle[key])
                    row.update(status="scored", evaluation_status="verified")
                except (ValueError, TypeError, RecursionError):
                    row.update(status="invalid_response", category="incomplete_response", evaluation_status="inconclusive")
            except ProviderError as exc:
                row["category"] = failure_category(exc.kind)
                row["evaluation_status"] = "inconclusive"
                row["reason"] = exc.kind
                row["status"] = "inconclusive" if row["category"] == "identity" else exc.kind
                if exc.execution:
                    row["provider_execution"] = exc.execution
                if exc.usage is not None:
                    row["usage"] = exc.usage
                if exc.reported_model is not None:
                    row["reported_model"] = exc.reported_model
                if exc.kind in {"model_mismatch", "session_mismatch"}:
                    state = "stopped_" + exc.kind
                elif exc.kind == "model_unverified":
                    disabled.add(model)
                elif exc.kind == "unsupported_protocol":
                    disabled.add(model)
                elif exc.kind not in {"incomplete_response", "context_incomplete"}:
                    state = "stopped_" + exc.kind
            except (ValueError, OSError, RuntimeError):
                row.update(status="transport_error", category="infrastructure", evaluation_status="inconclusive")
                state = "stopped_transport_error"
            if "provider_execution" in row:
                row["provider_execution"]["evaluation_status"] = row["evaluation_status"]
            row.update(
                elapsed_ms=round((time.perf_counter() - start) * 1000, 3), process_peak_rss_bytes=peak_rss()
            )
            row["trial_integrity"] = trial_seal(row)
            rows.append(row)
            record("trial_finished", row)
            if state.startswith("stopped_"):
                break
        if state == "completed" and any(r["status"] != "scored" for r in rows):
            state = "finished_with_unscored"
        end = {
            "mode": mode,
            "state": state, "run_id": run_id,
            "planned": design["planned_trials"],
            "attempted": len(rows),
            "transport_calls": transport_calls,
            "unattempted": design["planned_trials"] - len(rows),
            **results(design, rows, legacy="metrics_version" not in design),
        }
        end["run_integrity"] = _journal_root(record_digests, end)
        record("summary", end)
    return end


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Experimentos do ANACONDA com contratos sintéticos versionados."
    )
    sub = parser.add_subparsers(dest="operation", required=True)
    for name in ("catalog", "plan", "run"):
        p = sub.add_parser(name)
        p.add_argument("--codex-catalog", type=Path, help="catálogo local de codex debug models")
        p.add_argument("--claude-model", action="append", default=[], help="ID exato para o cliente Claude Code local, repetível")
        p.add_argument("--api-catalog", type=Path, help="lista local de GET /v1/models")
        if name != "catalog":
            p.add_argument(
                "--model", action="append", help="limitar a um modelo, repetível. Padrão: todos os elegíveis"
            )
            p.add_argument("--split", choices=("development", "evaluation", "controls"), default="development")
            p.add_argument("--repetitions", type=int, default=3)
            p.add_argument("--seed", type=int, default=20261207)
            p.add_argument("--source-bytes", type=int, default=320)
            p.add_argument(
                "--context-ablations",
                action="store_true",
                help="incluir condições sem fatia e sem planejamento",
            )
        if name == "run":
            p.add_argument("--authorized", action="store_true", help="autorizar o envio dos casos sintéticos às CLIs selecionadas")
            p.add_argument("--max-calls", type=int, required=True)
            p.add_argument("--output", type=Path, required=True, help="novo diário JSONL desta execução")
    verify = sub.add_parser("verify", help="conferir offline um diário JSONL concluído")
    verify.add_argument("journal", type=Path)
    verify.add_argument("--max-bytes", type=int, default=MAX_JOURNAL_BYTES, help="limite total de leitura do diário")
    verify.add_argument("--expected-root", help="raiz Merkle guardada separadamente")
    sub.add_parser("api-catalog", help="aviso de migração do antigo inventário HTTP")
    p = sub.add_parser("offline", help="medir cinco componentes e os limites da captura sem provedor")
    p.add_argument("--source-bytes", type=int, default=320)
    p = sub.add_parser("context-check", help="medir busca e prévia em controles pareados de chamadas Python")
    p.add_argument("--budget-bytes", type=int, default=3200, help="orçamento por prompt UTF-8, incluindo a pergunta")
    p.add_argument("--suite", choices=("callers", "bindings", "order"), default="callers", help="conjunto de controles")
    p.add_argument("--count-tokens", action="store_true", help="medir tokens com cl100k_base em cache ou estimar por bytes")
    detail = p.add_mutually_exclusive_group()
    detail.add_argument("--list-pairs", action="store_true", help="listar os pares disponíveis sem executar a medição")
    detail.add_argument("--pair", metavar="ID", help="repetir um par e mostrar fontes, relações e linhas da prévia")
    detail.add_argument("--summary", action="store_true", help="omitir casos individuais e preservar métricas e falhas")
    p = sub.add_parser("purple-team", help="testar busca e contexto em cenários sintéticos pareados, offline")
    p.add_argument("--suite", choices=PURPLE_SUITES, help="conjunto de cenários (padrão: core)")
    p.add_argument("--format", choices=("json", "text", "html", "compact"), default="json",
                   help="JSON completo, texto, HTML local ou JSON compacto com custos e falhas")
    pick = p.add_mutually_exclusive_group()
    pick.add_argument("--list", action="store_true", help="listar desafios e verificações sem executar testes")
    pick.add_argument("--scenario", action="append", metavar="ID",
                      help="selecionar um ou mais cenários, repetível. Um único ID mostra as linhas por orçamento")
    pick.add_argument("--from-report", type=Path, metavar="JSON",
                      help="consultar ou comparar uma medição original salva, sem Git ou nova execução")
    p.add_argument("--report-sha256", metavar="SHA256",
                   help="conferir o report_sha256 da medição salva com um valor externo")
    p.add_argument("--budget-bytes", type=int, action="append", help="até oito orçamentos UTF-8 distintos, repetível")
    p.add_argument("--count-tokens", action="store_true", help="contar tokens localmente ou estimar por bytes")
    p.add_argument("--baseline", type=Path, help="comparar com um relatório anterior dos mesmos controles")
    p.add_argument("--baseline-sha256", metavar="SHA256",
                   help="conferir o report_sha256 da referência com um valor externo")
    p.add_argument("--breakdown", action="store_true", help="detalhar custos por par e orçamento")
    p.add_argument("--max-pair-byte-growth", type=int, metavar="N",
                   help="limitar o aumento em bytes de cada par frente a uma referência com --breakdown")
    p.add_argument("--max-pair-token-growth", type=int, metavar="N",
                   help="limitar o aumento em tokens medidos de cada par frente a uma referência com --breakdown")
    p.add_argument("--max-byte-growth", type=int, metavar="N",
                   help="limitar o aumento total em bytes por orçamento frente a --baseline")
    p.add_argument("--max-token-growth", type=int, metavar="N",
                   help="limitar o aumento total em tokens medidos por orçamento frente a --baseline")
    p.add_argument("--strict", action="store_true", help="retornar código 3 se algum controle ou limite falhar")
    p = sub.add_parser("audit-fixture", help="criar revisões sintéticas para a auditoria normal")
    p.add_argument("--output", type=Path, required=True, help="novo diretório do repositório Git")
    p = sub.add_parser("audit-evaluate", help="consolidar julgamentos vinculados a auditorias do perfil")
    p.add_argument("--profile", type=Path, required=True, help="diretório do Ledger")
    p.add_argument("--input", type=Path, required=True, help="arquivo JSON de julgamentos e tentativas")
    args = parser.parse_args(argv)
    try:
        if args.operation == "verify":
            value = verify_journal(args.journal, args.expected_root, max_bytes=args.max_bytes)
        elif args.operation == "audit-fixture":
            value = create_audit_fixture(args.output)
        elif args.operation == "audit-evaluate":
            value = evaluate_audits(args.profile, args.input)
        elif args.operation == "api-catalog":
            value = api_inventory()
        elif args.operation == "purple-team":
            from . import experiment_purple

            if args.list:
                if args.format == "compact":
                    raise ValueError("--format compact exige uma medição. Use --list com json, text ou html.")
                if args.baseline is not None or args.count_tokens or args.budget_bytes is not None:
                    raise ValueError("--list não executa medições. Remova --baseline, --count-tokens e --budget-bytes.")
                if args.baseline_sha256 is not None or args.report_sha256 is not None:
                    raise ValueError("--list não aceita --baseline-sha256 ou --report-sha256.")
                if args.breakdown or any(n is not None for n in (
                    args.max_byte_growth, args.max_token_growth, args.max_pair_byte_growth, args.max_pair_token_growth,
                )):
                    raise ValueError("--list não aceita --breakdown ou limites de custo (--max-...-growth).")
                value = experiment_purple.catalog(args.suite or "core")
            else:
                value = experiment_purple.run(
                    args.scenario, args.budget_bytes, args.count_tokens, args.baseline, suite=args.suite,
                    baseline_sha256=args.baseline_sha256, from_report=args.from_report, report_sha256=args.report_sha256,
                    max_byte_growth=args.max_byte_growth, max_token_growth=args.max_token_growth,
                    breakdown=args.breakdown, max_pair_byte_growth=args.max_pair_byte_growth,
                    max_pair_token_growth=args.max_pair_token_growth,
                )
        elif args.operation == "context-check":
            from .experiment_calls import check_callers, list_pairs

            if args.list_pairs:
                value = list_pairs(args.suite)
            else:
                with tempfile.TemporaryDirectory(prefix="anaconda-context-") as tmp:
                    value = check_callers(Path(tmp), args.budget_bytes, suite=args.suite,
                                          count_tokens=args.count_tokens, pair=args.pair)
                if args.summary:
                    del value["cases"]
        elif args.operation == "offline":
            if args.source_bytes < 0:
                raise ValueError("O orçamento deve ser não negativo.")
            with tempfile.TemporaryDirectory(prefix="anaconda-offline-") as tmp:
                value = offline(Path(tmp), args.source_bytes)
        else:
            if args.operation == "run" and (not args.authorized or not (args.model or args.claude_model)):
                raise ValueError("Um ensaio real exige --authorized e uma seleção explícita de modelo.")
            value = catalog(args.codex_catalog, args.api_catalog, args.claude_model)
            if args.operation != "catalog":
                value = plan(
                    value,
                    (args.model or []) + args.claude_model,
                    args.split,
                    args.repetitions,
                    args.seed,
                    args.source_bytes,
                    context_ablations=args.context_ablations,
                )
            if args.operation == "run":
                with tempfile.TemporaryDirectory(prefix="anaconda-experiment-") as tmp:
                    value = run(value, Path(tmp), args.output, args.max_calls)
        if args.operation == "purple-team" and args.format == "html":
            from .purple_html import format_html

            print(format_html(value, suite=args.suite or "core"))
        elif args.operation == "purple-team" and args.format == "compact":
            from .purple_summary import compact

            print(json.dumps(compact(value), ensure_ascii=True, separators=(",", ":"), allow_nan=False))
        elif args.operation == "purple-team" and args.format == "text":
            print(experiment_purple.format_text(value))
        else:
            print(json.dumps(value, ensure_ascii=True, indent=2, allow_nan=False))
        if args.operation == "purple-team" and args.strict and value.get("status") == "failed":
            return 3
        return int(args.operation == "run" and value["state"].startswith("stopped_"))
    except (LedgerError, ValueError, OSError, RuntimeError) as exc:
        print(f"ANACONDA: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
