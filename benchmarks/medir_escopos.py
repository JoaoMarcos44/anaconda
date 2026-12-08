"""Measure the public source-contract API against the scope observation cases."""
import json
from pathlib import Path

from anaconda_harness.slicing import contract_source


def measure():
    groups, controls, rows = {}, {}, []
    identifiers = set()
    cases = Path(__file__).resolve().with_name("casos_escopos.jsonl")
    with cases.open(encoding="utf-8") as stream:
        for line in stream:
            if not line.strip():
                continue
            case = json.loads(line)
            if case["id"] in identifiers:
                raise ValueError(f"Identificador de caso duplicado: {case['id']}.")
            identifiers.add(case["id"])
            source = case["source"]
            if case.get("padded"):
                source += "reserva = '" + "z" * 8000 + "'\n"

            try:
                selected, source_bytes, names = contract_source(
                    source, "calcular", 1000, include_module=False
                )
                error = None
                selected_lines = [[number, text] for number, text in selected.items()]
            except ValueError as exc:
                names, error, selected_lines, source_bytes = None, str(exc), None, None

            expected, mode, group = case["expected"], case["mode"], case["group"]
            rows.append({
                "id": case["id"], "group": group, "mode": mode, "expected": expected,
                "names": names, "error": error, "lines": selected_lines, "source_bytes": source_bytes,
            })
            if mode == "names":
                metrics = groups.setdefault(group, {"cases": 0, "exact": 0, "tp": 0, "fp": 0, "fn": 0})
                wanted, observed = set(expected), set(names) if names is not None else set()
                metrics["cases"] += 1
                metrics["exact"] += int(error is None and observed == wanted and len(names) == len(observed))
                metrics["tp"] += len(wanted & observed)
                metrics["fp"] += len(observed - wanted)
                metrics["fn"] += len(wanted - observed)
            elif mode == "fallback":
                controls[case["id"]] = error is None and names == expected
            elif mode == "error":
                controls[case["id"]] = error is not None and error == expected
            else:
                raise ValueError(f"Modo de avaliação desconhecido: {mode}.")

    return {"groups": groups, "controls": controls, "rows": rows}


if __name__ == "__main__":
    print(json.dumps(measure(), ensure_ascii=True, indent=2))
