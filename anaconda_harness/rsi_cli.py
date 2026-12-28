"""Command-line options and local reports for the RSI operator."""
import argparse
from decimal import Decimal
import json
from pathlib import Path
import re
import sys

from .cli_help import PlainParser
from .display import safe_text
from .engineering_context import is_test_path
from .i18n import say, tr
from .privacy import display_path
from .rsi_budget import PROMPT_BUDGET_ERROR, valid_prompt_budget
from .rsi_dataset import MANIFEST, valid_sha256
from .rsi_history import metric_delta
from .rsi_measurements import COUNT_ERROR, valid_count


def _sha256(value: str) -> str:
    if not valid_sha256(value):
        raise argparse.ArgumentTypeError(tr("Enter a SHA-256 digest with 64 hexadecimal digits."))
    return value.lower()


def _commit(value: str) -> str:
    if len(value) not in (40, 64) or not re.fullmatch(r"[0-9a-fA-F]+", value):
        raise argparse.ArgumentTypeError(tr("Enter a full commit ID with 40 or 64 hexadecimal digits."))
    return value.lower()


def _checkpoint(value: str) -> tuple[int, str]:
    seq, _, digest = value.partition(":")
    if not re.fullmatch(r"[0-9]{1,20}", seq):
        raise argparse.ArgumentTypeError(tr("Use SEQ:SHA256 from a verified journal."))
    return int(seq), _sha256(digest)


def _run(value: str) -> str | int:
    if value.casefold() in {"latest", "ultima", "última"}:
        return "latest"
    if re.fullmatch(r"[0-9]{1,20}", value):
        return int(value)
    raise argparse.ArgumentTypeError(tr("Use latest or the sequence number of a run's first entry."))


def prompt_budget(value: str) -> int:
    if not re.fullmatch(r"[0-9]{1,10}", value) or not valid_prompt_budget(int(value)):
        raise argparse.ArgumentTypeError(tr(PROMPT_BUDGET_ERROR))
    return int(value)


def _limit(value: str) -> int:
    if not re.fullmatch(r"[0-9]{1,3}", value) or not 1 <= int(value) <= 100:
        raise argparse.ArgumentTypeError(tr("Choose a limit from 1 to 100."))
    return int(value)


def _measurements(value: str) -> int:
    if not re.fullmatch(r"[0-9]", value) or not valid_count(int(value)):
        raise argparse.ArgumentTypeError(tr(COUNT_ERROR))
    return int(value)


def _sequence(value: str) -> int:
    if not re.fullmatch(r"[0-9]{1,20}", value):
        raise argparse.ArgumentTypeError(tr("Enter a nonnegative sequence number."))
    return int(value)


def parse_args(argv, *, max_output, usd_per_mtok):
    parser = PlainParser(prog="anaconda rsi", description=tr("Preview and review changes to ANACONDA under a fixed budget."))
    sub = parser.add_subparsers(dest="action", required=True)
    for name, alias, help_text in (("init", "exemplo", "create an editable A/B example in a new directory"),
                                   ("check-cases", "validar-casos", "validate A/B cases and line numbers offline"),
                                   ("seal", "selar", "seal a local development dataset"),
                                   ("verify", "verificar", "check a dataset against its manifest")):
        command = sub.add_parser(name, aliases=[alias], help=tr(help_text), allow_abbrev=False)
        command.set_defaults(action=name)
        command.add_argument("--dev-set", required=True, type=Path, help=tr("development dataset directory"))
        command.add_argument("--repo", required=name == "init", type=Path,
                             help=tr("check that the dataset and repository are separate"))
        command.add_argument("--format", choices=("text", "json"), default="text")
        if name == "seal":
            command.add_argument("--replace", "--substituir", action="store_true",
                                 help=tr("replace the manifest after reviewing dataset changes"))
        elif name == "verify":
            command.add_argument("--changes", "--mudancas", action="store_true",
                                 help=tr("count added, removed and modified files without showing paths"))

    baseline = sub.add_parser("baseline", aliases=["base"], allow_abbrev=False,
                              help=tr("measure the committed baseline locally without a provider"))
    baseline.add_argument("--repo", required=True, type=Path)
    baseline.add_argument("--dev-set", required=True, type=Path, help=tr("development dataset directory"))
    baseline.add_argument("--manifest-sha256", type=_sha256, metavar="SHA256",
                          help=tr("require the exact manifest digest shown by the preview"))
    baseline.add_argument("--check-cases", "--validar-casos", action="store_true",
                          help=tr("validate A/B cases before confirming execution"))
    baseline.add_argument("--require-zero-failures", "--exigir-zero-falhas", action="store_true",
                          help=tr("validate A/B cases and exit with code 1 if any ANACONDA case fails"))
    baseline.add_argument("--require-all-complete", "--exigir-todos-completos", action="store_true",
                          help=tr("validate cases and exit with code 1 if ANACONDA fails or misses any essential line"))
    baseline.add_argument("--show-cases", "--mostrar-casos", type=_limit, metavar="N",
                          help=tr("validate the dataset and show up to N cases, failures and lowest recall first"))
    baseline.add_argument("--deadline", "--prazo", type=float, help=tr("baseline time limit in seconds"))
    baseline.add_argument("--format", choices=("text", "json"), default="text")

    status = sub.add_parser("status", help=tr("verify the local journal and show recent entries"))
    status.add_argument("--ledger-dir", type=Path, default=Path(".anaconda"))
    status.add_argument("--format", choices=("text", "json"), default="text", help=tr("journal output format"))
    view = status.add_mutually_exclusive_group()
    view.add_argument("--run", "--execucao", type=_run, metavar="SEQ",
                      help=tr("show one run by its starting sequence number or latest"))
    view.add_argument("--runs", "--execucoes", action="store_true",
                      help=tr("list runs with the most recent first"))
    view.add_argument("--compare", "--comparar", type=_sequence, nargs=2, metavar=("FROM", "TO"),
                      help=tr("compare two measurements by run start, baseline or cycle entry number"))
    status.add_argument("--before", "--antes", type=_sequence, metavar="SEQ",
                        help=tr("with --runs, show runs starting before this entry"))
    status.add_argument("--attempts", "--tentativas", action="store_true",
                        help=tr("with --run, include patch attempts and partial receipts"))
    status.add_argument("--limit", "--limite", type=_limit, default=10, metavar="N",
                        help=tr("show 1 to 100 recent entries, cycles or runs (default 10)"))
    status.add_argument("--checkpoint", type=_checkpoint, metavar="SEQ:SHA256",
                        help=tr("also check a previously saved journal entry"))

    local = sub.add_parser("evaluate-diff", aliases=["avaliar-diff"], allow_abbrev=False,
                           help=tr("review and evaluate one local diff without a provider"))
    local.set_defaults(action="evaluate-diff")
    local.add_argument("--diff-file", "--arquivo-diff", required=True, type=Path,
                       help=tr("read a UTF-8 Git diff up to 256 KiB"))
    local.add_argument("--diff-sha256", type=_sha256, metavar="SHA256",
                       help=tr("require the exact diff digest shown by the preview"))
    local.add_argument("--show-cases", "--mostrar-casos", type=_limit, metavar="N",
                       help=tr("validate the dataset and compare up to N changed cases, regressions first"))
    cycle = sub.add_parser("cycle", aliases=["ciclo"], help=tr("preview or run a budgeted cycle"))
    for command in (baseline, local, cycle):
        command.add_argument("--measurements", "--medicoes", type=_measurements, default=1, metavar="N",
                             help=tr("require 1 to 5 matching local A/B measurements per revision (default 1)"))
        command.add_argument("--budget-bytes", "--orcamento-bytes", type=prompt_budget, metavar="N",
                             help=tr("limit each A/B evaluation prompt to N UTF-8 bytes"))
        command.add_argument("--expected-commit", "--commit-esperado", type=_commit, metavar="COMMIT",
                             help=tr("require the full commit ID shown by the preview"))
        command.add_argument("--reference-sha256", "--referencias-sha256", type=_sha256, metavar="SHA256",
                             help=tr("require the reference results measured by the baseline"))
    for command in (local, cycle):
        command.add_argument("--repo", required=command is local, type=Path)
        command.add_argument("--dev-set", required=command is local, type=Path)
        command.add_argument("--manifest-sha256", type=_sha256, metavar="SHA256",
                             help=tr("require the exact manifest digest shown by the preview"))
        command.add_argument("--check-cases", "--validar-casos", action="store_true",
                             help=tr("validate A/B cases before opening the profile"))
        command.add_argument("--scope", required=command is local)
        # Existing invocations can still request these checks explicitly.
        command.add_argument("--preserve-complete", "--preservar-completos", action="store_true", default=True,
                             help=tr("reject any candidate that loses a previously complete case"))
        command.add_argument("--no-new-failures", "--sem-novas-falhas", action="store_true", default=True,
                             help=tr("reject any new case failure even when another case recovers"))
        command.add_argument("--require-red-green", "--exigir-red-green", action="store_true",
                             help=tr("require a new pytest file to prove a failure on the baseline and a pass on the candidate"))
        command.add_argument("--preview", "--previa", dest="preview", action="store_true",
                             help=tr("preview locally without submitting requests or running the project"))
        command.add_argument("--format", choices=("text", "json"), default="text",
                             help=tr("JSON is available with --preview only") if command is cycle else None)
        command.add_argument("--target", "--alvo", dest="target", action="append", default=[],
                             help=tr("select a production file in scope. Repeat for more files"))
        command.add_argument("--ledger-dir", type=Path, default=Path(".anaconda"))
        command.add_argument("--deadline", "--prazo", type=float, default=7200.0)
    cycle.add_argument("--max-cycles", "--max-ciclos", type=int, default=3)
    cycle.add_argument("--max-tokens", type=int, default=200_000)
    cycle.add_argument("--max-cost", "--max-custo", type=float, default=5.0)
    cycle.add_argument("--usd-per-mtok", "--usd-por-mtok", type=float, default=usd_per_mtok)
    cycle.add_argument("--max-output", "--max-saida", type=int, default=max_output,
                       help=tr("reserve this many output tokens per cycle"))
    cycle.add_argument("--provider", choices=("claude-code", "codex"), default="claude-code")
    cycle.add_argument("--model")
    cycle.add_argument("--effort", "--esforco", dest="effort", help=tr("reasoning level. Use persistent only with gpt-6.3-astra"))
    cycle.add_argument("--blue", action="store_true")
    cycle.add_argument("--authorized", action="store_true")
    return parser.parse_args(list(argv))


def invalid_options(args, message: str) -> int:
    if args.format == "json":
        print(json.dumps({"status": "invalid", "message": tr(message)}))
    else:
        say(message, file=sys.stderr)
    return 2


_CASE_ERRORS = {
    "invalid_root": "Use a dataset directory without links or junctions.",
    "document_unreadable": "The metadata file is missing or unreadable. Use a regular UTF-8 file.",
    "invalid_record": "Check the JSON object and required fields on this line.",
    "duplicate_id": "Each case ID must appear only once in this file.",
    "empty_cases": "Add at least one case to casos.jsonl.",
    "missing_oracle": "Add a matching record to gabarito.jsonl.",
    "orphan_oracle": "This record has no matching case in casos.jsonl.",
    "invalid_path": "Use a single folder name for the ID and relative paths within each case.",
    "unlisted_target": "Include the target file in the case file list.",
    "file_unreadable": "Check that every listed source is a regular UTF-8 file inside the case directory.",
    "empty_essentials": "Provide at least one essential line for this case.",
    "unlisted_source": "The answer key refers to a file outside the case file list.",
    "invalid_line": "Use whole line numbers from 1 through the last line of the source file.",
}


def show_case_error(error, output_format: str) -> int:
    message = tr(_CASE_ERRORS[error.code])
    if output_format == "json":
        print(json.dumps({"status": "invalid", "reason": error.code, "source": error.source,
                          "line": error.line, "message": message}))
    else:
        location = error.source or ""
        if error.line is not None:
            location += f":{error.line}"
        print(f"{location} · {message}" if location else message, file=sys.stderr)
    return 1


def show_cases(data: dict, output_format: str) -> None:
    if output_format == "json":
        print(json.dumps({"status": "valid", **data}))
    else:
        say(f"A/B cases {data['cases']} · Files {data['files']} · Languages {data['languages']}")
        say(f"Essential lines {data['essential_lines']} · Relevant lines {data['relevant_lines']}")
        say("Case format checked. Use verify to check the manifest.")


def _budget_number(value: float, places: int = 2) -> str:
    """Keep fractional seconds and sub-cent limits visible without scientific notation."""
    shown = f"{value:.{places}f}"
    return shown if float(shown) == value else format(Decimal(str(value)), "f")


def _show_budget(max_cycles, max_tokens, max_cost, deadline) -> None:
    cycles = "1 cycle" if max_cycles == 1 else f"{max_cycles} cycles"
    tokens = "1 token" if max_tokens == 1 else f"{max_tokens} tokens"
    say(f"Budget: up to {cycles}, {tokens}, USD {_budget_number(max_cost)}, "
        f"deadline {_budget_number(deadline, 0)} s.")


_MANDATORY_RULES = {"preserve_complete": True, "no_new_failures": True, "preserve_precision": True,
                    "preserve_case_recall": True, "preserve_case_precision": True,
                    "preserve_case_relevant_recall": True, "prove_new_tests": True}


def _show_rules(rules):
    if rules.get("preserve_complete"):
        say("Every case complete in the baseline must stay complete.")
    if rules.get("no_new_failures"):
        say("No case that ran without errors in the baseline may fail.")
    if rules.get("preserve_case_recall"):
        say("Essential recall must not decrease for any case.")
    if rules.get("preserve_precision"):
        say("Mean precision must not decrease.")
    if rules.get("preserve_case_precision"):
        say("Precision must not decrease for any case.")
    if rules.get("preserve_case_relevant_recall"):
        say("Relevant-line recall must not decrease for any case measured in the baseline.")
    if rules.get("require_red_green"):
        say("RED/GREEN required. New tests must fail on the baseline and pass on the candidate with identical cases.")
    elif rules.get("prove_new_tests"):
        say("New pytest files require RED/GREEN proof with the same cases and parameters.")


def _show_prompt_budget(budget_bytes: int | None, *, file=None) -> None:
    if budget_bytes is not None:
        say(f"A/B prompts are limited to {budget_bytes} UTF-8 bytes.", file=file)


def _show_measurements(count: int, *, file=None) -> None:
    if count > 1:
        say(f"Each revision requires {count} matching local A/B measurements within the time limit.", file=file)


def _pending_reference(digest: str | None) -> dict:
    return {"expected_reference_sha256": digest, "reference_check": "pending"} if digest else {}


def _show_reference(digest: str | None, *, file=None) -> None:
    if digest:
        say(f"Reference check pending until the baseline is measured. Expected SHA-256: {digest}", file=file)


def local_plan(args, local, digest, manifest, new_tests) -> dict:
    return {
        "schema_version": 1, "source": "local_diff", "commit": local.commit,
        "diff_sha256": digest, "manifest_sha256": manifest, "deadline_s": local.timeout_s,
        **({"measurements": args.measurements} if args.measurements > 1 else {}),
        **_pending_reference(args.reference_sha256),
        **({"budget_bytes": args.budget_bytes} if args.budget_bytes is not None else {}),
        "targets": [display_path(path) for path in local.targets],
        "new_tests": [display_path(path) for path in new_tests],
        **_MANDATORY_RULES, "require_red_green": args.require_red_green,
        "provider_calls": 0, "tokens": 0, "cost_usd": 0.0,
    }


def show_local_plan(plan: dict, *, preview: bool) -> None:
    say("Local diff evaluation · no provider calls")
    say(f"Commit: {plan['commit']}")
    print(f"{MANIFEST}: {plan['manifest_sha256']}")
    say(f"Diff SHA-256: {plan['diff_sha256']}")
    _show_reference(plan.get("expected_reference_sha256"))
    say(f"Time limit: {_budget_number(plan['deadline_s'], 0)} s.")
    _show_prompt_budget(plan.get("budget_bytes"))
    _show_measurements(plan.get("measurements", 1))
    for title, key in (("Selected production files:", "targets"), ("New tests:", "new_tests")):
        if plan[key]:
            say(title)
            for path in plan[key]:
                print(f"  - {safe_text(path)}")
    _show_rules(plan)
    if preview:
        say("Preview complete. Nothing was sent or executed.")


def show_local_result(plan: dict, report, output_format: str, *, case_details: list[dict] | None = None) -> int:
    cycle = report.cycles[0] if report.cycles else None
    validated = cycle is not None and cycle.state == "VALIDADO"
    # Only a comparable candidate survives the evaluator, reference and deadline checks.
    if cycle is None or cycle.candidate is None:
        case_details = None
    verified = report.base is not None and "expected_reference_sha256" in plan
    if output_format == "text":
        if verified:
            say("The baseline matches the expected reference results.")
        show_report(report)
        if case_details is not None:
            _show_case_changes(case_details)
    else:
        instability = getattr(cycle, "instability", None)
        base = report.base.to_record() if report.base else None
        candidate = cycle.candidate.to_record() if cycle and cycle.candidate else None
        status = "validated" if validated else "deadline" if report.stop == "prazo" else "rejected"
        print(json.dumps({
            **plan, "status": status, "stop": report.stop,
            **({"reference_check": "verified"} if verified else {}),
            "patch_id": cycle.patch_id if cycle else None, "state": cycle.state if cycle else None,
            "reason": cycle.reason_code if cycle else status,
            "baseline": base, "candidate": candidate, "delta": metric_delta(base, candidate),
            "case_changes": cycle.case_changes if cycle else None,
            **({"instability": instability.to_record()} if instability else {}),
            **({"case_details": case_details} if case_details is not None else {}),
        }, allow_nan=False))
    return 0 if validated else 1


def show_plan(args, preparation, model, budget, manifest, reserve, reserve_cost, projection):
    if args.preview:
        targets = [display_path(path) for path in preparation.targets if not is_test_path(path)]
        tests = [display_path(path) for path in preparation.targets if is_test_path(path)]
        neighbors = [display_path(path) for path in preparation.neighbors]
        if args.format == "json":
            print(json.dumps({
                "status": "preview", "commit": preparation.commit, "manifest_sha256": manifest,
                **({"measurements": args.measurements} if args.measurements > 1 else {}),
                **_pending_reference(args.reference_sha256),
                **({"budget_bytes": args.budget_bytes} if args.budget_bytes is not None else {}),
                **_MANDATORY_RULES,
                **({"require_red_green": True} if args.require_red_green else {}),
                "provider": args.provider, "model": model, "effort": args.effort,
                "targets": targets, "tests": tests, "neighbors": neighbors,
                "allow_send": preparation.policy.allow_send, "budget": budget.to_record(),
                "reservation": {"input_tokens": preparation.estimated_tokens, "max_output_tokens": args.max_output,
                                "tokens": reserve, "cost_usd": reserve_cost},
                "projection": projection,
            }, allow_nan=False))
            return
    if manifest is not None:
        print(f"{MANIFEST}: {manifest}")
    _show_reference(args.reference_sha256)
    if args.preview:
        say("Local RSI cycle preview")
        say(f"Commit: {safe_text(preparation.commit)}")
        say(f"Model: {safe_text(model)} · {args.provider}")
        for title, paths in (("Selected production files:", targets), ("Existing tests in the selection:", tests),
                             ("Related signatures (read-only):", neighbors)):
            if paths:
                say(title)
                for path in paths:
                    print(f"  - {safe_text(path)}")
        say("Submission policy: " + ("allowed" if preparation.policy.allow_send else "blocked") + ".")
    _show_budget(budget.max_cycles, budget.max_tokens, budget.max_cost_usd, budget.timeout_s)
    _show_prompt_budget(args.budget_bytes)
    _show_measurements(args.measurements)
    _show_rules({**_MANDATORY_RULES, "require_red_green": args.require_red_green})
    if args.effort is not None:
        say(f"Requested effort: {safe_text(args.effort)}.")
        if args.effort == "persistent":
            say("Persistent can use more tokens. The budget applies between cycles. "
                "A single response can still exceed the estimate.")
    say(f"Estimate per cycle: ~{reserve} tokens (~{preparation.estimated_tokens} input, up to {args.max_output} output), "
        f"~USD {_budget_number(reserve_cost)}. Provider: {args.provider}.")
    count = projection["cycles"]
    if not count:
        if "max_tokens_previsto" in projection["limits"]:
            say("No proposal fits this budget. The first cycle would exceed --max-tokens.")
        if "max_custo_previsto" in projection["limits"]:
            say("No proposal fits this budget. The first cycle would exceed --max-cost.")
    elif budget.max_cycles > 1:
        say(f"Estimated cycles within budget: {count} of {budget.max_cycles} "
            f"(~{projection['tokens']} tokens, ~USD {_budget_number(projection['cost_usd'])}).")
        if "max_tokens_previsto" in projection["limits"]:
            say("Another reservation would exceed --max-tokens.")
        if "max_custo_previsto" in projection["limits"]:
            say("Another reservation would exceed --max-cost.")
    if args.preview:
        say("Preview complete. Nothing was sent or executed.")


def _metrics(data: dict | None, *, label: str = "") -> None:
    if not data:
        return

    def score(key):
        return f"{data[key]:.9f}".rstrip("0").rstrip(".")

    parts = [label] if label else []
    if "completos" in data or "casos" in data:
        parts.append(tr(f"Complete cases {data.get('completos', '?')}/{data.get('casos', '?')}"))
    if "recall_essencial" in data:
        parts.append(tr(f"essential recall {score('recall_essencial')}"))
    if "precisao" in data:
        parts.append(tr(f"precision {score('precisao')}"))
    if "bytes" in data:
        parts.append(f"{data['bytes']} bytes")
    if "falhas" in data:
        parts.append(tr(f"failures {data['falhas']}"))
    print("    " + " · ".join(parts))


def _points(value: float) -> str:
    # Fractions are compared to nine decimal places, so keep seven in percentage points.
    magnitude = f"{abs(value) * 100:.7f}".rstrip("0").rstrip(".")
    sign = "+" if value > 0 else "-" if value < 0 else ""
    return sign + tr(f"{magnitude} pp")


def baseline_notice(commit: str, digest: str, duration: float, isolation: str, budget_bytes: int | None = None,
                    measurements: int = 1, reference_sha256: str | None = None) -> None:
    say("This runs code from the selected commit in a disposable worktree. No provider is used.", file=sys.stderr)
    say(isolation, file=sys.stderr)
    say(f"Commit: {commit}", file=sys.stderr)
    print(f"{MANIFEST}: {digest}", file=sys.stderr)
    say(f"Baseline deadline: {_budget_number(duration, 0)} s.", file=sys.stderr)
    _show_prompt_budget(budget_bytes, file=sys.stderr)
    _show_measurements(measurements, file=sys.stderr)
    _show_reference(reference_sha256, file=sys.stderr)


def _case_metrics(case: dict, label: str = "") -> None:
    _metrics({"recall_essencial": case["recall"], "precisao": case["precision"],
              "bytes": case["bytes"], "falhas": int(case["failed"])}, label=label)
    if "relevant_recall" in case:
        say(f"Relevant-line recall {100 * case['relevant_recall']:.2f}%")
    if "prompt_bytes" in case:
        say(f"Prompt uses {case['prompt_bytes']} bytes with {case['remaining_bytes']} bytes remaining.")


def _show_case_changes(changes: list[dict]) -> None:
    if not changes:
        say("No individual case metrics changed.")
    for case in changes:
        before, after = case["baseline"], case["candidate"]
        say(f"casos.jsonl line {case['line']} · missing essential lines "
            f"{before['missing_lines']} → {after['missing_lines']} of {case['essential_lines']}")
        _case_metrics(before, tr("Baseline metrics"))
        _case_metrics(after, tr("Candidate metrics"))


def show_baseline(report: dict, output_format: str) -> None:
    if output_format == "json":
        print(json.dumps(report, allow_nan=False))
        return
    say("Baseline metrics")
    _metrics(report["metrics"])
    for case in report.get("case_details", ()):
        say(f"casos.jsonl line {case['line']} · missing essential lines {case['missing_lines']}/{case['essential_lines']}")
        _case_metrics(case)
    say(f"Evaluator SHA-256: {report['evaluator_sha256']}")
    say(f"Reference results SHA-256: {report['reference_sha256']}")
    if report.get("reference_check") == "verified":
        say("The baseline matches the expected reference results.")
    if report["status"] == "failed":
        print(report["message"])
    else:
        say("Local measurement complete. No proposal or journal entry was created.")


def _change(delta: dict | None, *, comparison: bool = False) -> None:
    if delta is None:
        return
    if not any(delta.values()):
        say("    Identical metrics." if comparison else "    No change from baseline.")
        return
    complete, size, failed = (f"{delta[key]:+d}" if delta[key] else "0" for key in ("completos", "bytes", "falhas"))
    recall, precision = _points(delta["recall_essencial"]), _points(delta["precisao"])
    heading = "Change between measurements" if comparison else "Change from baseline"
    say(f"    {heading} · complete cases {complete} · essential recall {recall} "
        f"· precision {precision} · {size} bytes · failures {failed}")


def _paired_counts(changes: dict | None) -> None:
    if changes:
        say(f"    Newly complete {changes['completed']} · Lost {changes['lost']} · "
            f"New failures {changes['new_failures']} · Recovered {changes['recovered']}")


def _inspect(patch_id: str) -> None:
    say(f"    Inspect in the same profile with /patches {safe_text(patch_id)}")


def _usage(tokens: int | None, cost: float | None, *, indent: str = "") -> None:
    if tokens is not None and cost is not None:
        say(f"{indent}Recorded usage: {tokens} tokens · USD {_budget_number(cost)}")
    elif tokens is not None:
        say(f"{indent}Recorded usage: {tokens} tokens")
    elif cost is not None:
        say(f"{indent}Recorded usage: USD {_budget_number(cost)}")


def show_changes(data: dict, changed: bool) -> None:
    say("The dataset differs from its manifest." if changed else "Development dataset verified.")
    print(f"{MANIFEST}: {data['manifest_sha256']}")
    say(f"Files now {data['files']} · Unchanged {data['unchanged']} · Added {data['added']} "
        f"· Removed {data['removed']} · Modified {data['modified']}")
    if changed:
        say("Review the changes before replacing the manifest.")


def show_runs(page: dict) -> None:
    if not page["runs"]:
        say("No RSI runs on this page.")
        return
    states = {"finished": tr("Run finished"), "aborted": tr("Run aborted"),
              "incomplete": tr("No recorded end, final usage unknown")}
    for run in page["runs"]:
        details = [f"--run {run['start_seq']}", states[run["state"]]]
        if run["started_at"]:
            details.append(run["started_at"])
        if run["commit"]:
            details.append(run["commit"][:12])
        print("  " + " · ".join(details))
        say(f"    Cycles {run['cycles']} · validated {run['validated']} · rejected {run['rejected']}")
        _usage(run["tokens"], run["cost_usd"], indent="    ")
    if page["next_before"] is not None:
        say(f"See earlier runs with --runs --before {page['next_before']}.")


COMPARISON_ERRORS = {
    "not_found": "Select two journal entries for a run start, baseline or cycle.",
    "missing_baseline": "The selected entry has no matching baseline.",
    "ambiguous_baseline": "The selected run has multiple baseline entries.",
    "missing_identity": "The journal lacks a valid commit, measurement identity or candidate decision.",
    "manifest_mismatch": "The measurements use different dataset manifests.",
    "evaluator_mismatch": "The measurements use different evaluators.",
    "budget_mismatch": "The measurements use different A/B prompt budgets.",
    "reference_mismatch": "The measurements use different reference results or byte budgets.",
    "baseline_mismatch": "The cycle does not repeat the baseline of its run.",
    "missing_metrics": "The selected entry has missing or invalid metrics.",
    "cases_mismatch": "Both measurements need the same positive number of cases.",
}


def show_comparison(comparison: dict) -> None:
    left, right = comparison["from"], comparison["to"]
    say(f"RSI measurements {left['seq']} → {right['seq']}")
    for item in (left, right):
        label = tr("Baseline metrics") if item["kind"] == "baseline" else tr("Candidate metrics")
        details = [str(item["seq"]), label, f"--run {item['start_seq']}", item["commit"][:12]]
        if item["kind"] == "candidate":
            details.extend((item["patch_id"] or "?", item["state"]))
        print("  " + " · ".join(details))
        _show_prompt_budget(item.get("budget_bytes"))
        if item.get("source") == "local_diff":
            say(f"Local diff SHA-256: {item['diff_sha256']}")
        elif "diff_sha256" in item:
            say(f"Diff SHA-256: {item['diff_sha256']}")
        _metrics(item["metrics"])
    _change(comparison["delta"], comparison=True)


def show_run(run: dict) -> None:
    start = run["start_seq"]
    if run["state"] == "finished":
        say(f"RSI run {start} finished. Stop reason: {run['stop'] or '?'}.")
    elif run["state"] == "aborted":
        say(f"RSI run {start} aborted. Error: {run['error'] or '?'}.")
    else:
        say(f"RSI run {start} has no recorded end. Final usage is unknown.")
    if run["started_at"]:
        say(f"Started at {run['started_at']}")
    if run["ended_at"]:
        say(f"Ended at {run['ended_at']}")
    if run["commit"]:
        say(f"Commit: {run['commit']}")
    if run["manifest_sha256"]:
        print(f"{MANIFEST}: {run['manifest_sha256']}")
    budget = run["budget"]
    if run.get("source") == "local_diff":
        say(f"Local diff SHA-256: {run['diff_sha256']}")
        if budget and "prazo_s" in budget:
            say(f"Time limit: {_budget_number(budget['prazo_s'], 0)} s.")
    if budget and {"max_ciclos", "max_tokens", "max_custo_usd", "prazo_s"} <= budget.keys():
        _show_budget(budget["max_ciclos"], budget["max_tokens"], budget["max_custo_usd"], budget["prazo_s"])
    _show_measurements(run.get("measurements", 1))
    if run["baseline"]:
        say("Baseline metrics")
        _show_prompt_budget(run.get("budget_bytes"))
        _metrics(run["baseline"])
    _show_rules(run)
    say(f"Cycles {run['cycles']} · validated {run['validated']} · rejected {run['rejected']}")
    _usage(run["tokens"], run["cost_usd"])
    if run["cycles"] != run["recorded_cycles"]:
        say(f"Cycle entries in the journal: {run['recorded_cycles']}.")
    shown = len(run["recent"])
    if run["recorded_cycles"] > shown:
        say("Showing the last cycle. Adjust with --limit." if shown == 1 else
            f"Showing the last {shown} cycles. Adjust with --limit.")
    for row in run["recent"]:
        print(f"  {row['seq']:>4} {row['patch_id'] or '?'} {row['state'] or '?'}")
        if row.get("reason"):
            print(f"    {tr('Reason')}: {row['reason']}")
        _usage(row["tokens"], row["cost_usd"], indent="    ")
        _metrics(row["candidate"])
        _change(row["delta"])
        _paired_counts(row.get("case_changes"))
        if row["patch_id"] and row["state"] == "VALIDADO":
            _inspect(row["patch_id"])
    if "attempts" in run:
        _show_attempts(run["attempts"])


def _show_attempts(attempts: dict) -> None:
    say(f"Attempts {attempts['total']} · with a cycle {attempts['with_cycle']} · without a cycle {attempts['without_cycle']}")
    if attempts["unmatched_cycles"]:
        say(f"Cycle entries without a matching attempt: {attempts['unmatched_cycles']}.")
    shown = len(attempts["recent"])
    if shown < attempts["total"]:
        say("Showing the last attempt. Adjust with --limit." if shown == 1 else
            f"Showing the last {shown} attempts. Adjust with --limit.")
    for row in attempts["recent"]:
        seq, calls = row["cycle_seq"], row["provider_calls"]
        link = tr(f"Cycle entry {seq}") if seq is not None else tr("No matching cycle")
        print(f"  {row['patch_id']} {row['state'] or '?'} · {link}")
        if calls is not None:
            say(f"    Provider calls: {calls}")
        _usage(row["tokens"], row["cost_usd"], indent="    ")


def show_report(report) -> None:
    if report.base is None:
        say("The RSI deadline expired before baseline evaluation finished. No proposal was requested.")
        return
    say(f"Stopped: {report.stop}.")
    _usage(report.tokens, report.cost_usd)
    say("Baseline metrics")
    baseline = report.base.to_record()
    _metrics(baseline)
    if report.stop == "max_tokens_previsto":
        say(f"The next request was not sent. Reserving ~{report.reserve_tokens} tokens would exceed --max-tokens.")
    elif report.stop == "max_custo_previsto":
        say(f"The next request was not sent. Reserving ~USD {_budget_number(report.reserve_cost_usd)} would exceed --max-cost.")
    for cycle in report.cycles:
        reason = safe_text("; ".join(map(tr, cycle.reasons))[:200])
        print(f"  {safe_text(cycle.patch_id)} {safe_text(cycle.state)} {reason}")
        if instability := getattr(cycle, "instability", None):
            say(instability.notice())
        if cycle.candidate is not None:
            candidate = cycle.candidate.to_record()
            _metrics(candidate)
            _change(metric_delta(baseline, candidate))
            _paired_counts(cycle.case_changes)
        if cycle.state == "VALIDADO":
            _inspect(cycle.patch_id)
    if any(c.state == "VALIDADO" for c in report.cycles):
        say("Accepted patches remain validated. Review each diff before using /apply PATCH_ID.")
    else:
        say("No patch was validated in this run.")
