"""Compare pytest runs against a validation manifest supplied by the operator."""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import sys


FAILURES = {"failed", "error", "xpassed_strict"}
UNCONFIRMED = {"skipped", "xfailed", "xpassed"}
# A subtest report can raise its parent's outcome according to the collector's precedence.
OUTCOME_PRIORITY = {state: rank for rank, state in enumerate(
    ("passed", "xpassed", "skipped", "xfailed", "xpassed_strict", "failed", "error")
)}
MARKER = "ANACONDA_RSI_OUTCOMES_SHA256 "
COUNT = re.compile(r"(\d+) (subtests passed|passed|failed|skipped|deselected|errors?|xfailed|xpassed)\b")


def unique_keys(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Chave JSON repetida no registro.")
    return result


def read_object(raw: bytes) -> dict:
    value = json.loads(raw, object_pairs_hook=unique_keys)
    if not isinstance(value, dict):
        raise ValueError("O registro deve ser um objeto JSON.")
    return value


def revision_one(data: dict) -> bool:
    return type(data.get("version")) is int and data["version"] == 1


def read_oracle(path: Path) -> dict:
    raw = path.read_bytes()
    spec = read_object(raw)
    files = spec.get("files")
    if (not revision_one(spec) or not re.fullmatch("[a-f0-9]{64}", spec.get("collector_sha256", ""))
            or not isinstance(files, dict) or not files):
        raise ValueError("Manifesto de validação inválido.")
    for name, digest in files.items():
        relative = PurePosixPath(name)
        if (not relative.parts or relative.is_absolute() or relative.as_posix() != name or ".." in relative.parts
                or any(c in name for c in "\\:\0") or not re.fullmatch("[a-f0-9]{64}", digest)):
            raise ValueError(f"Entrada inválida no manifesto de validação: {name!r}.")
    return {**spec, "sha256": hashlib.sha256(raw).hexdigest()}


def verify_log(receipt: Path, data: dict) -> tuple[list[str], dict]:
    raw = receipt.with_suffix(".log").read_bytes()
    declared = data["log_sha256"]
    stored = hashlib.sha256(raw).hexdigest()
    if stored == declared:
        representation = "stored_bytes"
    elif b"\r\r\n" in raw and hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest() == declared:
        representation = "before_windows_newline_translation"
    else:
        raise ValueError(f"O hash do log diverge do recibo {receipt.name}.")

    lines = [line for line in raw.decode("utf-8").splitlines() if line.strip()]
    if not lines or lines[-1] != data["summary"] or any("stopping after" in line for line in lines):
        raise ValueError(f"O log de {receipt.name} está incompleto.")
    counts = {"error" if key == "errors" else key: int(n) for n, key in COUNT.findall(lines[-1])}
    if not counts or counts.get("deselected") or "interrupted" in lines[-1]:
        raise ValueError(f"Execução incompleta em {receipt.name}.")
    return lines, {"counts": counts, "declared_log_sha256": declared, "stored_log_sha256": stored,
                   "hash_representation": representation}


def check_terminal(lines: list[str], counts: dict, items: dict, detail: dict) -> dict[str, Counter]:
    # Multiple reports can belong to an item, e.g. a passed call followed by a teardown error.
    expected_counts = detail.get("terminal_counts")
    if expected_counts is None:
        expected_counts = Counter("failed" if state == "xpassed_strict" else state for state in items.values())
    if (not isinstance(expected_counts, dict) or any(type(n) is not int or n < 0 for n in expected_counts.values())
            or {key: n for key, n in expected_counts.items() if n} != counts):
        raise ValueError("As contagens do log divergem dos resultados registrados.")

    failing = {nodeid for nodeid, status in items.items() if status in FAILURES}
    display = detail.get("terminal_ids", {nodeid: nodeid for nodeid in failing})
    if (not isinstance(display, dict) or display.keys() != failing
            or any(not isinstance(label, str) or not label for label in display.values())
            or len(set(display.values())) != len(failing)):
        raise ValueError("Identificadores inconsistentes no resumo do pytest.")
    canonical = {label: nodeid for nodeid, label in display.items()}
    error_reports = Counter()
    call_failures = Counter()
    subtest_failures = Counter()
    for line in lines[:-1]:
        if line.startswith("FAILED "):
            category, body = "failed", line[7:]
        elif line.startswith("ERROR "):
            category, body = "error", line[6:]
        elif line.startswith("SUBFAILED"):
            category, body = "subfailed", line
        else:
            continue
        if category == "subfailed":
            matches = [n for n in canonical if " " + n + " - " in body or body.endswith(" " + n)]
        else:
            matches = [n for n in canonical if body == n or body.startswith(n + " - ")]
        if not matches:
            raise ValueError(f"Falha sem item correspondente no resumo do pytest: {body}")
        nodeid = canonical[max(matches, key=len)]
        if category == "error":
            error_reports[nodeid] += 1
        else:
            call_failures[nodeid] += 1
            if category == "subfailed":
                subtest_failures[nodeid] += 1
    if (failing != (call_failures.keys() | error_reports.keys()) or error_reports.total() != counts.get("error", 0)
            or call_failures.total() != counts.get("failed", 0)
            or set(error_reports) != {n for n, state in items.items() if state == "error"}
            or sum(state == "passed" for state in items.values()) > counts.get("passed", 0)):
        raise ValueError("As falhas identificadas divergem do resumo do pytest. Use -rfE.")
    if "subtest_outcomes" in detail:
        recorded = Counter({nodeid: sum(state in FAILURES for state in states)
                            for nodeid, states in detail["subtest_outcomes"].items()})
        if subtest_failures - recorded or recorded - call_failures:
            raise ValueError("As falhas de subtestes divergem do resumo do pytest.")
    return {nodeid: Counter(failed=call_failures[nodeid], error=error_reports[nodeid]) for nodeid in sorted(failing)}


def check_phases(detail: dict, items: dict, failure_reports: dict) -> dict:
    phases = detail["phase_outcomes"]
    if not isinstance(phases, dict) or phases.keys() != items.keys():
        raise ValueError("Identificadores inconsistentes no registro por fase.")
    for nodeid, row in phases.items():
        if not isinstance(row, dict):
            raise ValueError(f"Registro por fase inválido: {nodeid}.")
        expected = {"setup", "teardown"}
        if row.get("setup") == "passed":
            expected.add("call")
        if row.keys() != expected or any(
            not isinstance(value, str) or value not in OUTCOME_PRIORITY or value == "error"
            or (phase != "call" and value == "xpassed_strict")
            for phase, value in row.items()
        ):
            raise ValueError(f"Fases incompletas ou inválidas: {nodeid}.")
        errors = sum(row[phase] == "failed" for phase in ("setup", "teardown"))
        subtests = detail.get("subtest_outcomes", {}).get(nodeid, [])
        aggregate = "error" if errors else max([*row.values(), *subtests], key=OUTCOME_PRIORITY.__getitem__)
        if aggregate != items[nodeid] or errors != failure_reports.get(nodeid, {}).get("error", 0):
            raise ValueError(f"Desfecho incompatível com as fases registradas: {nodeid}.")
    return phases


def verified(receipt: Path, expected_commit: str, oracle: dict | None = None) -> dict:
    data = read_object(receipt.read_bytes())
    if not re.fullmatch(r"[0-9a-f]{40}", expected_commit) or data["commit"] != expected_commit:
        raise ValueError(f"O recibo {receipt.name} pertence a outra revisão.")
    tests = data["tests"]
    if (not isinstance(tests, list) or not tests or not all(isinstance(t, str) and t for t in tests)
            or len(set(tests)) != len(tests)):
        raise ValueError(f"Seleção de testes inválida em {receipt.name}.")
    lines, log = verify_log(receipt, data)
    if type(data["exit_code"]) is not int or data["exit_code"] not in (0, 1):
        raise ValueError(f"Pytest interrompido em {receipt.name}.")
    run = {"commit": expected_commit, "tests": tests, "pytest_exit": data["exit_code"],
           "elapsed_s": data["elapsed_s"], **log}
    if oracle is None:
        failed = [line[7:].partition(" - ")[0] for line in lines if line.startswith("FAILED ")]
        if (len(failed) != len(set(failed)) or len(failed) != log["counts"].get("failed", 0)
                or data["exit_code"] != int(bool(failed)) or log["counts"].get("error")
                or not (failed or log["counts"].get("passed"))):
            raise ValueError(f"Resumo agregado inconsistente ou incompleto em {receipt.name}.")
        return {**run, "failed": sorted(failed)}

    raw = receipt.with_suffix(".outcomes.json").read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if [line for line in lines if line.startswith(MARKER)] != [MARKER + digest]:
        raise ValueError(f"O log de {receipt.name} não identifica os resultados por teste.")
    detail = read_object(raw)
    if (not revision_one(detail) or detail["commit"] != expected_commit
            or detail["oracle_sha256"] != oracle["sha256"] or detail["collector_sha256"] != oracle["collector_sha256"]):
        raise ValueError(f"Revisão, coletor ou manifesto divergente em {receipt.name}.")
    if detail["files"] != oracle["files"]:
        observed = detail["files"]
        changed = [p for p in oracle["files"] if not isinstance(observed, dict) or observed.get(p) != oracle["files"][p]]
        raise ValueError(f"Arquivos da validação divergentes em {receipt.name}: {', '.join(changed)}.")
    if detail["complete"] is not True or type(detail["exit_code"]) is not int or detail["exit_code"] != data["exit_code"]:
        raise ValueError(f"Execução parcial ou código de saída divergente em {receipt.name}.")
    collected, items = detail["collected"], detail["outcomes"]
    if (not isinstance(collected, list) or not collected or not isinstance(items, dict)
            or set(collected) != items.keys() or len(collected) != len(items)
            or any(not isinstance(nodeid, str) or not nodeid.partition("::")[2] for nodeid in collected)
            or {nodeid.partition("::")[0] for nodeid in items} != set(tests) or not set(tests) <= oracle["files"].keys()
            or not all(state in FAILURES | UNCONFIRMED | {"passed"} for state in items.values())
            or int(any(state in FAILURES for state in items.values())) != data["exit_code"]):
        raise ValueError(f"Coleção ou desfechos inconsistentes em {receipt.name}.")
    subtests = detail.get("subtests", {})
    if (not isinstance(subtests, dict) or not subtests.keys() <= items.keys()
            or not all(isinstance(names, list) and all(isinstance(n, str) for n in names) for names in subtests.values())):
        raise ValueError(f"Registro de subtestes inconsistente em {receipt.name}.")
    if "subtest_outcomes" in detail:
        states = detail["subtest_outcomes"]
        if (not isinstance(states, dict) or states.keys() != subtests.keys()
                or not all(isinstance(row, list) and len(row) == len(subtests[nodeid]) and all(
                    isinstance(state, str) and state in OUTCOME_PRIORITY and state != "error"
                    and OUTCOME_PRIORITY[state] <= OUTCOME_PRIORITY[items[nodeid]] for state in row
                ) for nodeid, row in states.items())):
            raise ValueError(f"Desfechos de subtestes inconsistentes em {receipt.name}.")
        run["subtest_outcomes"] = states
    run["failure_reports"] = check_terminal(lines, run["counts"], items, detail)
    if "phase_outcomes" in detail:
        run["phase_outcomes"] = check_phases(detail, items, run["failure_reports"])
    if "call_failure_kinds" in detail:
        kinds = detail["call_failure_kinds"]
        phases = run.get("phase_outcomes")
        if (phases is None or not isinstance(kinds, dict)
                or kinds.keys() != {nodeid for nodeid, row in phases.items() if row.get("call") == "failed"}
                or any(value is not None and (type(value) is not str or value not in ("assertion", "subtests"))
                       for value in kinds.values())
                or any(value == "subtests" and "failed" not in detail.get("subtest_outcomes", {}).get(nodeid, [])
                       for nodeid, value in kinds.items())):
            raise ValueError(f"Tipos de falha de chamada inconsistentes em {receipt.name}.")
        run["call_failure_kinds"] = kinds
    if "assertion_site_digests" in detail:
        sites = detail["assertion_site_digests"]
        kinds = run.get("call_failure_kinds")
        if (kinds is None or not isinstance(sites, dict)
                or sites.keys() != {nodeid for nodeid, kind in kinds.items() if kind == "assertion"}
                or any(digest is not None and (type(digest) is not str or not re.fullmatch(r"[0-9a-f]{64}", digest))
                       for digest in sites.values())):
            raise ValueError(f"Identidades de assertiva inconsistentes em {receipt.name}.")
        run["assertion_site_digests"] = sites
    if "parameter_digests" in detail:
        parameters = detail["parameter_digests"]
        if (not isinstance(parameters, dict) or not parameters.keys() <= items.keys()
                or any(digest is not None and (not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest))
                       for digest in parameters.values())):
            raise ValueError(f"Identidades de parâmetros inconsistentes em {receipt.name}.")
        run["parameter_digests"] = parameters
    return {**run, "outcomes_sha256": digest, "outcomes": items, "subtests": subtests,
            "failed": sorted(n for n, s in items.items() if s in FAILURES)}


def subtest_counts(run: dict, nodeid: str) -> dict[str, Counter]:
    names = run["subtests"].get(nodeid, [])
    states = run.get("subtest_outcomes", {}).get(nodeid)
    if states is None:
        # A passing parent certifies that every observed subtest passed.
        states = ["passed" if run["outcomes"].get(nodeid) == "passed" else None] * len(names)
    counts = {}
    for name, state in zip(names, states, strict=True):
        counts.setdefault(name, Counter())[state] += 1
    return counts


def compare_subtests(reference: dict, candidate: dict) -> dict:
    new_failures, missing, unconfirmed, ambiguous = {}, {}, {}, {}
    for nodeid in sorted(reference["subtests"].keys() | candidate["subtests"].keys()):
        before = subtest_counts(reference, nodeid)
        after = subtest_counts(candidate, nodeid)
        parent_failed = reference["outcomes"].get(nodeid) in FAILURES
        for name in sorted(before.keys() | after.keys()):
            old = before.get(name, Counter())
            new = after.get(name, Counter())
            old_count, new_count = old.total(), new.total()
            if new_count < old_count:
                missing.setdefault(nodeid, []).extend([name] * (old_count - new_count))

            old_failed = sum(old[state] for state in FAILURES)
            new_failed = sum(new[state] for state in FAILURES)
            # An unknown result from a failing parent might account for the same failure.
            newly_failed = new_failed - old_failed - (old[None] if parent_failed else 0)
            if newly_failed > 0:
                new_failures.setdefault(nodeid, []).extend([name] * newly_failed)

            new_unconfirmed = sum(new[state] for state in UNCONFIRMED)
            changes = new - old
            lost = max(0, sum(changes[state] for state in UNCONFIRMED) - old[None])
            kind_changed = new_failed <= old_failed and any(changes[state] for state in FAILURES)
            if lost or kind_changed:
                unconfirmed.setdefault(nodeid, []).extend([name] * max(lost, int(kind_changed)))

            # Equal labels do not establish which occurrence in a mixed group failed or skipped.
            unknown = new[None] or old[None] and (new_failed or new_unconfirmed)
            mixed_failures = new_failed and old_failed and (old_failed < old_count or new_count > old_count)
            # A passing occurrence can replace a failed one while preserving a repeated label.
            ambiguous_recovery = old_failed and new_count >= max(2, old_count) and new["passed"] == new_count
            old_unconfirmed = sum(old[state] for state in UNCONFIRMED)
            mixed_coverage = new_unconfirmed and not lost and old_count > 1 and old_count > old_unconfirmed
            if unknown or mixed_failures or mixed_coverage or ambiguous_recovery:
                ambiguous.setdefault(nodeid, []).append(name)
    return {"new_subtest_failures": new_failures, "missing_subtests": missing,
            "unconfirmed_subtests": unconfirmed, "ambiguous_subtests": ambiguous}


def compare_phases(before: dict, after: dict) -> tuple[dict[str, dict[str, str]], list[str]]:
    regressions = {}
    unconfirmed = []
    for nodeid in sorted(before.keys() & after.keys()):
        old, new = before[nodeid], after[nodeid]
        old_failures = {phase for phase, status in old.items() if status in FAILURES}
        new_failures = {phase for phase, status in new.items() if status in FAILURES}
        added_failures = new_failures - old_failures
        lost_phase = any(status != new.get(phase) and new.get(phase) in UNCONFIRMED for phase, status in old.items())
        lost_call = "call" in old and "call" not in new
        moved_failure = bool(added_failures and old_failures - new_failures)
        changed_failure = any(old[phase] != new[phase] for phase in old_failures & new_failures)
        if added_failures and not moved_failure:
            regressions[nodeid] = {phase: new[phase] for phase in sorted(added_failures)}
        if lost_phase or lost_call or moved_failure or changed_failure:
            unconfirmed.append(nodeid)
    return regressions, unconfirmed


def compare_parameters(reference: dict, candidate: dict, recoveries: set[str]) -> tuple[set[str], set[str], set[str]]:
    old, new = reference.get("parameter_digests"), candidate.get("parameter_digests")
    if old is None or new is None:
        # pytest.HIDDEN_PARAM can omit the parameter suffix entirely.
        return set(), recoveries, set()

    shared = reference["outcomes"].keys() & candidate["outcomes"].keys()
    changed = {n for n in shared if (n in old) != (n in new) or
               (old.get(n) is not None and new.get(n) is not None and old[n] != new[n])}
    unconfirmed = {n for n in recoveries - changed if n in old and (old[n] is None or new[n] is None)}
    transitions = {n for n in shared if n in old and n in new and (old[n] is None) != (new[n] is None)}
    return changed, unconfirmed, transitions


def compare(reference_receipt: Path, reference_sha: str, candidate_receipt: Path, candidate_sha: str,
            oracle_path: Path | None = None, *, require_phase_evidence: bool = False,
            required_resolutions: tuple[str, ...] = (), require_distinct_revisions: bool = False) -> dict:
    if require_distinct_revisions and reference_sha == candidate_sha:
        raise ValueError("A comparação exige revisões distintas para referência e candidato.")
    oracle = read_oracle(oracle_path) if oracle_path is not None else None
    reference = verified(reference_receipt, reference_sha, oracle)
    candidate = verified(candidate_receipt, candidate_sha, oracle)
    result = {"reference": reference, "candidate": candidate, "status": "inconclusive", "resolved_failures": []}
    if oracle is None:
        return {**result, "reason": "Recibos agregados sem manifesto independente e resultados por teste."}

    phase_arms = ["phase_outcomes" in arm for arm in (reference, candidate)]
    phase_failures, phase_changes = {}, []
    if all(phase_arms):
        phase_failures, phase_changes = compare_phases(
            reference["phase_outcomes"], candidate["phase_outcomes"],
        )
    elif require_phase_evidence or any(phase_arms):
        raise ValueError("A comparação exige os desfechos por fase nos dois recibos.")
    before, after = reference["outcomes"], candidate["outcomes"]
    previous, current = set(reference["failed"]), set(candidate["failed"])
    removed = sorted(before.keys() - after.keys())
    changes = {n: [before[n], after[n]] for n in sorted(before.keys() & after.keys()) if before[n] != after[n]}
    lost = [n for n, (old, new) in changes.items() if new in UNCONFIRMED or old in FAILURES and new in FAILURES]
    subtests = compare_subtests(reference, candidate)
    new_failures = sorted(current - previous)
    shared_failures = sorted(previous & current)
    unconfirmed_call_failures = []
    kind_arms = ["call_failure_kinds" in arm for arm in (reference, candidate)]
    site_arms = ["assertion_site_digests" in arm for arm in (reference, candidate)]
    if all(phase_arms) and (require_phase_evidence or all(kind_arms)):
        for nodeid in shared_failures:
            old_kind = reference.get("call_failure_kinds", {}).get(nodeid)
            new_kind = candidate.get("call_failure_kinds", {}).get(nodeid)
            unconfirmed_kind = old_kind is None or old_kind != new_kind
            if old_kind == new_kind == "assertion" and (require_phase_evidence or all(site_arms)):
                old_site = reference.get("assertion_site_digests", {}).get(nodeid)
                new_site = candidate.get("assertion_site_digests", {}).get(nodeid)
                unconfirmed_kind = old_site is None or old_site != new_site
            if (reference["phase_outcomes"][nodeid].get("call") == "failed"
                    and candidate["phase_outcomes"][nodeid].get("call") == "failed"
                    and unconfirmed_kind):
                unconfirmed_call_failures.append(nodeid)
    additional_failure_reports = {}
    for nodeid in shared_failures:
        previous_reports = reference["failure_reports"][nodeid]
        current_reports = candidate["failure_reports"][nodeid]
        if before[nodeid] != after[nodeid] and previous_reports - current_reports:
            continue
        increases = current_reports - previous_reports
        if increases:
            additional_failure_reports[nodeid] = increases
    recoveries = {n for n in previous if after.get(n) == "passed"}
    changed_parameters, unconfirmed_parameters, parameter_transitions = compare_parameters(reference, candidate, recoveries)
    unverified = (subtests["missing_subtests"].keys() | subtests["ambiguous_subtests"].keys()
                  | changed_parameters | unconfirmed_parameters | parameter_transitions)
    resolved = sorted(recoveries - unverified)
    unmet = sorted(set(required_resolutions) - set(resolved))
    status = "comparable"
    if new_failures or phase_failures or additional_failure_reports or subtests["new_subtest_failures"]:
        status = "regression"
    elif (removed or lost or phase_changes or unconfirmed_call_failures or unmet
          or changed_parameters or unconfirmed_parameters or parameter_transitions or any(subtests.values())
          or any(after[n] in UNCONFIRMED for n in after.keys() - before.keys())
          or all(s in UNCONFIRMED for s in before.values()) or all(s in UNCONFIRMED for s in after.values())):
        status = "inconclusive"
    return {**result, "status": status, "oracle_sha256": oracle["sha256"],
            "new_failures": new_failures, "shared_failures": shared_failures,
            "new_phase_failures": phase_failures,
            "unconfirmed_call_failures": unconfirmed_call_failures,
            "additional_failure_reports": additional_failure_reports,
            "resolved_failures": resolved, "unmet_required_resolutions": unmet,
            "changed_parameters": sorted(changed_parameters),
            "unconfirmed_parameter_recoveries": sorted(unconfirmed_parameters),
            "unconfirmed_parameter_transitions": sorted(parameter_transitions),
            "removed_tests": removed, "added_tests": sorted(after.keys() - before.keys()),
             "outcome_changes": changes, "unconfirmed_changes": lost, "unconfirmed_phase_changes": phase_changes, **subtests,
            "removed_test_modules": sorted(set(reference["tests"]) - set(candidate["tests"])),
            "added_test_modules": sorted(set(candidate["tests"]) - set(reference["tests"]))}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Conferir dois recibos pytest do RSI e seus logs locais.")
    parser.add_argument("--reference", required=True, help="SHA completo da referência selecionada")
    parser.add_argument("--candidate", required=True, help="SHA completo da revisão candidata")
    parser.add_argument("--oracle", type=Path, help="Manifesto de validação congelado pelo operador")
    parser.add_argument("--require-phase-evidence", action="store_true", help="Exigir recibos com desfechos por fase")
    parser.add_argument("--require-distinct-revisions", action="store_true",
                        help="Exigir revisões distintas na referência e no candidato")
    parser.add_argument("--require-resolved", metavar="NODEID", action="append", default=[],
                        help="Exigir que este teste falho passe no candidato (repetível)")
    parser.add_argument("reference_receipt", type=Path)
    parser.add_argument("candidate_receipt", type=Path)
    args = parser.parse_args(argv)
    try:
        result = compare(args.reference_receipt, args.reference, args.candidate_receipt, args.candidate, args.oracle,
                         require_phase_evidence=args.require_phase_evidence,
                         required_resolutions=tuple(args.require_resolved),
                         require_distinct_revisions=args.require_distinct_revisions)
    except (KeyError, OSError, TypeError, ValueError) as error:
        print(f"Comparação inconclusiva. {error}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=True, indent=2))
    return {"comparable": 0, "regression": 1, "inconclusive": 2}[result["status"]]


if __name__ == "__main__":
    sys.exit(main())
