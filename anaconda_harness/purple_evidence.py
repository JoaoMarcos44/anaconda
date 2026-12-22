"""Compute line evidence from live previews or saved selections of the same fixed scenario."""
from __future__ import annotations

from dataclasses import dataclass
import re

from .experiment_calls import line_selected
from .integrity import digest
from .purple_reference import QUERIES
from .purple_scenarios import CALLER, TARGET, Scenario


@dataclass(frozen=True)
class Control:
    """One source variant. Line numbers always refer to the static catalog files."""

    scenario: Scenario
    files: dict[str, str]
    line: int
    required: tuple[tuple[str, int], ...]

    @classmethod
    def create(cls, scenario, role):
        source, extras = scenario.positive, scenario.extras
        if role == "negative":
            source = scenario.negative
            if scenario.negative_extras is not None:
                extras = scenario.negative_extras
        files = {TARGET: "def total(): return 17\n", "shop/other.py": "def total(): return 99\n",
                 CALLER: source, **dict(extras)}
        line, = (i for i, text in enumerate(source.splitlines(), 1) if scenario.anchor in text)
        lengths = {p: len(text.splitlines()) for p, text in files.items()}
        # The negative variant may replace several supporting statements with one.
        proof = tuple((p, n) for p, n in scenario.proof if 1 <= n <= lengths.get(p, 0))
        if role == "positive" and (proof != scenario.proof
                                   or any(not 1 <= n <= lengths.get(p, 0) for p, n in scenario.excluded)):
            raise ValueError("Evidência fora das linhas do controle positivo.")
        return cls(scenario, files, line, ((CALLER, 1), *proof))

    def preview(self, selected, budget, size, tokens):
        if type(size) is not int or not 0 < size <= budget or not line_selected(selected, TARGET, 1):
            raise ValueError("Medição inconclusiva por falta de cobertura da definição.")
        visible = line_selected(selected, CALLER, self.line)
        row = {
            "selected_lines": selected, "prompt_bytes": size, "caller": visible,
            "missing_lines": [(p, n) for p, n in self.required if visible and not line_selected(selected, p, n)],
        }
        if self.scenario.excluded:
            row["extra_lines"] = [(p, n) for p, n in self.scenario.excluded if visible and line_selected(selected, p, n)]
        if tokens is not None:
            row["prompt_tokens"] = tokens
        return row

    def observation(self, commit, destinations, previews):
        return {
            "commit": commit, "caller_line": self.line, "call": self.files[CALLER].splitlines()[self.line - 1].strip(),
            "required_lines": [{"path": p, "line": n, "text": self.files[p].splitlines()[n - 1]} for p, n in self.required],
            "destinations": destinations, "previews": previews,
        }

    def restore(self, data, budgets, count_tokens):
        """Accept measured coordinates and costs. Derive the actual claims from those observations."""
        commit = data["commit"]
        if not re.fullmatch("[a-f0-9]{40}", commit):
            raise ValueError
        lengths = {p: len(s.splitlines()) for p, s in self.files.items()}

        def location(path, n):
            if path not in lengths or type(n) is not int or not 1 <= n <= lengths[path]:
                raise ValueError
            return path, n

        destinations = {k: [location(path, n) for path, n in data["destinations"][k]] for k in QUERIES}
        previews = {}
        for budget in budgets:
            raw = data["previews"][str(budget)]
            selected = raw["selected_lines"]
            if not isinstance(selected, dict) or not selected.keys() <= lengths.keys():
                raise ValueError
            for path, lines in selected.items():
                if lines is None:
                    continue
                if not isinstance(lines, list) or sorted(set(lines)) != lines:
                    raise ValueError
                for n in lines:
                    location(path, n)
            tokens = raw["prompt_tokens"] if count_tokens else None
            if count_tokens and (type(tokens) is not int or tokens < 0):
                raise ValueError
            previews[str(budget)] = self.preview(selected, budget, raw["prompt_bytes"], tokens)
        return self.observation(commit, destinations, previews)


def observations(scenarios, measured):
    """Keep measured positions and costs only. Bind the reconstruction to the original fixture text."""
    controls = {}
    catalog = {}
    for name, scenario in scenarios.items():
        rows, sources = {}, {}
        for role, observed in measured[name].items():
            sources[role] = Control.create(scenario, role).files
            rows[role] = {
                "commit": observed["commit"], "destinations": observed["destinations"],
                "previews": {
                    budget: {k: row[k] for k in ("selected_lines", "prompt_bytes", "prompt_tokens") if k in row}
                    for budget, row in observed["previews"].items()
                },
            }
        controls[name] = rows
        catalog[name] = (scenario.red, scenario.blue, sources)
    return {"catalog_sha256": digest(catalog), "controls": controls}


def fingerprint(scenarios, measured):
    manifest = {}
    for name, scenario in scenarios.items():
        controls = measured[name]
        manifest[name] = {"question": scenario.question, "proof": scenario.proof,
                          "controls": {k: (v["commit"], v["caller_line"]) for k, v in controls.items()}}
        if scenario.excluded:
            manifest[name]["excluded"] = scenario.excluded
    return digest({"queries": QUERIES, "scenarios": manifest, "target": [TARGET, 1]})
