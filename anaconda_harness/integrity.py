"""Domain-separated SHA-256 Merkle commitment to an ordered audit and its evidence."""
import hashlib
import hmac
import json
import re
from typing import Any


LOCAL_METHODS = ("static_ast", "static_source")
BROKEN_EVIDENCE = "Falha na verificação da integridade das evidências."


def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _canonical(value) -> bytes:
    try:
        return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    except TypeError:  # A binary value stored in a text column cannot match any recorded hash.
        raise ValueError(BROKEN_EVIDENCE) from None


def digest(value):
    return hashlib.sha256(_canonical(value)).hexdigest()


def _hash(data):
    return hashlib.sha256(data).digest()


def merkle(records):
    layer = [_hash(b"\x00" + i.to_bytes(8, "big") + _canonical(record)) for i, record in enumerate(records)]
    while len(layer) > 1:
        layer = [_hash(b"\x01" + layer[i] + layer[i+1]) if i+1 < len(layer) else _hash(b"\x02" + layer[i])
                 for i in range(0, len(layer), 2)]
    return {"algorithm": "sha256-merkle-v1", "leaves": len(records), "root": layer[0].hex()}


def seal(report):
    header = {k: v for k, v in report.items() if k not in {"evidence_seal", "findings"}}
    return merkle([header, *report["findings"]])


def verify_seal(report, expected=None):
    recorded = report.get("evidence_seal")
    if expected is not None and (not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected)):
        raise ValueError("Raiz Merkle esperada inválida.")
    if recorded is None and expected is None:
        if report.get("method") in LOCAL_METHODS or "invocation_id" in (report.get("provider_execution") or {}):
            raise ValueError("Selo de integridade ausente.")
        return {"status": "legacy_unsealed"}
    actual = seal(report)
    if (recorded is not None and recorded != actual) or (expected and not hmac.compare_digest(expected, actual["root"])):
        raise ValueError(BROKEN_EVIDENCE)
    return {"status": "verified", **actual}
