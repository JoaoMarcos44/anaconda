"""RSI command handlers for offline datasets, measurements, history and cycles."""
from __future__ import annotations

from collections import deque
from contextlib import redirect_stdout
from functools import partial
import json
import math
from pathlib import Path
import sys

from review_ledger.models import LedgerError

from . import codex_models, rsi, rsi_cases, rsi_cli, rsi_dataset
from .display import safe_text
from .engineering_context import is_test_path
from .i18n import say, tr
from .processes import temporary_workdir
from .review import validate_settings
from .rsi_budget import Budget, estimated_cost, validate_estimates
from .rsi_dataset import IntegrityViolation
from .rsi_history import RunIndex, RunSummary
from .rsi_local import read_candidate, require_commit
from .rsi_measurements import Instability, WithCaseDetails
from .rsi_metrics import InconsistentMetrics, matches_prompt_budget
from .rsi_reasons import NEW_TEST_REQUIRED
from .sandbox_git import DeadlineReached as _DeadlineReached, SandboxError


def _evaluator_for(checked: rsi_cases.CheckedCases | None, budget_bytes: int | None,
                   comparison: rsi_cases.CaseComparison | None = None):
    if checked is None and budget_bytes is None:
        return rsi.evaluate_with_ab

    def evaluate(evaluator, worktree, dev_set):
        if budget_bytes is None:
            data = rsi.evaluate_with_ab(evaluator, worktree, dev_set)
        else:
            data = rsi.evaluate_with_ab(evaluator, worktree, dev_set, budget_bytes=budget_bytes)
            if not matches_prompt_budget(data, budget_bytes):
                raise rsi.PromptBudgetMismatch
        if checked is not None:
            if not checked.matches(data):
                raise rsi.CaseMismatch
            try:
                checked.validate_scores(data)
            except InconsistentMetrics:
                raise InconsistentMetrics("The baseline metrics disagree with the individual cases.") from None
        return data

    if comparison is not None:
        return WithCaseDetails(evaluate, partial(comparison.add, checked))
    return evaluate


def baseline(args) -> int:
    """Measure the confirmed revision with temporary storage and no operator profile."""
    duration = args.deadline if args.deadline is not None else rsi.EVALUATOR_TIMEOUT_S
    if not math.isfinite(duration) or duration <= 0:
        return rsi_cli.invalid_options(args, "The baseline deadline must be positive and finite.")
    try:
        repo = rsi.repository_root(args.repo)
        args.dev_set = args.dev_set.absolute()
        digest = rsi._verify_dev_set(repo, args.dev_set, args.manifest_sha256)
        commit = rsi._head(repo)
    except (ValueError, OSError, RuntimeError):
        return status_error(args.format, "invalid", "Check the Git repository, the separate dataset and its manifest.")
    require_commit(commit, args.expected_commit)
    reject_errors = args.require_zero_failures or args.require_all_complete
    validate = args.check_cases or reject_errors or args.show_cases is not None
    checked = rsi_cases.inspect_cases(args.dev_set) if validate else None
    if not _confirm_baseline(commit, digest, duration, args.budget_bytes, args.measurements, args.reference_sha256):
        return status_error(args.format, "cancelled", "Baseline cancelled. No project code ran.")
    try:
        with rsi._cycle_time(duration, rsi.time.monotonic, None), temporary_workdir(prefix="anaconda-rsi-base-") as folder:
            rsi._remaining()
            evaluate = _evaluator_for(checked, args.budget_bytes)
            ctx = rsi._prepare(repo, args.dev_set, Path(folder), evaluate, (), digest, commit,
                               measurements=args.measurements)
            ctx, data, metrics = rsi._measure_base(ctx)
            if args.reference_sha256 is not None and ctx.reference_sha != args.reference_sha256:
                raise rsi.ReferenceMismatch
            if args.show_cases:
                details = checked.details(data, args.show_cases, budget_bytes=args.budget_bytes)
            rsi._remaining()
    except _DeadlineReached:
        return status_error(args.format, "deadline", "The baseline deadline expired.")
    except rsi.OutsideWorktree:
        return status_error(args.format, "failed", "The evaluator could not load the confirmed worktree.")
    except IntegrityViolation:
        return status_error(args.format, "invalid", "The commit, dataset or frozen evaluator changed. Check them and retry.")
    except SandboxError:
        return status_error(args.format, "failed", "Could not confirm the local execution environment.")
    except rsi.CaseMismatch as exc:
        return status_error(args.format, "failed", str(exc), reason="case_mismatch")
    except rsi.PromptBudgetMismatch as exc:
        return status_error(args.format, "failed", str(exc), reason="budget_mismatch")
    except rsi.UnstableMeasurement as exc:
        return status_error(args.format, "failed", str(exc), reason="unstable_measurement",
                            instability=exc.instability)
    except rsi.ReferenceMismatch as exc:
        return status_error(args.format, "failed", str(exc), reason="reference_mismatch")
    except InconsistentMetrics:
        return status_error(args.format, "failed", "The baseline metrics disagree with the individual cases.",
                            reason="inconsistent_metrics")
    except Exception:
        # The evaluator has access to the answer key. Never repeat its error or raw output.
        return status_error(args.format, "failed", "Baseline evaluation failed. Check the evaluator and the A/B cases.")
    report = {
        "status": "measured", "schema_version": 1, "source": "local_baseline", "commit": ctx.commit,
        "manifest_sha256": ctx.manifest_sha, "evaluator_sha256": ctx.evaluator_sha,
        "reference_sha256": ctx.reference_sha, "metrics": metrics.to_record(),
        **({"measurements": args.measurements} if args.measurements > 1 else {}),
        **({"budget_bytes": args.budget_bytes} if args.budget_bytes is not None else {}),
    }
    if args.reference_sha256 is not None:
        report.update(expected_reference_sha256=args.reference_sha256, reference_check="verified")
    if args.show_cases:
        report["case_details"] = details
    # The requested detail limit must never restrict the acceptance check.
    if reject_errors and metrics.failures:
        report.update(status="failed", reason="case_failures",
                      message=tr("Baseline rejected. At least one ANACONDA case failed during measurement."))
    elif args.require_all_complete and metrics.complete < metrics.cases:
        report.update(status="failed", reason="incomplete_cases",
                      message=tr("Baseline rejected. ANACONDA missed at least one essential line."))
    rsi_cli.show_baseline(report, args.format)
    return 1 if report["status"] == "failed" else 0


def _confirm_baseline(commit: str, digest: str, duration: float, budget_bytes: int | None, measurements: int,
                      reference_sha256: str | None = None) -> bool:
    expected = f"MEDIR {commit[:12]}"
    rsi_cli.baseline_notice(commit, digest, duration, rsi._ISOLATION, budget_bytes, measurements, reference_sha256)
    say(f"Type {expected} to measure this baseline: ", end="", flush=True, file=sys.stderr)
    try:
        return rsi.prompt_privacy.read_line("") == expected
    except EOFError:
        return False


def dataset_command(args) -> int:
    if args.repo is not None:
        rsi._check_separation(rsi.repository_root(args.repo), args.dev_set)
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
        digest = rsi.verify_seal(args.dev_set)
    if args.format == "json":
        print(json.dumps({"status": "sealed" if seal else "verified", "manifest_sha256": digest}))
    else:
        say("Development dataset sealed." if seal else "Development dataset verified.")
        print(f"{rsi.MANIFEST}: {digest}")
    return 0


def status(args) -> int:
    from .encrypted_profile import protected
    from .ledger_store import _store
    from .privacy import display_path
    path = rsi.journal_path(args.ledger_dir)
    location = _store(args.ledger_dir).path if protected(args.ledger_dir) else path
    # A comparison can be shared without revealing the operator's profile path.
    shown = safe_text(display_path(location.name if args.compare is not None else str(location)))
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
        total, last_digest, _ = rsi._chain(path, visit=collect)
    except IntegrityViolation as exc:
        return status_error(args.format, "invalid", f"RSI journal verification failed: {safe_text(exc)}")
    except (OSError, UnicodeError):
        return status_error(args.format, "unreadable", f"Could not read the RSI journal at {shown}.")
    if args.checkpoint and not matched:
        return status_error(args.format, "checkpoint_mismatch", "The saved journal entry is missing or has changed.")
    summary = selected.result() if selected is not None else None
    if selected is not None and summary is None:
        return status_error(args.format, "not_found", "No RSI run starts at the requested entry.")
    if args.attempts:
        from .ledger_patches import patches_for_commit
        try:
            records = patches_for_commit(args.ledger_dir, summary["commit"]) if summary["commit"] else ()
            summary["attempts"] = selected.attempts(records)
        except (LedgerError, OSError, ValueError):
            return status_error(args.format, "invalid", "Could not verify the patch history for this RSI run.")
    if args.compare is not None and "reason" in summary:
        reason = summary["reason"]
        state = "not_found" if reason == "not_found" else "incomparable"
        return status_error(args.format, state, rsi_cli.COMPARISON_ERRORS[reason], reason=reason)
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


def status_error(output_format: str, state: str, message: str, *, reason: str | None = None,
                 instability: Instability | None = None) -> int:
    if output_format == "json":
        result = {"status": state, "message": tr(message)}
        if reason is not None:
            result["reason"] = reason
        if instability:
            result["instability"] = instability.to_record()
        print(json.dumps(result))
    else:
        say(message, file=sys.stderr if state == "unreadable" else sys.stdout)
        if instability:
            say(instability.notice())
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


def evaluate_diff(args) -> int:
    from .profile_cli import unlocked
    if not math.isfinite(args.deadline) or args.deadline <= 0:
        return rsi_cli.invalid_options(args, "The evaluation deadline must be positive and finite.")
    try:
        root = rsi.repository_root(args.repo)
        manifest = rsi._verify_dev_set(root, args.dev_set, args.manifest_sha256)
    except (ValueError, OSError, RuntimeError):
        return status_error(args.format, "invalid", "Check the Git repository, the separate dataset and its manifest.")
    if args.expected_commit:
        require_commit(rsi._head(root), args.expected_commit)
    checked = rsi_cases.inspect_cases(args.dev_set) if args.check_cases or args.show_cases else None
    with unlocked(args.ledger_dir):
        local = read_candidate(args, root)
        validation, tests = rsi._validate_candidate(local.diff, rsi._inventory(root, local.commit), local.policy, local.targets)
        if not validation.accepted:
            # Patch diagnostics may quote added lines. Never echo an unreviewed file.
            return status_error(args.format, "invalid", "Check the Git diff format, selected files and scope policy.")
        if not local.permits_tests(args.repo, tests):
            return status_error(args.format, "invalid", "To include new tests outside this folder, use the Git root with --repo.")
        if not set(local.targets).intersection(validation.files):
            return status_error(args.format, "invalid", "The diff must change a selected production file.")
        if args.require_red_green and not tests:
            return status_error(args.format, "invalid", NEW_TEST_REQUIRED)
        if args.diff_sha256 and args.diff_sha256 != validation.sha256:
            return status_error(args.format, "invalid", "The diff does not match --diff-sha256.")
        rsi._verify_dev_set(root, args.dev_set, manifest)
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
            say(rsi._ISOLATION)
            approved = rsi._approve_patch_cli(local.diff, validation.sha256)
        if approved is not True:
            return status_error(args.format, "cancelled", "Evaluation cancelled. No project code ran.")

        def confirmed(diff, digest):
            return (diff == local.diff and digest == validation.sha256
                    and rsi.policy_for(args.ledger_dir, root) == local.policy and rsi._head(root) == local.commit)

        if not confirmed(local.diff, validation.sha256):
            return status_error(args.format, "invalid", "The commit or scope policy changed after review. Try again.")
        rsi._verify_dev_set(root, args.dev_set, manifest)
        comparison = rsi_cases.CaseComparison(args.show_cases, args.budget_bytes) if args.show_cases else None
        try:
            evaluate = _evaluator_for(checked, args.budget_bytes, comparison)
            report = rsi.execute_cycle(root, args.dev_set, generate_patch=local, evaluate=evaluate,
                                       approve_patch=confirmed, budget=None, data_dir=args.ledger_dir,
                                       measurements=args.measurements,
                                       target_paths=local.targets, expected_commit=local.commit, expected_manifest=manifest,
                                       preserve_complete=args.preserve_complete, require_red_green=args.require_red_green,
                                       no_new_failures=args.no_new_failures, reference_sha256=args.reference_sha256)
        except rsi.ReferenceMismatch as exc:
            return status_error(args.format, "failed", str(exc), reason="reference_mismatch")
        except rsi.CaseMismatch as exc:
            return status_error(args.format, "failed", str(exc), reason="case_mismatch")
        except rsi.PromptBudgetMismatch as exc:
            return status_error(args.format, "failed", str(exc), reason="budget_mismatch")
        except rsi.UnstableMeasurement as exc:
            return status_error(args.format, "failed", str(exc), reason="unstable_measurement",
                                instability=exc.instability)
        except Exception as exc:
            if checked is not None and isinstance(exc, InconsistentMetrics):
                return status_error(args.format, "failed", "The baseline metrics disagree with the individual cases.",
                                    reason="inconsistent_metrics")
            # An evaluator exception can contain private case data. Keep its text out of the CLI.
            return status_error(args.format, "failed", "Local evaluation failed. Check the journal and the A/B cases.")
        details = comparison.details if comparison is not None else None
        return rsi_cli.show_local_result(plan, report, args.format, case_details=details)


def cycle(args) -> int:
    if args.format == "json" and not args.preview:
        return rsi_cli.invalid_options(args, "Use --format json only with --preview.")
    if args.manifest_sha256 and args.dev_set is None:
        return rsi_cli.invalid_options(args, "--manifest-sha256 requires --dev-set.")
    if args.reference_sha256 and args.dev_set is None:
        return rsi_cli.invalid_options(args, "--reference-sha256 requires --dev-set.")
    if args.check_cases and args.dev_set is None:
        return rsi_cli.invalid_options(args, "--check-cases requires --dev-set.")
    if args.repo is None or not args.scope or (not args.preview and (not args.authorized or args.dev_set is None)):
        if args.preview:
            return rsi_cli.invalid_options(args, "anaconda rsi cycle --preview requires --repo and --scope. Nothing was sent.")
        return rsi_cli.invalid_options(args, "anaconda rsi cycle requires --repo, --dev-set, --scope and --authorized. Nothing was sent.")
    if args.expected_commit:
        require_commit(rsi._head(rsi.repository_root(args.repo)), args.expected_commit)
    checked = None
    if args.check_cases:
        # Bind the preflight to the exact set that will be read after unlocking the profile.
        args.manifest_sha256 = rsi._verify_dev_set(rsi.repository_root(args.repo), args.dev_set, args.manifest_sha256)
        checked = rsi_cases.inspect_cases(args.dev_set)
    from .profile_cli import unlocked
    with unlocked(args.ledger_dir):
        return _run_cycle(args, checked)


def _run_cycle(args, checked: rsi_cases.CheckedCases | None) -> int:
    model = args.model if args.model is not None else rsi.implementation_default(args.provider)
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
        manifest = rsi._verify_dev_set(rsi.repository_root(args.repo), args.dev_set, args.manifest_sha256)
    scope = rsi.implementation.option_path(args.scope)
    target_paths = tuple(rsi.implementation.option_path(path) for path in args.target)
    if any(is_test_path(path) for path in target_paths):
        raise ValueError("Select production files only with --target.")
    preparation = rsi.implementation.prepare(args.repo, scope, args.ledger_dir, "estimativa",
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
        rsi._verify_dev_set(preparation.root, args.dev_set, manifest)
    projection = budget.projection(reserve, reserve_cost)
    rsi_cli.show_plan(args, preparation, model, budget, manifest, reserve, reserve_cost, projection)
    if args.preview:
        return 0
    if not projection["cycles"]:
        say(f"Stopped before baseline evaluation: {projection['limits'][0]}. Nothing was sent.")
        return 0
    say("Execution notice: " + rsi.LIMITATIONS[0] + ".")
    try:
        response = rsi.prompt_privacy.read_line(tr(f"Type {rsi.CONFIRMATION} to start: "))
    except EOFError:
        response = ""
    if response.strip() != rsi.CONFIRMATION:
        say("Cancelled. Nothing was sent.")
        return 1
    deadline = rsi.time.monotonic() + budget.timeout_s
    if not math.isfinite(deadline):
        raise ValueError("O prazo absoluto do ciclo deve ser finito.")
    generate = rsi.implementation_generator(args.repo, scope, args.ledger_dir, provider=args.provider,
                                            model=model, blue=args.blue, usd_per_mtok=args.usd_per_mtok,
                                            max_output=args.max_output,
                                            target_paths=preparation.targets if target_paths else (),
                                            expected_commit=preparation.commit, expected_targets=preparation.targets,
                                            effort=args.effort, deadline=deadline)
    report = rsi.execute_cycle(args.repo, args.dev_set, generate_patch=generate,
                               evaluate=_evaluator_for(checked, args.budget_bytes),
                               measurements=args.measurements,
                               approve_patch=rsi._approve_patch_cli, budget=budget,
                               data_dir=args.ledger_dir, reserve_tokens=reserve, reserve_cost=reserve_cost,
                               target_paths=preparation.targets if target_paths else (),
                               expected_commit=preparation.commit, expected_manifest=manifest, deadline=deadline,
                               preserve_complete=args.preserve_complete, require_red_green=args.require_red_green,
                               no_new_failures=args.no_new_failures, reference_sha256=args.reference_sha256)
    if args.reference_sha256 and report.base is not None:
        say("The baseline matches the expected reference results.")
    rsi_cli.show_report(report)
    return 1 if report.stop == "medicao_instavel" else 0
