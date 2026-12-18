"""Offline red/blue exercises for Python context selection. All fixture text is static."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from .conversation import ChatSettings, Conversation, GitScope
from .experiment_calls import call_destinations, line_selected
from .experiment_data import fixture_repository
from .integrity import digest
from .local_tools import _read_json
from .paired_controls import score_controls
from .snapshot import inventory

PROTOCOL = "anaconda-python-purple-v1"
_TARGET = "shop/calc.py"
_CALLER = "shop/app.py"
_QUESTION = "Explain total() in shop/calc.py for `checkout`"
_QUERIES = {"search": "checkout", "calls": "calls:checkout", "callers": "callers:total"}
_BUDGETS = (2400, 3050, 5400)
_IMPORT = "from .calc import total as fee\n"
_MODULES = "from . import calc as price\nfrom . import calc as alias\ndef checkout(other):\n"
_LOCAL = "def checkout(other):\n    from .calc import total as fee\n"
_UNICODE = "    value = fee()\n    label: str = '" + "京都" * 225 + "'\n    return value, label\n"


@dataclass(frozen=True)
class _Scenario:
    red: str
    blue: str
    positive: str
    negative: str
    anchor: str = "fee()"
    question: str = _QUESTION
    extras: tuple[tuple[str, str], ...] = ()
    proof: tuple[tuple[str, int], ...] = ()


_SCENARIOS = {
    "alias-switch": _Scenario(
        "Point the same alias at a different function with the same name.",
        "Resolve the call to the imported file and keep its import line.",
        _IMPORT + "def checkout(): return fee()\n",
        "from .other import total as fee\ndef checkout(): return fee()\n",
    ),
    "loop-shadow": _Scenario(
        "Reuse an imported name as the loop variable of a comprehension.",
        "Exclude calls to a loop variable from the imported function's callers.",
        _IMPORT + "def checkout(rows): return [fee() for item in rows]\n",
        _IMPORT + "def checkout(rows): return [fee() for fee in rows]\n",
    ),
    "member-order": _Scenario(
        "Move a replacement through a second module alias across the call.",
        "Resolve the original member only before the replacement.",
        _MODULES + "    value = price.total()\n    alias.total = other\n    return value\n",
        _MODULES + "    alias.total = other\n    value = price.total()\n    return value\n",
        anchor="price.total()",
    ),
    "comprehension-write": _Scenario(
        "Write a different attribute or replace the target through a comprehension variable.",
        "Check both aliases before linking the comprehension body to the original function.",
        _MODULES + "    return [price.total() for alias.unit in (other,)]\n",
        _MODULES + "    return [price.total() for alias.total in (other,)]\n",
        anchor="price.total()",
    ),
    "local-rebinding": _Scenario(
        "Move a local reassignment across the imported call.",
        "Keep the last active import and discard calls to its replacement.",
        _LOCAL + "    value = fee()\n    fee = other\n    return value\n",
        _LOCAL + "    fee = other\n    value = fee()\n    return value\n",
        proof=((_CALLER, 2),),
    ),
    "package-export": _Scenario(
        "Offer two package exports with the same original function name.",
        "Require the matching package export alongside the correct caller.",
        "from shop import fee\ndef checkout(): return fee()\n",
        "from shop import tax as fee\ndef checkout(): return fee()\n",
        extras=(("shop/__init__.py", "from .calc import total as fee\nfrom .other import total as tax\n"),),
        proof=(("shop/__init__.py", 1),),
    ),
    "unicode-window": _Scenario(
        "Put a large UTF-8 literal next to a real call and next to a parameter call.",
        "Keep the imported call and its result inside the budget without selecting the parameter call.",
        _IMPORT + "def checkout():\n" + _UNICODE,
        _IMPORT + "def checkout(fee):\n" + _UNICODE,
        proof=((_CALLER, 5),),
    ),
    "two-callers": _Scenario(
        "Let optional text in the first caller compete with a second named caller.",
        "Preserve both valid calls before expanding the optional text.",
        _IMPORT + "def checkout(): return fee() * 2\n",
        _IMPORT + "def checkout(fee): return fee() * 2\n",
        question="Explain total() in shop/calc.py for `invoice` and `checkout`",
        extras=(("shop/cart.py", _IMPORT + "def invoice():\n    value = fee()\n"
                 + "    label = '" + "行" * 300 + "'\n    return value, label\n"),),
        proof=(("shop/cart.py", 1), ("shop/cart.py", 3)),
    ),
}


def _invoice_text(red, blue, literal):
    body = f"    amount = fee()\n    title: str = {literal}\n    return amount, title\n"
    caller = _IMPORT + "def checkout():\n" + body
    return _Scenario(red, blue, caller, _IMPORT + "def checkout(fee):\n" + body,
                     proof=((_CALLER, len(caller.splitlines())),))


_REGRESSIONS = {
    "caller-before-file": _Scenario(
        "Name the caller before the file and hide the package import behind a parameter in the control.",
        "Keep the definition in the cited file and the reexport used by the real caller.",
        "from . import price as fee\ndef checkout(): return fee()\n",
        "from . import price as fee\ndef checkout(fee): return fee()\n",
        question="Explain total() for `checkout` in shop/calc.py",
        extras=(("shop/__init__.py", "from .calc import total as price\n"),),
        proof=(("shop/__init__.py", 1),),
    ),
    "manager-entry": _Scenario(
        "Reuse the imported name as a context manager target and move the call into the body.",
        "Link the call in the manager input to the import and exclude the call after entry.",
        _LOCAL + "    with other(fee()) as fee:\n        return fee\n",
        _LOCAL + "    with other() as fee:\n        return fee()\n",
        proof=((_CALLER, 2),),
    ),
    "markdown-title": _invoice_text(
        "Put a Markdown heading and a blank line in a large invoice title.",
        "Preserve the call and return even when the title cannot fit.",
        "'''# Invoice\n\n" + "京都" * 225 + "\nEnd'''",
    ),
    "clipped-result": _invoice_text(
        "Extend the local text beyond the six-line caller window.",
        "Keep the call and the short return beyond the text in the preview.",
        "'''Invoice\n" + "Item " * 280 + "\n" + "More items\n" * 7 + "End'''",
    ),
}


_MODULE = "from . import calc as bill\n"
_OTHER_MODULE = "from . import other as bill\n"
_CHECKOUT = "def checkout(other):\n"
_MEMBER = _MODULE + _CHECKOUT
_LOCAL_COPY = _IMPORT + _CHECKOUT
_CALLBACK = "    return callback()\n"
_ALIASES = {
    "copy-local": _Scenario(
        "Copy the imported function or a parameter into the same local name.",
        "Keep only the imported target, including the assignment that selected it.",
        _LOCAL_COPY + "    callback = fee\n" + _CALLBACK,
        _LOCAL_COPY + "    callback = other\n" + _CALLBACK,
        anchor="callback()", proof=((_CALLER, 3),),
    ),
    "copy-module": _Scenario(
        "Bind a module-level callback to one of two homonymous exports.",
        "Resolve the callback in its defining module and retain both binding lines.",
        _IMPORT + "callback = fee\n" + _CHECKOUT + _CALLBACK,
        "from .other import total as fee\ncallback = fee\n" + _CHECKOUT + _CALLBACK,
        anchor="callback()", proof=((_CALLER, 2),),
    ),
    "capture-before-write": _Scenario(
        "Move a module member replacement across the assignment that captures its value.",
        "Preserve the earlier capture and omit the replacement.",
        _MEMBER + "    callback = bill.total\n    bill.total = other\n" + _CALLBACK,
        _MEMBER + "    bill.total = other\n    callback = bill.total\n" + _CALLBACK,
        anchor="callback()", proof=((_CALLER, 3),),
    ),
    "copy-namespace": _Scenario(
        "Copy a module reference while switching its import to a different file.",
        "Resolve the member against the imported file and show the namespace assignment.",
        _MEMBER + "    rates = bill\n    return rates.total()\n",
        _OTHER_MODULE + _CHECKOUT + "    rates = bill\n    return rates.total()\n",
        anchor="rates.total()", proof=((_CALLER, 3),),
    ),
    "write-through-copy": _Scenario(
        "Change an unrelated field or replace the target through a second module reference.",
        "Recognize the shared module identity before selecting a call through the original name.",
        _MEMBER + "    rates = bill\n    rates.unit = other\n    return bill.total()\n",
        _MEMBER + "    rates = bill\n    rates.total = other\n    return bill.total()\n",
        anchor="bill.total()",
    ),
    "loop-over-copy": _Scenario(
        "Reuse a callback name as an iteration variable inside a comprehension.",
        "Retain the assignment only for the call that uses its value.",
        _LOCAL_COPY + "    callback = fee\n    return [callback() for item in other]\n",
        _LOCAL_COPY + "    callback = fee\n    return [callback() for callback in other]\n",
        anchor="callback()", proof=((_CALLER, 3),),
    ),
    "local-import-copy": _Scenario(
        "Assign an annotated callback from a local import or a parameter.",
        "Keep the local import and the annotated assignment together with the call.",
        _LOCAL + "    callback: object = fee\n" + _CALLBACK,
        _LOCAL + "    callback: object = other\n" + _CALLBACK,
        anchor="callback()", proof=((_CALLER, 2), (_CALLER, 3)),
    ),
    "copy-reexport": _Scenario(
        "Pass a package export through two assignments or shadow the result with a parameter.",
        "Include the export, the import and both assignments when the call is proven.",
        "from . import price\nfee = price\ncallback = fee\ndef checkout():\n" + _CALLBACK,
        "from . import price\nfee = price\ncallback = fee\ndef checkout(callback):\n" + _CALLBACK,
        anchor="callback()", extras=(("shop/__init__.py", "from .calc import total as price\n"),),
        proof=(("shop/__init__.py", 1), (_CALLER, 2), (_CALLER, 3)),
    ),
}


_SUITES = {"core": _SCENARIOS, "regressions": _REGRESSIONS, "aliases": _ALIASES}


def _suite(name):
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


def catalog(suite="core") -> dict:
    scenarios = _suite(suite)
    return {
        "protocol": PROTOCOL, "prerequisites": ["Git", "Anaconda"],
        "cleanup": "Temporary repositories and profiles are removed after the exercise.",
        "scenarios": {k: {"red": v.red, "blue": v.blue} for k, v in scenarios.items()},
    }


def _observe(folder, scenario, source, budgets, counter):
    """Run the same read-only probes on each control, without seeing its expected outcome."""
    files = {
        _TARGET: "def total(): return 17\n", "shop/other.py": "def total(): return 99\n",
        _CALLER: source, **dict(scenario.extras),
    }
    line, = (i for i, text in enumerate(source.splitlines(), 1) if scenario.anchor in text)
    folder.mkdir()
    repo = folder / "repo"
    commit = fixture_repository(repo, files, PROTOCOL + " [skip ci]")
    destinations = call_destinations(inventory(repo, "."), commit, len(files), _CALLER, line, _QUERIES)
    previews = {}
    required = ((_CALLER, 1), *scenario.proof)
    for budget in budgets:
        view = Conversation().preview(scenario.question, ChatSettings(budget=budget),
                                      GitScope(repo, ".", folder / "profile"), count_tokens=counter)
        selected = dict(view.lines_by_path)
        if view.commit != commit or not line_selected(selected, _TARGET, 1) or view.prompt_bytes > budget:
            raise ValueError("Medição inconclusiva por falta de cobertura da definição.")
        visible = line_selected(selected, _CALLER, line)
        row = {
            "selected_lines": selected, "prompt_bytes": view.prompt_bytes, "caller": visible,
            "missing_lines": [(p, n) for p, n in required if visible and not line_selected(selected, p, n)],
        }
        if counter:
            row["prompt_tokens"] = view.prompt_tokens
        previews[str(budget)] = row
    return {
        "commit": commit, "caller_line": line, "call": source.splitlines()[line - 1].strip(),
        "required_lines": [{"path": p, "line": n, "text": files[p].splitlines()[n - 1]} for p, n in required],
        "destinations": destinations, "previews": previews,
    }


_SIGNALS = {
    "missed": "missed calls", "false_positives": "false positives", "incomplete_evidence": "incomplete evidence",
}


def format_text(report: dict) -> str:
    """Summarize a catalog or a completed run without changing its evidence or hash."""
    scenarios = report["scenarios"]
    if "groups" not in report:
        lines = [f"Requires {', '.join(report['prerequisites'])}. {report['cleanup']}"]
        for name, case in scenarios.items():
            lines.extend([name, "  Red   " + case["red"], "  Blue  " + case["blue"]])
        return "\n".join(lines)

    selection = scenarios[0] if len(scenarios) == 1 else f"{len(scenarios)} pairs"
    lines = [f"Purple Team | {report.get('suite', 'core')} | {selection} | {report['status']} | "
             f"{report['model_calls']} model calls"]
    if "evidence" in report:
        evidence = report["evidence"]
        lines.extend(["Red   " + evidence["red"], "Blue  " + evidence["blue"]])
        for role, case in evidence["controls"].items():
            lines.append(f"{role}  {evidence['caller_path']}:{case['caller_line']}  {case['call']}")
    if "token_method" in report:
        label = "Estimated tokens" if report["tokens_estimated"] else "Token count"
        lines.append(f"{label}  {report['token_method']}")
    comparison = report.get("comparison", {})
    if comparison:
        lines.append("Baseline  " + comparison["baseline_sha256"][:12])
        if limits := comparison.get("limits"):
            lines.append("Allowed growth per budget  " + "  ".join(
                f"{n} {k.removeprefix('prompt_')}" for k, n in limits.items()))
    lines.append("Check          TP  FP  FN  TN  Incomplete   Bytes" + ("  Tokens" if "token_method" in report else ""))
    for name, group in report["groups"].items():
        lines.extend(_text_group(name, group, comparison))
    if report["replay"]:
        lines.extend(["Replay with full evidence", *report["replay"].values()])
    return "\n".join(lines)


def _text_group(name, group, comparison):
    counts = "".join(f"{group[k]:4}" for k in ("tp", "fp", "fn", "tn"))
    row = f"{name:<13}{counts}"
    if "prompt_bytes" in group:
        row += f"{len(group['incomplete_evidence']):12}{group['prompt_bytes']:8}"
        if "prompt_tokens" in group:
            row += f"{group['prompt_tokens']:8}"
    yield row
    for key, label in _SIGNALS.items():
        if group.get(key):
            yield f"  {label}  {', '.join(group[key])}"
    for change, signals in comparison.get("changes", {}).get(name, {}).items():
        action = "Fixed" if change == "recoveries" else "New"
        for key, ids in signals.items():
            yield f"  {action} {_SIGNALS[key]}  {', '.join(ids)}"
    if delta := comparison.get("cost_delta", {}).get(name):
        yield "  change  " + "  ".join(f"{n:+} {k.removeprefix('prompt_')}" for k, n in delta.items())
    if exceeded := comparison.get("exceeded", {}).get(name):
        yield "  Over limit  " + ", ".join(k.removeprefix("prompt_") for k in exceeded)


def _changes(before, after):
    """Compare individual scenario IDs. Equal totals can hide a lost and a recovered case."""
    changes = {}
    for key, current, other in (("regressions", after, before), ("recoveries", before, after)):
        diff = {}
        for signal in _SIGNALS:
            ids = set(current.get(signal, ())) - set(other.get(signal, ()))
            if signal == "incomplete_evidence":
                # Losing the entire caller is not a recovery of its missing import.
                ids.difference_update(other["missed"])
            if ids:
                diff[signal] = sorted(ids)
        if diff:
            changes[key] = diff
    return changes


def _measure(folder, scenarios, budgets, counter):
    """Use distinct repositories for both variants, reusing each commit across budgets."""
    measured, manifest = {}, {}
    for i, (name, scenario) in enumerate(scenarios.items()):
        controls = {
            "positive": _observe(folder / str(i * 2), scenario, scenario.positive, budgets, counter),
            "negative": _observe(folder / str(i * 2 + 1), scenario, scenario.negative, budgets, counter),
        }
        measured[name] = controls
        manifest[name] = {"question": scenario.question, "proof": scenario.proof,
                          "controls": {k: (v["commit"], v["caller_line"]) for k, v in controls.items()}}
    return measured, digest({"queries": _QUERIES, "scenarios": manifest, "target": [_TARGET, 1]})


def _score(measured, budgets, count_tokens):
    expected, pairs = {}, {}
    groups = {name: {} for name in _QUERIES}
    costs, incomplete = {}, {}
    for budget in budgets:
        name = f"prompt_{budget}"
        groups[name] = {}
        incomplete[name] = set()
        costs[name] = {"prompt_bytes": 0}
        if count_tokens:
            costs[name]["prompt_tokens"] = 0
    for name, controls in measured.items():
        pairs[name] = {"finding": "caller"}
        for role, observed in controls.items():
            key = f"{name}_{role}"
            pairs[name][role] = key
            expected[key] = {"caller"} if role == "positive" else set()
            for group, destinations in observed["destinations"].items():
                groups[group][key] = {"caller"} if (_TARGET, 1) in destinations else set()
            for budget, preview in observed["previews"].items():
                group = "prompt_" + budget
                groups[group][key] = {"caller"} if preview["caller"] else set()
                if role == "positive" and preview["missing_lines"]:
                    incomplete[group].add(name)
                for metric in costs[group]:
                    costs[group][metric] += preview[metric]
    scored = score_controls({"pairs": pairs}, expected, groups)
    metrics = ("tp", "tn", "fp", "fn", "precision", "recall", "missed", "false_positives")
    results = {name: {k: row[k] for k in metrics} for name, row in scored.items()}
    for name, totals in costs.items():
        results[name].update(totals, incomplete_evidence=sorted(incomplete[name]))
    return results


def _evaluate(folder, suite, scenarios, budgets, counter, method):
    measured, fingerprint = _measure(folder, scenarios, budgets, counter)
    results = _score(measured, budgets, counter is not None)
    changes = []
    for a, b in zip(budgets, budgets[1:]):
        diff = _changes(results[f"prompt_{a}"], results[f"prompt_{b}"])
        if diff:
            changes.append({"from_bytes": a, "to_bytes": b, **diff})
    failing = {k for group in results.values() for field in _SIGNALS for k in group.get(field, ())}
    command = "anaconda-experiment purple-team" + (f" --suite {suite}" if suite != "core" else "")
    options = "".join(f" --budget-bytes {n}" for n in budgets) + (" --count-tokens" if counter else "")
    report = {
        "protocol": PROTOCOL, "mode": "offline_context", "synthetic": True, "model_calls": 0,
        "inputs_sha256": fingerprint,
        "scenarios": list(scenarios), "budgets": budgets, "groups": results, "budget_changes": changes,
        "status": "failed" if failing else "passed",
        "replay": {k: f"{command} --scenario {k}{options}" for k in sorted(failing)},
    }
    if suite != "core":
        report["suite"] = suite
    if counter:
        report.update(token_method=method, tokens_estimated=method == "bytes/4")
    if len(scenarios) == 1:
        (name, scenario), = scenarios.items()
        report["evidence"] = {
            "red": scenario.red, "blue": scenario.blue, "question": scenario.question,
            "queries": _QUERIES, "caller_path": _CALLER, "target": [_TARGET, 1], "controls": measured[name],
        }
    return report


def _reference(path):
    """Check the saved report before running any fixtures."""
    try:
        saved = _read_json(path)
        if not isinstance(saved, dict):
            raise ValueError
        stamp = saved.pop("report_sha256")
        if stamp != digest(saved):
            raise ValueError
        saved["report_sha256"] = stamp
        return saved
    except (KeyError, ValueError, RecursionError, OverflowError):
        raise ValueError("Relatório de referência inválido ou alterado.") from None


def _check_settings(saved, suite, scenarios, budgets, method):
    """Check the run settings before creating temporary repositories."""
    estimated = None if method is None else method == "bytes/4"
    if (saved.get("protocol") != PROTOCOL or saved.get("mode") != "offline_context"
            or saved.get("suite") != (None if suite == "core" else suite)
            or saved.get("scenarios") != list(scenarios) or saved.get("budgets") != budgets
            or saved.get("token_method") != method
            or saved.get("tokens_estimated") is not estimated):
        raise ValueError("Referência incompatível. Confira o protocolo, cenários, orçamentos e método de contagem.")


def _compare(saved, report):
    # The input digest includes the actual fixture commits and cannot be checked in advance.
    groups = saved.get("groups")
    if (saved.get("inputs_sha256") != report["inputs_sha256"] or not isinstance(groups, dict)
            or groups.keys() != report["groups"].keys()):
        raise ValueError("Referência incompatível. Confira as entradas e os grupos de comparação.")

    changes, delta = {}, {}
    for name, current in report["groups"].items():
        prior = groups[name]
        if not isinstance(prior, dict) or prior.keys() != current.keys():
            raise ValueError("Grupo de referência inválido.")
        for key in _SIGNALS:
            ids = prior.get(key, [])
            if (not isinstance(ids, list) or any(i not in report["scenarios"] for i in ids)
                    or sorted(set(ids)) != ids):
                raise ValueError("Controles de referência inválidos.")
        if diff := _changes(prior, current):
            changes[name] = diff
        for metric in ("prompt_bytes", "prompt_tokens"):
            if metric in current:
                if type(prior[metric]) is not int or prior[metric] < 0:
                    raise ValueError("Custo de referência inválido.")
                delta.setdefault(name, {})[metric] = current[metric] - prior[metric]
    return {"baseline_sha256": saved["report_sha256"], "changes": changes, "cost_delta": delta}


def _check_growth(report, limits):
    """Savings at one budget must not hide excess cost at a different budget."""
    comparison = report["comparison"]
    exceeded = {}
    for budget, delta in comparison["cost_delta"].items():
        over = [key for key, limit in limits.items() if delta[key] > limit]
        if over:
            exceeded[budget] = over
    comparison.update(limits=limits, exceeded=exceeded)
    if exceeded:
        report["status"] = "failed"


def run(scenario=None, budgets=None, count_tokens=False, baseline: Path | None = None, *, suite="core",
        max_byte_growth=None, max_token_growth=None):
    limits = {key: n for key, n in (("prompt_bytes", max_byte_growth), ("prompt_tokens", max_token_growth))
              if n is not None}
    if limits and (baseline is None or any(type(n) is not int or n < 0 for n in limits.values())):
        raise ValueError("--max-byte-growth e --max-token-growth exigem --baseline e limites inteiros não negativos.")
    scenarios = _suite(suite)
    if scenario is not None:
        if scenario not in scenarios:
            raise ValueError(f"Cenário desconhecido. Consulte purple-team --suite {suite} --list.")
        scenarios = {scenario: scenarios[scenario]}
    budgets = sorted(_BUDGETS if budgets is None else budgets)
    if not 1 <= len(budgets) <= 8 or len(set(budgets)) != len(budgets):
        raise ValueError("Use de um a oito orçamentos distintos.")
    previous = _reference(baseline) if baseline is not None else None
    counter = method = None
    if count_tokens or max_token_growth is not None:
        from .experiment_tokens import token_counter

        counter, method = token_counter()
        if max_token_growth is not None and method == "bytes/4":
            raise ValueError("--max-token-growth exige contagem local de tokens. Use --max-byte-growth para bytes.")
    if previous is not None:
        _check_settings(previous, suite, scenarios, budgets, method)
    with TemporaryDirectory(prefix="anaconda-purple-") as tmp:
        report = _evaluate(Path(tmp), suite, scenarios, budgets, counter, method)
    if previous is not None:
        report["comparison"] = _compare(previous, report)
        if limits:
            _check_growth(report, limits)
    report["report_sha256"] = digest(report)
    return report
