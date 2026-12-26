"""Reproducible, inert audit revisions and explicitly attributed judgments."""
from __future__ import annotations

from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess

from .bounded_io import read_limited
from .integrity import unique_object, verify_seal
from .ledger import load, recent_attempts
from .provider_usage import ESTIMATED_COST, RAW_TOKENS, TOKEN_FIELDS, measurement_totals, token_counts
from .snapshot import _environment, _git_executable


PROTOCOL = "audit-evaluation-v1"
MAX_INPUT_BYTES = 4 * 1024 * 1024
_IDENTITY = b"Fixture <fixture@example.invalid> 1735689600 +0000"
_DISCOUNT = '"""A taxa de desconto fixa e de dez por cento."""\nDISCOUNT_PERCENT = 10\n'
_TOTAL = ('"""O total deve ser o subtotal menos dez por cento de desconto."""\n'
          'from .discount import DISCOUNT_PERCENT\n\n\n'
          'def total(subtotal):\n')
_CASES = (
    ("discount_bug", "discount bug", _TOTAL +
     '    amount = subtotal * DISCOUNT_PERCENT / 100\n    return subtotal + amount\n'),
    ("discount_fixed", "discount fixed", _TOTAL +
     '    amount = subtotal * DISCOUNT_PERCENT / 100\n    return subtotal - amount\n'),
    ("discount_control", "discount control", _TOTAL +
     '    return subtotal * (100 - DISCOUNT_PERCENT) / 100\n'),
)
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_FIELDS = {"origin", "cause", "impact", "correction", "false_positive", "helped", "context"}


def _object_hash(kind, data):
    return hashlib.sha1(kind.encode("ascii") + b" " + str(len(data)).encode("ascii") + b"\0" + data).digest()


def _expected_commits():
    """Calculate Git identities without importing or executing any fixture source."""
    parent = None
    result = {}
    for case, message, total in _CASES:
        files = {"discount.py": _DISCOUNT.encode(), "total.py": total.encode()}
        tree = b"".join(b"100644 " + name.encode() + b"\0" + _object_hash("blob", content)
                        for name, content in sorted(files.items()))
        src = _object_hash("tree", tree)
        root = _object_hash("tree", b"40000 src\0" + src).hex()
        contents = (f"tree {root}\n" + (f"parent {parent}\n" if parent else "")).encode()
        contents += b"author " + _IDENTITY + b"\ncommitter " + _IDENTITY + b"\n\n" + message.encode() + b"\n"
        parent = _object_hash("commit", contents).hex()
        result[case] = parent
    return result


def create_fixture(repo: Path):
    """Create three deterministic revisions without executing or importing their files."""
    repo = Path(repo)
    repo.mkdir()
    env = _environment()
    env.update(GIT_AUTHOR_DATE="2025-01-01T00:00:00Z", GIT_COMMITTER_DATE="2025-01-01T00:00:00Z")

    def git(*args):
        try:
            return subprocess.check_output([_git_executable(), "-C", str(repo), *args], env=env,
                                           stderr=subprocess.DEVNULL, timeout=30, encoding="utf-8").strip()
        except (OSError, subprocess.SubprocessError):
            raise ValueError("O Git não concluiu a criação da fixture sintética.") from None

    git("init", "-q", "--template=", "--object-format=sha1")
    (repo / "src").mkdir()
    (repo / "src" / "discount.py").write_bytes(_DISCOUNT.encode("utf-8"))
    expected = _expected_commits()
    cases = []
    for case, message, source in _CASES:
        (repo / "src" / "total.py").write_bytes(source.encode("utf-8"))
        git("-c", "core.autocrlf=false", "add", "--", "src")
        git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "-qm", message)
        commit = git("rev-parse", "HEAD")
        if commit != expected[case]:
            raise ValueError("O Git produziu uma revisão diferente da fixture esperada.")
        cases.append({"case_id": case, "commit": commit, "scope": "src"})
    return {"protocol": PROTOCOL, "cases": cases}


def _judgment(value):
    if value is None:
        return None
    if not isinstance(value, dict) or not _FIELDS <= value.keys() or value.keys() - (_FIELDS | {"notes", "reviewer", "decision"}):
        raise ValueError("Julgamento incompleto ou com campos desconhecidos.")
    choices = {"origin": {"human", "synthetic"}, "cause": {"correct", "incorrect", "unknown", "not_applicable"},
               "impact": {"correct", "incorrect", "unknown", "not_applicable"},
               "correction": {"adequate", "inadequate", "unknown", "not_applicable"},
               "context": {"sufficient", "insufficient", "unknown"}}
    if "decision" in value:
        choices["decision"] = {"correct", "incorrect", "unknown"}
    if any(not isinstance(value[key], str) or value[key] not in allowed for key, allowed in choices.items()):
        raise ValueError("Valor de julgamento desconhecido.")
    if any(value[key] is not None and type(value[key]) is not bool for key in ("false_positive", "helped")):
        raise ValueError("Falso positivo e utilidade devem ser booleanos ou null.")
    if any(key in value and (not isinstance(value[key], str) or not value[key].strip() or len(value[key]) > 4000)
           for key in ("notes", "reviewer")):
        raise ValueError("Revisor ou nota inválido.")
    return {"decision": "unknown", **value}


def semantic_approval(judgment):
    """Derive only from the explicit assessment, never from a literal citation."""
    if judgment is None or judgment["context"] != "sufficient":
        return None
    if (judgment.get("decision") == "incorrect" or judgment["cause"] == "incorrect" or judgment["impact"] == "incorrect"
            or judgment["correction"] == "inadequate" or judgment["false_positive"] is True):
        return False
    if (judgment["cause"] == "correct" and judgment["impact"] == "correct"
            and judgment["correction"] == "adequate" and judgment["false_positive"] is False):
        return True
    return None


def _measure(value, *, integer=False):
    if value is None:
        return None
    if (type(value) not in ((int,) if integer else (int, float)) or value < 0
            or (type(value) is float and not math.isfinite(value))):
        raise ValueError("Medição inválida no recibo do provedor.")
    return value


def _summary(rows):
    by_origin = {}
    for origin in ("human", "synthetic"):
        items = [r["judgment"] for r in rows if r["judgment"] and r["judgment"]["origin"] == origin]
        group = {"count": len(items)}
        for name, choices in (("cause", ("correct", "incorrect", "unknown", "not_applicable")),
                              ("impact", ("correct", "incorrect", "unknown", "not_applicable")),
                              ("correction", ("adequate", "inadequate", "unknown", "not_applicable")),
                              ("decision", ("correct", "incorrect", "unknown")),
                              ("context", ("sufficient", "insufficient", "unknown"))):
            counts = Counter(item[name] for item in items)
            group[name] = {choice: counts[choice] for choice in choices}
        for name in ("false_positive", "helped"):
            group[name] = {"yes": sum(x[name] is True for x in items),
                           "no": sum(x[name] is False for x in items),
                           "unknown": sum(x[name] is None for x in items)}
        by_origin[origin] = group
    partial = any(row["usage_source"] == "assistant_message" for row in rows)
    return {"states": dict(sorted(Counter(row["state"] for row in rows).items())),
            "categories": dict(sorted(Counter(row["category"] for row in rows if row["category"]).items())),
            "inconclusive_reasons": dict(sorted(Counter(reason for row in rows for reason in row["inconclusive_reasons"]).items())),
            "inconclusive": sum(row["inconclusive"] for row in rows), "by_origin": by_origin,
            "unjudged": sum(row["audit_id"] is not None and row["judgment"] is None for row in rows),
            "elapsed_ms": measurement_totals([row["elapsed_ms"] for row in rows], len(rows), count_key="reported"),
            "usage": {key: measurement_totals([row["usage"][key] for row in rows], len(rows),
                                              count_key="reported", partial=partial)
                      for key in TOKEN_FIELDS},
            ESTIMATED_COST: measurement_totals([row[ESTIMATED_COST] for row in rows], len(rows),
                                              count_key="reported", decimal_cost=True)}


def evaluate(profile: Path, input_path: Path):
    """Join assessments to sealed reports and receipts from the specified profile."""
    try:
        data = json.loads(read_limited(input_path, MAX_INPUT_BYTES), object_pairs_hook=unique_object)
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        raise ValueError("Arquivo de avaliações JSON inválido.") from None
    if (not isinstance(data, dict) or set(data) != {"version", "records"} or type(data["version"]) is not int
            or data["version"] != 1 or not isinstance(data["records"], list) or not data["records"]
            or len(data["records"]) > 10000):
        raise ValueError("Arquivo deve conter version 1 e uma lista não vazia de records.")
    expected = _expected_commits()
    rows, seen = [], set()
    for item in data["records"]:
        if (not isinstance(item, dict) or item.keys() - {"case_id", "audit_id", "attempt_id", "response_sha256", "judgment"}
                or not isinstance(item.get("case_id"), str) or item.get("case_id") not in expected
                or ("audit_id" in item) == ("attempt_id" in item)):
            raise ValueError("Registro exige um caso conhecido e um único ID de auditoria ou tentativa.")
        case, audit_id = item["case_id"], item.get("audit_id")
        label = _judgment(item.get("judgment"))
        report = load(profile, audit_id) if audit_id is not None else None
        if report is not None:
            if (verify_seal(report)["status"] != "verified" or report.get("scope") != "src"
                    or not report.get("attempt_id")):
                raise ValueError("Relatório sem selo, escopo ou tentativa de auditoria verificáveis.")
            attempt_id = report["attempt_id"]
        else:
            attempt_id = item.get("attempt_id")
            if label is not None:
                raise ValueError("Não há relatório para o julgamento semântico informado.")
        if not isinstance(attempt_id, str) or not attempt_id.startswith("attempt_") or attempt_id in seen:
            raise ValueError("Tentativa inválida ou repetida.")
        found = recent_attempts(profile, attempt_id)
        if len(found) != 1:
            raise ValueError("Tentativa não encontrada no perfil.")
        attempt = found[0]
        if attempt.get("commit") != expected[case]:
            raise ValueError("O commit da tentativa não corresponde ao caso selecionado.")
        state = attempt.get("state")
        if state not in {"started", "completed", "failed", "refused", "interrupted"}:
            raise ValueError("Estado de tentativa desconhecido.")
        execution = attempt.get("provider_execution") or {}
        if state != "started" and not attempt.get("receipt_seal"):
            raise ValueError("A tentativa concluída não possui recibo selado.")
        if report is not None:
            if (state != "completed" or attempt.get("audit_id") != audit_id
                    or attempt.get("selection_id") != report.get("selection_id")
                    or attempt.get("commit") != report.get("commit")
                    or attempt.get("provider") != report.get("provider") or attempt.get("model") != report.get("model")
                    or execution != report.get("provider_execution")):
                raise ValueError("Relatório e recibo da tentativa não correspondem.")
        elif state == "completed" or attempt.get("audit_id") is not None:
            raise ValueError("Uma tentativa concluída deve ser importada pelo audit_id.")
        actual_hash = execution.get("response_sha256")
        supplied_hash = item.get("response_sha256")
        if actual_hash is not None and (not isinstance(actual_hash, str) or not _SHA.fullmatch(actual_hash)):
            raise ValueError("Hash de resposta inválido no recibo.")
        if supplied_hash != actual_hash or (report is not None and actual_hash is None):
            raise ValueError("O hash da resposta não corresponde ao recibo e ao relatório.")
        usage = execution.get("usage")
        if usage is not None and not isinstance(usage, dict):
            raise ValueError("Contadores de uso inválidos no recibo.")
        usage = {key: _measure((usage or {}).get(key), integer=True) for key in RAW_TOKENS}
        provider = attempt.get("provider")
        coverage = report.get("coverage") if report is not None else None
        submitted = coverage.get("submitted") if isinstance(coverage, dict) else None
        complete = (isinstance(submitted, list) and len(submitted) == 2
                    and set(submitted) == {"src/discount.py", "src/total.py"})
        findings = report.get("findings", []) if report is not None else []
        approval = semantic_approval(label) if findings and complete else None
        reasons = []
        if state != "completed":
            reasons.append(execution.get("category") or state)
        elif not complete:
            reasons.append("incomplete_context")
        if report is not None:
            if label is None:
                reasons.append("unjudged")
            elif label["context"] != "sufficient":
                reasons.append("incomplete_context" if label["context"] == "insufficient" else "unknown_context")
            elif approval is None and not (not findings and label["decision"] in {"correct", "incorrect"}
                                            and all(label[k] == "not_applicable" for k in ("cause", "impact", "correction"))):
                reasons.append("semantic_unresolved")
        reasons = list(dict.fromkeys(reasons))
        if reasons:
            approval = None if "incomplete_context" in reasons or "unknown_context" in reasons else approval
        rows.append({"case_id": case, "commit": attempt["commit"], "audit_id": audit_id, "attempt_id": attempt_id,
                     "response_sha256": actual_hash, "state": state, "category": execution.get("category"),
                     "provider": provider, "model": attempt.get("model"),
                     "reported_model": execution.get("reported_model"), "outcome": execution.get("outcome"),
                     "selection_id": attempt.get("selection_id"), "coverage": coverage,
                     "inconclusive": bool(reasons), "inconclusive_reasons": reasons,
                     "judgment": label, "semantic_approval": approval,
                     "elapsed_ms": _measure(execution.get("elapsed_ms")), "usage": token_counts(usage, provider),
                     "usage_source": execution.get("usage_source"),
                     ESTIMATED_COST: _measure(execution.get(ESTIMATED_COST))})
        seen.add(attempt_id)
    return {"protocol": PROTOCOL, "records": rows, "summary": _summary(rows)}
