"""Run an RSI cycle with aggregate metrics, a frozen evaluator and a sealed journal. Accepted patches
remain VALIDADO until a person applies them."""
from __future__ import annotations

from collections import deque
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from decimal import Decimal
from fractions import Fraction
from functools import partial
import hashlib
import io
import json
import math
from pathlib import Path
import statistics
import sys
import time
from typing import Callable, Sequence

from review_ledger.models import LedgerError

from . import codex_models, implementation, patch_kind, prompt_privacy
from .engineering_context import is_test_path
from .display import safe_text
from .i18n import say, tr
from .contained_files import regular_file
from .ledger import patch_attempt, transition_patch
from .locking import audit_lock
from .patch_prompt import SensitivePatch, extract_response, sensitive_diff
from .patching import applied_reasons, validate_patch
from .policy import policy_for
from .processes import temporary_workdir
from .review import ProviderError, validate_settings
from .rsi_budget import Budget, Proposal, estimated_cost, spending, validate_estimates, validate_spending
from .sandbox_git import SandboxError, _git, apply_patch, execute_reviewed as execute, with_worktree
from .snapshot import repository_root, tree_paths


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
    "On Linux, Bubblewrap isolates the network and restricts visible files"
    if sys.platform == "linux" else "The network and local files remain accessible on this system"
)
LIMITATIONS = (
    "The baseline runs locally before proposals are generated. Running a candidate in a disposable worktree "
    "requires explicit review and approval of its diff. " + _ISOLATION,
    "Token and cost budgets are checked between cycles. The first reservation uses estimated input plus configured "
    "maximum output. Later reservations use the largest observed cycle. The provider does not enforce this output "
    "estimate, so one response may exceed the budget",
    "The evaluator loads expected results and runs candidate code in the same process. Isolation of reference data "
    "is heuristic. Recomputing aggregates and checking ranges cannot verify the authenticity of consistent case "
    "results. Review the change before using /apply",
    "The test suite is a heuristic check. The evaluator reapplies the diff in a fresh worktree. "
    "A human must still review the change before using /apply",
)
OUTSIDE_WORKTREE_CODE = 97
# Rejection reasons enter the next request. Keep them fixed and independent of candidate output.
SCALE_CHANGED = "régua do avaliador alterada pelo candidato (braços de referência divergiram)"
EVALUATOR_FAILED = "avaliador falhou no candidato"
METRICS_INCONSISTENT = "métricas do candidato incoerentes com os casos (agregados ou faixas)"
OUTSIDE_WORKTREE = "avaliador recusou o candidato: anaconda_harness fora do worktree ou código reservado"
SUITE_FAILED = "suíte reprovada no worktree descartável"
REVIEW_REJECTED = "execução do patch recusada na revisão humana do diff"
TIME_EXPIRED = "prazo do RSI esgotado antes de concluir a validação"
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
            and all(_fraction(overall.get(k)) and math.isclose(overall[k], statistics.fmean(line[c] for line in lines),
                                                           abs_tol=1e-9) for k, c in averages.items()))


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
class CycleResult:
    patch_id: str
    state: str
    reasons: tuple[str, ...]
    candidate: Metrics | None


@dataclass(frozen=True)
class Report:
    base: Metrics | None  # A deadline can expire before the baseline is available.
    cycles: tuple[CycleResult, ...]
    stop: str
    tokens: int
    cost_usd: float
    reserve_tokens: int = 0
    reserve_cost_usd: float = 0.0


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha(text: str) -> str:
    return _sha_bytes(text.encode("utf-8"))


# Sealed dataset

def _dataset_files(folder: Path) -> dict[str, str]:
    return {p.relative_to(folder).as_posix(): _sha_bytes(p.read_bytes())
            for p in sorted(folder.rglob("*")) if p.is_file() and p.relative_to(folder).as_posix() != MANIFEST}


def seal_dataset(folder: Path) -> Path:
    destination = Path(folder) / MANIFEST
    lines = [f"{sha}  {name}" for name, sha in _dataset_files(Path(folder)).items()]
    if any("\r" in line or "\n" in line for line in lines):
        raise IntegrityViolation("Caminho com CR ou LF no conjunto.")
    destination.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return destination


# Public names used in earlier editions of the RSI runbook.
selar_conjunto = seal_dataset
IntegridadeViolada = IntegrityViolation
REGUA_ALTERADA = SCALE_CHANGED


def verify_seal(folder: Path) -> str:
    """Verify all files against MANIFESTO.sha256 and return its digest."""
    manifest = Path(folder) / MANIFEST
    if not manifest.is_file():
        raise IntegrityViolation("Conjunto sem MANIFESTO.sha256: selo ausente.")
    try:
        data = manifest.read_bytes()
        expected = {}
        for line in data.splitlines():
            sha, _, name = line.decode("utf-8").partition("  ")
            if name in expected:
                raise IntegrityViolation("Caminhos duplicados não são permitidos.")
            expected[name] = sha
        if expected != _dataset_files(Path(folder)) or manifest.read_bytes() != data:
            raise IntegrityViolation("Selo do conjunto quebrado: arquivos divergem do MANIFESTO.sha256.")
    except (OSError, UnicodeError):
        raise IntegrityViolation("Não foi possível conferir o selo do conjunto.") from None
    return _sha_bytes(data)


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


def _chain(path: Path, *, recent: deque[dict] | None = None, stream=None) -> tuple[int, str, str]:
    """Return the length, last digest and separator needed before the next entry."""
    previous, total, line = GENESIS, 0, ""
    for seq, line in enumerate(stream if stream is not None else _journal_lines(path)):
        try:
            entry = json.loads(line)
            valid = (entry["seq"] == seq and entry["anterior"] == previous
                      and isinstance(entry["tipo"], str) and isinstance(entry["dados"], dict)
                      and entry["hash"] == _entry_hash(entry))
        except (ValueError, KeyError, TypeError, RecursionError):
            valid = False
        if not valid:
            raise IntegrityViolation(f"Diário RSI adulterado na entrada {seq}.")
        previous, total = entry["hash"], seq + 1
        if recent is not None:
            recent.append(entry)
    # A complete last JSON object is valid even if the final LF was never written.
    return total, previous, "\n" if line and not line.endswith("\n") else ""


def verify_journal(path: Path) -> int:
    """Verify the hash chain and return its length or raise IntegrityViolation."""
    return _chain(Path(path))[0]


def record(data_dir: Path, kind: str, data: dict) -> str:
    path = journal_path(data_dir)
    with journal_stream(path, create=True) as stream:
        seq, previous, separator = _chain(path, stream=stream)
        entry = {"seq": seq, "em": datetime.now(timezone.utc).isoformat(), "tipo": kind, "dados": data,
                   "anterior": previous}
        entry["hash"] = _entry_hash(entry)
        stream.seek(0, 2)
        stream.write(separator + json.dumps(entry, ensure_ascii=True) + "\n")
    return entry["hash"]


# Frozen evaluator and repository

def _head(root: Path) -> str:
    result = _git(root, ["rev-parse", "--verify", "HEAD^{commit}"])
    if result.code != 0:
        raise ValueError("Não foi possível ler o HEAD do repositório.")
    return result.output.strip()


def _inventory(root: Path, commit: str) -> frozenset[str]:
    return frozenset(tree_paths(root, commit))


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


class _DeadlineReached(Exception):
    """The cycle's budget expired, independently of an individual command's timeout."""


# Evaluator callbacks keep their three-argument interface, including when called outside RSI.
_TIME_LEFT: ContextVar[Callable[[], float]] = ContextVar("rsi_time_left", default=lambda: math.inf)


def _check_deadline(value):
    if value is not None and (type(value) not in (int, float) or not -sys.float_info.max <= value <= sys.float_info.max):
        raise ValueError("O prazo absoluto do ciclo deve ser finito.")


@contextmanager
def _cycle_time(seconds, clock, deadline):
    _check_deadline(deadline)
    previous = -sys.float_info.max

    def read_clock():
        nonlocal previous
        now = clock()
        if type(now) not in (int, float) or not previous <= now <= sys.float_info.max:
            raise ValueError("O relógio do ciclo deve fornecer leituras finitas e não decrescentes.")
        previous = now
        return now

    end = read_clock() + seconds
    if deadline is not None:
        end = min(end, deadline)
    _check_deadline(end)
    token = _TIME_LEFT.set(lambda: end - read_clock())
    try:
        yield
    finally:
        _TIME_LEFT.reset(token)


def _remaining() -> float:
    left = _TIME_LEFT.get()()
    if left <= 0:
        raise _DeadlineReached
    return left


def _run_timed(command, worktree, limit, **kwargs):
    timeout = min(_remaining(), limit)
    result = execute(command, worktree, timeout, **kwargs)
    if result.timed_out and timeout < limit:
        raise _DeadlineReached
    _remaining()
    return result


def evaluate_with_ab(evaluator: Path, worktree: Path, dev_set: Path) -> dict:
    """Run the frozen evaluator against the worktree with a minimal environment and a timeout."""
    # Use a fresh output directory outside the worktree parent to avoid preexisting suite output.
    with temporary_workdir(prefix="anaconda-rsi-ab-") as folder:
        output = Path(folder).resolve() / "ab-saida.json"
        if output.exists():
            raise ValueError("Saída do avaliador já existia antes da execução.")
        done = _run_timed([sys.executable, "-P", "-c", _EVALUATOR_CODE], worktree, EVALUATOR_TIMEOUT_S,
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


# Cycle

def _stop(budget: Budget, cycles: int, tokens: int, cost: Fraction,
            reserve_tokens: int = 0, reserve_cost: float = 0.0) -> str | None:
    if _TIME_LEFT.get()() <= 0:
        return "prazo"
    if cycles >= budget.max_cycles:
        return "max_ciclos"
    if tokens >= budget.max_tokens:
        return "max_tokens"
    if cost >= Fraction(str(budget.max_cost_usd)):
        return "max_custo_usd"
    return _reservation_limit(budget, tokens + reserve_tokens, cost + Fraction(str(reserve_cost)))


def _reservation_limit(budget: Budget, tokens: int, cost: Fraction) -> str | None:
    """Use the same inclusive limits for a preview and the next request."""
    if tokens > budget.max_tokens:
        return "max_tokens_previsto"
    if cost > Fraction(str(budget.max_cost_usd)):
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
    _remaining()
    try:
        data = ctx.evaluate(ctx.evaluator, worktree, ctx.dev_set)
    finally:  # Verify even on evaluation failure. A changed evaluator must abort the run.
        _check_evaluator(ctx.evaluator, ctx.evaluator_sha)
        _check_manifest(ctx)
    _remaining()
    return data, Metrics.from_ab(data)


def _references(data: dict) -> dict:
    return {b: a for b, a in data["agregados"]["geral"].items() if b != ARM}


def _apply_checked(worktree: Path, diff: str) -> list[str]:
    applied = apply_patch(worktree, diff)
    if applied.code != 0 or applied.timed_out:
        return ["git apply --check falhou no worktree descartável"]
    return list(applied_reasons(worktree, diff))


def _candidate(ctx: _Context, diff: str, inventory, policy,
               approve_patch: Callable[[str, str], bool], *,
               target_paths: Sequence[str] = ()) -> tuple[list[str], Metrics | None]:
    validation = validate_patch(diff, inventory, policy)
    if not validation.accepted:
        return list(validation.reasons), None
    if target_paths and any(
        path not in target_paths and not (path.startswith("tests/") and path not in inventory
                                          and implementation._new_test(path))
        for path in validation.files
    ):
        return ["patch contém arquivo fora dos alvos autorizados ou teste novo permitido"], None
    # Keep validation pure until the operator reviews the exact diff and confirms its digest.
    # Only then may the proposed changes reach a worktree or a process.
    _remaining()
    if not approve_patch(diff, validation.sha256):
        return [REVIEW_REJECTED], None
    _check_manifest(ctx)
    _remaining()
    with with_worktree(ctx.root, ctx.commit) as worktree:
        _remaining()
        if reasons := _apply_checked(worktree, diff):
            return reasons, None
        suite = _run_timed(list(ctx.command_suite), worktree, SUITE_TIMEOUT_S)
        if suite.code != 0 or suite.timed_out:
            return [SUITE_FAILED], None
    # Reapply the diff in a fresh worktree to exclude test side effects.
    _remaining()
    with with_worktree(ctx.root, ctx.commit) as worktree:
        _remaining()
        if reasons := _apply_checked(worktree, diff):
            return reasons, None
        try:
            data, metrics = _measure(ctx, worktree)
            if any(data["agregados"]["geral"].get(b) != a for b, a in ctx.references.items()):
                return [SCALE_CHANGED], None
            return [], metrics
        except OutsideWorktree:  # A candidate may exit with 97. Reject only that candidate.
            return [OUTSIDE_WORKTREE], None
        except (IntegrityViolation, SandboxError, _DeadlineReached):
            raise
        except InconsistentMetrics:
            return [METRICS_INCONSISTENT], None
        except Exception:  # Use a fixed rejection reason when a candidate breaks evaluation.
            return [EVALUATOR_FAILED], None


def _review_proposal(ctx, base, patch_id, proposal, approve_patch, data_dir, inventory, policy, journal_hash,
                     target_paths) -> CycleResult:
    try:
        _remaining()
        if proposal.withheld:
            reasons, candidate = [SensitivePatch.reason], None
        else:
            reasons, candidate = _candidate(ctx, proposal.diff, inventory, policy, approve_patch, target_paths=target_paths)
        if candidate is None:  # Early rejection can bypass the evaluator's final check.
            _check_manifest(ctx)
        _remaining()
    except _DeadlineReached:
        reasons, candidate = [TIME_EXPIRED], None
    if candidate is not None:
        accepted, reason = Guard().decide(base, candidate)
        reasons = [] if accepted else [reason]
    state = "REJEITADO" if reasons else "VALIDADO"
    outcomes = {"diff": proposal.diff, "motivos": reasons, "metricas_base": base.to_record(),
                "metricas_candidato": candidate.to_record() if candidate else None,
                "tokens": proposal.tokens, "custo_usd": proposal.cost_usd, "fonte": proposal.source,
                "origem": "rsi", "diario_anterior": journal_hash}
    fields = {"diff_sha256": _sha(proposal.diff)} if proposal.diff else {}
    if state == "VALIDADO":
        fields["files"] = implementation._diff_files(proposal.diff)
    transition_patch(data_dir, patch_id, state, outcomes=outcomes,
                     reason="; ".join(reasons)[:2000] or None, **fields)
    return CycleResult(patch_id, state, tuple(reasons), candidate)


def _verify_dev_set(root: Path, dev_set: Path, expected: str | None = None) -> str:
    root = Path(root).resolve()
    dev_set = Path(dev_set).resolve()
    if dev_set.is_relative_to(root) or root.is_relative_to(dev_set):
        raise ValueError("O conjunto selado deve ficar fora do repositório e separado dele.")
    digest = verify_seal(dev_set)
    if expected is not None and digest != expected:
        raise IntegrityViolation("O conjunto de desenvolvimento mudou desde a estimativa. Repita o pedido.")
    return digest


def _prepare(repo: Path, dev_set: Path, data_dir: Path, evaluate, command_suite, expected_manifest) -> _Context:
    root = repository_root(repo)
    dev_set = Path(dev_set).resolve()
    manifest_sha = _verify_dev_set(root, dev_set, expected_manifest)
    commit = _head(root)
    evaluator, sha = freeze_evaluator(root, commit, data_dir)
    return _Context(root, commit, dev_set, evaluator, sha, evaluate, command_suite, manifest_sha)


def execute_cycle(repo: Path, dev_set: Path, *, generate_patch: Callable[[str], Proposal], evaluate: Callable,
                   approve_patch: Callable[[str, str], bool], budget: Budget, data_dir: Path,
                   command_suite: Sequence[str] | None = None,
                   clock: Callable[[], float] = time.monotonic, reserve_tokens: int = 0,
                   reserve_cost: float = 0.0, target_paths: Sequence[str] = (),
                   expected_commit: str | None = None, expected_manifest: str | None = None,
                   deadline: float | None = None) -> Report:
    """Run budgeted cycles from HEAD and leave approved patches pending human application."""
    validate_spending(reserve_tokens, reserve_cost)
    data_dir = Path(data_dir)
    with _cycle_time(budget.timeout_s, clock, deadline), ExitStack() as stack:
        # Freeze and inspect the actual arguments, including a value separated from its option.
        command_suite = tuple(command_suite or (sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"))
        for argument in command_suite:
            prompt_privacy.check(argument)
        prompt_privacy.check(" ".join(command_suite))
        try:
            stack.enter_context(audit_lock(data_dir, remaining=_remaining))
        except _DeadlineReached:
            # Another console still owns the journal. Leave it untouched.
            return Report(None, (), "prazo", 0, 0.0, reserve_tokens, reserve_cost)
        journal_hash = record(data_dir, "inicio", {"orcamento": budget.to_record(), "limitacoes": list(LIMITATIONS)})
        cycles, tokens, cost, previous = [], 0, Fraction(0), []

        def charge(used, price):
            # Sum receipt amounts exactly, independently of a caller's decimal context.
            nonlocal tokens, cost
            tokens += used
            cost += Fraction(str(price))

        reserve = reserve_tokens
        base = None
        try:
            _remaining()
            ctx = _prepare(repo, dev_set, data_dir, evaluate, command_suite, expected_manifest)
            if expected_commit is not None and ctx.commit != expected_commit:
                raise ValueError("O commit mudou desde a estimativa. Repita o pedido.")
            _remaining()
            with with_worktree(ctx.root, ctx.commit) as worktree:
                data_base, base = _measure(ctx, worktree)
            ctx = replace(ctx, references=_references(data_base))
            journal_hash = record(data_dir, "base", {
                "commit": ctx.commit, "avaliador_sha256": ctx.evaluator_sha, "manifesto_sha256": ctx.manifest_sha,
                "referencias_sha256": _sha(json.dumps(ctx.references, sort_keys=True)),
                "metricas": base.to_record(), "suite": list(ctx.command_suite)})
            _remaining()
            inventory, policy = _inventory(ctx.root, ctx.commit), policy_for(data_dir, ctx.root)
            while (stop := _stop(budget, len(cycles), tokens, cost, reserve, reserve_cost)) is None:
                request = metrics_request(data_base, previous)
                if isinstance(generate_patch, _ImplementationGenerator):
                    # Metrics and previous rejections were absent from the preview.
                    # Reserve the prompt we will send before opening a patch attempt.
                    plan = generate_patch.prepare(request)
                    needed = plan.estimated_tokens + generate_patch.max_output
                    reserve = max(reserve, needed)
                    reserve_cost = max(reserve_cost, estimated_cost(needed, generate_patch.usd_per_mtok))
                    stop = _stop(budget, len(cycles), tokens, cost, reserve, reserve_cost)
                    if stop is not None:
                        break
                    # Translate the remaining cycle budget to the clients' monotonic clock for this call only.
                    generate = partial(generate_patch.send, plan, time.monotonic() + _remaining(), charge)
                else:
                    generate = partial(generate_patch, request)
                _check_manifest(ctx)
                _remaining()
                with patch_attempt(data_dir, commit_base=ctx.commit, request_sha256=_sha(request)) as patch_id:
                    _remaining()
                    proposal = generate()
                    if not isinstance(generate_patch, _ImplementationGenerator):
                        charge(proposal.tokens, proposal.cost_usd)
                    _check_manifest(ctx)
                    # External generators can return Proposal directly, bypassing the parser.
                    private_source = not isinstance(proposal.source, str) or prompt_privacy.sensitive(proposal.source)
                    if private_source or proposal.withheld or sensitive_diff(proposal.diff):
                        proposal = replace(proposal, diff="", withheld=True,
                                           source="omitida" if private_source else proposal.source)
                    result = _review_proposal(ctx, base, patch_id, proposal, approve_patch, data_dir,
                                              inventory, policy, journal_hash, target_paths)
                cycles.append(result)
                reserve, reserve_cost = max(reserve, proposal.tokens), max(reserve_cost, proposal.cost_usd)
                previous += [f"ciclo {len(cycles)}: {m}" for m in result.reasons[:3]]
                journal_hash = record(data_dir, "ciclo", {
                    "patch_id": result.patch_id, "estado": result.state, "motivos": list(result.reasons),
                    "diff_sha256": _sha(proposal.diff), "metricas_base": base.to_record(),
                    "metricas_candidato": result.candidate.to_record() if result.candidate else None,
                    "tokens": proposal.tokens, "custo_usd": proposal.cost_usd, "fonte": proposal.source,
                    "reserva_tokens": reserve, "reserva_custo_usd": reserve_cost})
                if result.reasons == (TIME_EXPIRED,):
                    stop = "prazo"
                    break
        except _DeadlineReached:
            stop = "prazo"
        except BaseException as exc:
            # Even IntegrityViolation can come from an external callback. Never render its message in the journal.
            error = type(exc).__name__
            try:
                record(data_dir, "abortado", {"erro": error, "ciclos": len(cycles), "tokens": tokens,
                                                 "custo_usd": float(cost)})
            except Exception as failure:
                exc.add_note(f"Falha ao registrar 'abortado' no diário RSI: {type(failure).__name__}")
            raise
        record(data_dir, "fim", {"parada": stop, "ciclos": len(cycles), "tokens": tokens, "custo_usd": float(cost)})
    return Report(base, tuple(cycles), stop, tokens, float(cost), reserve, reserve_cost)


# Patch generation and CLI

@dataclass(frozen=True)
class _ImplementationGenerator:
    """Allow a cycle to check the exact preparation without building the prompt twice."""
    prepare: Callable[[str], implementation.Preparation]
    send: Callable[[implementation.Preparation, float | None, Callable[[int, float], None] | None], Proposal]
    max_output: int
    usd_per_mtok: float
    provider: str

    def __call__(self, request: str) -> Proposal:
        return self.send(self.prepare(request), None, None)


def implementation_generator(repo: Path, scope: str, data_dir: Path, *, provider: str, model: str,
                              blue: bool = False, usd_per_mtok: float = USD_PER_MILLION_TOKENS,
                              max_output: int = MAX_OUTPUT_TOKENS, target_paths: Sequence[str] = (),
                              expected_commit: str | None = None, expected_targets: Sequence[str] | None = None,
                              effort: str | None = None, deadline: float | None = None):
    validate_estimates(max_output, usd_per_mtok)
    target_paths = tuple(target_paths)
    expected_targets = tuple(expected_targets) if expected_targets is not None else target_paths
    if effort is not None and deadline is None:
        raise ValueError("Um esforço explícito exige prazo absoluto finito.")
    _check_deadline(deadline)

    def prepare(request: str) -> implementation.Preparation:
        if deadline is not None and time.monotonic() >= deadline:
            raise ValueError("O prazo do ciclo esgotou antes do envio.")
        preparation = implementation.prepare(repo, scope, data_dir, request, target_paths=target_paths, kind=patch_kind.CHANGE)
        if expected_commit is not None and preparation.commit != expected_commit:
            raise ValueError("O commit mudou desde a estimativa. Repita o pedido.")
        if expected_targets and set(preparation.targets) != set(expected_targets):
            raise ValueError("Os alvos mudaram desde a estimativa. Repita o pedido.")
        return preparation

    def send(preparation: implementation.Preparation, cycle_deadline: float | None, charge=None) -> Proposal:
        limit = deadline
        if cycle_deadline is not None:
            limit = cycle_deadline if deadline is None else min(deadline, cycle_deadline)
        if limit is not None and time.monotonic() >= limit:
            raise ValueError("O prazo do ciclo esgotou antes do envio.")
        options = {"effort": effort, "deadline": limit} if limit is not None else {}
        try:
            reply = implementation.send(preparation.prompt, provider, model, blue, **options)
        except (ProviderError, KeyboardInterrupt) as failure:
            if charge is not None:
                used, price, _ = spending(failure, provider, usd_per_mtok)
                charge(used, price)
            raise
        tokens, cost, source = spending(reply, provider, usd_per_mtok,
                                        estimated_input=preparation.estimated_tokens, max_output=max_output)
        if charge is not None:
            # The reply has already been paid for, even if parsing or review is interrupted.
            charge(tokens, cost)
        try:
            diff = extract_response(reply.text).patch
        except SensitivePatch:
            return Proposal("", tokens, cost, source, withheld=True)
        except ValueError:
            diff = ""
        return Proposal(diff, tokens, cost, source)
    return _ImplementationGenerator(prepare, send, max_output, usd_per_mtok, provider)


def _status(args) -> int:
    path = journal_path(args.ledger_dir)
    recent = deque(maxlen=10)
    try:
        total, last_digest, _ = _chain(path, recent=recent)
    except IntegrityViolation as exc:
        return _status_error(args.format, "invalid", f"RSI journal verification failed: {safe_text(exc)}")
    except (OSError, UnicodeError):
        return _status_error(args.format, "unreadable", f"Could not read the RSI journal at {safe_text(path)}.")
    summary = [_summarize_entry(entry) for entry in recent]
    if args.format == "json":
        print(json.dumps({"status": "verified", "total": total, "last_sha256": last_digest if total else None,
                          "recent": summary}))
        return 0
    if total == 1:
        say(f"RSI journal verified: 1 entry ({safe_text(path)}).")
    else:
        say(f"RSI journal verified: {total} entries ({safe_text(path)}).")
    for entry in summary:
        print(f"  {entry['seq']:>4} {safe_text(entry['tipo']):<9} "
              f"{safe_text(entry['patch_id'])} {safe_text(entry['detalhe'])}")
    return 0


def _status_error(output_format: str, state: str, message: str) -> int:
    if output_format == "json":
        print(json.dumps({"status": state, "message": message}))
    else:
        say(message, file=sys.stderr if state == "unreadable" else sys.stdout)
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
    say("\nReview this proposed diff before allowing any execution or edits.")
    print(f"SHA-256: {sha256}")
    visible = _terminal_diff(diff)
    print(visible, end="" if visible.endswith("\n") else "\n")
    expected = f"{PATCH_APPROVAL} {sha256[:12]}"
    try:
        response = prompt_privacy.read_line(tr(f"Type {expected} to run this patch in a disposable worktree: "))
    except EOFError:
        response = ""
    return response.strip() == expected


def _budget_number(value: float, places: int = 2) -> str:
    """Keep fractional seconds and sub-cent limits visible without scientific notation."""
    shown = f"{value:.{places}f}"
    return shown if float(shown) == value else format(Decimal(str(value)), "f")


def _cycle(args) -> int:
    if args.repo is None or not args.scope or (not args.preview and (not args.authorized or args.dev_set is None)):
        if args.preview:
            say("anaconda rsi cycle --preview requires --repo and --scope. Nothing was sent.", file=sys.stderr)
            return 2
        say("anaconda rsi cycle requires --repo, --dev-set, --scope and --authorized. Nothing was sent.", file=sys.stderr)
        return 2
    model = args.model if args.model is not None else implementation_default(args.provider)
    validate_settings(args.provider, model, args.blue, None)
    if args.effort is not None:
        codex_models.validate_effort(args.provider, model, args.effort)
    budget = Budget(args.max_cycles, args.max_tokens, args.max_cost, args.deadline)
    try:
        validate_estimates(args.max_output, args.usd_per_mtok)
    except ValueError as error:
        say(str(error), file=sys.stderr)
        return 2
    manifest = None
    if args.dev_set is not None:
        manifest = _verify_dev_set(repository_root(args.repo), args.dev_set)
    scope = implementation.option_path(args.scope)
    target_paths = tuple(implementation.option_path(path) for path in args.target)
    if any(is_test_path(path) for path in target_paths):
        raise ValueError("Select production files only with --target.")
    preparation = implementation.prepare(args.repo, scope, args.ledger_dir, "estimativa",
                                         target_paths=target_paths, preview=args.preview)
    if target_paths and set(preparation.targets) != set(target_paths):
        raise ValueError("The selection differs from the requested targets. Try again.")
    estimated = preparation.estimated_tokens
    reserve = estimated + args.max_output  # Estimated input plus configured maximum output.
    try:
        reserve_cost = estimated_cost(reserve, args.usd_per_mtok)
    except OverflowError:
        raise ValueError("The estimated budget exceeds the numeric limit.") from None
    if not math.isfinite(reserve_cost):
        raise ValueError("The estimated budget must be finite.")
    if manifest is not None:
        _verify_dev_set(preparation.root, args.dev_set, manifest)
        print(f"{MANIFEST}: {manifest}")
    if args.preview:
        say("Local RSI cycle preview")
        say(f"Commit: {safe_text(preparation.commit)}")
        say(f"Model: {safe_text(model)} · {args.provider}")
        say("Selected production files:")
        for path in preparation.targets:
            if not is_test_path(path):
                print(f"  - {safe_text(path)}")
        other_files = tuple(path for path in preparation.targets if is_test_path(path))
        if other_files:
            say("Existing tests in the selection:")
            for path in other_files:
                print(f"  - {safe_text(path)}")
        if preparation.neighbors:
            say("Related signatures (read-only):")
            for path in preparation.neighbors:
                print(f"  - {safe_text(path)}")
        say("Submission policy: " + ("allowed" if preparation.policy.allow_send else "blocked") + ".")
    cycles = "1 cycle" if budget.max_cycles == 1 else f"{budget.max_cycles} cycles"
    tokens = "1 token" if budget.max_tokens == 1 else f"{budget.max_tokens} tokens"
    say(f"Budget: up to {cycles}, {tokens}, USD {_budget_number(budget.max_cost_usd)}, "
        f"deadline {_budget_number(budget.timeout_s, 0)} s.")
    if args.effort is not None:
        say(f"Requested effort: {safe_text(args.effort)}.")
        if args.effort == "persistent":
            say("Persistent can use more tokens. The budget applies between cycles. "
                  "A single response can still exceed the estimate.")
    say(f"Estimate per cycle: ~{reserve} tokens (~{estimated} input, up to {args.max_output} output), "
        f"~USD {_budget_number(reserve_cost)}. Provider: {args.provider}.")
    limit = _reservation_limit(budget, reserve, Fraction(str(reserve_cost)))
    if limit == "max_tokens_previsto":
        say("No proposal fits this budget. The first cycle would exceed --max-tokens.")
    elif limit == "max_custo_previsto":
        say("No proposal fits this budget. The first cycle would exceed --max-cost.")
    elif budget.max_cycles > 1:
        say(f"At this estimate, {budget.max_cycles} cycles would use ~{reserve * budget.max_cycles} tokens.")
    if args.preview:
        say("Preview complete. Nothing was sent or executed.")
        return 0
    say("Execution notice: " + LIMITATIONS[0] + ".")
    try:
        response = prompt_privacy.read_line(tr(f"Type {CONFIRMATION} to start: "))
    except EOFError:
        response = ""
    if response.strip() != CONFIRMATION:
        say("Cancelled. Nothing was sent.")
        return 1
    deadline = time.monotonic() + budget.timeout_s
    if not math.isfinite(deadline):
        raise ValueError("O prazo absoluto do ciclo deve ser finito.")
    generate = implementation_generator(args.repo, scope, args.ledger_dir, provider=args.provider,
                                      model=model, blue=args.blue, usd_per_mtok=args.usd_per_mtok,
                                      max_output=args.max_output,
                                      target_paths=preparation.targets if target_paths else (),
                                      expected_commit=preparation.commit, expected_targets=preparation.targets,
                                      effort=args.effort, deadline=deadline)
    report = execute_cycle(args.repo, args.dev_set, generate_patch=generate, evaluate=evaluate_with_ab,
                               approve_patch=_approve_patch_cli, budget=budget,
                               data_dir=args.ledger_dir, reserve_tokens=reserve, reserve_cost=reserve_cost,
                               target_paths=preparation.targets if target_paths else (),
                               expected_commit=preparation.commit, expected_manifest=manifest, deadline=deadline)
    if report.base is None:
        say("The RSI deadline expired before baseline evaluation finished. No proposal was requested.")
        return 0
    say(f"Stopped: {report.stop}. Baseline: {report.base.to_record()}. Tokens: {report.tokens}. "
          f"Estimated cost: USD {_budget_number(report.cost_usd)}.")
    if report.stop == "max_tokens_previsto":
        say(f"The next request was not sent. Reserving ~{report.reserve_tokens} tokens would exceed --max-tokens.")
    elif report.stop == "max_custo_previsto":
        say(f"The next request was not sent. Reserving ~USD {_budget_number(report.reserve_cost_usd)} would exceed --max-cost.")
    for c in report.cycles:
        print(f"  {safe_text(c.patch_id)} {safe_text(c.state)} {safe_text('; '.join(map(tr, c.reasons))[:200])}")
    say("Accepted patches remain validated. Review each diff before using /apply PATCH_ID.")
    return 0


def implementation_default(provider: str) -> str:
    from .review import DEFAULT_MODELS
    return DEFAULT_MODELS[provider]


def main_cli(argv: Sequence[str]) -> int:
    from .cli_help import PlainParser
    parser = PlainParser(prog="anaconda rsi", description=tr("Preview and review changes to ANACONDA under a fixed budget."))
    sub = parser.add_subparsers(dest="action", required=True)
    status = sub.add_parser("status", help=tr("verify the local journal and show recent entries"))
    status.add_argument("--ledger-dir", type=Path, default=Path(".anaconda"))
    status.add_argument("--format", choices=("text", "json"), default="text", help=tr("journal output format"))
    cycle = sub.add_parser("cycle", aliases=["ciclo"], help=tr("preview or run a budgeted cycle"))
    cycle.add_argument("--repo", type=Path)
    cycle.add_argument("--dev-set", type=Path)
    cycle.add_argument("--scope")
    cycle.add_argument("--preview", "--previa", dest="preview", action="store_true",
                       help=tr("preview locally without submitting requests or running the project"))
    cycle.add_argument("--target", "--alvo", dest="target", action="append", default=[],
                       help=tr("select a production file in scope. Repeat for more files"))
    cycle.add_argument("--ledger-dir", type=Path, default=Path(".anaconda"))
    cycle.add_argument("--max-cycles", "--max-ciclos", type=int, default=3)
    cycle.add_argument("--max-tokens", type=int, default=200_000)
    cycle.add_argument("--max-cost", "--max-custo", type=float, default=5.0)
    cycle.add_argument("--deadline", "--prazo", type=float, default=7200.0)
    cycle.add_argument("--usd-per-mtok", "--usd-por-mtok", type=float, default=USD_PER_MILLION_TOKENS)
    cycle.add_argument("--max-output", "--max-saida", type=int, default=MAX_OUTPUT_TOKENS,
                       help=tr("reserve this many output tokens per cycle"))
    cycle.add_argument("--provider", choices=("claude-code", "codex"), default="claude-code")
    cycle.add_argument("--model")
    cycle.add_argument("--effort", "--esforco", dest="effort", help=tr("reasoning level. Use persistent only with gpt-6.3-astra"))
    cycle.add_argument("--blue", action="store_true")
    cycle.add_argument("--authorized", action="store_true")
    args = parser.parse_args(list(argv))
    try:
        return _status(args) if args.action == "status" else _cycle(args)
    except OSError as exc:
        from .launcher import io_error
        return io_error(exc)
    except (ValueError, RuntimeError, LedgerError) as exc:
        say(f"Error: {safe_text(tr(str(exc)))}", file=sys.stderr)
        return 1
