"""Run an RSI cycle with aggregate metrics, a frozen evaluator and a sealed journal. Accepted patches
remain VALIDADO until a person applies them."""
from __future__ import annotations

import argparse
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
import hashlib
import io
import json
import math
from pathlib import Path
import statistics
import sys
import time
from typing import Callable, Sequence

from . import implementation
from .display import safe_text
from .contained_files import regular_file
from .ledger import patch_attempt, transition_patch
from .locking import audit_lock
from .patch_prompt import extract_response
from .patching import applied_reasons, validate_patch
from .policy import policy_for
from .processes import temporary_workdir
from .provider_usage import ESTIMATED_COST, TOTAL, token_counts
from .sandbox_git import SandboxError, _git, apply_patch, execute_reviewed as execute, with_worktree
from .snapshot import repository_root


EVALUATOR = "benchmarks/ab_contexto.py"
MANIFEST = "MANIFESTO.sha256"
ARM = "anaconda"
GENESIS = "0" * 64
SUITE_TIMEOUT_S = 600.0
EVALUATOR_TIMEOUT_S = 1800.0
MAX_EVALUATION_BYTES = 64 * 2**20
USD_PER_MILLION_TOKENS = 15.0  # Conservative estimate, configurable with --usd-per-mtok.
MAX_OUTPUT_TOKENS = 32_000  # Maximum expected output per cycle, configurable with --max-output.
CONFIRMATION = "RSI"
PATCH_APPROVAL = "EXECUTAR"
_ISOLATION = (
    "No Linux, o Bubblewrap isola a rede e restringe os arquivos visíveis"
    if sys.platform == "linux" else "Neste sistema a rede e os arquivos locais ficam acessíveis"
)
LIMITATIONS = (
    "a base roda localmente antes de gerar propostas. A execução de cada candidato em worktree descartável "
    "requer revisão e aprovação explícita do diff. " + _ISOLATION,
    "orçamento de tokens/custo é conferido entre ciclos com reserva (entrada estimada + saída máxima "
    "configurada no 1º ciclo, depois o maior ciclo visto); a saída máxima não é imposta ao provedor, então "
    "uma única resposta ainda pode ultrapassá-lo",
    "o código do candidato roda no MESMO processo do avaliador, que já carregou o gabarito; a barreira contra "
    "introspecção/oráculo é só heurística (validate_patch); o RSI recomputa os agregados a partir dos casos e "
    "confere faixas, mas um candidato que forje casos E agregados coerentes ainda passa por essa conferência; "
    "revisão humana é obrigatória antes de /aplicar",
    "o portão da suíte é heurístico e contornável (por exemplo, por monkeypatch de _pytest num conftest ou "
    "teste do candidato); o avaliador roda num worktree novo com o diff reaplicado, mas a revisão humana "
    "continua obrigatória antes de /aplicar",
)
OUTSIDE_WORKTREE_CODE = 97
# Rejection reasons enter the next request. Keep them fixed and independent of candidate output.
SCALE_CHANGED = "régua do avaliador alterada pelo candidato (braços de referência divergiram)"
EVALUATOR_FAILED = "avaliador falhou no candidato"
METRICS_INCONSISTENT = "métricas do candidato incoerentes com os casos (agregados ou faixas)"
OUTSIDE_WORKTREE = "avaliador recusou o candidato: anaconda_harness fora do worktree ou código reservado"
SUITE_FAILED = "suíte reprovada no worktree descartável"
REVIEW_REJECTED = "execução do patch recusada na revisão humana do diff"
# -P excludes the working directory from sys.path[0]. Insert it between the standard library
# and site-packages, then verify that the harness came from this worktree.
_EVALUATOR_CODE = (
    "import os, sys\n"
    "i = next((n for n, p in enumerate(sys.path) if 'site-packages' in p), len(sys.path))\n"
    "sys.path.insert(i, os.getcwd())\n"
    "from pathlib import Path\n"
    "import importlib.util\n"
    "if importlib.util.find_spec('anaconda_harness') is None:\n"
    f"    sys.exit({OUTSIDE_WORKTREE_CODE})\n"
    "import anaconda_harness\n"
    "if not Path(anaconda_harness.__file__).resolve().is_relative_to(Path.cwd().resolve()):\n"
    f"    sys.exit({OUTSIDE_WORKTREE_CODE})\n"
    "import runpy\n"
    "sys.argv = sys.argv[1:]\n"
    "runpy.run_path(sys.argv[0], run_name='__main__')\n"
)


class IntegrityViolation(ValueError):
    """Abort RSI on a dataset seal, evaluator hash or journal chain mismatch."""


class OutsideWorktree(IntegrityViolation):
    """Evaluator exit code 97. A candidate returning this code rejects only that candidate."""


class InconsistentMetrics(ValueError):
    """Aggregates disagree with individual cases or exceed their valid ranges."""


def _integer(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _fraction(value) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
            and 0 <= value <= 1)


def _valid_case(line) -> bool:
    return (isinstance(line, dict) and _fraction(line.get("recall_essenciais"))
            and _fraction(line.get("precisao_relevantes")) and _integer(line.get("bytes"))
            and line.get("completo") is (line["recall_essenciais"] == 1))


def _consistent(overall: dict, lines: list) -> bool:
    """Recompute arm aggregates from individual cases and check counts and ranges."""
    if not lines or not all(_valid_case(line) for line in lines):
        return False
    integers = {"casos": len(lines), "completos": sum(line["completo"] for line in lines),
                "falhas": sum("erro" in line for line in lines),
                "bytes_total": sum(line["bytes"] for line in lines)}
    averages = {"recall_essenciais_medio": "recall_essenciais", "precisao_relevantes_media": "precisao_relevantes"}
    return (all(_integer(overall.get(k)) and overall[k] == v for k, v in integers.items())
            and all(_fraction(overall.get(k)) and math.isclose(overall[k], statistics.fmean(l[c] for l in lines),
                                                           abs_tol=1e-9) for k, c in averages.items()))


@dataclass(frozen=True)
class Budget:
    max_cycles: int
    max_tokens: int
    max_cost_usd: float
    timeout_s: float

    def to_record(self) -> dict:
        """Preserve the journal format used by existing installations."""
        return {"max_ciclos": self.max_cycles, "max_tokens": self.max_tokens,
                "max_custo_usd": self.max_cost_usd, "prazo_s": self.timeout_s}

    def __post_init__(self):
        if self.max_cycles < 1 or self.max_tokens < 1 or self.max_cost_usd <= 0 or self.timeout_s <= 0:
            raise ValueError("O orçamento exige ciclos, tokens, custo e prazo positivos.")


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
            metrics = cls(int(overall["completos"]), float(overall["recall_essenciais_medio"]),
                           float(overall["precisao_relevantes_media"]), int(overall["bytes_total"]),
                           int(overall["falhas"]), int(overall["casos"]))
            lines = [case["bracos"][arm] for case in data["casos"]]
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"JSON do avaliador sem as métricas agregadas do braço {arm}.") from exc
        if not _consistent(overall, lines):
            raise InconsistentMetrics("JSON do avaliador incoerente: agregados não batem com os casos.")
        return metrics

    def key(self) -> tuple:
        return self.complete, round(self.essential_recall, 9), round(self.precision, 9), -self.bytes


@dataclass(frozen=True)
class Guard:
    """Require strict lexicographic improvement without losing complete cases or essential recall. Reasons
    are fixed because they enter the next request."""

    def decide(self, base: Metrics, candidate: Metrics) -> tuple[bool, str]:
        if candidate.cases != base.cases:
            return False, "número de casos mudou"
        if candidate.failures > base.failures:
            return False, "falhas do braço aumentaram"
        b, c = base.key(), candidate.key()
        if c[0] < b[0]:
            return False, "completos piorou"
        if c[1] < b[1]:
            return False, "recall essencial piorou"
        if c > b:
            return True, "melhora lexicográfica estrita (completos, recall essencial, precisão, -bytes)"
        return False, "sem melhora estrita em (completos, recall essencial, precisão, -bytes)"


@dataclass(frozen=True)
class Proposal:
    diff: str
    tokens: int = 0
    cost_usd: float = 0.0
    source: str = "recibo"  # recibo | estimativa_tarifa | estimativa_bytes_4


@dataclass(frozen=True)
class CycleResult:
    patch_id: str
    state: str
    reasons: tuple[str, ...]
    candidate: Metrics | None


@dataclass(frozen=True)
class Report:
    base: Metrics
    cycles: tuple[CycleResult, ...]
    stop: str
    tokens: int
    cost_usd: float


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha(text: str) -> str:
    return _sha_bytes(text.encode("utf-8"))


# --- Sealed dataset ---------------------------------------------------------

def _dataset_files(folder: Path) -> dict[str, str]:
    return {p.relative_to(folder).as_posix(): _sha_bytes(p.read_bytes())
            for p in sorted(folder.rglob("*")) if p.is_file() and p.relative_to(folder).as_posix() != MANIFEST}


def seal_dataset(folder: Path) -> Path:
    destination = Path(folder) / MANIFEST
    lines = [f"{sha}  {name}" for name, sha in _dataset_files(Path(folder)).items()]
    destination.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return destination


# Public names used in earlier editions of the RSI runbook.
selar_conjunto = seal_dataset
IntegridadeViolada = IntegrityViolation
REGUA_ALTERADA = SCALE_CHANGED


def verify_seal(folder: Path) -> str:
    """Check MANIFESTO.sha256 against every dataset file and return the manifest digest."""
    manifest = Path(folder) / MANIFEST
    if not manifest.is_file():
        raise IntegrityViolation("Conjunto sem MANIFESTO.sha256: selo ausente.")
    expected = {}
    for line in manifest.read_text("utf-8").splitlines():
        sha, _, name = line.partition("  ")
        expected[name] = sha
    if expected != _dataset_files(Path(folder)):
        raise IntegrityViolation("Selo do conjunto quebrado: arquivos divergem do MANIFESTO.sha256.")
    return _sha_bytes(manifest.read_bytes())


# Sealed journal

def journal_path(data_dir: Path) -> Path:
    return Path(data_dir) / "rsi" / "diario.jsonl"


@contextmanager
def journal_stream(path: Path, *, create: bool = False):
    profile = path.parent.parent
    # The selected profile's parent may use a system alias, such as /var on macOS.
    # Its root and all journal components still pass through no-follow opens.
    physical = profile.parent.resolve() / profile.name / path.relative_to(profile)
    with regular_file(physical, create=create, single_link=True) as binary:
        with io.TextIOWrapper(binary, encoding="utf-8", newline="\n") as stream:
            yield stream


def _entry_hash(entry: dict) -> str:
    body = {k: entry[k] for k in ("seq", "em", "tipo", "dados", "anterior")}
    return _sha(json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")))


def _journal_lines(path: Path) -> Iterator[str]:
    """Stream entries individually, preserving Unicode separators within fields."""
    try:
        with journal_stream(path) as stream:
            yield from stream
    except FileNotFoundError:
        return


def _chain(path: Path, *, recent: deque[dict] | None = None, stream=None) -> tuple[int, str]:
    previous, total = GENESIS, 0
    for seq, line in enumerate(stream if stream is not None else _journal_lines(path)):
        try:
            entry = json.loads(line)
            valid = (entry["seq"] == seq and entry["anterior"] == previous
                      and entry["hash"] == _entry_hash(entry))
        except (ValueError, KeyError, TypeError):
            valid = False
        if not valid:
            raise IntegrityViolation(f"Diário RSI adulterado na entrada {seq}.")
        previous, total = entry["hash"], seq + 1
        if recent is not None:
            recent.append(entry)
    return total, previous


def verify_journal(path: Path) -> int:
    """Verify the hash chain and return its length or raise IntegrityViolation."""
    return _chain(Path(path))[0]


def record(data_dir: Path, kind: str, data: dict) -> str:
    path = journal_path(data_dir)
    with journal_stream(path, create=True) as stream:
        seq, previous = _chain(path, stream=stream)
        entry = {"seq": seq, "em": datetime.now(timezone.utc).isoformat(), "tipo": kind, "dados": data,
                   "anterior": previous}
        entry["hash"] = _entry_hash(entry)
        stream.seek(0, 2)
        stream.write(json.dumps(entry, ensure_ascii=True) + "\n")
    return entry["hash"]


# Frozen evaluator and repository

def _head(root: Path) -> str:
    result = _git(root, ["rev-parse", "--verify", "HEAD^{commit}"])
    if result.code != 0:
        raise ValueError("Não foi possível ler o HEAD do repositório.")
    return result.output.strip()


def _inventory(root: Path, commit: str) -> frozenset[str]:
    result = _git(root, ["ls-tree", "-r", "--name-only", commit])
    if result.code != 0:
        raise ValueError("Não foi possível listar o commit base.")
    return frozenset(line for line in result.output.splitlines() if line)


def freeze_evaluator(root: Path, commit: str, data_dir: Path) -> tuple[Path, str]:
    """Copy the baseline evaluator outside the worktree and return its path and digest."""
    with with_worktree(root, commit) as worktree:
        data = (worktree / EVALUATOR).read_bytes()
    sha = _sha_bytes(data)
    destination = Path(data_dir).resolve() / "rsi" / "avaliador" / f"ab_contexto-{sha[:16]}.py"
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(data)
    return destination, sha


def _check_evaluator(path: Path, sha: str) -> None:
    if _sha_bytes(path.read_bytes()) != sha:
        raise IntegrityViolation("O avaliador congelado mudou: sha256 divergente.")


def evaluate_with_ab(evaluator: Path, worktree: Path, dev_set: Path) -> dict:
    """Run the frozen evaluator against the worktree with a minimal environment and a timeout."""
    # Use a fresh output directory outside the worktree parent to avoid preexisting suite output.
    with temporary_workdir(prefix="anaconda-rsi-ab-") as folder:
        output = Path(folder).resolve() / "ab-saida.json"
        if output.exists():
            raise ValueError("Saída do avaliador já existia antes da execução.")
        done = execute([sys.executable, "-P", "-c", _EVALUATOR_CODE], worktree, EVALUATOR_TIMEOUT_S,
                       evaluation=(evaluator.resolve(), dev_set.resolve(), output))
        if done.code == OUTSIDE_WORKTREE_CODE and not done.timed_out:
            raise OutsideWorktree("avaliador importaria anaconda_harness de fora do worktree")
        if done.code != 0 or done.timed_out:
            # Exclude process output because the evaluator has read the oracle.
            raise ValueError(f"O avaliador falhou (código {done.code}, prazo estourado: {done.timed_out})")
        try:
            with regular_file(output, single_link=True) as stream:
                data = stream.read(MAX_EVALUATION_BYTES + 1)
        except OSError:
            raise ValueError("O avaliador não gravou uma saída regular e exclusiva.") from None
        if len(data) > MAX_EVALUATION_BYTES:
            raise ValueError("A saída do avaliador excedeu o limite de leitura.")
        return json.loads(data.decode("utf-8"))


# Requests based on aggregates

def _aggregate_line(label: str, a: dict) -> str:
    return (f"- {label}: completos {a.get('completos')}/{a.get('casos')}, recall essencial médio "
            f"{a.get('recall_essenciais_medio', 0):.3f}, precisão média {a.get('precisao_relevantes_media', 0):.3f}, "
            f"bytes {a.get('bytes_total')}, falhas {a.get('falhas', 0)}")


def metrics_request(data: dict, previous: Sequence[str] = ()) -> str:
    """Build a request using only overall and per-language aggregates."""
    aggregates = data["agregados"]
    lines = ["Melhore a seleção de contexto do ANACONDA (braço anaconda do medidor A/B).",
              "Critério de aceite, nesta ordem: mais casos completos, maior recall essencial, maior precisão, "
              "menos bytes; qualquer piora em completos ou recall essencial é rejeitada.",
              "Inclua um teste novo em tests/ que falhe sem a mudança.", "", "Métricas agregadas atuais:",
              _aggregate_line("geral", aggregates["geral"][ARM])]
    lines += [_aggregate_line(f"linguagem {lang}", arms[ARM])
               for lang, arms in sorted(aggregates.get("por_linguagem", {}).items()) if ARM in arms]
    if previous:
        lines += ["", "Ciclos anteriores (motivos de rejeição):", *(f"- {m}" for m in previous)]
    return "\n".join(lines)


# --- Cycle ------------------------------------------------------------------

def _stop(budget: Budget, cycles: int, tokens: int, cost: float, start: float, clock,
            reserve_tokens: int = 0, reserve_cost: float = 0.0) -> str | None:
    if clock() - start >= budget.timeout_s:
        return "prazo"
    if cycles >= budget.max_cycles:
        return "max_ciclos"
    if tokens >= budget.max_tokens:
        return "max_tokens"
    if cost >= budget.max_cost_usd:
        return "max_custo_usd"
    if tokens + reserve_tokens > budget.max_tokens:
        return "max_tokens_previsto"
    if cost + reserve_cost > budget.max_cost_usd:
        return "max_custo_previsto"
    return None


@dataclass(frozen=True)
class _Context:
    root: Path
    commit: str
    dev_set: Path
    evaluator: Path
    evaluator_sha: str
    evaluate: Callable
    command_suite: tuple[str, ...]
    manifest_sha: str
    references: dict = field(default_factory=dict)


def _check_manifest(ctx: _Context) -> None:
    if verify_seal(ctx.dev_set) != ctx.manifest_sha:
        raise IntegrityViolation("Conjunto selado de novo durante o RSI: manifesto divergente da base.")


def _measure(ctx: _Context, worktree: Path) -> tuple[dict, Metrics]:
    _check_manifest(ctx)
    _check_evaluator(ctx.evaluator, ctx.evaluator_sha)
    try:
        data = ctx.evaluate(ctx.evaluator, worktree, ctx.dev_set)
    finally:  # Verify even on evaluation failure. A changed evaluator must abort the run.
        _check_evaluator(ctx.evaluator, ctx.evaluator_sha)
        _check_manifest(ctx)
    return data, Metrics.from_ab(data)


def _references(data: dict) -> dict:
    return {b: a for b, a in data["agregados"]["geral"].items() if b != ARM}


def _apply_checked(worktree: Path, diff: str) -> list[str]:
    applied = apply_patch(worktree, diff)
    if applied.code != 0 or applied.timed_out:
        return ["git apply --check falhou no worktree descartável"]
    return list(applied_reasons(worktree, diff))


def _candidate(ctx: _Context, diff: str, inventory, policy,
               approve_patch: Callable[[str, str], bool]) -> tuple[list[str], Metrics | None]:
    validation = validate_patch(diff, inventory, policy)
    if not validation.accepted:
        return list(validation.reasons), None
    # Keep validation pure until the operator reviews the exact diff and confirms its digest.
    # Only then may the proposed changes reach a worktree or a process.
    if not approve_patch(diff, validation.sha256):
        return [REVIEW_REJECTED], None
    with with_worktree(ctx.root, ctx.commit) as worktree:
        if reasons := _apply_checked(worktree, diff):
            return reasons, None
        suite = execute(list(ctx.command_suite), worktree, SUITE_TIMEOUT_S)
        if suite.code != 0 or suite.timed_out:
            return [SUITE_FAILED], None
    # Reapply the diff in a fresh worktree to exclude test side effects.
    with with_worktree(ctx.root, ctx.commit) as worktree:
        if reasons := _apply_checked(worktree, diff):
            return reasons, None
        try:
            data, metrics = _measure(ctx, worktree)
            if any(data["agregados"]["geral"].get(b) != a for b, a in ctx.references.items()):
                return [SCALE_CHANGED], None
            return [], metrics
        except OutsideWorktree:  # A candidate may exit with 97. Reject only that candidate.
            return [OUTSIDE_WORKTREE], None
        except (IntegrityViolation, SandboxError):
            raise
        except InconsistentMetrics:
            return [METRICS_INCONSISTENT], None
        except Exception:  # Use a fixed rejection reason when a candidate breaks evaluation.
            return [EVALUATOR_FAILED], None


def _run_cycle(ctx, base, request, generate_patch, approve_patch, data_dir, inventory, policy, journal_hash):
    with patch_attempt(data_dir, commit_base=ctx.commit, request_sha256=_sha(request)) as patch_id:
        proposal = generate_patch(request)
        reasons, candidate = _candidate(ctx, proposal.diff, inventory, policy, approve_patch)
        if candidate is not None:
            accepted, reason = Guard().decide(base, candidate)
            reasons = [] if accepted else [reason]
        state = "REJEITADO" if reasons else "VALIDADO"
        outcomes = {"diff": proposal.diff, "motivos": reasons, "metricas_base": base.to_record(),
                     "metricas_candidato": candidate.to_record() if candidate else None,
                     "tokens": proposal.tokens, "custo_usd": proposal.cost_usd, "fonte": proposal.source,
                     "origem": "rsi",
                     "diario_anterior": journal_hash}
        fields = {"diff_sha256": _sha(proposal.diff)} if proposal.diff else {}
        if state == "VALIDADO":
            fields["files"] = implementation._diff_files(proposal.diff)
        transition_patch(data_dir, patch_id, state, outcomes=outcomes,
                           reason="; ".join(reasons)[:2000] or None, **fields)
    return proposal, CycleResult(patch_id, state, tuple(reasons), candidate)


def _prepare(repo: Path, dev_set: Path, data_dir: Path, evaluate, command_suite) -> _Context:
    root = repository_root(repo)
    dev_set = Path(dev_set).resolve()
    if dev_set.is_relative_to(Path(root).resolve()):
        raise ValueError("O conjunto selado deve ficar fora do repositório.")
    commit = _head(root)
    evaluator, sha = freeze_evaluator(root, commit, data_dir)
    suite = tuple(command_suite or (sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"))
    return _Context(root, commit, dev_set, evaluator, sha, evaluate, suite, verify_seal(dev_set))


def execute_cycle(repo: Path, dev_set: Path, *, generate_patch: Callable[[str], Proposal], evaluate: Callable,
                   approve_patch: Callable[[str, str], bool], budget: Budget, data_dir: Path,
                   command_suite: Sequence[str] | None = None,
                   clock: Callable[[], float] = time.monotonic, reserve_tokens: int = 0,
                   reserve_cost: float = 0.0) -> Report:
    """Run budgeted cycles from HEAD and leave approved patches pending human application."""
    start = clock()
    data_dir = Path(data_dir)
    with audit_lock(data_dir):
        journal_hash = record(data_dir, "inicio", {"orcamento": budget.to_record(), "limitacoes": list(LIMITATIONS)})
        cycles, tokens, cost, previous = [], 0, 0.0, []
        reserve = reserve_tokens
        try:
            ctx = _prepare(repo, dev_set, data_dir, evaluate, command_suite)
            with with_worktree(ctx.root, ctx.commit) as worktree:
                data_base, base = _measure(ctx, worktree)
            ctx = replace(ctx, references=_references(data_base))
            journal_hash = record(data_dir, "base", {
                "commit": ctx.commit, "avaliador_sha256": ctx.evaluator_sha, "manifesto_sha256": ctx.manifest_sha,
                "referencias_sha256": _sha(json.dumps(ctx.references, sort_keys=True)),
                "metricas": base.to_record(), "suite": list(ctx.command_suite)})
            inventory, policy = _inventory(ctx.root, ctx.commit), policy_for(data_dir, ctx.root)
            while (stop := _stop(budget, len(cycles), tokens, cost, start, clock,
                                     reserve, reserve_cost)) is None:
                request = metrics_request(data_base, previous)
                proposal, result = _run_cycle(ctx, base, request, generate_patch, approve_patch, data_dir,
                                                inventory, policy, journal_hash)
                cycles.append(result)
                tokens, cost = tokens + proposal.tokens, cost + proposal.cost_usd
                reserve, reserve_cost = max(reserve, proposal.tokens), max(reserve_cost, proposal.cost_usd)
                previous += [f"ciclo {len(cycles)}: {m}" for m in result.reasons[:3]]
                journal_hash = record(data_dir, "ciclo", {
                    "patch_id": result.patch_id, "estado": result.state, "motivos": list(result.reasons),
                    "diff_sha256": _sha(proposal.diff), "metricas_base": base.to_record(),
                    "metricas_candidato": result.candidate.to_record() if result.candidate else None,
                    "tokens": proposal.tokens, "custo_usd": proposal.cost_usd, "fonte": proposal.source,
                    "reserva_tokens": reserve, "reserva_custo_usd": reserve_cost})
        except BaseException as exc:
            # Only integrity failures have safe journal messages. Other errors can contain candidate output.
            error = (f"{type(exc).__name__}: {str(exc)[:500]}" if isinstance(exc, IntegrityViolation)
                    else type(exc).__name__)
            try:
                record(data_dir, "abortado", {"erro": error, "ciclos": len(cycles), "tokens": tokens,
                                                 "custo_usd": cost})
            except Exception as failure:
                exc.add_note(f"Falha ao registrar 'abortado' no diário RSI: {type(failure).__name__}")
            raise
        record(data_dir, "fim", {"parada": stop, "ciclos": len(cycles), "tokens": tokens, "custo_usd": cost})
    return Report(base, tuple(cycles), stop, tokens, cost)


# Patch generation and CLI

def _valid_cost(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0


def implementation_generator(repo: Path, scope: str, data_dir: Path, *, provider: str, model: str,
                              blue: bool = False, usd_per_mtok: float = USD_PER_MILLION_TOKENS,
                              max_output: int = MAX_OUTPUT_TOKENS):
    def generate(request: str) -> Proposal:
        preparation = implementation.prepare(repo, scope, data_dir, request)
        reply = implementation.send(preparation.prompt, provider, model, blue)
        total = token_counts(reply.usage, provider)[TOTAL]
        # If usage is missing, reserve estimated input and the configured output limit.
        tokens = total if total is not None else preparation.estimated_tokens + max_output
        receipt = (reply.execution or {}).get(ESTIMATED_COST)
        if _valid_cost(receipt):
            cost, source = float(receipt), "recibo"
        else:
            cost = tokens * usd_per_mtok / 1_000_000
            source = "estimativa_tarifa" if total is not None else "estimativa_bytes_4"
        try:
            diff = extract_response(reply.text).patch
        except ValueError:
            diff = ""
        return Proposal(diff, tokens, cost, source)
    return generate


def _status(args) -> int:
    path = journal_path(args.ledger_dir)
    recent = deque(maxlen=10)
    try:
        total, last_digest = _chain(path, recent=recent)
    except IntegrityViolation as exc:
        return _status_error(args.format, "invalid", f"Diário RSI: ADULTERADO — {exc}")
    except (OSError, UnicodeError):
        return _status_error(args.format, "unreadable", f"Não foi possível ler o diário RSI em {safe_text(path)}.")
    summary = [_summarize_entry(entry) for entry in recent]
    if args.format == "json":
        print(json.dumps({"status": "verified", "total": total, "last_sha256": last_digest if total else None,
                          "recent": summary}))
        return 0
    print(f"Diário RSI íntegro: {total} entradas ({safe_text(path)}).")
    for entry in summary:
        print(f"  {entry['seq']:>4} {safe_text(entry['tipo']):<9} "
              f"{safe_text(entry['patch_id'])} {safe_text(entry['detalhe'])}")
    return 0


def _status_error(output_format: str, state: str, message: str) -> int:
    if output_format == "json":
        print(json.dumps({"status": state, "message": message}))
    else:
        print(message, file=sys.stderr if state == "unreadable" else sys.stdout)
    return 1


def _summarize_entry(entry: dict) -> dict:
    data = entry["dados"]
    return {
        "seq": entry["seq"],
        "tipo": entry["tipo"],
        "patch_id": data.get("patch_id", ""),
        "detalhe": data.get("estado") or data.get("parada") or data.get("erro") or "",
    }


def _terminal_diff(diff: str) -> str:
    """Escape control and invisible characters before displaying a diff for review."""
    return "".join(c if c in "\n\t" or c.isprintable() else c.encode("unicode_escape").decode("ascii")
                   for c in diff)


def _approve_patch_cli(diff: str, sha256: str) -> bool:
    print("\nDiff proposto pelo modelo; revise antes de permitir qualquer aplicação ou execução:")
    print(f"SHA-256: {sha256}")
    visible = _terminal_diff(diff)
    print(visible, end="" if visible.endswith("\n") else "\n")
    expected = f"{PATCH_APPROVAL} {sha256[:12]}"
    try:
        response = input(f"Digite {expected} para executar este patch no worktree descartável: ")
    except EOFError:
        response = ""
    return response.strip() == expected


def _cycle(args) -> int:
    if not args.authorized or args.repo is None or args.dev_set is None or not args.scope:
        print("anaconda rsi ciclo exige --repo, --dev-set, --scope e --authorized. Nada foi enviado.", file=sys.stderr)
        return 2
    budget = Budget(args.max_cycles, args.max_tokens, args.max_cost, args.deadline)
    verify_seal(args.dev_set)
    if args.max_output < 1 or args.usd_per_mtok <= 0:
        print("--max-saida e --usd-por-mtok devem ser positivos. Nada foi enviado.", file=sys.stderr)
        return 2
    estimated = implementation.prepare(args.repo, args.scope, args.ledger_dir, "estimativa").estimated_tokens
    reserve = estimated + args.max_output  # Estimated input plus configured maximum output.
    reserve_cost = reserve * args.usd_per_mtok / 1_000_000
    print(f"Orçamento: até {budget.max_cycles} ciclos, {budget.max_tokens} tokens, "
          f"US$ {budget.max_cost_usd:.2f}, prazo {budget.timeout_s:.0f} s.")
    print(f"Estimativa: ~{estimated} tokens de entrada + até {args.max_output} de saída por ciclo "
          f"(~US$ {reserve_cost:.2f}); até ~{reserve * budget.max_cycles} tokens em {budget.max_cycles} "
          f"ciclos. Provedor: {args.provider}.")
    print("Limitação: " + LIMITATIONS[0] + ".")
    try:
        response = input(f"Digite {CONFIRMATION} para iniciar: ")
    except EOFError:
        response = ""
    if response.strip() != CONFIRMATION:
        print("Cancelado. Nada foi enviado.")
        return 1
    generate = implementation_generator(args.repo, args.scope, args.ledger_dir, provider=args.provider,
                                      model=args.model or implementation_default(args.provider),
                                      blue=args.blue, usd_per_mtok=args.usd_per_mtok, max_output=args.max_output)
    report = execute_cycle(args.repo, args.dev_set, generate_patch=generate, evaluate=evaluate_with_ab,
                               approve_patch=_approve_patch_cli, budget=budget,
                               data_dir=args.ledger_dir, reserve_tokens=reserve, reserve_cost=reserve_cost)
    print(f"Parada: {report.stop}; base {report.base.to_record()}; tokens {report.tokens}; "
          f"custo US$ {report.cost_usd:.2f}.")
    for c in report.cycles:
        print(f"  {safe_text(c.patch_id)} {safe_text(c.state)} {safe_text('; '.join(c.reasons)[:200])}")
    print("Aceitos ficam VALIDADO; aplique só após revisão com /aplicar ID.")
    return 0


def implementation_default(provider: str) -> str:
    from .review import DEFAULT_MODELS
    return DEFAULT_MODELS[provider]


def main_cli(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="anaconda rsi", description="Ciclo de autoaprimoramento com guarda.")
    sub = parser.add_subparsers(dest="action", required=True)
    status = sub.add_parser("status", help="verificar o diário selado e mostrar as últimas entradas")
    status.add_argument("--ledger-dir", type=Path, default=Path(".anaconda"))
    status.add_argument("--format", choices=("text", "json"), default="text", help="formato da saída do diário")
    cycle = sub.add_parser("ciclo", aliases=["cycle"], help="rodar ciclos com orçamento; exige --authorized e confirmação")
    cycle.add_argument("--repo", type=Path)
    cycle.add_argument("--dev-set", type=Path)
    cycle.add_argument("--scope")
    cycle.add_argument("--ledger-dir", type=Path, default=Path(".anaconda"))
    cycle.add_argument("--max-cycles", "--max-ciclos", type=int, default=3)
    cycle.add_argument("--max-tokens", type=int, default=200_000)
    cycle.add_argument("--max-cost", "--max-custo", type=float, default=5.0)
    cycle.add_argument("--deadline", "--prazo", type=float, default=7200.0)
    cycle.add_argument("--usd-per-mtok", "--usd-por-mtok", type=float, default=USD_PER_MILLION_TOKENS)
    cycle.add_argument("--max-output", "--max-saida", type=int, default=MAX_OUTPUT_TOKENS,
                       help="limite de tokens de saída por ciclo usado na reserva de orçamento")
    cycle.add_argument("--provider", choices=("claude-code", "codex"), default="claude-code")
    cycle.add_argument("--model")
    cycle.add_argument("--blue", action="store_true")
    cycle.add_argument("--authorized", action="store_true")
    args = parser.parse_args(list(argv))
    try:
        return _status(args) if args.action == "status" else _cycle(args)
    except (ValueError, OSError) as exc:
        print(f"Erro: {safe_text(exc)}", file=sys.stderr)
        return 1
