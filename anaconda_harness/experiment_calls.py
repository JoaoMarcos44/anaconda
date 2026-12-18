"""Offline paired controls for callers in Python search and the actual prompt preview."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .conversation import ChatSettings, Conversation, GitScope
from .experiment_data import fixture_repository
from .local_tools import score
from .retrieval import search_index
from .snapshot import inventory


PROTOCOL = "anaconda-python-callers-v1"
_TARGET = "loja/calculo.py"
_CALLER = "loja/caixa.py"
_QUESTION = "Confira total() em loja/calculo.py para fechar_caixa"


@dataclass(frozen=True)
class _Case:
    source: str
    extra: tuple[str, ...] = ()
    anchor: str = "return "


# Each pair changes the binding, leaving the target and the question fixed.
_PAIRS = {
    "module": (
        _Case("import loja.calculo\ndef fechar_caixa(): return loja.calculo.total()"),
        _Case("import loja.outro\ndef fechar_caixa(): return loja.outro.total()"),
    ),
    "parameter": (
        _Case("from .calculo import total as somar\ndef fechar_caixa(): return somar()"),
        _Case("from .calculo import total as somar\ndef fechar_caixa(somar): return somar()"),
    ),
    "comprehension": (
        _Case("from .calculo import total\ndef fechar_caixa(itens): return [total() for item in itens]"),
        _Case("from .calculo import total\ndef fechar_caixa(itens): return [total() for total in itens]"),
    ),
    "member": (
        _Case("from . import calculo as calc\ndef fechar_caixa(): return calc.total()"),
        _Case("from . import calculo as calc\ncalc.total = outra\ndef fechar_caixa(): return calc.total()"),
    ),
    "local_alias": (
        _Case("def fechar_caixa():\n    from .calculo import total as soma\n    return soma()"),
        _Case("def fechar_caixa():\n    from .outro import total as soma\n    return soma()"),
    ),
    "local_package": (
        _Case("def fechar_caixa():\n    import loja.calculo\n    return loja.calculo.total()"),
        _Case("def fechar_caixa():\n    import loja.calculo\n    loja = outra\n    return loja.calculo.total()"),
    ),
    "local_override": (
        _Case("from .outro import total\ndef fechar_caixa():\n    from .calculo import total\n    return total()"),
        _Case("from .calculo import total\ndef fechar_caixa():\n    from .outro import total\n    return total()"),
    ),
    "order": (
        _Case("def fechar_caixa():\n    from . import calculo as calc\n    return calc.total()"),
        _Case("def fechar_caixa():\n    return calc.total()\n    from . import calculo as calc"),
    ),
    "namespace": (
        _Case("from loja.calculo import total\ndef fechar_caixa(): return total()"),
        _Case("from loja.calculo import total\ndef fechar_caixa(): return total()", ("loja.py",)),
    ),
    "package": (
        _Case("from loja.calculo import total as t\ndef fechar_caixa(): return t()", ("loja/__init__.py",)),
        _Case("from loja.calculo import total as t\ndef fechar_caixa(): return t()", ("loja/__init__.py", "loja.py")),
    ),
}


# Keep the original evaluation stable. This set exercises other kinds of bindings.
_BINDINGS = {
    "global_read": (
        _Case("from .calculo import total as price\ndef fechar_caixa():\n    global price\n    return price()"),
        _Case("from .calculo import total as price\n"
              "def fechar_caixa():\n    global price\n    price = other\n    return price()"),
    ),
    "attribute_hint": (
        _Case("from . import calculo as billing\n"
              "def fechar_caixa():\n    billing.total: object\n    return billing.total()"),
        _Case("from . import calculo as billing\n"
              "def fechar_caixa():\n    billing.total: object = other\n    return billing.total()"),
    ),
    "local_hint": (
        _Case("from .calculo import total\ndef fechar_caixa():\n    charge: object\n    return total()"),
        _Case("from .calculo import total\ndef fechar_caixa():\n    total: object\n    return total()"),
    ),
    "duplicate_import": (
        _Case("from .calculo import total as price\nfrom .calculo import total as price\n"
              "def fechar_caixa(): return price()"),
        _Case("from .calculo import total as price\nfrom .outro import total as price\n"
              "def fechar_caixa(): return price()"),
    ),
    "repeat_module": (
        _Case("import loja.calculo as billing\nimport loja.calculo as billing\n"
              "def fechar_caixa(): return billing.total()"),
        _Case("import loja.calculo as billing\nimport loja.outro as billing\ndef fechar_caixa(): return billing.total()"),
    ),
    "async_unpack": (
        _Case("from .calculo import total\nasync def fechar_caixa(rows): return [total() async for k, v in rows]"),
        _Case("from .calculo import total\nasync def fechar_caixa(rows): return [total() async for total, v in rows]"),
    ),
    "pattern": (
        _Case("from .calculo import total\n"
              "def fechar_caixa(row):\n    match row:\n        case {'x': other}: return total()"),
        _Case("from .calculo import total\n"
              "def fechar_caixa(row):\n    match row:\n        case {'x': total}: return total()"),
    ),
    "deletion": (
        _Case("from . import calculo as billing\ndef fechar_caixa():\n    del billing.other\n    return billing.total()"),
        _Case("from . import calculo as billing\ndef fechar_caixa():\n    del billing.total\n    return billing.total()"),
    ),
    "package_sibling": (
        _Case("import loja.calculo\nimport loja.outro\ndef fechar_caixa(): return loja.calculo.total()"),
        _Case("import loja.calculo\nimport loja.outro\ndef fechar_caixa(): return loja.outro.total()"),
    ),
    "walrus": (
        _Case("from .calculo import total\ndef fechar_caixa(f):\n    if (other := f): return total()"),
        _Case("from .calculo import total\ndef fechar_caixa(f):\n    if (total := f): return total()"),
    ),
}


def _order_case(body: str) -> _Case:
    header = ("from . import calculo as billing\ndef fechar_caixa(other):\n"
              "    from . import calculo as alias\n    ")
    return _Case(header + body.replace("\n", "\n    "), anchor="billing.total()")


_ORDER = {
    "reassignment": (
        _order_case("value = billing.total()\nalias.total = other\nreturn value"),
        _order_case("alias.total = other\nvalue = billing.total()\nreturn value"),
    ),
    "deletion": (
        _order_case("value = billing.total()\ndel alias.total\nalias.total = other\nreturn value"),
        _order_case("del alias.total\nalias.total = other\nvalue = billing.total()\nreturn value"),
    ),
    "assignment_value": (
        _order_case("alias.total = billing.total()\nreturn alias.total"),
        _order_case("alias.total = other\nalias.total = billing.total()\nreturn alias.total"),
    ),
    "annotation": (
        _order_case("alias.total: object = billing.total()\nreturn alias.total"),
        _order_case("alias.total: object = other\nreturn billing.total()"),
    ),
    "unpacking": (
        _order_case("_, alias.total = (0, billing.total())\nreturn alias.total"),
        _order_case("_, alias.total = (0, other)\nreturn billing.total()"),
    ),
    "loop_target": (
        _order_case("for alias.total in (billing.total(),):\n    return alias.total"),
        _order_case("for alias.total in (other,):\n    return billing.total()"),
    ),
}

_SUITES = {
    "callers": (PROTOCOL, _PAIRS),
    "bindings": ("anaconda-python-bindings-v1", _BINDINGS),
    "order": ("anaconda-python-order-v1", _ORDER),
}


def list_pairs(suite: str) -> dict:
    """List stable pair IDs without creating repositories or loading a tokenizer."""
    protocol, controls = _SUITES[suite]
    return {"protocol": protocol, "pairs": list(controls)}


def line_selected(selected, path, number):
    return path in selected and (selected[path] is None or number in selected[path])


def call_destinations(index, commit, file_count, caller, line, queries):
    """Observe a specific call in each search direction, rejecting incomplete scans."""
    destinations = {}
    for group, query in queries.items():
        found = search_index(index, query)
        coverage = found["coverage"]
        if (found["commit"] != commit or coverage["python_parsed"] != file_count
                or not coverage["examined_calls"] or coverage["omitted_relations"]
                or coverage["relations_limit_reached"]):
            raise ValueError("Medição de chamadores inconclusiva por falta de cobertura.")
        destinations[group] = [
            (link["target_path"], link["target_line"])
            for row in found["results"] for link in row["relations"]
            if link["kind"] == "calls" and link["source_path"] == caller and link["source_line"] == line
        ]
    return destinations


def _measure(folder, case, settings, message, queries, counter, *, explain):
    files = {
        _TARGET: "def total():\n    return 17\n", "loja/outro.py": "def total():\n    return 99\n",
        _CALLER: case.source + "\n", **{name: "valor = 0\n" for name in case.extra},
    }
    line, = (i for i, row in enumerate(case.source.splitlines(), 1) if case.anchor in row)
    folder.mkdir()
    repo = folder / "repo"
    commit = fixture_repository(repo, files, message)
    index = inventory(repo, ".")
    preview = Conversation().preview(_QUESTION, settings, GitScope(repo, ".", folder / "profile"), count_tokens=counter)
    selected = dict(preview.lines_by_path)
    if preview.commit != commit or not line_selected(selected, _TARGET, 2):
        raise ValueError("Medição de chamadores inconclusiva por falta de cobertura.")
    edge = {"kind": "calls", "source_path": _CALLER, "source_line": line, "target_path": _TARGET, "target_line": 1}
    trial = {
        "commit": commit, "prompt_bytes": preview.prompt_bytes, "source_bytes": preview.source_bytes,
        "prompt": line_selected(selected, _CALLER, line),
    }
    if preview.prompt_tokens is not None:
        trial["prompt_tokens"] = preview.prompt_tokens
    destinations = call_destinations(index, commit, len(files), _CALLER, line, queries)
    if explain:
        trial["evidence"] = {
            "files": files, "checked_relation": edge, "selected_lines": selected, "destinations": destinations,
        }
    for group, targets in destinations.items():
        trial[group] = (_TARGET, 1) in targets
    return trial


def check_callers(folder: Path, budget: int, *, suite: str = "callers", count_tokens: bool = False,
                  pair: str | None = None) -> dict:
    """Measure each surface independently. Keep expected labels out of the measurement."""
    if suite not in _SUITES:
        raise ValueError("Conjunto de controles de chamadas desconhecido.")
    protocol, controls = _SUITES[suite]
    if pair is not None:
        if pair not in controls:
            raise ValueError(f"Par desconhecido em {suite}. Use um de {', '.join(controls)}.")
        controls = {pair: controls[pair]}
    # The original fixture messages are part of the two published sets of commit IDs.
    message = protocol if suite in ("callers", "bindings") else protocol + " [skip ci]"
    queries = {"search": "fechar_caixa"}
    if suite != "callers":
        queries.update(calls="calls:fechar_caixa", callers="callers:total")
    counter = method = None
    if count_tokens:
        from .experiment_tokens import token_counter

        counter, method = token_counter()
    settings = ChatSettings(budget=budget)
    cases, pairs, trials = {}, {}, {}
    groups = {name: {} for name in (*queries, "prompt")}
    for name, variants in controls.items():
        pairs[name] = {"finding": "caller"}
        for role, case in zip(("positive", "negative"), variants, strict=True):
            key = f"{name}_{role}"
            pairs[name][role] = key
            cases[key] = {"expected_findings": ["caller"] if role == "positive" else []}
            trials[key] = _measure(folder / str(len(trials)), case, settings, message, queries, counter,
                                   explain=pair is not None)
            if pair is not None:
                trials[key]["expected"] = role == "positive"
            for group, observations in groups.items():
                observations[key] = ["caller"] if trials[key][group] else []
    report = score({"cases": cases, "groups": groups, "paired_controls": {"pairs": pairs}})
    result = {
        "protocol": protocol, "mode": "offline_context", "synthetic": True, "model_calls": 0,
        "budget_bytes": budget, "prompt_bytes": sum(row["prompt_bytes"] for row in trials.values()),
        "groups": report["groups"], "cases": trials,
    }
    if pair is not None:
        result["pair"] = {"name": pair, "question": _QUESTION, "queries": queries}
    if count_tokens:
        result.update(token_method=method, tokens_estimated=method == "bytes/4",
                      prompt_tokens=sum(row["prompt_tokens"] for row in trials.values()))
    return result
