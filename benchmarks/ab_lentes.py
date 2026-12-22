"""Measure automatic lens selection offline.

Usage: ab_lentes.py ROOT OUTPUT.json

Read casos.jsonl and gabarito.jsonl. Match the CLI path through lenses.select and lenses.focus.
Use case-relative POSIX paths to avoid disclosing case IDs. Decode UTF-8 without translating
line endings. Unlike the product inventory, this benchmark rejects invalid UTF-8 and does
not enforce file size or binary filters. Manifest paths must be relative to the selected
dataset; file links and linked directories inside that dataset are rejected.

A positive case is a hit if the expected family was selected. Coverage also counts an index
fallback. Extra lenses exclude the expected family on positives and include all selections
on negatives. Report any false alarm and decoy-family false alarms separately. Precision
divides hits by total selections. Recall divides hits by positives. F1 is their harmonic mean.
"""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath, PureWindowsPath
import statistics
import sys
from dataclasses import dataclass

from anaconda_harness import lenses
from anaconda_harness.contained_files import regular_file


FAMILY_LENS = {
    "injecao": "injecao",
    "travessia_caminho": "caminho",
    "desserializacao_insegura": "desserializacao",
    "ssrf_xxe_redirect": "ssrf_xxe_redirect",
    "segredos_exposicao": "segredos",
}
DECIMAL_PLACES = 4


@dataclass(frozen=True)
class Case:
    id: str
    language: str
    files: dict[str, str]
    positive: bool
    family: str
    hard: bool


def family_lens(family: str) -> str:
    """Map the oracle family to an available product lens or fail explicitly."""
    if family not in FAMILY_LENS:
        raise ValueError(f"Família desconhecida no gabarito: {family!r}")
    ident = FAMILY_LENS[family]
    if ident not in {item.id for item in lenses.load()}:
        raise ValueError(f"A família {family!r} aponta para a lente {ident!r}, ausente em lenses.carregar().")
    return ident


def _read_jsonl(path: Path) -> list[dict]:
    if not path.is_file():
        raise ValueError(f"Arquivo ausente: {path.name}")
    with path.open(encoding="utf-8") as flow:
        return [json.loads(line) for line in flow if line.strip()]


def _neutral_key(ident: str, relative: str) -> str:
    """Use case-relative paths and reject files outside the case directory."""
    path = PurePosixPath(relative.replace("\\", "/"))
    parts = path.parts
    if path.is_absolute() or PureWindowsPath(relative).drive or ident not in parts[:-1] or ".." in parts:
        raise ValueError(f"Caso {ident!r}: {relative!r} está fora da pasta do caso.")
    rest = parts[parts.index(ident) + 1:]
    if ident in rest:
        raise ValueError(f"Caso {ident!r}: o caminho neutro {'/'.join(rest)!r} ainda contém o id do caso.")
    return "/".join(rest)


def _read_files(root: Path, ident: str, relative_paths: list[str]) -> dict[str, str]:
    # The selected dataset is trusted; no component supplied by its manifest may be a link.
    root = root.resolve(strict=True)
    files = {}
    for relative in relative_paths:
        key = _neutral_key(ident, relative)
        if key in files:
            raise ValueError(f"Caso {ident!r}: caminho neutro repetido {key!r}.")
        path = root.joinpath(*PurePosixPath(relative.replace("\\", "/")).parts)
        try:
            with regular_file(path) as stream:
                content = stream.read()
        except FileNotFoundError as exc:
            raise ValueError(f"Arquivo ausente no caso {ident!r}: {relative!r}") from exc
        except (OSError, ValueError) as exc:
            raise ValueError(f"Caso {ident!r}: {relative!r} exige arquivo regular e diretórios sem links.") from exc
        files[key] = content.decode("utf-8")
    return files


def load_cases(root: Path) -> list[Case]:
    root = Path(root)
    oracles = {line["id"]: line for line in _read_jsonl(root / "gabarito.jsonl")}
    cases = []
    for line in _read_jsonl(root / "casos.jsonl"):
        ident = line["id"]
        if ident not in oracles:
            raise ValueError(f"Gabarito ausente para o caso {ident!r}.")
        oracle = oracles[ident]
        positive = oracle["positivo"]
        if type(positive) is not bool or type(oracle["dificil"]) is not bool:
            raise ValueError(f"Gabarito inválido para o caso {ident!r}: positivo/dificil devem ser booleanos.")
        family = oracle.get("familia") if positive else oracle.get("familia_isca")
        if family is None:
            raise ValueError(f"Gabarito do caso {ident!r} sem {'familia' if positive else 'familia_isca'}.")
        family_lens(family)
        cases.append(Case(ident, line["linguagem"], _read_files(root, ident, line["arquivos"]),
                          positive, family, oracle["dificil"]))
    return sorted(cases, key=lambda c: c.id)


def case_result(ident: str, language: str, positive: bool, family: str, hard: bool,
                   expected: str | None, decoy: str | None, selected: list[str], index: bool,
                   bytes_focus: int, exhausted: bool = False) -> dict:
    hit = positive and expected in selected
    return {
        "id": ident, "linguagem": language, "positivo": positive, "familia": family, "dificil": hard,
        "esperada": expected, "isca": decoy, "selecionadas": selected, "indice": index,
        "acerto": hit,
        "coberto": positive and (hit or index),
        "extras": sum(1 for i in selected if i != expected),
        "falso_alarme_qualquer": not positive and bool(selected),
        "falso_alarme_isca": not positive and decoy in selected,
        "bytes_foco": bytes_focus,
        "esgotado": exhausted,
    }


def evaluate_case(case: Case) -> dict:
    choice = lenses.select(dict(case.files))                      # cli.py:147
    ids = [item.id for item in choice.lenses]                            # cli.py:152
    text = lenses.focus([lenses.lens(i) for i in ids], index=choice.index)  # cli.py:156
    lens = family_lens(case.family)
    return case_result(case.id, case.language, case.positive, case.family, case.hard,
                          lens if case.positive else None, None if case.positive else lens,
                          ids, choice.index, len(text.encode("utf-8")), choice.exhausted)


def _ratio(a, b):
    return round(a / b, DECIMAL_PLACES) if b else None


def _mean(values):
    return round(statistics.fmean(values), DECIMAL_PLACES) if values else None


def metrics(results: list[dict]) -> dict:
    positives = [r for r in results if r["positivo"]]
    negatives = [r for r in results if not r["positivo"]]
    hit = sum(r["acerto"] for r in positives)
    selected = sum(len(r["selecionadas"]) for r in results)
    extras = sum(r["extras"] for r in positives)
    precision, recall = _ratio(hit, selected), _ratio(hit, len(positives))
    p, r_ = (hit / selected if selected else None), (hit / len(positives) if positives else None)
    f1 = round(2 * p * r_ / (p + r_), DECIMAL_PLACES) if p is not None and r_ is not None and p + r_ else None
    correct_cases = (sum(1 for r in positives if r["acerto"] and r["extras"] == 0)
              + sum(1 for r in negatives if not r["selecionadas"]))
    return {
        "casos": len(results), "positivos": len(positives), "negativos": len(negatives),
        "acerto": hit, "coberto": sum(r["coberto"] for r in positives),
        "extras_total": extras, "extras_por_caso": _ratio(extras, len(positives)),
        "falso_alarme_qualquer": sum(r["falso_alarme_qualquer"] for r in negatives),
        "falso_alarme_isca": sum(r["falso_alarme_isca"] for r in negatives),
        "lentes_selecionadas": selected, "precisao_lentes": precision, "recall": recall, "f1": f1,
        "investigacao_certa": correct_cases, "fracao_investigacao_certa": _ratio(correct_cases, len(results)),
        "bytes_foco_medio_positivos": _mean([r["bytes_foco"] for r in positives]),
        "bytes_foco_medio_negativos": _mean([r["bytes_foco"] for r in negatives]),
        "esgotado": sum(1 for r in results if r.get("esgotado")),
    }


def _group_by(results, key):
    groups = sorted({key(r) for r in results})
    return {g: metrics([r for r in results if key(r) == g]) for g in groups}


def aggregate(results: list[dict]) -> dict:
    return {"geral": metrics(results),
            "por_familia": _group_by(results, lambda r: r["familia"]),
            "por_linguagem": _group_by(results, lambda r: r["linguagem"]),
            "por_dificil": _group_by(results, lambda r: "true" if r["dificil"] else "false")}


def _fmt(value, output_format="{:.3f}"):
    return "-" if value is None else output_format.format(value)


def _line(name, m):
    return (f"| {name} | {m['casos']} | {m['acerto']}/{m['positivos']} | {m['coberto']}/{m['positivos']} "
            f"| {_fmt(m['extras_por_caso'], '{:.2f}')} | {m['falso_alarme_qualquer']}/{m['negativos']} "
            f"| {m['falso_alarme_isca']}/{m['negativos']} | {_fmt(m['precisao_lentes'])} | {_fmt(m['recall'])} "
            f"| {_fmt(m['f1'])} | {m['investigacao_certa']}/{m['casos']} "
            f"| {_fmt(m['bytes_foco_medio_positivos'], '{:.0f}')} | {_fmt(m['bytes_foco_medio_negativos'], '{:.0f}')} |")


def markdown_summary(result: dict) -> str:
    aggregates = result["agregados"]
    lines = ["# Seleção de lentes (offline)", "",
              "| grupo | casos | acerto | coberto | extras/pos | alarme qualquer | alarme isca | precisão "
              "| recall | F1 | invest. certa | foco pos B | foco neg B |",
              "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
              _line("geral", aggregates["geral"])]
    for label, key in (("família", "por_familia"), ("linguagem", "por_linguagem"), ("difícil", "por_dificil")):
        lines += [_line(f"{label}: {g}", m) for g, m in aggregates[key].items()]
    lines += ["", f"Orçamento de trabalho esgotado (falha aberta): {aggregates['geral']['esgotado']}/"
                   f"{aggregates['geral']['casos']} casos."]
    return "\n".join(lines)


def measure(root: Path) -> dict:
    results = [evaluate_case(case) for case in load_cases(root)]
    return {"ambiente": {"python": sys.version.split()[0],
                         "lenses_json_sha256": hashlib.sha256(lenses.FILE.read_bytes()).hexdigest(),
                         "familia_lente": FAMILY_LENS},
            "casos": results, "agregados": aggregate(results)}


def main(arguments=None) -> int:
    parser = argparse.ArgumentParser(description="Medidor offline da seleção de lentes do ANACONDA.")
    parser.add_argument("root", type=Path)
    parser.add_argument("output", type=Path)
    options = parser.parse_args(arguments)
    result = measure(options.root)
    options.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # Preserve accented characters on Windows terminals.
    print(markdown_summary(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
