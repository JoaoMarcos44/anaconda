"""Offline diagnostics and scoring for manually supplied benchmark data."""

from __future__ import annotations

from importlib import metadata
import json
import os
from pathlib import Path
import platform
import shutil
import stat
import sys
from typing import Any

from . import codex


MAX_BENCHMARK_BYTES = 4 * 1024 * 1024


def doctor() -> dict[str, Any]:
    """Report local versions and executable availability without starting tools."""
    try:
        package_version = metadata.version("anaconda-research-harness")
    except metadata.PackageNotFoundError:
        package_version = None

    executables = {}
    for name in ("git", "codex", "claude"):
        if name == "codex":
            try:
                path = codex.executable()[0]
            except ValueError:
                path = None
        else:
            path = shutil.which(name)
        executables[name] = {"available": path is not None, "path": path}
    return {
        "python": {"version": platform.python_version(), "executable": sys.executable},
        "package": {"version": package_version},
        "executables": executables,
    }


def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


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
    return {"metadata": metadata, "groups": results}


def benchmark(path: str | Path) -> dict[str, Any]:
    """Score finding IDs in a local JSON file, preserving validation errors."""
    def check(info: os.stat_result) -> None:
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("benchmark input must be a regular file")
        if info.st_size > MAX_BENCHMARK_BYTES:
            raise ValueError(f"benchmark input exceeds {MAX_BENCHMARK_BYTES} bytes")

    check(os.stat(path))
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    descriptor = os.open(path, flags)
    try:
        check(os.fstat(descriptor))
        with os.fdopen(descriptor, "rb") as stream:
            descriptor = None
            content = stream.read(MAX_BENCHMARK_BYTES + 1)
    finally:
        if descriptor is not None:
            os.close(descriptor)
    if len(content) > MAX_BENCHMARK_BYTES:
        raise ValueError(f"benchmark input exceeds {MAX_BENCHMARK_BYTES} bytes")
    data = json.loads(content.decode("utf-8"), object_pairs_hook=unique_object)
    return score(data)
