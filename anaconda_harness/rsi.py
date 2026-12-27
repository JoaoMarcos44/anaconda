"""Run an RSI cycle with aggregate metrics, a frozen evaluator and a sealed journal. Accepted patches
remain VALIDADO until a person applies them."""
from __future__ import annotations

from collections import deque
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager, redirect_stdout
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from fractions import Fraction
from functools import partial
import hashlib
import io
import json
import math
from pathlib import Path
import sys
import time
from typing import Callable, Sequence

from review_ledger.models import LedgerError

from . import codex_models, implementation, patch_kind, prompt_privacy, rsi_cases, rsi_cli, rsi_dataset
from .engineering_context import is_test_path
from .display import safe_text
from .i18n import say, tr
from .contained_files import regular_file
from .ledger import patch_attempt, transition_patch
from .locking import audit_lock
from .patch_prompt import SensitivePatch, extract_response, sensitive_diff
from .patching import Validation, applied_reasons, validate_patch
from .policy import policy_for
from .processes import temporary_workdir
from .provenance import billing_metrics, measured_usage
from .review import ProviderError, validate_settings
from .rsi_budget import Budget, Proposal, estimated_cost, spending, validate_estimates, validate_spending
from .rsi_dataset import MANIFEST, IntegrityViolation, dataset_files as _dataset_files, publish_manifest, verify_seal
from .rsi_history import RunIndex, RunSummary
from .rsi_local import LocalDiff, read_candidate, require_commit
from .rsi_metrics import ARM, CaseOutcomes, InconsistentMetrics, Metrics, case_transitions, check_breakdown
from .rsi_reasons import (CASE_COUNT_CHANGED, COMPLETE_CASE_LOST, EVALUATOR_FAILED, FEWER_COMPLETE,
                          GREEN_UNPROVEN, LOWER_RECALL, METRICS_INCONSISTENT, MORE_FAILURES, NEW_CASE_FAILURE,
                          NEW_TEST_REQUIRED, NO_IMPROVEMENT, OUTSIDE_WORKTREE, RED_UNPROVEN, REJECTION_CODES,
                          REVIEW_REJECTED, SCALE_CHANGED, SUITE_FAILED, TEST_CASES_CHANGED, TIME_EXPIRED)
from .sandbox_git import (DeadlineReached as _DeadlineReached, SandboxError, _git, apply_patch,
                          execute_reviewed as execute, git_time_budget, with_worktree)
from .snapshot import repository_root, tree_paths


EVALUATOR = "benchmarks/ab_contexto.py"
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


class OutsideWorktree(IntegrityViolation):
    """Evaluator exit code 97. A candidate returning this code rejects only that candidate."""


@dataclass(frozen=True)
class Guard:
    """Require strict lexicographic improvement without losing complete cases or essential recall. Reasons
    are fixed because they enter the next request."""

    def decide(self, base: Metrics, candidate: Metrics) -> tuple[bool, str]:
        if candidate.cases != base.cases:
            return False, CASE_COUNT_CHANGED
        if candidate.failures > base.failures:
            return False, MORE_FAILURES
        b, c = base.key(), candidate.key()
        if c[0] < b[0]:
            return False, FEWER_COMPLETE
        if c[1] < b[1]:
            return False, LOWER_RECALL
        if c > b:
            return True, "melhora lexicográfica estrita (completos, recall essencial, precisão, -bytes)"
        return False, NO_IMPROVEMENT


@dataclass(frozen=True)
class CycleResult:
    patch_id: str
    state: str
    reasons: tuple[str, ...]
    candidate: Metrics | None
    case_changes: dict[str, int] | None = field(default=None, hash=False)

    @property
    def reason_code(self) -> str | None:
        """Report a stable decision without copying diagnostics from a candidate."""
        if not self.reasons:
            return None
        return REJECTION_CODES.get(self.reasons[0], "guard_rejected" if self.candidate is not None else "invalid_patch")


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

def seal_dataset(folder: Path) -> Path:
    folder = Path(folder)
    return publish_manifest(folder, _dataset_files(folder))


# Public names used in earlier editions of the RSI runbook.
selar_conjunto = seal_dataset
IntegridadeViolada = IntegrityViolation
REGUA_ALTERADA = SCALE_CHANGED


# Sealed journal

def journal_path(data_dir: Path) -> Path:
    return Path(data_dir) / "rsi" / "diario.jsonl"


@contextmanager
def journal_stream(path: Path, *, create: bool = False):
    from . import encrypted_profile
    profile = path.parent.parent
    if encrypted_profile.protected(profile):
        from .encrypted_journal import opened
        with opened(profile, create=create) as journal:
            yield journal
        return
    encrypted_profile.require_plain_journal(profile)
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


def _chain(path: Path, *, visit: Callable[[dict], None] | None = None, stream=None) -> tuple[int, str, str]:
    """Return the length, last digest and separator needed before the next entry."""
    previous, total, line = GENESIS, 0, ""
    for seq, line in enumerate(stream if stream is not None else _journal_lines(path)):
        try:
            entry = json.loads(line)
            valid = (type(entry["seq"]) is int and entry["seq"] == seq and entry["anterior"] == previous
                      and isinstance(entry["tipo"], str) and isinstance(entry["dados"], dict)
                      and entry["hash"] == _entry_hash(entry))
        except (ValueError, KeyError, TypeError, RecursionError):
            valid = False
        if not valid:
            raise IntegrityViolation(f"Diário RSI adulterado na entrada {seq}.")
        previous, total = entry["hash"], seq + 1
        if visit is not None:
            visit(entry)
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
        from .encrypted_journal import Journal
        line = json.dumps(entry, ensure_ascii=True) + "\n"
        if isinstance(stream, Journal):
            stream.append(seq, line, separator)
        else:
            stream.seek(0, 2)
            stream.write(separator + line)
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
        with git_time_budget(_remaining):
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


def metrics_request(data: dict, previous: Sequence[str] = (), *, preserve_complete: bool = False,
                    require_red_green: bool = False, no_new_failures: bool = False) -> str:
    """Build a request using only overall and per-language aggregates."""
    aggregates = data["agregados"]
    lines = ["Melhore a seleção de contexto do ANACONDA (braço anaconda do medidor A/B).",
              "Critério de aceite, nesta ordem: mais casos completos, maior recall essencial, maior precisão, "
              "menos bytes; qualquer piora em completos ou recall essencial é rejeitada."]
    if preserve_complete:
        lines.append("Todo caso completo na base precisa continuar completo.")
    if no_new_failures:
        lines.append("Nenhum caso sem falha na base pode passar a falhar, mesmo que outro se recupere.")
    if require_red_green:
        lines.append("RED/GREEN: crie um arquivo pytest em tests/. O teste precisa ser coletado e falhar "
                     "na base e passar no candidato com os mesmos casos e parâmetros.")
    else:
        lines.append("Inclua um teste novo em tests/ que falhe sem a mudança.")
    lines += ["", "Métricas agregadas atuais:", _aggregate_line("geral", aggregates["geral"][ARM])]
    lines += [_aggregate_line(f"linguagem {lang}", arms[ARM])
               for lang, arms in sorted(aggregates.get("por_linguagem", {}).items()) if ARM in arms]
    if previous:
        lines += ["", "Ciclos anteriores (motivos de rejeição):", *(f"- {m}" for m in previous)]
    return "\n".join(lines)


# Cycle

def _stop(budget: Budget | None, cycles: int, tokens: int, cost: Fraction,
            reserve_tokens: int = 0, reserve_cost: float = 0.0) -> str | None:
    if _TIME_LEFT.get()() <= 0:
        return "prazo"
    if budget is None:  # A confirmed local diff has exactly one attempt and no provider budget.
        return "max_ciclos" if cycles else None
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
    reference_sha: str = ""
    base_cases: CaseOutcomes = field(default_factory=dict, repr=False)
    preserve_complete: bool = False
    require_red_green: bool = False
    no_new_failures: bool = False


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


def _reference_digest(data: dict) -> str:
    """Match the same cases and reference scores regardless of evaluation order. Keep identifiers out of the log."""
    def fixed(arms):
        return {name: values for name, values in arms.items() if name != ARM}

    cases = sorted(_sha(json.dumps([case.get("id"), case.get("linguagem"), case.get("defeito"),
                                    fixed(case["bracos"])], sort_keys=True)) for case in data["casos"])
    totals = data["agregados"]
    languages = {lang: fixed(arms) for lang, arms in totals.get("por_linguagem", {}).items()}
    return _sha(json.dumps([data.get("orcamento_bytes"), fixed(totals["geral"]), languages, cases], sort_keys=True))


def _apply_checked(worktree: Path, diff: str) -> list[str]:
    applied = apply_patch(worktree, diff)
    if applied.code != 0 or applied.timed_out:
        return ["git apply --check falhou no worktree descartável"]
    return list(applied_reasons(worktree, diff))


def _pytest_command(*targets):
    return (sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *targets)


def _test_patch(ctx, diff, command, **proof):
    _remaining()
    with with_worktree(ctx.root, ctx.commit) as worktree:
        _remaining()
        if reasons := _apply_checked(worktree, diff):
            return reasons, None
        return [], _run_timed(list(command), worktree, SUITE_TIMEOUT_S, **proof)


def _test_receipts(result, code, files):
    return (not result.timed_out and result.code == code and len(result.cases) == len(files)
            and all(type(case) is bytes and len(case) == 32 for case in result.cases))


def _test_candidate(ctx, diff, new_tests):
    """Run the same selection on both copies, then any distinct suite on a clean candidate."""
    if ctx.require_red_green:
        if not new_tests:
            return [NEW_TEST_REQUIRED]
        proof = {"must_pass": new_tests, "case_files": new_tests}
        targeted = _pytest_command(*new_tests)
        reasons, red = _test_patch(ctx, implementation._blocks_of(diff, new_tests), targeted,
                                   require_red=True, **proof)
        if reasons:
            return reasons
        if not _test_receipts(red, 1, new_tests):
            return [RED_UNPROVEN]

        _check_manifest(ctx)
        # Directory discovery may omit a new file or fail on an unrelated regression.
        reasons, green = _test_patch(ctx, diff, targeted, **proof)
        if reasons:
            return reasons
        if not _test_receipts(green, 0, new_tests):
            return [GREEN_UNPROVEN]
        if green.cases != red.cases:
            return [TEST_CASES_CHANGED]
        if targeted == ctx.command_suite:
            return []
        _check_manifest(ctx)

    reasons, suite = _test_patch(ctx, diff, ctx.command_suite)
    if reasons:
        return reasons
    return [SUITE_FAILED] if suite.code != 0 or suite.timed_out else []


def _validate_candidate(diff: str, inventory, policy, target_paths) -> tuple[Validation, tuple[str, ...]]:
    """Apply identical path and patch checks before local review and before any candidate runs."""
    validation = validate_patch(diff, inventory, policy)
    if not validation.accepted:
        return validation, ()
    new_tests = tuple(path for path in validation.files if path.startswith("tests/")
                      and path not in inventory and implementation._new_test(path))
    if target_paths and any(path not in target_paths and path not in new_tests for path in validation.files):
        reason = "patch contém arquivo fora dos alvos autorizados ou teste novo permitido"
        validation = replace(validation, accepted=False, reasons=(reason,))
    return validation, new_tests


def _candidate(ctx: _Context, diff: str, inventory, policy,
               approve_patch: Callable[[str, str], bool], *,
               target_paths: Sequence[str] = ()) -> tuple[list[str], tuple[Metrics, dict[str, int]] | None]:
    validation, new_tests = _validate_candidate(diff, inventory, policy, target_paths)
    if not validation.accepted:
        return list(validation.reasons), None
    # Keep validation pure until the operator reviews the exact diff and confirms its digest.
    # Only then may the proposed changes reach a worktree or a process.
    _remaining()
    approved = approve_patch(diff, validation.sha256)
    if type(approved) is not bool:
        raise ValueError("approve_patch deve retornar True ou False.")
    if not approved:
        return [REVIEW_REJECTED], None
    _check_manifest(ctx)
    if reasons := _test_candidate(ctx, diff, new_tests):
        return reasons, None
    # Reapply the diff in a fresh worktree to exclude test side effects.
    _remaining()
    with with_worktree(ctx.root, ctx.commit) as worktree:
        _remaining()
        if reasons := _apply_checked(worktree, diff):
            return reasons, None
        try:
            data, metrics = _measure(ctx, worktree)
            if _reference_digest(data) != ctx.reference_sha:
                return [SCALE_CHANGED], None
            changes = case_transitions(ctx.base_cases, check_breakdown(data))
            return [], (metrics, changes)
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
            reasons, measured = [SensitivePatch.reason], None
        else:
            reasons, measured = _candidate(ctx, proposal.diff, inventory, policy, approve_patch, target_paths=target_paths)
        if measured is None:  # Early rejection can bypass the evaluator's final check.
            _check_manifest(ctx)
        _remaining()
    except _DeadlineReached:
        reasons, measured = [TIME_EXPIRED], None
    candidate = changes = None
    if measured is not None:
        candidate, changes = measured
        accepted, reason = Guard().decide(base, candidate)
        if accepted and ctx.preserve_complete and changes["lost"]:
            accepted, reason = False, COMPLETE_CASE_LOST
        if accepted and ctx.no_new_failures and changes["new_failures"]:
            accepted, reason = False, NEW_CASE_FAILURE
        reasons = [] if accepted else [reason]
    state = "REJEITADO" if reasons else "VALIDADO"
    outcomes = {"diff": proposal.diff, "motivos": reasons, "metricas_base": base.to_record(),
                "metricas_candidato": candidate.to_record() if candidate else None,
                "tokens": proposal.tokens, "custo_usd": proposal.cost_usd, "fonte": proposal.source,
                "origem": "rsi", "diario_anterior": journal_hash}
    if changes is not None:
        outcomes["mudancas_casos"] = changes
    if ctx.require_red_green:
        outcomes["exigir_red_green"] = True
    if ctx.no_new_failures:
        outcomes["sem_novas_falhas"] = True
    fields = {"diff_sha256": _sha(proposal.diff)} if proposal.diff else {}
    if state == "VALIDADO":
        fields["files"] = implementation._diff_files(proposal.diff)
    transition_patch(data_dir, patch_id, state, outcomes=outcomes,
                     reason="; ".join(reasons)[:2000] or None, **fields)
    return CycleResult(patch_id, state, tuple(reasons), candidate, changes)


def _check_separation(root: Path, dev_set: Path) -> None:
    root = Path(root).resolve()
    dev_set = Path(dev_set).resolve()
    if dev_set.is_relative_to(root) or root.is_relative_to(dev_set):
        raise ValueError("O conjunto selado deve ficar fora do repositório e separado dele.")


def _verify_dev_set(root: Path, dev_set: Path, expected: str | None = None) -> str:
    rsi_dataset.validate_dataset_root(dev_set)
    _check_separation(root, dev_set)
    digest = verify_seal(dev_set)
    if expected is not None and digest != expected:
        raise IntegrityViolation("O conjunto de desenvolvimento mudou desde a estimativa. Repita o pedido.")
    return digest


def _prepare(repo: Path, dev_set: Path, data_dir: Path, evaluate, command_suite, expected_manifest,
             expected_commit=None) -> _Context:
    root = repository_root(repo)
    manifest_sha = _verify_dev_set(root, dev_set, expected_manifest)
    dev_set = Path(dev_set).resolve()
    commit = _head(root)
    if expected_commit is not None and commit != expected_commit:
        raise IntegrityViolation("O commit mudou desde a estimativa. Repita o pedido.")
    _remaining()
    evaluator, sha = freeze_evaluator(root, commit, data_dir)
    return _Context(root, commit, dev_set, evaluator, sha, evaluate, command_suite, manifest_sha)


def _measure_base(ctx: _Context) -> tuple[_Context, dict, Metrics]:
    _remaining()
    with with_worktree(ctx.root, ctx.commit) as worktree:
        data, metrics = _measure(ctx, worktree)
    cases = check_breakdown(data)
    return replace(ctx, reference_sha=_reference_digest(data), base_cases=cases), data, metrics


def execute_cycle(repo: Path, dev_set: Path, *, generate_patch: Callable[[str], Proposal] | LocalDiff, evaluate: Callable,
                   approve_patch: Callable[[str, str], bool], budget: Budget | None, data_dir: Path,
                   command_suite: Sequence[str] | None = None,
                   clock: Callable[[], float] = time.monotonic, reserve_tokens: int = 0,
                   reserve_cost: float = 0.0, target_paths: Sequence[str] = (),
                   expected_commit: str | None = None, expected_manifest: str | None = None,
                   deadline: float | None = None, preserve_complete: bool = False,
                   require_red_green: bool = False, no_new_failures: bool = False) -> Report:
    """Run budgeted cycles from HEAD and leave approved patches pending human application."""
    validate_spending(reserve_tokens, reserve_cost)
    if type(preserve_complete) is not bool:
        raise ValueError("preserve_complete deve ser True ou False.")
    if type(require_red_green) is not bool:
        raise ValueError("require_red_green deve ser True ou False.")
    if type(no_new_failures) is not bool:
        raise ValueError("no_new_failures deve ser True ou False.")
    local = generate_patch if isinstance(generate_patch, LocalDiff) else None
    if (budget is None) != (local is not None):
        raise ValueError("Only a local diff runs without a provider budget.")
    if local:
        limits = {"max_ciclos": 1, "prazo_s": local.timeout_s}
        origin = {"fonte": "local_diff", "diff_sha256": _sha(local.diff)}
    else:
        limits, origin = budget.to_record(), {}
    data_dir = Path(data_dir)
    with _cycle_time(limits["prazo_s"], clock, deadline), ExitStack() as stack:
        # Freeze and inspect the actual arguments, including a value separated from its option.
        command_suite = tuple(command_suite or _pytest_command("tests"))
        for argument in command_suite:
            prompt_privacy.check(argument)
        prompt_privacy.check(" ".join(command_suite))
        try:
            stack.enter_context(audit_lock(data_dir, remaining=_remaining))
        except _DeadlineReached:
            # Another console still owns the journal. Leave it untouched.
            return Report(None, (), "prazo", 0, 0.0, reserve_tokens, reserve_cost)
        limitations = (_ISOLATION, *LIMITATIONS[2:]) if local else LIMITATIONS
        start_hash = record(data_dir, "inicio", {"orcamento": limits, **origin, "limitacoes": list(limitations),
                                                 "preservar_completos": preserve_complete,
                                                 **({"sem_novas_falhas": True} if no_new_failures else {}),
                                                 "exigir_red_green": require_red_green})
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
            ctx = _prepare(repo, dev_set, data_dir, evaluate, command_suite, expected_manifest, expected_commit)
            if local and policy_for(data_dir, ctx.root) != local.policy:
                raise IntegrityViolation("The scope policy changed after review. Try again.")
            ctx, data_base, base = _measure_base(ctx)
            ctx = replace(ctx, preserve_complete=preserve_complete, require_red_green=require_red_green,
                          no_new_failures=no_new_failures)
            journal_hash = record(data_dir, "base", {
                "commit": ctx.commit, "avaliador_sha256": ctx.evaluator_sha, "manifesto_sha256": ctx.manifest_sha,
                "referencias_sha256": ctx.reference_sha,
                "metricas": base.to_record(), "suite": list(ctx.command_suite)})
            _remaining()
            inventory, policy = _inventory(ctx.root, ctx.commit), policy_for(data_dir, ctx.root)
            while (stop := _stop(budget, len(cycles), tokens, cost, reserve, reserve_cost)) is None:
                request = ("local_diff:" + origin["diff_sha256"] if local else
                           metrics_request(data_base, previous, preserve_complete=preserve_complete,
                                           require_red_green=require_red_green, no_new_failures=no_new_failures))
                if local:
                    attempt_execution = {"provider_calls": 0}
                    generate = partial(Proposal, local.diff, source="local_diff")
                elif isinstance(generate_patch, _ImplementationGenerator):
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
                    attempt_execution = {}
                    generate = partial(generate_patch.send, plan, time.monotonic() + _remaining(), charge, attempt_execution)
                else:
                    attempt_execution = None
                    generate = partial(generate_patch, request)
                _check_manifest(ctx)
                _remaining()
                with patch_attempt(data_dir, commit_base=ctx.commit, request_sha256=_sha(request),
                                   diff_sha256=origin.get("diff_sha256"),
                                   execution=attempt_execution, rsi_start_sha256=start_hash) as patch_id:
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
                calls = (attempt_execution or {}).get("provider_calls")
                journal_hash = record(data_dir, "ciclo", {
                    "patch_id": result.patch_id, "estado": result.state, "motivos": list(result.reasons),
                    "diff_sha256": _sha(proposal.diff), "metricas_base": base.to_record(),
                    "metricas_candidato": result.candidate.to_record() if result.candidate else None,
                    **({"mudancas_casos": result.case_changes} if result.case_changes is not None else {}),
                    **({"chamadas_provedor": calls} if calls is not None else {}),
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
    send: Callable[[implementation.Preparation, float | None, Callable[[int, float], None] | None, dict | None], Proposal]
    max_output: int
    usd_per_mtok: float
    provider: str

    def __call__(self, request: str) -> Proposal:
        return self.send(self.prepare(request), None, None, None)


def _remember_usage(execution: dict | None, result) -> None:
    """Keep the receipt if the attempt ends before a patch decision is recorded."""
    if execution is None:
        return
    metadata = getattr(result, "execution", None)
    execution.update(billing_metrics(metadata))
    usage = measured_usage(getattr(result, "usage", None))
    if usage is None and isinstance(metadata, dict):
        usage = measured_usage(metadata.get("usage"))
    execution["usage"] = usage


def _request_timed_out_at(failure, cycle_deadline: float | None) -> bool:
    if cycle_deadline is None or not isinstance(failure, ProviderError) or failure.kind != "timeout":
        return False
    # Older clients may report only a call count. A check or a shorter client timer is not the cycle timer.
    return (getattr(failure, "timeout_stage", "request") == "request"
            and getattr(failure, "timeout_deadline", cycle_deadline) == cycle_deadline
            and (not isinstance(failure.execution, dict) or failure.execution.get("provider_calls") != 0))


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

    def send(preparation: implementation.Preparation, cycle_deadline: float | None, charge=None, execution=None) -> Proposal:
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
            _remember_usage(execution, failure)
            if _request_timed_out_at(failure, cycle_deadline):
                _remaining()
            raise
        tokens, cost, source = spending(reply, provider, usd_per_mtok,
                                        estimated_input=preparation.estimated_tokens, max_output=max_output)
        if charge is not None:
            # The reply has already been paid for, even if parsing or review is interrupted.
            charge(tokens, cost)
        _remember_usage(execution, reply)
        try:
            diff = extract_response(reply.text).patch
        except SensitivePatch:
            return Proposal("", tokens, cost, source, withheld=True)
        except ValueError:
            diff = ""
        return Proposal(diff, tokens, cost, source)
    return _ImplementationGenerator(prepare, send, max_output, usd_per_mtok, provider)


class CaseMismatch(InconsistentMetrics):
    """The evaluator measured a different set of cases or languages."""

    def __str__(self):
        return "The measured cases or languages do not match the checked dataset."


def _evaluator_for(checked: rsi_cases.CheckedCases | None):
    if checked is None:
        return evaluate_with_ab

    def evaluate(evaluator, worktree, dev_set):
        data = evaluate_with_ab(evaluator, worktree, dev_set)
        if not checked.matches(data):
            raise CaseMismatch
        return data

    return evaluate


def _baseline(args) -> int:
    """Measure the confirmed revision with temporary storage and no operator profile."""
    duration = args.deadline if args.deadline is not None else EVALUATOR_TIMEOUT_S
    if not math.isfinite(duration) or duration <= 0:
        return rsi_cli.invalid_options(args, "The baseline deadline must be positive and finite.")
    try:
        repo = repository_root(args.repo)
        args.dev_set = args.dev_set.absolute()
        digest = _verify_dev_set(repo, args.dev_set, args.manifest_sha256)
        commit = _head(repo)
    except (ValueError, OSError, RuntimeError):
        return _status_error(args.format, "invalid", "Check the Git repository, the separate dataset and its manifest.")
    require_commit(commit, args.expected_commit)
    checked = rsi_cases.inspect_cases(args.dev_set) if args.check_cases or args.show_cases else None
    if not _confirm_baseline(commit, digest, duration):
        return _status_error(args.format, "cancelled", "Baseline cancelled. No project code ran.")
    try:
        with _cycle_time(duration, time.monotonic, None), temporary_workdir(prefix="anaconda-rsi-base-") as folder:
            _remaining()
            ctx = _prepare(repo, args.dev_set, Path(folder), _evaluator_for(checked), (), digest, commit)
            ctx, data, metrics = _measure_base(ctx)
            if args.show_cases:
                details = checked.details(data, args.show_cases)
            _remaining()
    except _DeadlineReached:
        return _status_error(args.format, "deadline", "The baseline deadline expired.")
    except OutsideWorktree:
        return _status_error(args.format, "failed", "The evaluator could not load the confirmed worktree.")
    except IntegrityViolation:
        return _status_error(args.format, "invalid", "The commit, dataset or frozen evaluator changed. Check them and retry.")
    except SandboxError:
        return _status_error(args.format, "failed", "Could not confirm the local execution environment.")
    except CaseMismatch as exc:
        return _status_error(args.format, "failed", str(exc), reason="case_mismatch")
    except InconsistentMetrics:
        return _status_error(args.format, "failed", "The baseline metrics disagree with the individual cases.",
                             reason="inconsistent_metrics")
    except Exception:
        # The evaluator has access to the answer key. Never repeat its error or raw output.
        return _status_error(args.format, "failed", "Baseline evaluation failed. Check the evaluator and the A/B cases.")
    report = {
        "status": "measured", "schema_version": 1, "source": "local_baseline", "commit": ctx.commit,
        "manifest_sha256": ctx.manifest_sha, "evaluator_sha256": ctx.evaluator_sha,
        "reference_sha256": ctx.reference_sha, "metrics": metrics.to_record(),
    }
    if args.show_cases:
        report["case_details"] = details
    rsi_cli.show_baseline(report, args.format)
    return 0


def _confirm_baseline(commit: str, digest: str, duration: float) -> bool:
    expected = f"MEDIR {commit[:12]}"
    rsi_cli.baseline_notice(commit, digest, duration, _ISOLATION)
    say(f"Type {expected} to measure this baseline: ", end="", flush=True, file=sys.stderr)
    try:
        return prompt_privacy.read_line("") == expected
    except EOFError:
        return False


def _dataset_command(args) -> int:
    if args.repo is not None:
        _check_separation(repository_root(args.repo), args.dev_set)
    if args.action == "init":
        from .rsi_example import create_example
        create_example(args.dev_set)
        if args.format == "json":
            print(json.dumps({"status": "created", "sealed": False}))
        else:
            say("Example created. Edit the files, then run check-cases before sealing the dataset.")
        return 0
    if args.action == "check-cases":
        rsi_cli.show_cases(rsi_cases.check_cases(args.dev_set), args.format)
        return 0
    seal = args.action == "seal"
    if seal:
        digest = rsi_dataset.prepare_dataset(args.dev_set, replace=args.replace)
    elif args.changes:
        data = rsi_dataset.inspect_dataset(args.dev_set)
        changed = any(data[key] for key in ("added", "removed", "modified"))
        if args.format == "json":
            print(json.dumps({"status": "changed" if changed else "verified", **data}))
        else:
            rsi_cli.show_changes(data, changed)
        return int(changed)
    else:
        rsi_dataset.validate_dataset_root(args.dev_set)
        digest = verify_seal(args.dev_set)
    if args.format == "json":
        print(json.dumps({"status": "sealed" if seal else "verified", "manifest_sha256": digest}))
    else:
        say("Development dataset sealed." if seal else "Development dataset verified.")
        print(f"{MANIFEST}: {digest}")
    return 0


def _status(args) -> int:
    from .encrypted_profile import protected
    from .ledger_store import _store
    from .privacy import display_path
    path = journal_path(args.ledger_dir)
    location = _store(args.ledger_dir).path if protected(args.ledger_dir) else path
    shown = safe_text(display_path(str(location)))
    recent = deque(maxlen=args.limit)
    selected = None
    if args.runs:
        selected = RunIndex(args.limit, before=args.before)
    elif args.run is not None:
        selected = RunSummary(None if args.run == "latest" else args.run, args.limit, inspect_attempts=args.attempts)
    elif args.compare is not None:
        from .rsi_compare import Comparison
        selected = Comparison(*args.compare)
    matched = False

    def collect(entry):
        nonlocal matched
        if args.checkpoint and entry["seq"] == args.checkpoint[0]:
            matched = entry["hash"] == args.checkpoint[1]
        if selected is not None:
            selected.add(entry)
        else:
            recent.append(_summarize_entry(entry))

    try:
        total, last_digest, _ = _chain(path, visit=collect)
    except IntegrityViolation as exc:
        return _status_error(args.format, "invalid", f"RSI journal verification failed: {safe_text(exc)}")
    except (OSError, UnicodeError):
        return _status_error(args.format, "unreadable", f"Could not read the RSI journal at {shown}.")
    if args.checkpoint and not matched:
        return _status_error(args.format, "checkpoint_mismatch", "The saved journal entry is missing or has changed.")
    summary = selected.result() if selected is not None else None
    if selected is not None and summary is None:
        return _status_error(args.format, "not_found", "No RSI run starts at the requested entry.")
    if args.attempts:
        from .ledger_patches import patches_for_commit
        try:
            records = patches_for_commit(args.ledger_dir, summary["commit"]) if summary["commit"] else ()
            summary["attempts"] = selected.attempts(records)
        except (LedgerError, OSError, ValueError):
            return _status_error(args.format, "invalid", "Could not verify the patch history for this RSI run.")
    if args.compare is not None and "reason" in summary:
        reason = summary["reason"]
        state = "not_found" if reason == "not_found" else "incomparable"
        return _status_error(args.format, state, rsi_cli.COMPARISON_ERRORS[reason], reason=reason)
    if args.format == "json":
        result = {"status": "verified", "total": total, "last_sha256": last_digest if total else None}
        if args.runs:
            result.update(summary)
        elif args.compare is not None:
            result["comparison"] = summary
        elif summary is not None:
            result["run"] = summary
        else:
            result["recent"] = list(recent)
        if matched:
            result["checkpoint"] = {"seq": args.checkpoint[0], "sha256": args.checkpoint[1]}
        print(json.dumps(result, allow_nan=False))
        return 0
    if total == 1:
        say(f"RSI journal verified: 1 entry ({shown}).")
    else:
        say(f"RSI journal verified: {total} entries ({shown}).")
    if matched:
        say(f"Saved checkpoint verified at entry {args.checkpoint[0]}.")
    if total:
        print(f"  --checkpoint {total - 1}:{last_digest}")
    if args.runs:
        rsi_cli.show_runs(summary)
    elif args.compare is not None:
        rsi_cli.show_comparison(summary)
    elif summary is not None:
        rsi_cli.show_run(summary)
    for entry in recent:
        print(f"  {entry['seq']:>4} {safe_text(entry['tipo']):<9} "
              f"{safe_text(entry['patch_id'])} {safe_text(entry['detalhe'])}")
    return 0


def _status_error(output_format: str, state: str, message: str, *, reason: str | None = None) -> int:
    if output_format == "json":
        result = {"status": state, "message": tr(message)}
        if reason is not None:
            result["reason"] = reason
        print(json.dumps(result))
    else:
        say(message, file=sys.stderr if state == "unreadable" else sys.stdout)
    return 1


def _summarize_entry(entry: dict) -> dict:
    data = entry["dados"]
    patch_id = data.get("patch_id")
    detail = data.get("estado") or data.get("parada") or data.get("erro")
    return {
        "seq": entry["seq"],
        "tipo": entry["tipo"],
        "patch_id": patch_id if isinstance(patch_id, str) else "",
        "detalhe": detail if isinstance(detail, str) else "",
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


def _evaluate_diff(args) -> int:
    from .profile_cli import unlocked
    if not math.isfinite(args.deadline) or args.deadline <= 0:
        return rsi_cli.invalid_options(args, "The evaluation deadline must be positive and finite.")
    try:
        root = repository_root(args.repo)
        manifest = _verify_dev_set(root, args.dev_set, args.manifest_sha256)
    except (ValueError, OSError, RuntimeError):
        return _status_error(args.format, "invalid", "Check the Git repository, the separate dataset and its manifest.")
    if args.expected_commit:
        require_commit(_head(root), args.expected_commit)
    checked = rsi_cases.inspect_cases(args.dev_set) if args.check_cases else None
    with unlocked(args.ledger_dir):
        local = read_candidate(args, root)
        validation, tests = _validate_candidate(local.diff, _inventory(root, local.commit), local.policy, local.targets)
        if not validation.accepted:
            # Patch diagnostics may quote added lines. Never echo an unreviewed file.
            return _status_error(args.format, "invalid", "Check the Git diff format, selected files and scope policy.")
        if not local.permits_tests(args.repo, tests):
            return _status_error(args.format, "invalid", "To include new tests outside this folder, use the Git root with --repo.")
        if not set(local.targets).intersection(validation.files):
            return _status_error(args.format, "invalid", "The diff must change a selected production file.")
        if args.require_red_green and not tests:
            return _status_error(args.format, "invalid", NEW_TEST_REQUIRED)
        if args.diff_sha256 and args.diff_sha256 != validation.sha256:
            return _status_error(args.format, "invalid", "The diff does not match --diff-sha256.")
        _verify_dev_set(root, args.dev_set, manifest)
        plan = rsi_cli.local_plan(args, local, validation.sha256, manifest, tests)
        if args.preview:
            if args.format == "json":
                print(json.dumps({"status": "preview", **plan}, allow_nan=False))
            else:
                rsi_cli.show_local_plan(plan, preview=True)
            return 0
        with redirect_stdout(sys.stderr if args.format == "json" else sys.stdout):
            rsi_cli.show_local_plan(plan, preview=False)
            say("Approval runs the baseline, tests and candidate in disposable worktrees.")
            say(_ISOLATION)
            approved = _approve_patch_cli(local.diff, validation.sha256)
        if approved is not True:
            return _status_error(args.format, "cancelled", "Evaluation cancelled. No project code ran.")

        def confirmed(diff, digest):
            return (diff == local.diff and digest == validation.sha256
                    and policy_for(args.ledger_dir, root) == local.policy and _head(root) == local.commit)

        if not confirmed(local.diff, validation.sha256):
            return _status_error(args.format, "invalid", "The commit or scope policy changed after review. Try again.")
        _verify_dev_set(root, args.dev_set, manifest)
        try:
            report = execute_cycle(root, args.dev_set, generate_patch=local, evaluate=_evaluator_for(checked),
                                   approve_patch=confirmed, budget=None, data_dir=args.ledger_dir,
                                   target_paths=local.targets, expected_commit=local.commit, expected_manifest=manifest,
                                   preserve_complete=args.preserve_complete, require_red_green=args.require_red_green,
                                   no_new_failures=args.no_new_failures)
        except CaseMismatch as exc:
            return _status_error(args.format, "failed", str(exc), reason="case_mismatch")
        except Exception:
            # An evaluator exception can contain private case data. Keep its text out of the CLI.
            return _status_error(args.format, "failed", "Local evaluation failed. Check the journal and the A/B cases.")
        return rsi_cli.show_local_result(plan, report, args.format)


def _cycle(args) -> int:
    if args.format == "json" and not args.preview:
        return rsi_cli.invalid_options(args, "Use --format json only with --preview.")
    if args.manifest_sha256 and args.dev_set is None:
        return rsi_cli.invalid_options(args, "--manifest-sha256 requires --dev-set.")
    if args.check_cases and args.dev_set is None:
        return rsi_cli.invalid_options(args, "--check-cases requires --dev-set.")
    if args.repo is None or not args.scope or (not args.preview and (not args.authorized or args.dev_set is None)):
        if args.preview:
            return rsi_cli.invalid_options(args, "anaconda rsi cycle --preview requires --repo and --scope. Nothing was sent.")
        return rsi_cli.invalid_options(args, "anaconda rsi cycle requires --repo, --dev-set, --scope and --authorized. Nothing was sent.")
    if args.expected_commit:
        require_commit(_head(repository_root(args.repo)), args.expected_commit)
    checked = None
    if args.check_cases:
        # Bind the preflight to the exact set that will be read after unlocking the profile.
        args.manifest_sha256 = _verify_dev_set(repository_root(args.repo), args.dev_set, args.manifest_sha256)
        checked = rsi_cases.inspect_cases(args.dev_set)
    from .profile_cli import unlocked
    with unlocked(args.ledger_dir):
        return _run_cycle(args, checked)


def _run_cycle(args, checked: rsi_cases.CheckedCases | None) -> int:
    model = args.model if args.model is not None else implementation_default(args.provider)
    validate_settings(args.provider, model, args.blue, None)
    if args.effort is not None:
        codex_models.validate_effort(args.provider, model, args.effort)
    budget = Budget(args.max_cycles, args.max_tokens, args.max_cost, args.deadline)
    try:
        validate_estimates(args.max_output, args.usd_per_mtok)
    except ValueError as error:
        return rsi_cli.invalid_options(args, str(error))
    manifest = None
    if args.dev_set is not None:
        manifest = _verify_dev_set(repository_root(args.repo), args.dev_set, args.manifest_sha256)
    scope = implementation.option_path(args.scope)
    target_paths = tuple(implementation.option_path(path) for path in args.target)
    if any(is_test_path(path) for path in target_paths):
        raise ValueError("Select production files only with --target.")
    preparation = implementation.prepare(args.repo, scope, args.ledger_dir, "estimativa",
                                         target_paths=target_paths, preview=args.preview)
    require_commit(preparation.commit, args.expected_commit)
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
    projection = budget.projection(reserve, reserve_cost)
    rsi_cli.show_plan(args, preparation, model, budget, manifest, reserve, reserve_cost, projection)
    if args.preview:
        return 0
    if not projection["cycles"]:
        say(f"Stopped before baseline evaluation: {projection['limits'][0]}. Nothing was sent.")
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
    report = execute_cycle(args.repo, args.dev_set, generate_patch=generate, evaluate=_evaluator_for(checked),
                               approve_patch=_approve_patch_cli, budget=budget,
                               data_dir=args.ledger_dir, reserve_tokens=reserve, reserve_cost=reserve_cost,
                               target_paths=preparation.targets if target_paths else (),
                               expected_commit=preparation.commit, expected_manifest=manifest, deadline=deadline,
                               preserve_complete=args.preserve_complete, require_red_green=args.require_red_green,
                               no_new_failures=args.no_new_failures)
    rsi_cli.show_report(report)
    return 0


def implementation_default(provider: str) -> str:
    from .review import DEFAULT_MODELS
    return DEFAULT_MODELS[provider]


def main_cli(argv: Sequence[str]) -> int:
    args = rsi_cli.parse_args(argv, max_output=MAX_OUTPUT_TOKENS, usd_per_mtok=USD_PER_MILLION_TOKENS)
    try:
        if args.action in ("init", "check-cases", "seal", "verify"):
            return _dataset_command(args)
        if args.action in ("baseline", "base"):
            return _baseline(args)
        if args.action == "evaluate-diff":
            return _evaluate_diff(args)
        if args.action == "status":
            if args.before is not None and not args.runs:
                return rsi_cli.invalid_options(args, "--before requires --runs.")
            if args.attempts and args.run is None:
                return rsi_cli.invalid_options(args, "--attempts requires --run.")
            from .profile_cli import unlocked
            with unlocked(args.ledger_dir):
                return _status(args)
        return _cycle(args)
    except KeyboardInterrupt:
        say("ANACONDA: comando interrompido.", file=sys.stderr)
        return 130
    except OSError as exc:
        from .launcher import io_error
        return io_error(exc)
    except rsi_cases.CaseError as exc:
        return rsi_cli.show_case_error(exc, args.format)
    except (ValueError, RuntimeError, LedgerError) as exc:
        if args.format == "json" and args.action != "status":
            return _status_error(args.format, "invalid", safe_text(tr(str(exc))))
        say(f"Error: {safe_text(tr(str(exc)))}", file=sys.stderr)
        return 1
