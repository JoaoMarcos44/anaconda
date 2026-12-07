"""Offline diagnostics and scoring for manually supplied benchmark data."""

from __future__ import annotations

from contextlib import contextmanager
from importlib import metadata
import hashlib
import json
import os
from pathlib import Path
import platform
import stat
import sys
from typing import Any

from . import claude_code, codex
from .review import unique_object
from .snapshot import _git_executable


MAX_BENCHMARK_BYTES = 4 * 1024 * 1024
CORPUS = Path(__file__).with_name("corpus-v1.json")


def package_version() -> str | None:
    try:
        return metadata.version("anaconda-research-harness")
    except metadata.PackageNotFoundError:
        return None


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
        executables[name] = {"available": path is not None, "path": path}
    return {
        "python": {"version": platform.python_version(), "executable": sys.executable},
        "package": {"version": package_version()},
        "executables": executables,
        "providers": {"codex": {"cli_available": executables["codex"]["available"],
                                "checksum_configured": bool(os.environ.get("ANACONDA_CODEX_SHA256"))},
                      "claude-code": {"cli_available": executables["claude"]["available"],
                                      "checksum_configured": bool(os.environ.get("ANACONDA_CLAUDE_CODE_SHA256"))}},
    }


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
    for group_id, findings_by_case in groups.items():
        if not group_id.strip() or not isinstance(findings_by_case, dict):
            raise ValueError("each group needs an ID and an object of cases")
        missing = sorted(expected.keys() - findings_by_case.keys())
        extra = sorted(findings_by_case.keys() - expected.keys())
        if missing or extra:
            raise ValueError(f"group {group_id} case mismatch: missing {missing}, extra {extra}")

        tp = fp = fn = 0
        for case_id, labels in expected.items():
            findings = finding_ids(findings_by_case[case_id], f"group {group_id}, case {case_id}")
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
    return {"mode": "offline_import", "identity_status": "not_observed", "metadata": metadata, "groups": results}


@contextmanager
def regular_input(path: str | Path, *, byte_limit: int | None = None):
    def check(info: os.stat_result) -> None:
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("benchmark input must be a regular file")
        if byte_limit is not None and info.st_size > byte_limit:
            raise ValueError(f"benchmark input exceeds {byte_limit} bytes")

    check(os.stat(path))
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    descriptor = os.open(path, flags)
    try:
        check(os.fstat(descriptor))
        with os.fdopen(descriptor, "rb") as stream:
            descriptor = None
            yield stream
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _read_json(path: str | Path) -> Any:
    with regular_input(path, byte_limit=MAX_BENCHMARK_BYTES) as stream:
        content = stream.read(MAX_BENCHMARK_BYTES + 1)
    if len(content) > MAX_BENCHMARK_BYTES:
        raise ValueError(f"benchmark input exceeds {MAX_BENCHMARK_BYTES} bytes")
    return json.loads(content.decode("utf-8-sig"), object_pairs_hook=unique_object)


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
