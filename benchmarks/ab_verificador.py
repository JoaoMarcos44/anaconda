"""Compare first-stage selection with verified selections using the same case definitions.

Usage: ab_verificador.py ROOT OUTPUT.json --provider NAME [--simulate] [--max-calls N]

Both arms use the same first-stage index. Report provider usage or an estimated token count
when usage is unavailable. Simulation builds prompts and records sizes without sending them.
The offline providers are sempre, oraculo, oraculo-ruidoso and falso. Live clients require
explicit authorization.

Blind datasets require --allow-blind. Only aggregate counts and metrics may leave the run.
Suppress small groups and complementary groups, forbid caching, keep output and keys outside
the dataset and report generic errors with status 2.
"""
import argparse
import importlib.util
import json
from pathlib import Path
import statistics
import sys

from anaconda_harness import lenses
from anaconda_harness import lens_verifier as vl

_SPEC = importlib.util.spec_from_file_location("ab_lentes", Path(__file__).with_name("ab_lentes.py"))
ab = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(ab)

PROVIDERS_OFFLINE = ("falso", "sempre", "oraculo", "oraculo-ruidoso")
KEYS_SUMMARY = ("precisao_lentes", "recall", "falso_alarme_qualquer", "extras_total", "investigacao_certa",
                 "lentes_selecionadas")


def _result(case, choice, ids: list[str]) -> dict:
    """Use first-stage case scoring with the supplied list of retained lenses."""
    text = lenses.focus([lenses.lens(i) for i in ids], index=choice.index)
    lens = ab.family_lens(case.family)
    return ab.case_result(case.id, case.language, case.positive, case.family, case.hard,
                             lens if case.positive else None, None if case.positive else lens,
                             ids, choice.index, len(text.encode("utf-8")), choice.exhausted)


def reject_blind(path: Path) -> None:
    """Reject blind dataset paths unless explicitly authorized for aggregate reporting."""
    text = str(Path(path).resolve()).casefold()
    if "-c-" in text or "-e-" in text:
        raise ValueError(f"Caminho de conjunto cego recusado (-C-/-E-): {path}")


def load_cases(root: Path, allow_blind: bool = False) -> list:
    if not allow_blind:
        reject_blind(root)
    return ab.load_cases(root)


MIN_GROUP_BLIND = 3


def _visible(groups: dict) -> dict:
    """Suppress groups below the minimum and any complement that could reveal their counts."""
    visible = {g: m for g, m in groups.items() if m["casos"] >= MIN_GROUP_BLIND}
    if visible and len(visible) < len(groups):
        smaller = min(visible, key=lambda g: (visible[g]["casos"], g))
        visible = {g: m for g, m in visible.items() if g != smaller}
    return visible


def _exclude_small_groups(aggregates: dict) -> dict:
    """Omit small family, language and difficulty groups."""
    return {key: (value if key == "geral" else _visible(value)) for key, value in aggregates.items()}


def aggregates_only(result: dict) -> dict:
    """Return aggregate metrics and counts without individual cases."""
    cost = {k: v for k, v in result["custo"].items()}
    return {"ambiente": {**result["ambiente"], "permitir_cego": True, "min_grupo": MIN_GROUP_BLIND},
            "antes": _exclude_small_groups(result["antes"]), "depois": _exclude_small_groups(result["depois"]),
            "custo": cost,
            "descartes_total": len(result["descartes"]),
            "possivel_injecao_total": sum(len(d["possivel_injecao"]) for d in result["casos"])}


def require_external_cache(cache: Path | None, root: Path) -> None:
    """Require a cache path outside the dataset tree."""
    if cache is None:
        return
    reject_blind(cache)
    target, base = Path(cache).resolve(), Path(root).resolve()
    if target == base or target.is_relative_to(base):
        raise ValueError("O diretório de cache não pode ficar dentro do conjunto de casos medido.")


def create_provider(name: str, cases, *, model=None, rate=0.1, seed=0):
    oracle = {c.id: (ab.family_lens(c.family) if c.positive else None) for c in cases}

    def vulnerable(case, lens):
        return oracle.get(case) == lens
    if name == "sempre":
        return vl.ConstantProvider()
    if name == "oraculo":
        return vl.OracleProvider(vulnerable)
    if name == "oraculo-ruidoso":
        return vl.NoisyOracleProvider(vulnerable, rate, seed)
    if name == "falso":
        return vl.FakeProvider()
    return vl.LiveProvider(name, model)  # Live calls require ANACONDA_VERIFICADOR_REAL=1.


def measure(root: Path, provider, *, max_calls=None, cache=None, simulate=False,
          budget_bytes=vl.SNIPPET_BUDGET_BYTES, cases=None, key_path=None, require_guard=False,
          allow_blind=False) -> dict:
    """Accept blind datasets only for aggregate reporting when requested."""
    if allow_blind:
        if cache is not None:
            raise ValueError("Medição cega não aceita cache: nada por caso pode ser persistido.")
        result = _measure(root, provider, max_calls=max_calls, cache=cache, simulate=simulate,
                           budget_bytes=budget_bytes, cases=cases if cases is not None
                           else load_cases(root, allow_blind=True), key_path=key_path,
                           require_guard=require_guard, blind_authorized=True)
        return aggregates_only(result)
    return _measure(root, provider, max_calls=max_calls, cache=cache, simulate=simulate,
                  budget_bytes=budget_bytes, cases=cases, key_path=key_path,
                  require_guard=require_guard)


def _measure(root: Path, provider, *, max_calls, cache, simulate, budget_bytes, cases, key_path,
           require_guard, blind_authorized=False) -> dict:
    if not blind_authorized:
        reject_blind(root)
    require_external_cache(cache, root)
    if isinstance(provider, vl.LiveProvider) and max_calls is None and not simulate:
        raise ValueError("max_chamadas é obrigatório com provedor real (claude-code/codex).")
    cases = cases if cases is not None else load_cases(root)
    budget = vl.Budget(max_calls)
    before, after, details, prompts = [], [], [], []
    for case in cases:
        choice = lenses.select(dict(case.files))
        ids = [item.id for item in choice.lenses]
        verification = vl.verify_lenses(dict(case.files), choice, provider, case=case.id,
                                          budget_bytes=budget_bytes, budget=budget,
                                          cache=cache, simulate=simulate, prompts=prompts, root=root,
                                          key_path=key_path, require_guard=require_guard)
        kept = [i for i in ids if i in set(verification.kept)]
        before.append(_result(case, choice, ids))
        after.append(_result(case, choice, kept))
        details.append({"id": case.id, "antes": ids, "depois": kept, **vl.summary(verification)})
    sizes = [p["bytes"] for p in prompts]
    cost = {
        "casos": len(cases), "prompts": len(prompts),
        "bytes_prompt_total": sum(sizes),
        "bytes_prompt_medio": round(statistics.fmean(sizes), 1) if sizes else None,
        "bytes_prompt_max": max(sizes) if sizes else None,
        "tokens_entrada_estimados_total": sum(vl.estimate_tokens(b) for b in sizes),
        "chamadas": sum(d["chamadas"] for d in details), "cache": sum(d["cache"] for d in details),
        "bytes_enviados": sum(d["bytes_enviados"] for d in details),
        "tokens_entrada": sum(d["tokens_entrada"] for d in details),
        "tokens_saida": sum(d["tokens_saida"] for d in details),
        "truncados": sum(1 for d in details for x in d["decisoes"] if x["truncado"]),
        "motivos": _count(x["motivo"] for d in details for x in d["decisoes"]),
    }
    n = len(cases) or 1
    cost["por_caso"] = {k: round(cost[k] / n, 2) for k in ("prompts", "bytes_prompt_total",
                                                             "tokens_entrada_estimados_total", "chamadas",
                                                             "tokens_entrada", "tokens_saida")}
    return {"ambiente": {"python": sys.version.split()[0], "verificador": vl.PROMPT_VERSION,
                         "prompt_sha256": vl.PROMPT_SHA256, "provedor": provider.name, "modelo": provider.model,
                         "simular": simulate, "orcamento_bytes": budget_bytes, "max_chamadas": max_calls, "exigir_guarda": require_guard},
            "antes": ab.aggregate(before), "depois": ab.aggregate(after), "custo": cost,
            "descartes": [{"caso": d["id"], **x} for d in details for x in d["descartes"]],
            "casos": details}


def _count(values) -> dict:
    count = {}
    for v in values:
        count[v] = count.get(v, 0) + 1
    return dict(sorted(count.items()))


def markdown_summary(result: dict) -> str:
    a, d, c = result["antes"]["geral"], result["depois"]["geral"], result["custo"]
    amb = result["ambiente"]
    lines = [f"# Verificador de lentes ({amb['provedor']}/{amb['modelo']}{', simulado' if amb['simular'] else ''})",
              "", "| métrica | antes | depois |", "|---|---|---|"]
    lines += [f"| {k} | {a[k]} | {d[k]} |" for k in KEYS_SUMMARY]
    lines += ["", f"prompts {c['prompts']} | chamadas {c['chamadas']} | cache {c['cache']} | "
                   f"bytes prompt {c['bytes_prompt_total']} (médio {c['bytes_prompt_medio']}, máx {c['bytes_prompt_max']}) | "
                   f"tokens entrada {c['tokens_entrada']} saída {c['tokens_saida']} | "
                   f"tokens entrada estimados (todos os prompts) {c['tokens_entrada_estimados_total']} | "
                   f"truncados {c['truncados']}",
               f"motivos: {json.dumps(c['motivos'], ensure_ascii=False)}",
               f"por caso: {json.dumps(c['por_caso'], ensure_ascii=False)}"]
    return "\n".join(lines)


def main(arguments=None) -> int:
    p = argparse.ArgumentParser(description="Medidor offline do verificador de lentes (estágio 2).")
    p.add_argument("root", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--provider", "--provedor", required=True)
    p.add_argument("--model", "--modelo")
    p.add_argument("--max-calls", "--max-chamadas", type=int)
    p.add_argument("--cache", type=Path)
    p.add_argument("--error-rate", "--taxa-erro", type=float, default=0.1)
    p.add_argument("--seed", "--semente", type=int, default=0)
    p.add_argument("--budget-bytes", "--orcamento-bytes", type=int, default=vl.SNIPPET_BUDGET_BYTES)
    p.add_argument("--simulate", "--simular", action="store_true")
    p.add_argument("--require-guard", "--exigir-guarda", action="store_true", help="modo estrito: citação precisa casar guarda")
    p.add_argument("--key", "--chave", type=Path, help="arquivo da chave HMAC do cache (padrão: %%LOCALAPPDATA%%\\anaconda)")
    p.add_argument("--allow-blind", "--permitir-cego", action="store_true",
                   help="aceita raiz -C-/-E- e grava só agregados (sem casos, ids, descartes por caso ou trechos)")
    o = p.parse_args(arguments)
    if o.allow_blind and o.cache is not None:
        p.error("--cache não é aceito com --permitir-cego (nada por caso pode ser persistido).")
    for path in ((o.output, o.cache, o.key) if o.allow_blind else (o.root, o.output, o.cache, o.key)):
        if path is not None:
            reject_blind(path)
    require_external_cache(o.cache, o.root)
    require_external_cache(o.key, o.root)  # Keep the key outside the dataset.
    if o.allow_blind:
        output, base = o.output.resolve(), o.root.resolve()
        if output == base or output.is_relative_to(base):
            raise ValueError("A saída não pode ficar dentro do conjunto medido.")
    if not o.simulate and o.provider not in PROVIDERS_OFFLINE and o.max_calls is None:
        p.error("--max-chamadas é obrigatório com provedor real (claude-code/codex).")
    if not o.allow_blind:
        return _execute(o)
    try:
        return _execute(o)
    except Exception as exc:  # noqa: BLE001 - suppress identifiers and paths in blind mode
        print(f"Medição cega falhou ({type(exc).__name__}); detalhes suprimidos.", file=sys.stderr)
        return 2


def _execute(o) -> int:
    cases = load_cases(o.root, allow_blind=o.allow_blind)
    if o.simulate:
        provider = vl.FakeProvider(model="simulado")  # Never called
    else:
        provider = create_provider(o.provider, cases, model=o.model, rate=o.error_rate, seed=o.seed)
    result = measure(o.root, provider, max_calls=o.max_calls, cache=o.cache, simulate=o.simulate,
                      budget_bytes=o.budget_bytes, cases=cases,
                      key_path=o.key, require_guard=o.require_guard, allow_blind=o.allow_blind)
    o.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    print(markdown_summary(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
