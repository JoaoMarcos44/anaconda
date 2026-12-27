"""Score one specified contract per case. Abstentions and unobserved turns stay explicit."""

import json

from .experiment_data import ENTRY
from .local_tools import unique_object
from .provider_usage import ESTIMATED_COST, RAW_TOKENS, TOKEN_FIELDS, measurement_totals, token_counts


LEGACY_TOKEN_FIELDS = RAW_TOKENS[:3]


def adjudicate(text, shown, key):
    answer = json.loads(text, object_pairs_hook=unique_object)
    if (
        not isinstance(answer, dict)
        or set(answer) != {"verdict", "explanation", "citations"}
        or answer["verdict"] not in ("violated", "satisfied", "inconclusive")
        or not isinstance(answer["explanation"], str)
        or not answer["explanation"].strip()
        or not isinstance(answer["citations"], list)
        or len(answer["citations"]) > 32
    ):
        raise ValueError("Resposta fora do protocolo de avaliação.")
    literal = target = 0
    for citation in answer["citations"]:
        if (
            not isinstance(citation, dict)
            or set(citation) != {"path", "line", "quote"}
            or type(citation["line"]) is not int
            or citation["line"] < 1
            or not isinstance(citation["path"], str)
            or not isinstance(citation["quote"], str)
        ):
            raise ValueError("Citação fora do protocolo.")
        line = shown.get(citation["path"], {}).get(citation["line"])
        matches = bool(line and citation["quote"].strip() and line.strip() == citation["quote"].strip())
        literal += matches
        target += matches and citation["path"] == ENTRY and citation["line"] in key["lines"]
    gold = key["verdict"]
    verdict = answer["verdict"]
    return {
        "verdict": verdict,
        "expected": gold,
        "citations": len(answer["citations"]),
        "literal_citations": literal,
        "correct_with_evidence": bool(verdict == gold and target and literal == len(answer["citations"])),
        "response": answer,
    }


def ratio(a, b):
    return a / b if b else None


def summarize(rows, expected, *, legacy=False, decimal_cost=True):
    evaluated = [row["score"] for row in rows if row.get("status") == "scored"]
    metrics = None
    if len(evaluated) == expected and expected:
        positives = [r for r in evaluated if r["expected"] == "violated"]
        tp = sum(r["verdict"] == "violated" for r in positives)
        fp = sum(r["verdict"] == "violated" and r["expected"] == "satisfied" for r in evaluated)
        fn = len(positives) - tp
        quotes = sum(r["citations"] for r in evaluated)
        metrics = {
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "tn": sum(r["verdict"] == r["expected"] == "satisfied" for r in evaluated),
            "abstained": sum(r["verdict"] == "inconclusive" for r in evaluated),
            "precision": ratio(tp, tp + fp),
            "recall": ratio(tp, tp + fn),
            "f1": ratio(2 * tp, 2 * tp + fp + fn),
            "literal_citation_rate": ratio(sum(r["literal_citations"] for r in evaluated), quotes),
            "correct_with_evidence_rate": ratio(
                sum(r["correct_with_evidence"] for r in evaluated), len(evaluated)
            ),
        }
    group = {
        "planned": expected,
        "attempted": len(rows),
        "scored": len(evaluated),
        "metrics": metrics,
    }
    if legacy:
        # Preserve the precise aggregates in previously sealed summaries.
        tokens = {}
        for field in LEGACY_TOKEN_FIELDS:
            values = [r["usage"][field] for r in rows if r.get("usage") and field in r["usage"]]
            tokens[field] = {
                "observed_trials": len(values),
                "observed_sum": sum(values) if values else None,
                "total": sum(values) if len(values) == expected and expected else None,
            }
        return {**group, "tokens": tokens}

    receipts = [row.get("provider_execution") or {} for row in rows]
    partial = any(receipt.get("usage_source") == "assistant_message" for receipt in receipts)
    usage = [token_counts(row.get("usage"), row.get("transport")) for row in rows]
    return {
        **group,
        "tokens": {
            field: measurement_totals([counts[field] for counts in usage], expected,
                                      count_key="observed_trials", partial=partial)
            for field in TOKEN_FIELDS
        },
        ESTIMATED_COST: measurement_totals([receipt.get(ESTIMATED_COST) for receipt in receipts], expected,
                                          count_key="observed_trials", decimal_cost=decimal_cost),
    }
