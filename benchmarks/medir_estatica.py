"""Reproducible offline comparison of AST review, context and planning on labeled fixtures."""
from __future__ import annotations

import hashlib
from itertools import combinations
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import time
import tracemalloc

from anaconda_harness.conversation import ChatSettings, GitScope, Prompt, _build_context
from anaconda_harness.dependencies import maximum_coverage
from anaconda_harness.integrity import verify_seal
from anaconda_harness.local_tools import package_version
from anaconda_harness.policy import ScopePolicy
from anaconda_harness.snapshot import inventory
from anaconda_harness.triage import AstCache, analyze
from anaconda_harness.validation import minimize, ochiai


# Labels describe the fixture contracts and include one intentional assertion and one out-of-catalog bug.
FIXTURES = {
    "contador.py": ("def soma(x):\n" + "".join(f"    detalhe_{i} = {i}\n" for i in range(80))
                    + "    total = x + 1\n    return total\n", []),
    "colecao.py": ("def guardar(x, itens=[]):\n    itens.append(x)\n    return itens\n", ["ANA101@1"]),
    "erro.py": ("try:\n    n = int('x')\nexcept:\n    pass\n", ["ANA102@3"]),
    "comparacao.py": ("def igual(x):\n    return x is 10\n", ["ANA103@2"]),
    "contrato.py": ("def positivo(x):\n    assert x > 0\n    return x\n", ["ANA104@2"]),
    "depuracao.py": ("# Invariante de depuração intencional.\nassert __debug__\n", []),
    "intervalo.py": ("# Contrato: incluir os dois limites.\ndef faixa(a, b):\n    return range(a, b)\n", ["fim-inclusivo@3"]),
    "seguro.py": ("def igual(x):\n    return x == 10\n", []),
}


def _git(repo, *args):
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_") and k.upper() != "EMAIL"}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0",
               GIT_AUTHOR_DATE="2025-01-01T00:00:00Z", GIT_COMMITTER_DATE="2025-01-01T00:00:00Z")
    return subprocess.check_output(["git", "-C", str(repo), *args], env=env, text=True).strip()


def _metrics(report):
    expected = {(p, label) for p, (_, labels) in FIXTURES.items() for label in labels}
    observed = {(f["path"], f"{f['rule_id']}@{f['line']}") for f in report["findings"]}
    quotes = sum(f["quote"] == FIXTURES[f["path"]][0].splitlines()[f["line"]-1] for f in report["findings"])
    tp, fp, fn = len(expected & observed), len(observed - expected), len(expected - observed)
    return {"tp": tp, "fp": fp, "fn": fn, "precision": tp / (tp + fp) if tp + fp else None,
            "recall": tp / (tp + fn), "literal_quotes": quotes, "findings": len(observed),
            "evidence_integrity": verify_seal(report)["status"]}


def _rss():
    if sys.platform != "win32":
        import resource
        raw = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return raw if sys.platform == "darwin" else raw * 1024
    import ctypes
    from ctypes import wintypes
    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
            (name, ctypes.c_size_t) for name in ("PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage",
            "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage")]
    counters = Counters()
    counters.cb = ctypes.sizeof(counters)
    current = ctypes.windll.kernel32.GetCurrentProcess
    current.restype = wintypes.HANDLE
    read = ctypes.windll.psapi.GetProcessMemoryInfo
    read.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
    return counters.PeakWorkingSetSize if read(current(), ctypes.byref(counters), counters.cb) else None


def measure(folder):
    repo, profile = folder / "fixture", folder / "ledger"
    repo.mkdir()
    _git(repo, "init", "-q", "--template=", "--object-format=sha1")
    for path, (source, _) in FIXTURES.items():
        (repo / path).write_bytes(source.encode())
    _git(repo, "-c", "core.autocrlf=false", "add", ".")
    _git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false",
         "-c", "core.hooksPath=", "commit", "-qm", "anaconda static fixture v1")
    index = inventory(repo, ".")
    cache, runs = AstCache(), {}
    for label, budget in (("cold", 32000), ("warm", 32000), ("limited", 120)):
        tracemalloc.start()
        start = time.perf_counter()
        report = analyze(index, ScopePolicy(), profile, budget=budget, cache=cache)
        elapsed = time.perf_counter() - start
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        runs[label] = {"budget": budget, "elapsed_ms": round(1000 * elapsed, 3), "peak_python_bytes": peak,
                       "spent_bytes": report["planning"]["spent_bytes"], "goals_weight": report["planning"]["covered_weight"],
                       **report["resource_usage"], **_metrics(report)}
    messages = [{"role": "user", "content": "Explique o retorno de soma."}]
    settings = ChatSettings()
    def prompt_size(line):
        source = GitScope(repo, "contador.py", profile, line).revision()
        return Prompt(settings.instructions, _build_context(source, 16000), messages).size("codex")
    criterion = len(FIXTURES["contador.py"][0].splitlines())
    goals = {"a": {"x"}, "b": {"x"}, "c": {"y", "z"}}
    plan = maximum_coverage(goals, {k: 1 for k in goals}, {g: 1 for g in "xyz"}, 2)
    point = {"path": "contador.py", "line": criterion}
    spectrum = ochiai({"commit": index.commit, "tests": [
        {"id": "f", "outcome": "fail", "covered": [point]}, {"id": "p", "outcome": "pass", "covered": []}]})
    conditions = ["limite", "arredondar", "formato", "ordem"]
    observations = []
    for count in range(5):
        for subset in combinations(conditions, count):
            fail = {"limite", "arredondar"}.issubset(subset)
            observations.append({"conditions": subset, "outcome": "fail" if fail else "pass",
                                 **({"failure_id": "soma-incorreta"} if fail else {})})
    case = folder / "observations.json"
    case.write_text(json.dumps({"conditions": conditions, "failure_id": "soma-incorreta", "observations": observations}))
    return {"fixture": "static-v1", "commit": index.commit, "fixture_sha256": hashlib.sha256(
                json.dumps(FIXTURES, sort_keys=True, ensure_ascii=False).encode()).hexdigest(),
            "python": platform.python_version(), "platform": platform.system(), "harness_version": package_version(),
            "config": {"engine": report["model"], "rules": report["rule_ids"], "cache_capacity": cache.capacity},
            "runs": runs, "codex_prompt_bytes": {"whole_file": prompt_size(None), "slice": prompt_size(criterion)},
            "coverage_ablation": {"budget": 2, "alphabetical": len(goals["a"] | goals["b"]), "planned": plan["covered_weight"]},
            "ochiai_top": spectrum["ranking"][0], "delta": minimize(case), "peak_process_rss_bytes": _rss(),
            "provider_tokens": None, "provider_calls": 0}


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="anaconda-measure-") as tmp:
        print(json.dumps(measure(Path(tmp)), ensure_ascii=True, indent=2))
