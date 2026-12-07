"""Single-factor experiments on development fixtures. No model or target program is invoked."""

import json
import platform
import statistics

from . import snapshot
from .claims import claim_graph
from .experiment_context import context, prepare
from .experiment_data import (
    BASELINE,
    ENTRY,
    PROTOCOL,
    case_repository,
    cases,
    digest,
    fixture_repository,
    labels,
)
from .experiment_resources import measured
from .integrity import verify_seal
from .ledger import load, save
from .local_tools import package_version
from .policy import ScopePolicy
from .triage import AstCache, inspect_snapshot


def _context_arms(case, gold):
    variants = [("full", True, True), ("without_slice", True, False), ("without_planning", False, True)]
    arms = {name: {"samples": []} for name, _, _ in variants}
    for round_index in range(len(variants)):
        for name, plan, slicing in variants[round_index:] + variants[:round_index]:
            view, cost = measured(context, case, planning=plan, slicing=slicing)
            shown = set(view["lines"].get(ENTRY, {}))
            arm = arms[name]
            if "prompt_sha256" in arm and arm["prompt_sha256"] != view["prompt_sha256"]:
                raise ValueError("A repetição offline divergiu no mesmo contexto.")
            arm.update(
                selected=view["selected"],
                target_complete=view["coverage"]["target_complete"],
                source_bytes=view["source_bytes"],
                prompt_bytes=view["prompt_bytes"],
                prompt_sha256=view["prompt_sha256"],
                gold_location_visible=bool(shown.intersection(gold["lines"])),
            )
            arm["samples"].append(cost)
    for arm in arms.values():
        arm["median_elapsed_ms"] = statistics.median(s["elapsed_ms"] for s in arm["samples"])
    return arms


def _storage_stages(repo, profile, folder):
    index = snapshot.inventory(repo, "regra.py")

    def inspect(cache):
        return inspect_snapshot(index, ScopePolicy(), profile, budget=4096, cache=cache)

    cache = AstCache()
    inspect(cache)
    raw, cold = measured(inspect, AstCache(0))
    warmed, warm = measured(inspect, cache)
    cold.update(raw["resource_usage"])
    warm.update(warmed["resource_usage"])

    def evidence(report):
        return [(f["rule_id"], f["path"], f["line"], f["quote"]) for f in report["findings"]]

    plain, memory_cost = measured(evidence, raw)

    def persist():
        saved = save(profile, raw)
        return load(profile, saved["audit_id"])

    stored, ledger_cost = measured(persist)
    audit = stored["audit_id"]
    packet = folder / "controle.json"
    packet.write_text(
        json.dumps(
            {
                "audit_id": audit,
                "commit": stored["commit"],
                "records": [
                    {
                        "id": "controle",
                        "finding_id": stored["findings"][0]["finding_id"],
                        "kind": "negative_control",
                        "relation": "contradicts",
                        "source": "contrato-sintetico",
                        "text": "O contrato permite compartilhar a coleção.",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    claim_graph(profile, audit, packet)
    flat, flat_cost = measured(load, profile, audit)
    graph, graph_cost = measured(claim_graph, profile, audit)
    return {
        "cache": {
            "without_cache": cold,
            "warm_cache": warm,
            "same_findings": evidence(warmed) == plain,
            "same_selection": raw["planning"] == warmed["planning"],
        },
        "ledger": {
            "memory_read": memory_cost,
            "save_and_reload": ledger_cost,
            "same_evidence": evidence(stored) == plain,
            "integrity": verify_seal(stored)["status"],
        },
        "evidence_graph": {
            "audit_read": flat_cost,
            "graph_read": graph_cost,
            "flat_findings": len(flat["findings"]),
            "graph_nodes": len(graph["nodes"]),
            "flat_contradiction_edges": sum(
                e.get("relation") == "contradicts" for e in flat.get("edges", [])
            ),
            "graph_contradiction_edges": sum(e["relation"] == "contradicts" for e in graph["edges"]),
        },
    }


def capture_study(repo, profile):
    policy = ScopePolicy(("lote", "volume"), ("lote/negado.py",), False)
    index = snapshot.inventory(repo, "lote", permits=policy.includes)
    batch = snapshot.read_inventory(index, sorted(index.entries))
    target = "lote/mod039.py"
    narrow = snapshot.inventory(repo, target, permits=policy.includes)
    narrow_result = snapshot.read_inventory(narrow, [target])
    bulk = snapshot.inventory(repo, "volume", permits=policy.includes)
    volume = snapshot.read_inventory(bulk, sorted(bulk.entries))
    private = snapshot.inventory(repo, "lote/a.py", permits=policy.includes)
    probe = inspect_snapshot(private, policy, profile, budget=100000)
    return {
        "limits": {
            "files": snapshot.MAX_FILES,
            "file_bytes": snapshot.MAX_FILE_BYTES,
            "total_bytes": snapshot.MAX_TOTAL_BYTES,
        },
        "eligible": len(index.entries),
        "captured": len(batch.files),
        "skipped": batch.skipped,
        "target_in_first_batch": target in batch.files,
        "target_in_explicit_scope": target in narrow_result.files,
        "volume_captured": len(volume.files),
        "volume_skipped": volume.skipped,
        "targeted_privacy_skips": probe["coverage"]["skipped"].get("privacy", 0),
        "private_file_scanned": bool(probe["coverage"]["scanned"]),
        "outside_in_inventory": "fora.py" in index.entries,
        "denied_in_inventory": "lote/negado.py" in index.entries,
    }


def target_coverage(folder, budget):
    """Measure final-set context availability without loading its oracle or invoking a model."""
    inputs = cases("evaluation")
    repo = folder / "target-fixtures"
    commit = case_repository(repo, inputs)
    counts = {"conventional": 0, "anaconda": 0}
    for key, value in inputs.items():
        case = prepare(repo, key, value, folder / "target-profile", budget)
        for arm in counts:
            treated = arm == "anaconda"
            view = context(case, planning=treated, slicing=treated)
            counts[arm] += int(view["coverage"]["target_complete"] and ENTRY in view["lines"])
    return {"fixture_commit": commit, "cases": len(inputs), "complete_targets": counts}


def offline(folder, budget):
    inputs, oracle = cases("development"), labels("development")
    repo, profile, probe = folder / "cases", folder / "profile", folder / "probe"
    commit = case_repository(repo, inputs)
    per_case = {}
    for key, value in inputs.items():
        case = prepare(repo, key, value, profile, budget)
        per_case[key] = _context_arms(case, oracle[key])
    files = {f"lote/mod{i:03}.py": f"valor = {i}\n" for i in range(40)}
    files.update({f"volume/{i}.py": "#" * (40 * 1024) for i in range(3)})
    files.update(
        {
            "lote/grande.py": "#" * (48 * 1024 + 1),
            "lote/negado.py": "n = 0\n",
            "fora.py": "n = 1\n",
            "lote/a.py": 'password = "fixture-sensitive-value"\n',
            "regra.py": "def somar(itens=[]):\n    return len(itens)\n",
        }
    )
    probe_commit = fixture_repository(probe, files, "component isolation v1")
    probes = [_storage_stages(probe, folder / f"profile-{i}", folder) for i in range(3)]
    return {
        "mode": "offline",
        "protocol": PROTOCOL,
        "baseline": BASELINE,
        "version": package_version(),
        "python": platform.python_version(),
        "os": platform.system(),
        "split": "development",
        "fixture_commit": commit,
        "probe_commit": probe_commit,
        "inputs_sha256": digest(inputs),
        "oracle_sha256": digest(oracle),
        "budget_source_bytes": budget,
        "context_ablations": per_case,
        "evaluation_context": target_coverage(folder, budget),
        "component_repetitions": probes,
        "capture": capture_study(probe, profile),
        "provider_calls": 0,
        "provider_usage": None,
        "model_quality": None,
    }
