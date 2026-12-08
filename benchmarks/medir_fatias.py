"""Measure the public slicing API against the labeled backward-slice cases."""
import json
from pathlib import Path

from anaconda_harness.slicing import slice_text


def measure():
    groups, rows = {}, []
    identifiers = set()
    cases = Path(__file__).resolve().with_name("casos_fatias.jsonl")
    with cases.open(encoding="utf-8") as stream:
        for line in stream:
            if not line.strip():
                continue
            case = json.loads(line)
            if case["id"] in identifiers:
                raise ValueError(f"Identificador de caso duplicado: {case['id']}.")
            identifiers.add(case["id"])

            try:
                part = slice_text(case["source"], case["line"])
                lines = [row["line"] for row in part["lines"]]
                unresolved = part["graph"]["unresolved_names"]
                error = None
            except ValueError as exc:
                lines, unresolved, error = None, None, str(exc)

            expected, wanted_names = case["expected_lines"], case["expected_unresolved"]
            rows.append({
                "id": case["id"], "group": case["group"], "line": case["line"], "expected_lines": expected,
                "lines": lines, "expected_unresolved": wanted_names, "unresolved": unresolved, "error": error,
            })
            metrics = groups.setdefault(case["group"], {
                "cases": 0, "exact": 0, "extra": 0, "missing": 0,
                "unresolved_cases": 0, "unresolved_exact": 0, "selected_lines": 0,
            })
            wanted, observed = set(expected), set(lines or ())
            metrics["cases"] += 1
            metrics["exact"] += int(error is None and lines == expected)
            metrics["extra"] += len(observed - wanted)
            metrics["missing"] += len(wanted - observed)
            metrics["selected_lines"] += len(observed)
            if wanted_names is not None:
                metrics["unresolved_cases"] += 1
                metrics["unresolved_exact"] += int(error is None and unresolved == wanted_names)

    return {"groups": groups, "rows": rows}


if __name__ == "__main__":
    print(json.dumps(measure(), ensure_ascii=True, indent=2))
