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


def _visible(selected, path, number):
    return path in selected and (selected[path] is None or number in selected[path])


def _measure(folder, case, settings):
    files = {
        _TARGET: "def total():\n    return 17\n", "loja/outro.py": "def total():\n    return 99\n",
        _CALLER: case.source + "\n", **{name: "valor = 0\n" for name in case.extra},
    }
    line, = (i for i, row in enumerate(case.source.splitlines(), 1) if "return " in row)
    folder.mkdir()
    repo = folder / "repo"
    commit = fixture_repository(repo, files, PROTOCOL)
    found = search_index(inventory(repo, "."), "fechar_caixa")
    preview = Conversation().preview(_QUESTION, settings, GitScope(repo, ".", folder / "profile"))
    selected = dict(preview.lines_by_path)
    coverage = found["coverage"]
    if (preview.commit != commit or found["commit"] != commit or coverage["python_parsed"] != len(files)
            or not coverage["examined_calls"] or coverage["omitted_relations"]
            or not _visible(selected, _TARGET, 2)):
        raise ValueError("Medição de chamadores inconclusiva por falta de cobertura.")
    edge = {"kind": "calls", "source_path": _CALLER, "source_line": line, "target_path": _TARGET, "target_line": 1}
    return {
        "commit": commit, "prompt_bytes": preview.prompt_bytes, "source_bytes": preview.source_bytes,
        "prompt": _visible(selected, _CALLER, line),
        "search": any(edge in result["relations"] for result in found["results"]),
    }


def check_callers(folder: Path, budget: int) -> dict:
    """Measure the same call in both surfaces. Only the scorer sees the expected labels."""
    settings = ChatSettings(budget=budget)
    cases, pairs, trials = {}, {}, {}
    groups = {"search": {}, "prompt": {}}
    for name, pair in _PAIRS.items():
        pairs[name] = {"finding": "caller"}
        for role, case in zip(("positive", "negative"), pair, strict=True):
            key = f"{name}_{role}"
            pairs[name][role] = key
            cases[key] = {"expected_findings": ["caller"] if role == "positive" else []}
            trials[key] = _measure(folder / str(len(trials)), case, settings)
            for group, observations in groups.items():
                observations[key] = ["caller"] if trials[key][group] else []
    report = score({"cases": cases, "groups": groups, "paired_controls": {"pairs": pairs}})
    return {
        "protocol": PROTOCOL, "mode": "offline_context", "synthetic": True, "model_calls": 0,
        "budget_bytes": budget, "prompt_bytes": sum(row["prompt_bytes"] for row in trials.values()),
        "groups": report["groups"], "cases": trials,
    }
