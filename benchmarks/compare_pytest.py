"""Compare two explicitly identified pytest runs from their receipts and saved logs."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys


def verified(receipt: Path, expected_commit: str) -> dict:
    data = json.loads(receipt.read_bytes())
    if not re.fullmatch(r"[0-9a-f]{40}", expected_commit) or data["commit"] != expected_commit:
        raise ValueError(f"O recibo {receipt.name} pertence a outra revisão.")
    tests = data["tests"]
    if not isinstance(tests, list) or not tests or not all(isinstance(t, str) and t for t in tests):
        raise ValueError(f"Seleção de testes inválida em {receipt.name}.")
    if len(set(tests)) != len(tests):
        raise ValueError(f"Seleção de testes duplicada em {receipt.name}.")

    raw = receipt.with_suffix(".log").read_bytes()
    declared = data["log_sha256"]
    stored = hashlib.sha256(raw).hexdigest()
    if stored == declared:
        representation = "stored_bytes"
    elif b"\r\r\n" in raw and hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest() == declared:
        representation = "before_windows_newline_translation"
    else:
        raise ValueError(f"O hash do log diverge do recibo {receipt.name}.")

    lines = raw.decode("utf-8").splitlines()
    last = next((line for line in reversed(lines) if line.strip()), "")
    if not last or last != data["summary"] or any("stopping after" in line for line in lines):
        raise ValueError(f"O log de {receipt.name} está incompleto.")
    failed = sorted(line.removeprefix("FAILED ").partition(" - ")[0] for line in lines if line.startswith("FAILED "))
    counts = {label: int(n) for n, label in re.findall(r"(\d+) (subtests passed|passed|failed|skipped|deselected|errors?)\b", last)}
    if ("interrupted" in last or counts.get("deselected") or counts.get("error") or counts.get("errors")
            or not (counts.get("passed") or failed)
            or counts.get("failed", 0) != len(failed) or len(failed) != len(set(failed))
            or type(data["exit_code"]) is not int or data["exit_code"] != int(bool(failed))):
        raise ValueError(f"As contagens do pytest divergem da conclusão de {receipt.name}.")
    return {"commit": expected_commit, "tests": tests, "pytest_exit": data["exit_code"], "counts": counts,
            "failed": failed, "declared_log_sha256": declared, "stored_log_sha256": stored,
            "hash_representation": representation, "elapsed_s": data["elapsed_s"]}


def compare(reference_receipt: Path, reference_sha: str, candidate_receipt: Path, candidate_sha: str) -> dict:
    reference = verified(reference_receipt, reference_sha)
    candidate = verified(candidate_receipt, candidate_sha)
    missing = sorted(set(reference["tests"]) - set(candidate["tests"]))
    if missing:
        raise ValueError("O candidato omitiu módulos da referência: " + ", ".join(missing))
    previous, current = set(reference["failed"]), set(candidate["failed"])
    return {"reference": reference, "candidate": candidate,
            "new_failures": sorted(current - previous), "resolved_failures": sorted(previous - current),
            "shared_failures": sorted(previous & current),
            "added_test_modules": sorted(set(candidate["tests"]) - set(reference["tests"]))}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Conferir dois recibos pytest do RSI e seus logs locais.")
    parser.add_argument("--reference", required=True, help="SHA completo da referência selecionada")
    parser.add_argument("--candidate", required=True, help="SHA completo da revisão candidata")
    parser.add_argument("reference_receipt", type=Path)
    parser.add_argument("candidate_receipt", type=Path)
    args = parser.parse_args(argv)
    try:
        result = compare(args.reference_receipt, args.reference, args.candidate_receipt, args.candidate)
    except (KeyError, OSError, TypeError, ValueError) as error:
        print(f"Comparação inconclusiva. {error}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=True, indent=2))
    return int(bool(result["new_failures"]))


if __name__ == "__main__":
    raise SystemExit(main())
