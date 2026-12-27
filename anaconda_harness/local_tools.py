"""Offline diagnostics and scoring for manually supplied benchmark data."""

from __future__ import annotations

from importlib import metadata as metadata
import hashlib
import json
import os
from pathlib import Path
import platform
import sys
from typing import Any

from . import claude_code, codex, providers
from ._version import package_version as package_version
from .bounded_io import read_limited, regular_input as regular_input
from .calibration import score_calibration
from .paired_controls import score_controls
from .privacy import display_path
from .review import unique_object
from .snapshot import _git_executable


MAX_BENCHMARK_BYTES = 4 * 1024 * 1024
CORPUS = Path(__file__).with_name("corpus-v1.json")


JOB_TITLE = "Configuração informada pelo Windows"
JOB_FIELDS = {
    "job_memory": "Memória do grupo", "active_processes": "Processos ativos",
    "kill_on_close": "Encerramento do grupo", "ui_restrictions": "Restrições da interface",
}


def _windows_job() -> dict[str, bool | str]:
    from .processes import ProcessLimits
    from .sandbox_git import MAX_SANDBOX_PROCESSES, SANDBOX_RAM_LIMIT
    from .windows_job import read_job_limits

    try:
        settings = read_job_limits(ProcessLimits(SANDBOX_RAM_LIMIT, MAX_SANDBOX_PROCESSES))
    except (AttributeError, OSError):
        settings = dict.fromkeys(JOB_FIELDS, False)
    if not all(settings.values()):
        settings["reason"] = "O Windows não confirmou todas as restrições. Evite testar patches e executar o RSI neste ambiente."
    return settings


def _public_executable(path: str | None) -> str | None:
    return display_path(path) if path else path


def doctor() -> dict[str, Any]:
    """Report local versions and executable availability without starting tools."""
    executables = {}
    for name in ("git", "codex", "claude"):
        if name in {"git", "codex"}:
            try:
                path = _git_executable() if name == "git" else codex.installed_path()
            except ValueError:
                path = None
        else:
            path = claude_code.installed_path()
        executables[name] = {"available": path is not None, "path": _public_executable(path)}
    report = {
        "python": {"version": platform.python_version(), "executable": _public_executable(sys.executable)},
        "package": {"version": package_version()},
        "executables": executables,
        "providers": {"codex": {"cli_available": executables["codex"]["available"],
                                "checksum_configured": bool(os.environ.get("ANACONDA_CODEX_SHA256")),
                                "capabilities": providers.get("codex").capabilities()},
                      "claude-code": {"cli_available": executables["claude"]["available"],
                                      "checksum_configured": bool(os.environ.get("ANACONDA_CLAUDE_CODE_SHA256")),
                                      "capabilities": providers.get("claude-code").capabilities()}},
    }
    if sys.platform == "win32":
        report["windows_job"] = _windows_job()
    return report


def finding_ids(value: Any, location: str) -> set[str]:
    if not isinstance(value, list):
        raise ValueError(f"{location} must be a list of finding IDs")
    if any(not isinstance(item, str) or not item.strip() for item in value):
        raise ValueError(f"{location} must contain non-empty string IDs")
    ids = set(value)
    if len(ids) != len(value):
        raise ValueError(f"{location} contains duplicate finding IDs")
    return ids


def score(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ValueError("input must be a JSON object")
    cases = data.get("cases")
    groups = data.get("groups")
    metadata = data.get("metadata", {})
    if not isinstance(cases, dict) or not cases:
        raise ValueError("cases must be a non-empty object")
    if not isinstance(groups, dict) or not groups:
        raise ValueError("groups must be a non-empty object")
    if not isinstance(metadata, dict):
        raise ValueError("metadata must be an object")

    expected = {}
    for case_id, case in cases.items():
        if not case_id.strip() or not isinstance(case, dict) or "expected_findings" not in case:
            raise ValueError("each case needs an ID and expected_findings")
        expected[case_id] = finding_ids(case["expected_findings"], f"case {case_id}")

    results = {}
    observations = {}
    for group_id, findings_by_case in groups.items():
        if not group_id.strip() or not isinstance(findings_by_case, dict):
            raise ValueError("each group needs an ID and an object of cases")
        missing = sorted(expected.keys() - findings_by_case.keys())
        extra = sorted(findings_by_case.keys() - expected.keys())
        if missing or extra:
            raise ValueError(f"group {group_id} case mismatch: missing {missing}, extra {extra}")

        tp = fp = fn = 0
        recorded = {}
        for case_id, labels in expected.items():
            findings = finding_ids(findings_by_case[case_id], f"group {group_id}, case {case_id}")
            if "paired_controls" in data:
                recorded[case_id] = findings
            tp += len(labels & findings)
            fp += len(findings - labels)
            fn += len(labels - findings)
        results[group_id] = {
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "precision": tp / (tp + fp) if tp + fp else None,
            "recall": tp / (tp + fn) if tp + fn else None,
        }
        if recorded:
            observations[group_id] = recorded
    if "paired_controls" in data:
        controls = score_controls(data["paired_controls"], expected, observations)
        for group_id, metrics in controls.items():
            results[group_id]["paired_controls"] = metrics
    if "calibration" in data:
        calibration = score_calibration(data["calibration"], expected, set(results))
        for group_id, metrics in calibration.items():
            results[group_id]["calibration"] = metrics
    try:
        json.dumps(metadata, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        raise ValueError("metadata must be JSON-serializable with finite numbers") from None
    return {"mode": "offline_import", "identity_status": "not_observed", "metadata": metadata, "groups": results}


def _read_json(path: str | Path) -> Any:
    content = read_limited(path, MAX_BENCHMARK_BYTES)
    try:
        return json.loads(content.decode("utf-8-sig"), object_pairs_hook=unique_object)
    except RecursionError:
        raise ValueError("O arquivo JSON tem níveis demais de aninhamento.") from None


def _reference() -> tuple[dict, str]:
    data = _read_json(CORPUS)
    canonical = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return data, hashlib.sha256(canonical).hexdigest()


def benchmark_cases() -> dict:
    """Export only the inputs an evaluator may show to each review group."""
    corpus, digest = _reference()
    return {"corpus": corpus["id"], "corpus_sha256": digest,
            "cases": {key: {"contract": case["contract"], "source": case["source"]}
                      for key, case in corpus["cases"].items()}}


def benchmark(path: str | Path) -> dict[str, Any]:
    """Score a labeled file or adjudicated group results against the packaged reference."""
    data = _read_json(path)
    if isinstance(data, dict) and "corpus" in data:
        corpus, digest = _reference()
        if data["corpus"] != corpus["id"] or data.get("corpus_sha256", digest) != digest:
            raise ValueError("A versão do corpus difere da referência instalada.")
        if "cases" in data:
            raise ValueError("Envie os grupos avaliados. O gabarito vem do corpus instalado.")
        result = score({**data, "cases": corpus["cases"]})
        return {"corpus": corpus["id"], "corpus_sha256": digest, **result}
    return score(data)
