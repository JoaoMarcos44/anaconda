"""Read A/B evaluation results for an RSI cycle and check them against individual cases."""
from collections.abc import Sequence
from dataclasses import dataclass
import math
import statistics

from . import prompt_privacy


ARM = "anaconda"


class InconsistentMetrics(ValueError):
    """Aggregates disagree with individual cases or exceed their valid ranges."""


def _integer(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _fraction(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 1


def _hits(ratio, count: int) -> int:
    """Recover the evaluator's integer numerator and check the original quotient exactly."""
    if not _fraction(ratio):
        raise InconsistentMetrics
    # Avoid converting an untrusted JSON line count to a potentially overflowing float.
    numerator, denominator = ratio.as_integer_ratio()
    hits = (numerator * count + denominator // 2) // denominator
    if (hits / count if count else 0.0) != ratio:
        raise InconsistentMetrics
    return hits


def _valid_sizes(line: dict) -> bool:
    """Selected lines are joined with LF before counting their UTF-8 bytes."""
    size = line.get("bytes")
    content = line.get("bytes_linhas", size)
    if not _integer(size) or not _integer(content) or content > size:
        return False
    if "linhas" not in line:
        return True
    count = line["linhas"]
    if type(count) is not int or count < 0:
        return False
    # Framing can cost bytes even for an empty selection. A single blank
    # line can cost zero, but two blank lines still need a separator.
    return content >= count - 1 if count else line.get("bytes_linhas", 0) == 0


def _valid_case(line) -> bool:
    if not (isinstance(line, dict) and _fraction(line.get("recall_essenciais"))
            and _fraction(line.get("precisao_relevantes")) and _valid_sizes(line)
            and ("recall_relevantes" not in line or _fraction(line["recall_relevantes"]))
            and ("tokens_aprox" not in line or _integer(line["tokens_aprox"]))
            and line.get("completo") is (line["recall_essenciais"] == 1)):
        return False
    if "linhas" not in line:
        return True
    try:
        hits = _hits(line["precisao_relevantes"], line["linhas"])
    except InconsistentMetrics:
        return False
    # All essential lines are relevant. The two recall denominators are
    # unknown without the oracle, but zero hits are still unambiguous.
    return ((hits > 0 or line["recall_essenciais"] == 0)
            and ("recall_relevantes" not in line or (hits > 0) == (line["recall_relevantes"] > 0)))


def matches_prompt_budget(data: dict, requested: int) -> bool:
    """Check the evaluator's limit and any actual prompt sizes reported by ANACONDA."""
    reported = data.get("orcamento_bytes") if isinstance(data, dict) else None
    if type(reported) is not int or reported != requested:
        return False
    try:
        for case in data["casos"]:
            line = case["bracos"][ARM]
            if not _integer(line["bytes"]) or line["bytes"] > requested:
                return False
            if "bytes_prompt" not in line:  # Older evaluators and failed selections omit the size.
                continue
            prompt = line["bytes_prompt"]
            if type(prompt) is not int or not line["bytes"] <= prompt <= requested:
                return False
    except (KeyError, TypeError):
        return False
    return True


def _score(value: float) -> float:
    return round(value, 9)


def _consistent_mean(reported, measured: float) -> bool:
    # A difference within the tolerance must not change the guard's decision.
    return (_fraction(reported) and math.isclose(reported, measured, abs_tol=1e-9)
            and _score(reported) == _score(measured))


def _optional_aggregates(overall: dict, lines: list, complete: int, size: int) -> bool:
    """Reproduce the evaluator's optional totals and rounding, even for a partial report."""
    expected = {}
    try:
        if "recall_relevantes_medio" in overall:
            expected["recall_relevantes_medio"] = statistics.fmean(line["recall_relevantes"] for line in lines)
        if "fracao_completos" in overall:
            expected["fracao_completos"] = complete / len(lines)
        if "bytes_linhas_total" in overall:
            expected["bytes_linhas_total"] = sum(line["bytes_linhas"] for line in lines)
        if "bytes_por_caso_completo" in overall:
            expected["bytes_por_caso_completo"] = round(size / complete, 1) if complete else None
        if "tokens_total" in overall or "tokens_por_caso_completo" in overall:
            tokens = sum(line["tokens_aprox"] for line in lines)
            if "tokens_total" in overall:
                expected["tokens_total"] = tokens
            if "tokens_por_caso_completo" in overall:
                expected["tokens_por_caso_completo"] = round(tokens / complete, 1) if complete else None
    except (KeyError, OverflowError):
        return False
    for key, value in expected.items():
        reported = overall[key]
        if reported != value or isinstance(reported, bool):
            return False
        if isinstance(value, int) and not _integer(reported):
            return False
    return True


def _consistent(overall: dict, lines: list) -> bool:
    """Recompute arm aggregates from individual cases and check counts and ranges."""
    if not lines or not all(_valid_case(line) for line in lines):
        return False
    integers = {"casos": len(lines), "completos": sum(line["completo"] for line in lines),
                "falhas": sum("erro" in line for line in lines),
                "bytes_total": sum(line["bytes"] for line in lines)}
    averages = {"recall_essenciais_medio": "recall_essenciais", "precisao_relevantes_media": "precisao_relevantes"}
    return (all(_integer(overall.get(k)) and overall[k] == v for k, v in integers.items())
            and all(_consistent_mean(overall.get(k), statistics.fmean(line[c] for line in lines))
                    for k, c in averages.items())
            and _optional_aggregates(overall, lines, integers["completos"], integers["bytes_total"]))


@dataclass(frozen=True)
class Metrics:
    complete: int
    essential_recall: float
    precision: float
    bytes: int
    failures: int = 0
    cases: int = 0

    def to_record(self) -> dict:
        return {"completos": self.complete, "recall_essencial": self.essential_recall,
                "precisao": self.precision, "bytes": self.bytes, "falhas": self.failures, "casos": self.cases}

    @classmethod
    def from_ab(cls, data: dict, arm: str = ARM) -> "Metrics":
        try:
            overall = data["agregados"]["geral"][arm]
            lines = [case["bracos"][arm] for case in data["casos"]]
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"JSON do avaliador sem as métricas agregadas do braço {arm}.") from exc
        # Check ranges before converting. A valid JSON number can be too large for a float.
        if not isinstance(overall, dict) or not _consistent(overall, lines):
            raise InconsistentMetrics("JSON do avaliador incoerente: agregados não batem com os casos.")
        # A rounded evaluator aggregate must not hide a real loss in the measured precision.
        return cls(overall["completos"], float(overall["recall_essenciais_medio"]),
                   statistics.fmean(line["precisao_relevantes"] for line in lines), overall["bytes_total"],
                   overall["falhas"], overall["casos"])

    def key(self) -> tuple:
        return self.complete, _score(self.essential_recall), _score(self.precision), -self.bytes


CaseOutcomes = dict[str | None, tuple[bool, bool]]
CaseScores = dict[str | None, tuple[float, float, float | None]]


def check_breakdown(data: dict) -> CaseOutcomes:
    """Validate identities and groups, retaining case outcomes only for an in-memory comparison."""
    cases = data["casos"]
    groups = data["agregados"].get("por_linguagem")
    error = "JSON do avaliador incoerente: agregados não batem com os casos."
    if not isinstance(cases, list) or "por_linguagem" in data["agregados"] and not isinstance(groups, dict):
        raise InconsistentMetrics(error)
    outcomes = {}
    measured = {}
    for case in cases:
        name = case.get("id")
        if len(cases) > 1 or "id" in case:
            if not isinstance(name, str) or not name.strip() or name in outcomes:
                raise InconsistentMetrics(error)
        line = case["bracos"][ARM]
        outcomes[name] = (line["completo"], "erro" in line)
        if groups is not None:
            language = case.get("linguagem")
            if not isinstance(language, str):
                raise InconsistentMetrics(error)
            measured.setdefault(language, []).append(line)

    if groups is None:
        return outcomes
    if measured.keys() != groups.keys():
        raise InconsistentMetrics(error)
    for language, lines in measured.items():
        # The label and scores are included verbatim in the next prompt.
        arms = groups[language]
        aggregate = arms.get(ARM) if isinstance(arms, dict) else None
        if (not language.strip() or not language.isprintable() or prompt_privacy.sensitive(language)
                or not isinstance(aggregate, dict) or not _consistent(aggregate, lines)):
            raise InconsistentMetrics(error)
    return outcomes


def case_scores(data: dict) -> CaseScores:
    """Keep unrounded scores by ID. Legacy measurements may omit relevant-line recall."""
    scores = {}
    for case in data["casos"]:
        arm = case["bracos"][ARM]
        scores[case.get("id")] = arm["recall_essenciais"], arm["precisao_relevantes"], arm.get("recall_relevantes")
    return scores


def case_transitions(base: CaseOutcomes, candidate: CaseOutcomes) -> dict[str, int]:
    """Count paired changes without serializing identifiers or individual scores."""
    if base.keys() != candidate.keys():
        raise InconsistentMetrics("As medições não cobrem os mesmos casos.")
    changes = {"completed": 0, "lost": 0, "new_failures": 0, "recovered": 0}
    for name, (complete, failed) in base.items():
        now_complete, now_failed = candidate[name]
        if complete != now_complete:
            changes["completed" if now_complete else "lost"] += 1
        if failed != now_failed:
            changes["new_failures" if now_failed else "recovered"] += 1
    return changes


def _aggregate_line(label: str, a: dict) -> str:
    return (f"- {label}: completos {a.get('completos')}/{a.get('casos')}, recall essencial médio "
            f"{a.get('recall_essenciais_medio', 0):.3f}, precisão média {a.get('precisao_relevantes_media', 0):.3f}, "
            f"bytes {a.get('bytes_total')}, falhas {a.get('falhas', 0)}")


def metrics_request(data: dict, previous: Sequence[str] = (), *, preserve_complete: bool = True,
                    require_red_green: bool = False, no_new_failures: bool = True) -> str:
    """Use only aggregates. Legacy boolean arguments cannot disable mandatory checks."""
    aggregates = data["agregados"]
    lines = ["Melhore a seleção de contexto do ANACONDA (braço anaconda do medidor A/B).",
              "Critério de aceite, nesta ordem: mais casos completos, maior recall essencial, maior precisão, "
              "menos bytes. A precisão média não pode diminuir.",
              "Todo caso completo na base precisa continuar completo.",
              "Nenhum caso sem falha na base pode passar a falhar, mesmo que outro se recupere.",
              "O recall essencial de cada caso precisa ser igual ou superior ao da base.",
              "A precisão de cada caso precisa ser igual ou superior à da base.",
              "O recall das linhas relevantes de cada caso medido na base não pode diminuir."]
    if require_red_green:
        lines.append("Para comprovar RED/GREEN, crie um arquivo pytest em tests/.")
    else:
        lines.append("Inclua um teste novo em tests/ que falhe sem a mudança.")
    lines += ["Em cada arquivo pytest novo, ao menos um caso precisa falhar na base durante a chamada.",
              "Erros de coleta, preparação ou limpeza não comprovam a falha.",
              "Os mesmos casos e parâmetros precisam passar com a mudança."]
    lines += ["", "Métricas agregadas atuais:", _aggregate_line("geral", aggregates["geral"][ARM])]
    lines += [_aggregate_line(f"linguagem {lang}", arms[ARM])
               for lang, arms in sorted(aggregates.get("por_linguagem", {}).items()) if ARM in arms]
    if previous:
        lines += ["", "Ciclos anteriores (motivos de rejeição):", *(f"- {m}" for m in previous)]
    return "\n".join(lines)
