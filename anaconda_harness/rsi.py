"""Run an RSI cycle with aggregate metrics, a frozen evaluator and a sealed journal. Accepted patches
remain VALIDADO until a person applies them."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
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

from . import implementation, patch_kind, prompt_privacy, rsi_cases, rsi_cli, rsi_dataset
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
from .review import ProviderError
from .rsi_budget import (PROMPT_BUDGET_ERROR, Budget, Proposal, estimated_cost, spending, valid_prompt_budget,
                         validate_estimates, validate_spending)
from .rsi_dataset import MANIFEST, IntegrityViolation, dataset_files as _dataset_files, publish_manifest, verify_seal
from .rsi_local import LocalDiff
from .rsi_measurements import (COUNT_ERROR, Guard, Instability, Measurement, ReferenceMismatch, UnstableMeasurement,
                               WithCaseDetails, reference_digest as _reference_digest, score_loss as _score_loss,
                               valid_count)
from .rsi_metrics import (ARM, CaseOutcomes, CaseScores, InconsistentMetrics, Metrics, case_scores,
                          case_transitions, check_breakdown, metrics_request)
from .rsi_reasons import (CASE_COUNT_CHANGED, CASE_PRECISION_LOST, CASE_RECALL_LOST, CASE_RELEVANT_RECALL_LOST,
                          COMPLETE_CASE_LOST,
                          EVALUATOR_FAILED, FEWER_COMPLETE, GREEN_UNPROVEN, LOWER_PRECISION, LOWER_RECALL,
                          METRICS_INCONSISTENT, MORE_FAILURES, NEW_CASE_FAILURE,
                          NEW_TEST_REQUIRED, NO_IMPROVEMENT, OUTSIDE_WORKTREE, RED_UNPROVEN, REJECTION_CODES,
                          PROMPT_BUDGET_MISMATCH, REVIEW_REJECTED, SCALE_CHANGED, SUITE_FAILED, TEST_CASES_CHANGED,
                          TIME_EXPIRED, UNSTABLE_MEASUREMENT)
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
    # The sandbox appends the three paths, mapping them inside the Linux namespace.
    "sys.argv = sys.argv[-3:] + sys.argv[1:-3]\n"
    "runpy.run_path(sys.argv[0], run_name='__main__')\n"
)


class OutsideWorktree(IntegrityViolation):
    """Evaluator exit code 97. A candidate returning this code rejects only that candidate."""


@dataclass(frozen=True)
class CycleResult:
    patch_id: str
    state: str
    reasons: tuple[str, ...]
    candidate: Metrics | None
    case_changes: dict[str, int] | None = field(default=None, hash=False)
    instability: Instability | None = None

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


def evaluate_with_ab(evaluator: Path, worktree: Path, dev_set: Path, *, budget_bytes: int | None = None) -> dict:
    """Run the frozen evaluator against the worktree with a minimal environment and a timeout."""
    command = [sys.executable, "-P", "-c", _EVALUATOR_CODE]
    if budget_bytes is not None:
        if not valid_prompt_budget(budget_bytes):
            raise ValueError(PROMPT_BUDGET_ERROR)
        command.extend(("--budget-bytes", str(budget_bytes)))
    # Use a fresh output directory outside the worktree parent to avoid preexisting suite output.
    with temporary_workdir(prefix="anaconda-rsi-ab-") as folder:
        output = Path(folder).resolve() / "ab-saida.json"
        if output.exists():
            raise ValueError("Saída do avaliador já existia antes da execução.")
        done = _run_timed(command, worktree, EVALUATOR_TIMEOUT_S,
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
        try:
            return rsi_cases.json_object(data.decode("utf-8"))
        except (ValueError, RecursionError):
            raise ValueError("A saída do avaliador não é um objeto JSON válido.") from None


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
    base_scores: CaseScores = field(default_factory=dict, repr=False)
    require_red_green: bool = False
    measurements: int = 1


def _check_manifest(ctx: _Context) -> None:
    if verify_seal(ctx.dev_set) != ctx.manifest_sha:
        raise IntegrityViolation("Conjunto selado de novo durante o RSI: manifesto divergente da base.")


def _measure(ctx: _Context, worktree: Path) -> Measurement:
    _check_manifest(ctx)
    _check_evaluator(ctx.evaluator, ctx.evaluator_sha)
    _remaining()
    try:
        data = ctx.evaluate(ctx.evaluator, worktree, ctx.dev_set)
    finally:  # Verify even on evaluation failure. A changed evaluator must abort the run.
        _check_evaluator(ctx.evaluator, ctx.evaluator_sha)
        _check_manifest(ctx)
    _remaining()
    return Measurement.read(data, ctx.reference_sha)


def _measure_series(ctx: _Context, diff: str | None = None) -> tuple[list[str], Measurement | None]:
    """A fresh copy per observation excludes both test and previous evaluator side effects."""
    first = None
    for index in range(ctx.measurements):
        _remaining()
        with with_worktree(ctx.root, ctx.commit) as worktree:
            if diff is not None:
                _remaining()
                if reasons := _apply_checked(worktree, diff):
                    if first is not None:
                        raise UnstableMeasurement(Instability(index + 1, "apply_failed"))
                    return reasons, None
            # Keep checkout errors outside the candidate evaluation handler.
            try:
                result = _measure(ctx, worktree)
                if ctx.measurements > 1:
                    observed = (result.reference, result.fingerprint())
                    _remaining()
            except OutsideWorktree:
                # Exit 97 can be a candidate result, but not after a valid observation.
                if diff is not None and first is not None:
                    raise UnstableMeasurement(Instability(index + 1, "outside_worktree")) from None
                raise
            except (IntegrityViolation, SandboxError, _DeadlineReached):
                raise
            except Exception as error:
                # A valid observation followed by a failed one is not repeatable.
                if first is not None:
                    if isinstance(error, ReferenceMismatch):
                        cause = "reference_changed"
                    elif isinstance(error, InconsistentMetrics):
                        cause = "invalid_result"
                    else:
                        cause = "evaluation_failed"
                    raise UnstableMeasurement(Instability(index + 1, cause)) from None
                if diff is None or isinstance(error, (InconsistentMetrics, UnstableMeasurement)):
                    raise
                return [EVALUATOR_FAILED], None
            if ctx.measurements > 1:
                if first is not None and first != observed:
                    cause = "reference_changed" if first[0] != observed[0] else "result_changed"
                    raise UnstableMeasurement(Instability(index + 1, cause))
                first = observed
                # Only the digests are needed until the final observation.
                # Release the case rows before opening another worktree.
                if index + 1 < ctx.measurements:
                    del result
    if isinstance(ctx.evaluate, WithCaseDetails):
        ctx.evaluate.collect(result.data)
    return [], result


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


def _discover_test_files(ctx, test_diff, diff, files):
    """Distinguish support modules from collected tests without executing any test calls."""
    commands = [_pytest_command("tests")]
    if ctx.command_suite[1:3] == ("-m", "pytest") and ctx.command_suite != commands[0]:
        # Explicit selectors can include another module, or omit one the project normally runs.
        commands.append(ctx.command_suite)
    discovered = set()
    for command in commands:
        receipts = []
        for patch, failure in ((test_diff, RED_UNPROVEN), (diff, GREEN_UNPROVEN)):
            reasons, run = _test_patch(ctx, patch, command, require_complete=True,
                                       collect_suite=True, discover_files=files)
            if reasons:
                return reasons, ()
            if (run.timed_out or run.code or len(run.cases) != len(files)
                    or any(case is not None and (type(case) is not bytes or len(case) != 32) for case in run.cases)):
                return [failure], ()
            receipts.append(run.cases)
            _check_manifest(ctx)
        if receipts[0] != receipts[1]:
            return [TEST_CASES_CHANGED], ()
        discovered.update(path for path, case in zip(files, receipts[0]) if case is not None)
    return [], discovered


def _test_candidate(ctx, diff, new_tests):
    """Run the same selection on both copies, then any distinct suite on a clean candidate."""
    test_diff = implementation._blocks_of(diff, new_tests) if new_tests else ""
    other = tuple(path for path in new_tests if not implementation._new_test(path))
    if other:
        reasons, discovered = _discover_test_files(ctx, test_diff, diff, other)
        if reasons:
            return reasons
        # Helpers may be imported by the tests on the baseline. Keep them in test_diff.
        new_tests = tuple(path for path in new_tests if path not in other or path in discovered)
    if ctx.require_red_green and not new_tests:
        return [NEW_TEST_REQUIRED]
    if new_tests:
        proof = {"must_pass": new_tests, "case_files": new_tests}
        targeted = _pytest_command(*new_tests)
        per_file = {"require_each_red": True} if len(new_tests) > 1 else {}
        reasons, red = _test_patch(ctx, test_diff, targeted, require_red=True, **per_file, **proof)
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

    suite_checks = {"require_complete": True} if ctx.command_suite[1:3] == ("-m", "pytest") else {}
    reasons, execution = _test_patch(ctx, diff, ctx.command_suite, **suite_checks)
    if reasons:
        return reasons
    if execution.code != 0 or execution.timed_out:
        return [SUITE_FAILED]
    if suite_checks:
        if execution.suite is None:
            return [SUITE_FAILED]
        # Collect on the untouched commit. A fix may repair a failing test, but
        # it must not remove that test or arrange for it to be skipped.
        _check_manifest(ctx)
        _remaining()
        with with_worktree(ctx.root, ctx.commit) as worktree:
            added = {"added_tests": new_tests} if new_tests else {}
            baseline = _run_timed(list(ctx.command_suite), worktree, SUITE_TIMEOUT_S,
                                  require_complete=True, collect_suite=True, **added)
        if (baseline.code != 0 or baseline.timed_out or baseline.suite is None
                or not execution.suite.preserves(baseline.suite)):
            return [SUITE_FAILED]
    return []


def _validate_candidate(diff: str, inventory, policy, target_paths) -> tuple[Validation, tuple[str, ...]]:
    """Apply identical path and patch checks before local review and before any candidate runs."""
    validation = validate_patch(diff, inventory, policy)
    if not validation.accepted:
        return validation, ()
    new_tests = tuple(path for path in validation.files if path.startswith("tests/")
                      and path not in inventory and path.endswith(".py"))
    # A dynamic collection must never expand the paths allowed before review.
    if target_paths and any(path not in target_paths and not (path in new_tests and implementation._new_test(path))
                            for path in validation.files):
        reason = "patch contém arquivo fora dos alvos autorizados ou teste novo permitido"
        validation = replace(validation, accepted=False, reasons=(reason,))
    return validation, new_tests


_CandidateMetrics = tuple[Metrics, dict[str, int], str | None]


def _candidate(ctx: _Context, diff: str, inventory, policy,
               approve_patch: Callable[[str, str], bool], *,
               target_paths: Sequence[str] = ()) -> tuple[list[str], _CandidateMetrics | Instability | None]:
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
    try:
        reasons, result = _measure_series(ctx, diff)
        if result is None:
            return reasons, None
        changes = case_transitions(ctx.base_cases, result.cases)
        return [], (result.metrics, changes, _score_loss(ctx.base_scores, case_scores(result.data)))
    except OutsideWorktree:  # A candidate may exit with 97. Reject only that candidate.
        return [OUTSIDE_WORKTREE], None
    except ReferenceMismatch:
        return [SCALE_CHANGED], None
    except UnstableMeasurement as error:
        return [UNSTABLE_MEASUREMENT], error.instability
    except PromptBudgetMismatch:
        return [PROMPT_BUDGET_MISMATCH], None
    except InconsistentMetrics:
        return [METRICS_INCONSISTENT], None


def _review_proposal(ctx, base, patch_id, proposal, approve_patch, data_dir, inventory, policy, journal_hash,
                     target_paths) -> CycleResult:
    instability = None
    try:
        _remaining()
        if proposal.withheld:
            reasons, measured = [SensitivePatch.reason], None
        else:
            reasons, measured = _candidate(ctx, proposal.diff, inventory, policy, approve_patch, target_paths=target_paths)
        if isinstance(measured, Instability):
            instability, measured = measured, None
        if measured is None:  # Early rejection can bypass the evaluator's final check.
            _check_manifest(ctx)
        _remaining()
    except _DeadlineReached:
        reasons, measured, instability = [TIME_EXPIRED], None, None
    candidate = changes = None
    if measured is not None:
        candidate, changes, score_loss = measured
        accepted, reason = Guard().decide(base, candidate)
        if accepted and changes["lost"]:
            accepted, reason = False, COMPLETE_CASE_LOST
        if accepted and changes["new_failures"]:
            accepted, reason = False, NEW_CASE_FAILURE
        if accepted and score_loss:
            accepted, reason = False, score_loss
        reasons = [] if accepted else [reason]
    state = "REJEITADO" if reasons else "VALIDADO"
    outcomes = {"diff": proposal.diff, "motivos": reasons, "metricas_base": base.to_record(),
                "metricas_candidato": candidate.to_record() if candidate else None,
                "tokens": proposal.tokens, "custo_usd": proposal.cost_usd, "fonte": proposal.source,
                "origem": "rsi", "diario_anterior": journal_hash, **_REQUIRED_CHECKS}
    if changes is not None:
        outcomes["mudancas_casos"] = changes
    if ctx.require_red_green:
        outcomes["exigir_red_green"] = True
    fields = {"diff_sha256": _sha(proposal.diff)} if proposal.diff else {}
    if state == "VALIDADO":
        fields["files"] = implementation._diff_files(proposal.diff)
    transition_patch(data_dir, patch_id, state, outcomes=outcomes,
                     reason="; ".join(reasons)[:2000] or None, **fields)
    return CycleResult(patch_id, state, tuple(reasons), candidate, changes, instability)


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
             expected_commit=None, *, measurements: int = 1) -> _Context:
    root = repository_root(repo)
    manifest_sha = _verify_dev_set(root, dev_set, expected_manifest)
    dev_set = Path(dev_set).resolve()
    commit = _head(root)
    if expected_commit is not None and commit != expected_commit:
        raise IntegrityViolation("O commit mudou desde a estimativa. Repita o pedido.")
    _remaining()
    evaluator, sha = freeze_evaluator(root, commit, data_dir)
    return _Context(root, commit, dev_set, evaluator, sha, evaluate, command_suite, manifest_sha,
                    measurements=measurements)


def _measure_base(ctx: _Context) -> tuple[_Context, dict, Metrics]:
    _, result = _measure_series(ctx)
    return replace(ctx, reference_sha=result.reference, base_cases=result.cases,
                   base_scores=case_scores(result.data)), result.data, result.metrics


_REQUIRED_CHECKS = {"preservar_completos": True, "sem_novas_falhas": True, "preservar_precisao": True,
                    "preservar_recall_por_caso": True, "preservar_precisao_por_caso": True,
                    "preservar_recall_relevante_por_caso": True, "provar_novos_testes": True}


def execute_cycle(repo: Path, dev_set: Path, *, generate_patch: Callable[[str], Proposal] | LocalDiff, evaluate: Callable,
                   approve_patch: Callable[[str, str], bool], budget: Budget | None, data_dir: Path,
                   command_suite: Sequence[str] | None = None,
                   clock: Callable[[], float] = time.monotonic, reserve_tokens: int = 0,
                   reserve_cost: float = 0.0, target_paths: Sequence[str] = (),
                   expected_commit: str | None = None, expected_manifest: str | None = None,
                   deadline: float | None = None, preserve_complete: bool = True,
                   require_red_green: bool = False, no_new_failures: bool = True,
                   reference_sha256: str | None = None, measurements: int = 1) -> Report:
    """Leave approved patches pending human application. Legacy flags cannot relax case checks."""
    validate_spending(reserve_tokens, reserve_cost)
    if not valid_count(measurements):
        raise ValueError(COUNT_ERROR)
    if reference_sha256 is not None and not rsi_dataset.valid_sha256(reference_sha256):
        raise ValueError("Enter a SHA-256 digest with 64 hexadecimal digits.")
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
                                                 **({"medicoes": measurements} if measurements > 1 else {}),
                                                 **_REQUIRED_CHECKS, "exigir_red_green": require_red_green})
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
            ctx = _prepare(repo, dev_set, data_dir, evaluate, command_suite, expected_manifest, expected_commit,
                           measurements=measurements)
            if local and policy_for(data_dir, ctx.root) != local.policy:
                raise IntegrityViolation("The scope policy changed after review. Try again.")
            ctx, data_base, base = _measure_base(ctx)
            if reference_sha256 is not None and ctx.reference_sha != reference_sha256.lower():
                raise ReferenceMismatch
            ctx = replace(ctx, require_red_green=require_red_green)
            measured_budget = data_base.get("orcamento_bytes")
            # Paired scores are already in ctx. Only aggregate metrics enter later requests.
            summary = None if local else {"agregados": data_base["agregados"]}
            del data_base
            journal_hash = record(data_dir, "base", {
                "commit": ctx.commit, "avaliador_sha256": ctx.evaluator_sha, "manifesto_sha256": ctx.manifest_sha,
                "referencias_sha256": ctx.reference_sha,
                **({"orcamento_bytes": measured_budget} if valid_prompt_budget(measured_budget) else {}),
                "metricas": base.to_record(), "suite": list(ctx.command_suite)})
            _remaining()
            inventory, policy = _inventory(ctx.root, ctx.commit), policy_for(data_dir, ctx.root)
            while (stop := _stop(budget, len(cycles), tokens, cost, reserve, reserve_cost)) is None:
                request = ("local_diff:" + origin["diff_sha256"] if local else
                           metrics_request(summary, previous, require_red_green=require_red_green))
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
                if result.reasons == (UNSTABLE_MEASUREMENT,):
                    stop = "medicao_instavel"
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


class PromptBudgetMismatch(InconsistentMetrics):
    """An explicit prompt limit must be confirmed by the evaluator."""

    def __str__(self):
        return PROMPT_BUDGET_MISMATCH


class CaseMismatch(InconsistentMetrics):
    """The evaluator measured a different set of cases or languages."""

    def __str__(self):
        return "The measured cases or languages do not match the checked dataset."


def _status(args) -> int:
    from .rsi_commands import status
    return status(args)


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


def implementation_default(provider: str) -> str:
    from .review import DEFAULT_MODELS
    return DEFAULT_MODELS[provider]


def main_cli(argv: Sequence[str]) -> int:
    from . import rsi_commands
    args = rsi_cli.parse_args(argv, max_output=MAX_OUTPUT_TOKENS, usd_per_mtok=USD_PER_MILLION_TOKENS)
    try:
        if args.action in ("init", "check-cases", "seal", "verify"):
            return rsi_commands.dataset_command(args)
        if args.action in ("baseline", "base"):
            return rsi_commands.baseline(args)
        if args.action == "evaluate-diff":
            return rsi_commands.evaluate_diff(args)
        if args.action == "status":
            if args.before is not None and not args.runs:
                return rsi_cli.invalid_options(args, "--before requires --runs.")
            if args.attempts and args.run is None:
                return rsi_cli.invalid_options(args, "--attempts requires --run.")
            from .profile_cli import unlocked
            with unlocked(args.ledger_dir):
                return _status(args)
        return rsi_commands.cycle(args)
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
            return rsi_commands.status_error(args.format, "invalid", safe_text(tr(str(exc))))
        say(f"Error: {safe_text(tr(str(exc)))}", file=sys.stderr)
        if isinstance(exc, UnstableMeasurement) and exc.instability:
            say(exc.instability.notice(), file=sys.stderr)
        return 1
