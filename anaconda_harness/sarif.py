"""SARIF 2.1.0 export of ANACONDA's local AST results."""
from urllib.parse import quote

from .integrity import LOCAL_METHODS
from .static_rules import BY_ID


def export(report):
    if report.get("method") not in LOCAL_METHODS:
        raise ValueError("O formato SARIF exige um relatório do analisador AST.")
    rules = [BY_ID[i] for i in report["rule_ids"] if i in BY_ID]
    results = []
    for item in report["findings"]:
        location = {"artifactLocation": {"uri": quote(item["path"], safe="/")},
                    "region": {"startLine": item["line"], "startColumn": item["column"]}}
        result = {"ruleId": item["rule_id"], "level": "warning" if item["severity"] == "MEDIUM" else "note",
                  "message": {"text": item["observation"]}, "locations": [{"physicalLocation": location}],
                  "partialFingerprints": {"anacondaFinding/v1": item["finding_id"]}}
        if item.get("references"):
            result["relatedLocations"] = [
                {"id": i, "physicalLocation": {"artifactLocation": {"uri": quote(ref["path"], safe="/")},
                                              "region": {"startLine": ref["line"]}}}
                for i, ref in enumerate(item["references"], 1)
            ]
        if item.get("partial_evidence"):
            result["properties"] = {"partialEvidence": True}
        results.append(result)
    return {"version": "2.1.0", "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
            "runs": [{"tool": {"driver": {"name": "ANACONDA", "version": report["model"],
                              "rules": [{"id": rule.id, "shortDescription": {"text": rule.name}} for rule in rules]}},
                      "columnKind": "unicodeCodePoints", "results": results,
                      "properties": {"commit": report["commit"], "auditId": report["audit_id"],
                                     "evidenceRoot": report["evidence_seal"]["root"]}}]}
