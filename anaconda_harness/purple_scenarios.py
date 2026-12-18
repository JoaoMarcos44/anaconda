"""Stable ordering and selection of offline Python context exercises."""
from __future__ import annotations

from ._purple_cases import CALLER as CALLER, TARGET as TARGET, Scenario as Scenario
from ._purple_cases.aliases import _ALIASES, _BRANCHES, _HEADERS, _IMPORTS, _LOCALS, _REIMPORTS
from ._purple_cases.context import _LABELS, _RETURNS, _SPACING
from ._purple_cases.core import _REGRESSIONS, _SCENARIOS
from ._purple_cases.exports import _CHAINS, _EXPORTS, _FACADES, _LIFETIME


SIGNALS = {
    "missed": "missed calls", "false_positives": "false positives", "incomplete_evidence": "incomplete evidence",
    "extra_evidence": "unnecessary lines",
}


_SUITES = {
    "core": _SCENARIOS, "regressions": _REGRESSIONS, "aliases": _ALIASES,
    "labels": _LABELS, "exports": _EXPORTS, "lifetime": _LIFETIME, "locals": _LOCALS,
    "spacing": _SPACING, "chains": _CHAINS, "imports": _IMPORTS, "returns": _RETURNS,
    "facades": _FACADES, "reimports": _REIMPORTS, "branches": _BRANCHES, "headers": _HEADERS,
}
SUITE_NAMES = (*_SUITES, "all")


def scenarios_for(name: str) -> dict[str, Scenario]:
    if name == "all":
        scenarios = {}
        for suite in _SUITES.values():
            if scenarios.keys() & suite.keys():
                raise ValueError("Identificador repetido entre conjuntos Purple Team.")
            scenarios.update(suite)
        return scenarios
    if name not in _SUITES:
        raise ValueError("Conjunto Purple Team desconhecido.")
    return _SUITES[name]


def select_scenarios(suite, requested):
    """Validate the full selection before measuring. The catalog fixes the order and the input hash."""
    cases = scenarios_for(suite)
    if requested is None:
        return cases
    names = [requested] if isinstance(requested, str) else list(requested)
    if not names or any(not isinstance(name, str) or name not in cases for name in names):
        raise ValueError(f"Cenário desconhecido. Consulte purple-team --suite {suite} --list.")
    selected = set(names)
    if len(selected) != len(names):
        raise ValueError("Cenário repetido. Use cada ID uma única vez com --scenario.")
    return {name: case for name, case in cases.items() if name in selected}
