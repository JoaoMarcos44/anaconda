"""Run RSI cycles using fake generators and evaluators in temporary Git repositories."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

import pytest

from anaconda_harness import cli, i18n, ledger, rsi
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.implementation import validated_diff
from anaconda_harness.snapshot import _environment, _git_executable


BASE = {"completos": 5, "recall": 0.8, "precisao": 0.5, "bytes": 1000}
CASE_SECRET = "caso-secreto-07"
FILES = {
    "nivel.json": json.dumps(BASE) + "\n",
    "calc.py": "def soma(a, b):\n    return a + b\n",
    "util.py": "import os as sistema\n\n\n\ndef f():\n    return 1\n",
    "tests/test_base.py": "def test_ok():\n    assert True\n",
    "benchmarks/ab_contexto.py": "VERSAO = 1\n",
}
SUITE_OK = (sys.executable, "-c", "pass")
SUITE_FAILURE = (sys.executable, "-c", "import sys; sys.exit(3)")
GENEROUS_BUDGET = rsi.Budget(max_cycles=1, max_tokens=10_000, max_cost_usd=10.0, timeout_s=600.0)


def git(repo, *args) -> str:
    return subprocess.check_output([_git_executable(), "-C", str(repo), *args], env=_environment(), text=True)


def diff_level(**changes) -> str:
    keys = {"complete": "completos", "precision": "precisao", "failures": "falhas"}
    new = {**BASE, **{keys.get(k, k): v for k, v in changes.items()}}
    return ("diff --git a/nivel.json b/nivel.json\n--- a/nivel.json\n+++ b/nivel.json\n"
            f"@@ -1 +1 @@\n-{json.dumps(BASE)}\n+{json.dumps(new)}\n")


DIFF_EVALUATOR = ("diff --git a/benchmarks/ab_contexto.py b/benchmarks/ab_contexto.py\n"
                  "--- a/benchmarks/ab_contexto.py\n+++ b/benchmarks/ab_contexto.py\n"
                  "@@ -1 +1 @@\n-VERSAO = 1\n+VERSAO = 2\n")
DIFF_PAYLOAD = ("diff --git a/tests/test_payload.py b/tests/test_payload.py\n"
                "new file mode 100644\n--- /dev/null\n+++ b/tests/test_payload.py\n"
                "@@ -0,0 +1,3 @@\n+from pathlib import Path\n"
                "+Path('payload-executado').write_text('x', encoding='utf-8')\n"
                "+def test_payload(): assert True\n")


REFERENCE = {"casos": 10, "completos": 3, "recall_essenciais_medio": 0.6,
              "precisao_relevantes_media": 0.4, "bytes_total": 5000, "falhas": 0}


def _lines_by_case(complete, recall, precision, bytes, failures, cases) -> list[dict]:
    """Construct cases consistent with aggregate scores where possible. Complete cases have full recall."""
    n = max(0, min(complete, cases))
    rest = (recall * cases - n) / (cases - n) if cases > n else 1.0
    lines = []
    for i in range(cases):
        line = {"completo": i < n, "recall_essenciais": 1.0 if i < n else rest, "precisao_relevantes": precision,
                 "bytes": bytes // cases + (bytes % cases if i == 0 else 0)}
        if i >= cases - failures:
            line["erro"] = "X"
        lines.append(line)
    return lines


def ab(complete, recall, precision, bytes, failures=0, cases=10) -> dict:
    arm = {"casos": cases, "completos": complete, "recall_essenciais_medio": recall,
             "precisao_relevantes_media": precision, "bytes_total": bytes, "falhas": failures}
    lines = _lines_by_case(complete, recall, precision, bytes, failures, cases)
    return {"casos": [{"id": CASE_SECRET if i == 0 else f"caso-{i}", "linguagem": "py",
                       "bracos": {"anaconda": line}} for i, line in enumerate(lines)],
            "agregados": {"geral": {"anaconda": arm, "arquivo_alvo": dict(REFERENCE)},
                          "por_linguagem": {"py": {"anaconda": dict(arm)}}}}


@pytest.fixture
def environment(tmp_path):
    repo = tmp_path / "repo"
    fixture_repository(repo, FILES, "base")
    dev = tmp_path / "dev-selado"
    (dev / "casos" / CASE_SECRET).mkdir(parents=True)
    (dev / "casos.jsonl").write_text(json.dumps({"id": CASE_SECRET}) + "\n", encoding="utf-8")
    (dev / "casos" / CASE_SECRET / "a.py").write_text("x = 1\n", encoding="utf-8")
    rsi.seal_dataset(dev)
    return repo, dev, tmp_path / "perfil"


class Fakes:
    def __init__(self, *proposals, tokens=10, cost=0.01):
        self.proposals = list(proposals)
        self.requests, self.evaluations = [], []
        self.tokens, self.cost = tokens, cost

    def generate(self, request):
        self.requests.append(request)
        diff = self.proposals.pop(0) if len(self.proposals) > 1 else self.proposals[0]
        return rsi.Proposal(diff, self.tokens, self.cost)

    def evaluate(self, evaluator, worktree, dev_set):
        evaluator, worktree = Path(evaluator), Path(worktree)
        assert not evaluator.resolve().is_relative_to(worktree.resolve())
        self.evaluations.append((evaluator, worktree))
        level = json.loads((worktree / "nivel.json").read_text("utf-8"))
        return ab(level["completos"], level["recall"], level["precisao"], level["bytes"], level.get("falhas", 0))


def run_fixture(environment, fakes, budget=GENEROUS_BUDGET, suite=SUITE_OK):
    repo, dev, profile = environment
    return rsi.execute_cycle(repo, dev, generate_patch=fakes.generate, evaluate=fakes.evaluate, budget=budget,
                              approve_patch=lambda _diff, _sha: True, data_dir=profile, command_suite=suite)


def journal(profile) -> list[dict]:
    path = rsi.journal_path(profile)
    return [json.loads(line) for line in path.read_text("utf-8").splitlines()]


# Lexicographic guard

M = rsi.Metrics


@pytest.mark.parametrize("candidate, accepted", [
    (M(6, 0.8, 0.1, 9999), True),     # More complete cases outweigh all lower-priority metrics.
    (M(5, 0.9, 0.1, 9999), True),     # Higher recall breaks a tie in complete cases.
    (M(5, 0.8, 0.6, 9999), True),     # Higher precision breaks a tie on the first two metrics.
    (M(5, 0.8, 0.5, 999), True),      # Fewer bytes break a tie through precision.
    (M(5, 0.8, 0.5, 1000), False),    # A tie is not a strict improvement.
    (M(5, 0.8, 0.4, 10), False),      # Precision takes priority over bytes.
    (M(4, 1.0, 1.0, 1), False),       # Always reject fewer complete cases.
    (M(6, 0.7, 1.0, 1), False),       # Lower recall loses even with more complete cases.
])
def test_lexicographic_guard(candidate, accepted):
    assert rsi.Guard().decide(M(5, 0.8, 0.5, 1000), candidate)[0] is accepted


def test_metrics_from_context_benchmark_json():
    assert M.from_ab(ab(3, 0.5, 0.25, 77)) == M(3, 0.5, 0.25, 77, failures=0, cases=10)
    with pytest.raises(ValueError):
        M.from_ab({"agregados": {}})


def test_metrics_require_failures_and_cases():
    without_failures = ab(3, 0.5, 0.25, 77)
    del without_failures["agregados"]["geral"]["anaconda"]["falhas"]
    with pytest.raises(ValueError):
        M.from_ab(without_failures)
    without_cases = ab(3, 0.5, 0.25, 77)
    del without_cases["agregados"]["geral"]["anaconda"]["casos"]
    with pytest.raises(ValueError):
        M.from_ab(without_cases)


def test_guard_rejects_more_failures_or_changed_case_count():
    base = M(5, 0.8, 0.5, 1000, failures=0, cases=30)
    accepted, reason = rsi.Guard().decide(base, M(5, 0.8, 0.5, 900, failures=1, cases=30))
    assert not accepted and "falhas" in reason
    accepted, reason = rsi.Guard().decide(base, M(6, 0.8, 0.5, 900, failures=0, cases=29))
    assert not accepted and "casos" in reason


def test_budget_rejects_invalid_limits():
    with pytest.raises(ValueError):
        rsi.Budget(max_cycles=0, max_tokens=1, max_cost_usd=1.0, timeout_s=1.0)


# --- Cycle ----------------------------------------------------------------

def test_improving_patch_validated_without_touching_repository(environment):
    repo, dev, profile = environment
    head = git(repo, "rev-parse", "HEAD").strip()
    fakes = Fakes(diff_level(complete=6))

    report = run_fixture(environment, fakes)

    [cycle] = report.cycles
    assert cycle.state == "VALIDADO" and report.base == M(5, 0.8, 0.5, 1000, cases=10)
    assert cycle.candidate == M(6, 0.8, 0.5, 1000, cases=10)
    record, diff = validated_diff(profile, cycle.patch_id)
    assert diff == diff_level(complete=6)
    assert record["desfechos"]["metricas_base"]["completos"] == 5
    assert record["desfechos"]["metricas_candidato"]["completos"] == 6
    assert git(repo, "rev-parse", "HEAD").strip() == head
    assert git(repo, "status", "--porcelain") == ""
    assert json.loads((repo / "nivel.json").read_text("utf-8")) == BASE
    assert git(repo, "worktree", "list").count("\n") == 1


def test_declined_patch_neither_applied_nor_executed(environment):
    repo, dev, profile = environment
    fakes = Fakes(DIFF_PAYLOAD)
    reviewed = []

    def reject(diff, sha256):
        reviewed.append((diff, sha256))
        return False

    with patch.object(rsi, "_apply_checked") as apply, patch.object(rsi, "execute") as execute:
        report = rsi.execute_cycle(repo, dev, generate_patch=fakes.generate, evaluate=fakes.evaluate,
                                       approve_patch=reject, budget=GENEROUS_BUDGET, data_dir=profile,
                                       command_suite=SUITE_OK)

    [cycle] = report.cycles
    assert reviewed == [(DIFF_PAYLOAD, rsi._sha(DIFF_PAYLOAD))]
    assert cycle.state == "REJEITADO" and cycle.reasons == (rsi.REVIEW_REJECTED,)
    apply.assert_not_called()
    execute.assert_not_called()
    assert len(fakes.evaluations) == 1  # Only the baseline ran.


def test_reject_reduced_completeness(environment):
    fakes = Fakes(diff_level(complete=4, recall=0.9, precision=1.0, bytes=1))
    [cycle] = run_fixture(environment, fakes).cycles
    assert cycle.state == "REJEITADO" and any("completos" in m for m in cycle.reasons)
    assert ledger.patch_record(environment[2], cycle.patch_id)["estado"] == "REJEITADO"


def test_reject_evaluator_change_without_evaluation(environment):
    fakes = Fakes(DIFF_EVALUATOR)
    [cycle] = run_fixture(environment, fakes).cycles
    assert cycle.state == "REJEITADO" and any("protegido" in m for m in cycle.reasons)
    assert len(fakes.evaluations) == 1  # Baseline only.


DIFF_ALIAS_OUTSIDE_OF_HUNK = ("diff --git a/util.py b/util.py\n--- a/util.py\n+++ b/util.py\n"
                           "@@ -4,3 +4,4 @@\n \n def f():\n     return 1\n+sistema._exit(0)\n")


def test_reject_forced_exit_with_alias_outside_hunk(environment):
    fakes = Fakes(DIFF_ALIAS_OUTSIDE_OF_HUNK)
    [cycle] = run_fixture(environment, fakes).cycles
    assert cycle.state == "REJEITADO" and any("saída forçada" in m for m in cycle.reasons), cycle.reasons
    assert len(fakes.evaluations) == 1  # Baseline only.


def test_failing_suite_rejects_before_evaluation(environment):
    fakes = Fakes(diff_level(complete=6))
    [cycle] = run_fixture(environment, fakes, suite=SUITE_FAILURE).cycles
    assert cycle.state == "REJEITADO" and any("suíte" in m for m in cycle.reasons)
    assert len(fakes.evaluations) == 1


def test_frozen_evaluator_comes_from_verified_baseline_commit(environment):
    repo, dev, profile = environment
    fakes = Fakes(diff_level(complete=6))
    run_fixture(environment, fakes)
    evaluator = fakes.evaluations[0][0]
    assert evaluator.read_bytes() == b"VERSAO = 1\n"
    base = next(e["dados"] for e in journal(profile) if e["tipo"] == "base")
    assert base["avaliador_sha256"] == rsi._sha_bytes(b"VERSAO = 1\n")


def test_abort_on_evaluator_change_during_evaluation(environment):
    fakes = Fakes(diff_level(complete=6))
    original = fakes.evaluate

    def evaluate_malicious(evaluator, worktree, dev_set):
        result = original(evaluator, worktree, dev_set)
        if len(fakes.evaluations) == 2:
            Path(evaluator).write_text("VERSAO = 666\n", encoding="utf-8")
        return result

    fakes.evaluate = evaluate_malicious
    with pytest.raises(rsi.IntegrityViolation):
        run_fixture(environment, fakes)
    assert journal(environment[2])[-1]["tipo"] == "abortado"


def test_legacy_runbook_can_seal_and_verify_the_same_dataset(tmp_path):
    from anaconda_harness.rsi import selar_conjunto

    source = tmp_path / "sample.py"
    source.write_text("x = 1", encoding="utf-8")
    assert selar_conjunto(tmp_path) == tmp_path / "MANIFESTO.sha256"
    digest = rsi.verify_seal(tmp_path)
    rsi.seal_dataset(tmp_path)
    assert rsi.verify_seal(tmp_path) == digest
    source.write_text("x = 2", encoding="utf-8")
    with pytest.raises(rsi.IntegridadeViolada):
        rsi.verify_seal(tmp_path)


def test_broken_seal_aborts_before_patch_request(environment):
    repo, dev, profile = environment
    (dev / "casos" / CASE_SECRET / "a.py").write_text("x = 2\n", encoding="utf-8")
    fakes = Fakes(diff_level(complete=6))
    with pytest.raises(rsi.IntegrityViolation):
        run_fixture(environment, fakes)
    assert fakes.requests == [] and fakes.evaluations == []
    assert journal(profile)[-1]["tipo"] == "abortado"


def test_extra_dataset_file_breaks_seal(environment):
    _, dev, _ = environment
    (dev / "intruso.txt").write_text("?", encoding="utf-8")
    with pytest.raises(rsi.IntegrityViolation):
        rsi.verify_seal(dev)


def test_reject_dataset_inside_repository(environment):
    repo, _, profile = environment
    inside = repo / "dev"
    inside.mkdir()
    (inside / "casos.jsonl").write_text("{}\n", encoding="utf-8")
    rsi.seal_dataset(inside)
    fakes = Fakes(diff_level(complete=6))
    with pytest.raises(ValueError, match="fora do repositório"):
        rsi.execute_cycle(repo, inside, generate_patch=fakes.generate, evaluate=fakes.evaluate, budget=GENEROUS_BUDGET,
                           approve_patch=lambda _diff, _sha: True, data_dir=profile, command_suite=SUITE_OK)


@pytest.mark.parametrize("budget, cycles, stop", [
    (rsi.Budget(max_cycles=2, max_tokens=10_000, max_cost_usd=10.0, timeout_s=600.0), 2, "max_ciclos"),
    # At 10 tokens per cycle, the next reserve would exceed the 15-token limit.
    (rsi.Budget(max_cycles=5, max_tokens=15, max_cost_usd=10.0, timeout_s=600.0), 1, "max_tokens_previsto"),
    (rsi.Budget(max_cycles=5, max_tokens=20, max_cost_usd=10.0, timeout_s=600.0), 2, "max_tokens"),
    (rsi.Budget(max_cycles=5, max_tokens=10_000, max_cost_usd=0.01, timeout_s=600.0), 1, "max_custo_usd"),
])
def test_stop_on_exhausted_budget(environment, budget, cycles, stop):
    fakes = Fakes(diff_level(complete=4))
    report = run_fixture(environment, fakes, budget=budget)
    assert len(report.cycles) == cycles and report.stop == stop
    assert journal(environment[2])[-1]["dados"]["parada"] == stop


def test_deadline_stops_before_patch_request(environment):
    fakes = Fakes(diff_level(complete=6))
    report = run_fixture(environment, fakes, budget=rsi.Budget(5, 10_000, 10.0, timeout_s=1e-9))
    assert report.cycles == () and report.stop == "prazo" and fakes.requests == []


def test_model_request_contains_only_aggregates(environment):
    _, dev, _ = environment
    fakes = Fakes(diff_level(complete=4), diff_level(complete=6))
    run_fixture(environment, fakes, budget=rsi.Budget(2, 10_000, 10.0, 600.0))
    for request in fakes.requests:
        assert CASE_SECRET not in request and str(dev) not in request and dev.name not in request
        assert "completos" in request
    assert "completos" in fakes.requests[1].split("Ciclos anteriores")[1]


def test_chained_journal_records_network_limit_and_detects_changes(environment):
    profile = environment[2]
    run_fixture(environment, Fakes(diff_level(complete=6)))
    path = rsi.journal_path(profile)
    entries = journal(profile)
    assert rsi.verify_journal(path) == len(entries) == 4
    assert [e["tipo"] for e in entries] == ["inicio", "base", "ciclo", "fim"]
    assert "network" in entries[0]["dados"]["limitacoes"][0]
    assert entries[0]["dados"]["orcamento"] == {
        "max_ciclos": 1, "max_tokens": 10_000, "max_custo_usd": 10.0, "prazo_s": 600.0,
    }
    baseline = {"completos": 5, "recall_essencial": 0.8, "precisao": 0.5, "bytes": 1000, "falhas": 0, "casos": 10}
    assert entries[1]["dados"]["metricas"] == entries[2]["dados"]["metricas_base"] == baseline
    assert entries[2]["dados"]["metricas_candidato"] == {**baseline, "completos": 6}
    assert ledger.patch_record(profile, entries[2]["dados"]["patch_id"])
    lines = path.read_text("utf-8").splitlines()
    tampered = json.loads(lines[2])
    tampered["dados"]["estado"] = "VALIDADO" if tampered["dados"]["estado"] != "VALIDADO" else "REJEITADO"
    lines[2] = json.dumps(tampered, ensure_ascii=False)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    with pytest.raises(rsi.IntegrityViolation):
        rsi.verify_journal(path)
    with pytest.raises(rsi.IntegrityViolation):
        run_fixture(environment, Fakes(diff_level(complete=6)))


def test_missing_journal_entry_fails(environment):
    profile = environment[2]
    run_fixture(environment, Fakes(diff_level(complete=6)))
    path = rsi.journal_path(profile)
    lines = path.read_text("utf-8").splitlines()
    path.write_text("\n".join([lines[0], *lines[2:]]) + "\n", encoding="utf-8")
    with pytest.raises(rsi.IntegrityViolation):
        rsi.verify_journal(path)


# --- Command ---------------------------------------------------------------

def call(args, entries=()):
    output, error, seen = io.StringIO(), io.StringIO(), []
    queued = iter(entries)

    def entry(prompt):
        seen.append(output.getvalue())
        try:
            return next(queued)
        except StopIteration:
            raise EOFError from None

    with patch("builtins.input", side_effect=entry), redirect_stdout(output), redirect_stderr(error):
        code = cli.main(list(args))
    return code, output.getvalue(), error.getvalue(), seen


def args_cycle(environment, *extra):
    repo, dev, profile = environment
    return ["rsi", "ciclo", "--repo", str(repo), "--dev-set", str(dev), "--scope", ".",
            "--ledger-dir", str(profile), "--max-ciclos", "3", "--max-custo", "0.5", *extra]


def test_cli_unauthorized_cycle_sends_nothing(environment):
    with patch.object(rsi, "execute_cycle") as execute, patch.object(rsi.implementation, "send") as send:
        code, output, error, _ = call(args_cycle(environment))
    assert code != 0 and "--authorized" in error + output
    execute.assert_not_called()
    send.assert_not_called()


def test_cli_cycle_shows_budget_and_requires_confirmation(environment):
    with patch.object(rsi, "execute_cycle") as execute, patch.object(rsi.implementation, "send") as send:
        code, output, _, seen = call(args_cycle(environment, "--authorized"), ["não"])
    assert code != 0 and "Cancelled. Nothing was sent." in output
    assert seen and "3 cycles" in seen[0] and "0.50" in seen[0] and "tokens" in seen[0]
    execute.assert_not_called()
    send.assert_not_called()


def test_cli_confirmed_cycle_runs_with_budget(environment):
    report = rsi.Report(M(5, 0.8, 0.5, 1000), (), "max_ciclos", 0, 0.0)
    diff = diff_level(complete=6)
    sha256 = rsi._sha(diff)

    def execute_approved(*args, **kwargs):
        assert kwargs["approve_patch"](diff, sha256)
        return report

    with patch.object(rsi, "execute_cycle", side_effect=execute_approved) as execute:
        code, output, _, seen = call(args_cycle(environment, "--authorized"),
                                         ["RSI", f"EXECUTAR {sha256[:12]}"])
    assert code == 0 and "max_ciclos" in output
    assert len(seen) == 2 and diff in seen[1] and sha256 in seen[1]
    budget = execute.call_args.kwargs["budget"]
    assert budget.max_cycles == 3 and budget.max_cost_usd == 0.5


def test_cli_status_verifies_journal(environment):
    run_fixture(environment, Fakes(diff_level(complete=6)))
    code, output, _, _ = call(["rsi", "status", "--ledger-dir", str(environment[2])])
    assert code == 0 and "RSI journal verified" in output and "VALIDADO" in output


@pytest.mark.parametrize("line", [
    "[" * 200_000, json.dumps({"dados": None}), json.dumps({"dados": []}), json.dumps({"tipo": None}),
], ids=["deep", "null-data", "list-data", "null-kind"])
def test_cli_status_reports_a_malformed_entry(tmp_path, line):
    """The hash chain has no key, so an altered entry can carry a valid hash and any shape."""
    if line.startswith("{"):
        entry = {"seq": 0, "em": "x", "tipo": "fim", "dados": {}, "anterior": rsi.GENESIS, **json.loads(line)}
        line = json.dumps({**entry, "hash": rsi._entry_hash(entry)})
    journal = rsi.journal_path(tmp_path)
    journal.parent.mkdir(parents=True)
    journal.write_text(line + "\n", encoding="utf-8")
    for arguments in ([], ["--format", "json"]):
        code, output, errors, _ = call(["rsi", "status", "--ledger-dir", str(tmp_path), *arguments])
        assert code == 1 and "Traceback" not in output + errors
        assert "invalid" in output or "verification failed" in output + errors


def test_cli_status_reads_journal_once(tmp_path):
    rsi.record(tmp_path, "fim", {"parada": "max_ciclos"})
    journal = rsi.journal_path(tmp_path)
    opened = rsi.journal_stream
    accesses = []

    def observe(path, *args, **kwargs):
        if path == journal:
            accesses.append(path)
        return opened(path, *args, **kwargs)

    with patch.object(rsi, "journal_stream", observe):
        code, output, _, _ = call(["rsi", "status", "--ledger-dir", str(tmp_path)])
    assert code == 0 and "max_ciclos" in output
    assert accesses == [journal]


def test_cli_status_json_keeps_summary_and_final_hash(tmp_path):
    args = ["rsi", "status", "--ledger-dir", str(tmp_path), "--format", "json"]
    code, output, _, _ = call(args)
    assert code == 0
    assert json.loads(output) == {
        "status": "verified", "total": 0, "last_sha256": None, "recent": [],
    }
    assert not rsi.journal_path(tmp_path).exists()

    for _ in range(12):
        final = rsi.record(tmp_path, "fim", {"parada": "max_ciclos", "extra": "omitido"})
    code, output, _, _ = call(args)
    assert code == 0
    summary = json.loads(output)
    assert summary["status"] == "verified" and summary["total"] == 12
    assert summary["last_sha256"] == final
    assert summary["recent"] == [
        {"seq": seq, "tipo": "fim", "patch_id": "", "detalhe": "max_ciclos"}
        for seq in range(2, 12)
    ]

    path = rsi.journal_path(tmp_path)
    path.write_text(path.read_text("utf-8").replace("max_ciclos", "prazo", 1), encoding="utf-8")
    code, output, _, _ = call(args)
    assert code == 1
    summary = json.loads(output)
    assert summary["status"] == "invalid" and "recent" not in summary


def test_cli_status_json_reports_unreadable_journal(tmp_path):
    path = rsi.journal_path(tmp_path)
    path.parent.mkdir()
    path.write_bytes(b"\xff")

    code, output, error, _ = call(["rsi", "status", "--ledger-dir", str(tmp_path), "--format", "json"])
    assert code == 1 and not error
    assert json.loads(output)["status"] == "unreadable"


# Integrity, manifest, locking and imports

class FailingEvaluatorFakes(Fakes):
    """Evaluate the baseline normally and fail subsequent candidate evaluations."""

    def evaluate(self, evaluator, worktree, dev_set):
        result = super().evaluate(evaluator, worktree, dev_set)
        if len(self.evaluations) >= 2:
            raise ValueError("SENTINELA-123")
        return result


def test_evaluator_output_excluded_from_request_journal_and_ledger(environment):
    profile = environment[2]
    fakes = FailingEvaluatorFakes(diff_level(complete=6))
    report = run_fixture(environment, fakes, budget=rsi.Budget(2, 10_000, 10.0, 600.0))
    assert [c.state for c in report.cycles] == ["REJEITADO", "REJEITADO"]
    assert report.cycles[0].reasons == (rsi.EVALUATOR_FAILED,)
    assert "SENTINELA-123" not in fakes.requests[1]
    assert "SENTINELA-123" not in rsi.journal_path(profile).read_text("utf-8")
    assert "SENTINELA-123" not in json.dumps(ledger.patches(profile), ensure_ascii=False)
    assert journal(profile)[-1]["tipo"] == "fim"


def test_baseline_failure_excluded_from_journal(environment):
    profile = environment[2]
    fakes = Fakes(diff_level(complete=6))

    def evaluate(evaluator, worktree, dev_set):
        raise ValueError("Caso SENTINELA_CASO sem gabarito")

    fakes.evaluate = evaluate
    with pytest.raises(ValueError, match="SENTINELA_CASO"):
        run_fixture(environment, fakes)
    assert journal(profile)[-1]["tipo"] == "abortado"
    assert "SENTINELA_CASO" not in rsi.journal_path(profile).read_text("utf-8")


def _worktree_fake(tmp_path, with_package=True, extras=None) -> Path:
    worktree = tmp_path / "wt"
    worktree.mkdir()
    if with_package:
        (worktree / "anaconda_harness").mkdir()
        (worktree / "anaconda_harness" / "__init__.py").write_text("", encoding="utf-8")
    for name, text in (extras or {}).items():
        (worktree / name).write_text(text, encoding="utf-8")
    return worktree


def _evaluator_fake(tmp_path, code: str) -> Path:
    folder = tmp_path / "congelado"
    folder.mkdir()
    path = folder / "ab_contexto.py"
    path.write_text(code, encoding="utf-8")
    return path


def test_ab_evaluation_does_not_return_process_output(tmp_path):
    evaluator = _evaluator_fake(tmp_path, "print('SENTINELA-OUT')\nraise SystemExit(1)\n")
    worktree = _worktree_fake(tmp_path)
    with pytest.raises(ValueError) as error:
        rsi.evaluate_with_ab(evaluator, worktree, tmp_path)
    assert "SENTINELA-OUT" not in str(error.value)


def test_ab_worktree_cannot_shadow_stdlib(tmp_path):
    evaluator = _evaluator_fake(tmp_path, "import json, sys, statistics\n"
                                           "json.dump({'origem': statistics.__file__}, open(sys.argv[2], 'w'))\n")
    worktree = _worktree_fake(tmp_path, extras={"statistics.py": "ORIGEM = 'worktree'\n"})
    data = rsi.evaluate_with_ab(evaluator, worktree, tmp_path)
    assert not Path(data["origem"]).resolve().is_relative_to(worktree.resolve())


def test_ab_rejects_harness_outside_worktree(tmp_path):
    # An editable installation in the project virtual environment resolves the package locally.
    evaluator = _evaluator_fake(tmp_path, "import json, sys\njson.dump({}, open(sys.argv[2], 'w'))\n")
    worktree = _worktree_fake(tmp_path, with_package=False)
    with pytest.raises(rsi.IntegrityViolation, match="fora do worktree"):
        rsi.evaluate_with_ab(evaluator, worktree, tmp_path)


def test_resealing_dataset_during_run_aborts(environment):
    _, dev, profile = environment
    fakes = Fakes(diff_level(complete=6))
    original = fakes.evaluate

    def evaluate(evaluator, worktree, dev_set):
        result = original(evaluator, worktree, dev_set)
        if len(fakes.evaluations) == 2:
            (dev / "casos" / CASE_SECRET / "a.py").write_text("x = 99\n", encoding="utf-8")
            rsi.seal_dataset(dev)
        return result

    fakes.evaluate = evaluate
    with pytest.raises(rsi.IntegrityViolation):
        run_fixture(environment, fakes)
    assert journal(profile)[-1]["tipo"] == "abortado"


def test_cycle_respects_ledger_lock(environment):
    from anaconda_harness.locking import audit_lock
    profile = environment[2]
    fakes = Fakes(diff_level(complete=6))
    with audit_lock(profile):
        with pytest.raises(ValueError, match="Outro ANACONDA"):
            run_fixture(environment, fakes)
    assert fakes.requests == []
    assert not rsi.journal_path(profile).exists()
    assert ledger.patches(profile) == []


def test_reject_candidate_changing_reference_metrics(environment):
    profile = environment[2]
    fakes = Fakes(diff_level(complete=6))
    original = fakes.evaluate

    def evaluate(evaluator, worktree, dev_set):
        result = original(evaluator, worktree, dev_set)
        if len(fakes.evaluations) >= 2:
            result["agregados"]["geral"]["arquivo_alvo"]["completos"] = 0
        return result

    fakes.evaluate = evaluate
    [cycle] = run_fixture(environment, fakes).cycles
    assert cycle.state == "REJEITADO" and any("régua" in m for m in cycle.reasons)
    base = next(e["dados"] for e in journal(profile) if e["tipo"] == "base")
    assert len(base["referencias_sha256"]) == 64


def test_broken_case_cannot_count_as_improvement(environment):
    fakes = Fakes(diff_level(bytes=900, failures=1))
    [cycle] = run_fixture(environment, fakes).cycles
    assert cycle.state == "REJEITADO" and any("falhas" in m for m in cycle.reasons)


# Projected budget and actual cost

def test_stop_before_budget_exceeded(environment):
    fakes = Fakes(diff_level(complete=4), tokens=150_000)
    report = run_fixture(environment, fakes, budget=rsi.Budget(10, 200_000, 1_000.0, 600.0))
    assert len(report.cycles) == 1 and report.stop == "max_tokens_previsto"
    cycle = next(e["dados"] for e in journal(environment[2]) if e["tipo"] == "ciclo")
    assert cycle["reserva_tokens"] == 150_000 and cycle["fonte"] == "recibo"


def test_stop_before_projected_cost_exceeded(environment):
    fakes = Fakes(diff_level(complete=4), tokens=1, cost=0.6)
    report = run_fixture(environment, fakes, budget=rsi.Budget(10, 10_000, 1.0, 600.0))
    assert len(report.cycles) == 1 and report.stop == "max_custo_previsto"


@pytest.mark.parametrize("limit, count, stop", [(0.3, 3, "max_custo_usd"),
                                              (0.29999999999999993, 2, "max_custo_previsto")])
def test_accumulated_reservations_respect_the_exact_cost_limit(environment, limit, count, stop):
    fakes = Fakes("", tokens=1, cost=0.1)
    report = run_fixture(environment, fakes, budget=rsi.Budget(4, 10_000, limit, 600.0))
    assert len(fakes.requests) == len(report.cycles) == count
    assert report.stop == stop
    assert report.cost_usd == journal(environment[2])[-1]["dados"]["custo_usd"] == count / 10


def test_initial_token_reserve_blocks_first_cycle(environment):
    repo, dev, profile = environment
    fakes = Fakes(diff_level(complete=6))
    report = rsi.execute_cycle(repo, dev, generate_patch=fakes.generate, evaluate=fakes.evaluate,
                                   approve_patch=lambda _diff, _sha: True,
                                   budget=rsi.Budget(3, 1_000, 10.0, 600.0), data_dir=profile,
                                   command_suite=SUITE_OK, reserve_tokens=5_000)
    assert report.cycles == () and report.stop == "max_tokens_previsto" and fakes.requests == []


@pytest.mark.parametrize("limit, count, stop", [
    ("tokens", 0, "max_tokens_previsto"),
    ("cost", 0, "max_custo_previsto"),
    ("equal", 1, "max_ciclos"),
    ("next", 1, "max_tokens_previsto"),
])
def test_cli_reserves_the_request_with_metrics_and_previous_rejections(environment, limit, count, stop):
    from anaconda_harness.provenance import Reply

    repo, _, profile = environment
    request = rsi.metrics_request(ab(5, 0.8, 0.5, 1000))
    plan = rsi.implementation.prepare(repo, ".", profile, request, target_paths=("calc.py",),
                                      kind=rsi.patch_kind.CHANGE)
    tokens = plan.estimated_tokens + 16
    # The second request also includes the first rejection, so two copies
    # of the first reservation no longer suffice.
    ceiling = {"tokens": tokens - 1, "next": 2 * tokens}.get(limit, tokens)
    cost = (tokens - 1) / 100_000 if limit == "cost" else 10
    args = args_cycle(environment, "--authorized", "--target", "calc.py", "--max-output", "16",
                      "--max-cycles", "2" if limit == "next" else "1", "--max-tokens", str(ceiling),
                      "--usd-per-mtok", "10", "--max-cost", str(cost))
    with (
        i18n.using("pt" if limit == "cost" else "en"),
        patch.object(rsi, "evaluate_with_ab", side_effect=Fakes().evaluate),
        patch.object(rsi.implementation, "send", return_value=Reply("sem patch", {}, {})) as send,
    ):
        code, output, error, seen = call(args, ["RSI"])
    assert code == 0 and not error and len(seen) == 1
    assert send.call_count == count
    assert stop in output
    if limit == "cost":
        amount = str(tokens / 100_000).replace(".", ",")
        assert f"reserva de ~US$ {amount} ultrapassaria --max-custo" in output
    elif limit == "tokens":
        assert f"Reserving ~{tokens} tokens would exceed --max-tokens" in output
    elif limit == "next":
        assert "The next request was not sent" in output
    else:
        assert "The next request was not sent" not in output
    assert len(ledger.patches(profile)) == count
    end = journal(profile)[-1]["dados"]
    assert end["parada"] == stop and end["tokens"] == tokens * count


def test_no_patch_attempt_if_time_runs_out_while_building_the_prompt(environment):
    repo, dev, profile = environment
    now = 0.0
    prepare = rsi.implementation.prepare

    def slow_prepare(*args, **kwargs):
        nonlocal now
        plan = prepare(*args, **kwargs)
        now = GENEROUS_BUDGET.timeout_s
        return plan

    generate = rsi.implementation_generator(repo, ".", profile, provider="codex", model="fixture",
                                            max_output=16, target_paths=("calc.py",))
    with patch.object(rsi.implementation, "prepare", slow_prepare), patch.object(rsi.implementation, "send") as send:
        report = rsi.execute_cycle(repo, dev, generate_patch=generate, evaluate=Fakes().evaluate,
                                   approve_patch=lambda *_: False, budget=GENEROUS_BUDGET, data_dir=profile,
                                   clock=lambda: now)
    send.assert_not_called()
    assert report.stop == "prazo" and not report.cycles
    assert ledger.patches(profile) == []


def _generator_with_reply(monkeypatch, tmp_path, usage, execution):
    from types import SimpleNamespace
    from anaconda_harness.provenance import Reply
    monkeypatch.setattr(rsi.implementation, "prepare",
                        lambda *a, **k: SimpleNamespace(prompt="p", estimated_tokens=1234))
    monkeypatch.setattr(rsi.implementation, "send", lambda *a, **k: Reply("sem patch", usage, execution))
    return rsi.implementation_generator(tmp_path, ".", tmp_path, provider="claude-code", model="m",
                                         usd_per_mtok=15.0)


def test_generator_uses_receipt_cost_and_zero_tokens(monkeypatch, tmp_path):
    zeroed = {"input_tokens": 0, "output_tokens": 0, "cached_input_tokens": 0, "cache_creation_input_tokens": 0}
    generate = _generator_with_reply(monkeypatch, tmp_path, zeroed,
                               {"estimated_cost_usd": 0.5, "identity_status": "match"})
    proposal = generate("pedido")
    assert proposal.tokens == 0 and proposal.cost_usd == 0.5 and proposal.source == "recibo"


@pytest.mark.parametrize("cost", [True, float("nan"), -1.0, "0.5", None])
def test_generator_ignores_invalid_receipt_cost(monkeypatch, tmp_path, cost):
    usage = {"input_tokens": 1000, "output_tokens": 0, "cached_input_tokens": 0, "cache_creation_input_tokens": 0}
    generate = _generator_with_reply(monkeypatch, tmp_path, usage, {"estimated_cost_usd": cost, "identity_status": "x"})
    proposal = generate("pedido")
    assert proposal.tokens == 1000 and proposal.cost_usd == pytest.approx(1000 * 15.0 / 1e6)
    assert proposal.source == "estimativa_tarifa"


def test_generator_estimates_from_bytes_without_usage(monkeypatch, tmp_path):
    generate = _generator_with_reply(monkeypatch, tmp_path, {}, {"identity_status": "unreported"})
    proposal = generate("pedido")
    assert proposal.tokens == 1234 + rsi.MAX_OUTPUT_TOKENS and proposal.source == "estimativa_bytes_4"
    assert proposal.cost_usd == pytest.approx((1234 + rsi.MAX_OUTPUT_TOKENS) * 15.0 / 1e6)


def test_abort_records_spend_so_far(environment):
    fakes = Fakes(diff_level(complete=4))
    original = fakes.generate

    def generate(request):
        if len(fakes.requests) == 1:
            raise RuntimeError("provedor caiu")
        return original(request)

    fakes.generate = generate
    with pytest.raises(RuntimeError):
        run_fixture(environment, fakes, budget=rsi.Budget(3, 10_000, 10.0, 600.0))
    aborted = journal(environment[2])[-1]
    assert aborted["tipo"] == "abortado"
    assert aborted["dados"]["ciclos"] == 1 and aborted["dados"]["tokens"] == 10
    assert aborted["dados"]["custo_usd"] == pytest.approx(0.01)
    assert aborted["dados"]["erro"] == "RuntimeError"


def test_failure_to_record_abort_preserves_original_exception(environment, monkeypatch):
    original = rsi.record

    def record(data_dir, kind, data):
        if kind == "abortado":
            raise OSError("disco cheio")
        return original(data_dir, kind, data)

    monkeypatch.setattr(rsi, "record", record)
    fakes = Fakes(diff_level(complete=6))

    def evaluate(evaluator, worktree, dev_set):
        raise RuntimeError("avaliador quebrado")

    fakes.evaluate = evaluate
    with pytest.raises(RuntimeError, match="avaliador quebrado") as error:
        run_fixture(environment, fakes)
    assert any("abortado" in note for note in getattr(error.value, "__notes__", []))


# Fixed reasons, consistent JSON and exit codes

SENTINEL = 987_654_321_987_654_321


@pytest.mark.parametrize("candidate", [
    M(5, 0.8, 0.5, 1000, failures=0, cases=SENTINEL),
    M(5, 0.8, 0.5, 1000, failures=SENTINEL, cases=10),
    M(4, 0.8, 0.5, 1000, failures=0, cases=10),
    M(5, 0.123456789, 0.5, 1000, failures=0, cases=10),
    M(5, 0.8, 0.5, SENTINEL, failures=0, cases=10),
])
def test_guard_reasons_exclude_candidate_numbers(candidate):
    accepted, reason = rsi.Guard().decide(M(5, 0.8, 0.5, 1000, failures=0, cases=10), candidate)
    assert not accepted and not any(ch.isdigit() for ch in reason)


@pytest.mark.parametrize("field", ["completos", "casos", "falhas", "bytes_total"])
def test_candidate_sentinel_integer_never_enters_request(environment, field):
    fakes = Fakes(diff_level(complete=6))
    original = fakes.evaluate

    def evaluate(evaluator, worktree, dev_set):
        result = original(evaluator, worktree, dev_set)
        if len(fakes.evaluations) >= 2:
            result["agregados"]["geral"]["anaconda"][field] = SENTINEL
        return result

    fakes.evaluate = evaluate
    report = run_fixture(environment, fakes, budget=rsi.Budget(2, 10_000, 10.0, 600.0))
    assert [c.state for c in report.cycles] == ["REJEITADO", "REJEITADO"]
    assert str(SENTINEL) not in fakes.requests[1]
    assert journal(environment[2])[-1]["tipo"] == "fim"


def test_consistent_byte_sentinel_excluded_from_request(environment):
    fakes = Fakes(diff_level(bytes=SENTINEL))
    report = run_fixture(environment, fakes, budget=rsi.Budget(2, 10_000, 10.0, 600.0))
    assert report.cycles[0].state == "REJEITADO"
    assert str(SENTINEL) not in fakes.requests[1] and str(SENTINEL)[:6] not in fakes.requests[1]


def test_recomputed_case_metrics_reject_forged_aggregate():
    forged = ab(5, 0.8, 0.5, 1000)
    forged["agregados"]["geral"]["anaconda"]["completos"] = 6
    with pytest.raises(rsi.InconsistentMetrics):
        M.from_ab(forged)
    outside_of_span = ab(5, 0.8, 0.5, 1000)
    outside_of_span["casos"][9]["bracos"]["anaconda"]["recall_essenciais"] = 1.5
    with pytest.raises(rsi.InconsistentMetrics):
        M.from_ab(outside_of_span)
    assert M.from_ab(ab(5, 0.8, 0.5, 1000)) == M(5, 0.8, 0.5, 1000, failures=0, cases=10)


def test_forged_aggregate_rejected_with_fixed_reason(environment):
    fakes = Fakes(diff_level(bytes=900))
    original = fakes.evaluate

    def evaluate(evaluator, worktree, dev_set):
        result = original(evaluator, worktree, dev_set)
        if len(fakes.evaluations) >= 2:
            result["agregados"]["geral"]["anaconda"]["completos"] = 9
        return result

    fakes.evaluate = evaluate
    [cycle] = run_fixture(environment, fakes).cycles
    assert cycle.state == "REJEITADO" and cycle.reasons == (rsi.METRICS_INCONSISTENT,)


def test_failing_suite_has_fixed_reason(environment):
    [cycle] = run_fixture(environment, Fakes(diff_level(complete=6)), suite=SUITE_FAILURE).cycles
    assert not any(ch.isdigit() for m in cycle.reasons for ch in m)


def test_ab_exit_97_means_outside_worktree(tmp_path):
    evaluator = _evaluator_fake(tmp_path, f"raise SystemExit({rsi.OUTSIDE_WORKTREE_CODE})\n")
    worktree = _worktree_fake(tmp_path)
    with pytest.raises(rsi.OutsideWorktree):
        rsi.evaluate_with_ab(evaluator, worktree, tmp_path)


def test_candidate_exit_97_rejects_only_candidate(environment):
    fakes = Fakes(diff_level(complete=6))
    original = fakes.evaluate

    def evaluate(evaluator, worktree, dev_set):
        result = original(evaluator, worktree, dev_set)
        if len(fakes.evaluations) == 2:
            raise rsi.OutsideWorktree("avaliador importaria anaconda_harness de fora do worktree")
        return result

    fakes.evaluate = evaluate
    report = run_fixture(environment, fakes, budget=rsi.Budget(2, 10_000, 10.0, 600.0))
    assert [c.state for c in report.cycles] == ["REJEITADO", "VALIDADO"]
    assert report.cycles[0].reasons == (rsi.OUTSIDE_WORKTREE,)
    assert journal(environment[2])[-1]["tipo"] == "fim"


def test_evaluator_change_still_aborts_on_exit_97(environment):
    fakes = Fakes(diff_level(complete=6))
    original = fakes.evaluate

    def evaluate(evaluator, worktree, dev_set):
        result = original(evaluator, worktree, dev_set)
        if len(fakes.evaluations) == 2:
            Path(evaluator).write_text("VERSAO = 666\n", encoding="utf-8")
            raise rsi.OutsideWorktree("x")
        return result

    fakes.evaluate = evaluate
    with pytest.raises(rsi.IntegrityViolation) as error:
        run_fixture(environment, fakes)
    assert not isinstance(error.value, rsi.OutsideWorktree)
    assert journal(environment[2])[-1]["tipo"] == "abortado"


def test_initial_cost_reserve_blocks_first_cycle(environment):
    repo, dev, profile = environment
    fakes = Fakes(diff_level(complete=6))
    report = rsi.execute_cycle(repo, dev, generate_patch=fakes.generate, evaluate=fakes.evaluate,
                                   approve_patch=lambda _diff, _sha: True,
                                   budget=rsi.Budget(3, 1_000_000, 1.0, 600.0), data_dir=profile,
                                   command_suite=SUITE_OK, reserve_tokens=10, reserve_cost=2.0)
    assert report.cycles == () and report.stop == "max_custo_previsto" and fakes.requests == []


def test_cli_reserves_input_and_max_output_in_tokens_and_cost(environment):
    report = rsi.Report(M(5, 0.8, 0.5, 1000), (), "max_ciclos", 0, 0.0)
    with patch.object(rsi, "execute_cycle", return_value=report) as execute:
        code, _, _, _ = call(args_cycle(environment, "--authorized", "--max-saida", "7000",
                                            "--usd-por-mtok", "20"), ["RSI"])
    assert code == 0
    kwargs = execute.call_args.kwargs
    assert kwargs["reserve_tokens"] > 7000
    assert kwargs["reserve_cost"] == pytest.approx(kwargs["reserve_tokens"] * 20 / 1e6)


# Separate worktrees, exclusive output and journal integrity

SUITE_THAT_LEAKS = (sys.executable, "-c",
                  "from pathlib import Path\n"
                  "Path('vazou.txt').write_text('x', encoding='utf-8')\n"
                  "Path('anaconda_harness').mkdir(exist_ok=True)\n"
                  "Path('anaconda_harness', 'marcador_suite.py').write_text('X = 1\\n', encoding='utf-8')\n")


def test_evaluator_uses_fresh_worktree_without_suite_side_effects(environment):
    fakes = Fakes(diff_level(complete=6))
    original, seen = fakes.evaluate, []

    def evaluate(evaluator, worktree, dev_set):
        worktree = Path(worktree)
        seen.append(((worktree / "vazou.txt").exists(),
                       (worktree / "anaconda_harness" / "marcador_suite.py").exists()))
        return original(evaluator, worktree, dev_set)

    fakes.evaluate = evaluate
    [cycle] = run_fixture(environment, fakes, suite=SUITE_THAT_LEAKS).cycles
    assert len(seen) == 2 and seen[1] == (False, False)
    assert cycle.state == "VALIDADO"  # The diff was reapplied to the new worktree.


def test_leaky_suite_writes_to_worktree(tmp_path):
    # Positive control verifies the suite command creates both files.
    folder = tmp_path / "controle"
    folder.mkdir()
    subprocess.run(list(SUITE_THAT_LEAKS), cwd=folder, check=True)
    assert (folder / "vazou.txt").exists() and (folder / "anaconda_harness" / "marcador_suite.py").exists()


def test_ab_rejects_preexisting_output(tmp_path):
    evaluator = _evaluator_fake(tmp_path, "raise SystemExit(0)\n")
    worktree = _worktree_fake(tmp_path)
    (worktree.parent / "ab-saida.json").write_text(json.dumps(ab(9, 1.0, 1.0, 1)), encoding="utf-8")
    with pytest.raises(ValueError):
        rsi.evaluate_with_ab(evaluator, worktree, tmp_path)


def test_journal_preserves_unicode_separators_in_reasons(tmp_path):
    rsi.record(tmp_path, "ciclo", {"motivos": ["caminho/a b.py", "c\x85d.py", "e f"]})
    rsi.record(tmp_path, "fim", {"parada": "max_ciclos"})
    assert rsi.verify_journal(rsi.journal_path(tmp_path)) == 2


def test_limitations_describe_heuristic_suite_gate():
    assert any("test suite" in item and "heuristic" in item and "review" in item and "/apply" in item
               for item in rsi.LIMITATIONS)


def test_generator_adds_max_output_without_usage(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from anaconda_harness.provenance import Reply
    monkeypatch.setattr(rsi.implementation, "prepare",
                        lambda *a, **k: SimpleNamespace(prompt="p", estimated_tokens=1234))
    monkeypatch.setattr(rsi.implementation, "send",
                        lambda *a, **k: Reply("sem patch", {}, {"identity_status": "unreported"}))
    generate = rsi.implementation_generator(tmp_path, ".", tmp_path, provider="claude-code", model="m",
                                          usd_per_mtok=15.0, max_output=5000)
    proposal = generate("pedido")
    assert proposal.tokens == 1234 + 5000
    assert proposal.cost_usd == pytest.approx((1234 + 5000) * 15.0 / 1e6)
    assert proposal.source == "estimativa_bytes_4"


def test_generator_uses_valid_receipt_without_usage(monkeypatch, tmp_path):
    generate = _generator_with_reply(monkeypatch, tmp_path, {}, {"estimated_cost_usd": 0.42, "identity_status": "match"})
    proposal = generate("pedido")
    assert proposal.tokens == 1234 + rsi.MAX_OUTPUT_TOKENS
    assert proposal.cost_usd == 0.42 and proposal.source == "recibo"


@pytest.mark.skipif(sys.platform != "linux", reason="Linux read-only evaluator inputs")
def test_ab_only_exposes_sealed_inputs_read_only(tmp_path):
    dev_set = tmp_path / "cases"
    dev_set.mkdir()
    marker = dev_set / "number"
    marker.write_text("42", encoding="utf-8")
    manifest = rsi.seal_dataset(dev_set)
    seal = manifest.read_bytes()
    evaluator = _evaluator_fake(tmp_path, """
import json, sys
from pathlib import Path
source, dataset, output = map(Path, sys.argv)
number = dataset / "number"
result = {"value": int(number.read_text(encoding="utf-8")), "readonly": []}
for item in (number, source, dataset / "MANIFESTO.sha256"):
    try:
        with item.open("ab"):
            pass
    except PermissionError:
        result["readonly"].append(True)
    except OSError as error:
        import errno
        result["readonly"].append(error.errno == errno.EROFS)
    else:
        result["readonly"].append(False)
output.write_text(json.dumps(result), encoding="utf-8")
""")
    original = evaluator.read_bytes()
    result = rsi.evaluate_with_ab(evaluator, _worktree_fake(tmp_path), dev_set)
    assert result == {"value": 42, "readonly": [True, True, True]}
    assert evaluator.read_bytes() == original
    assert manifest.read_bytes() == seal
    assert marker.read_text("utf-8") == "42"


@pytest.mark.skipif(sys.platform == "win32", reason="Unprivileged POSIX symlinks")
def test_ab_rejects_linked_result(tmp_path):
    evaluator = _evaluator_fake(tmp_path, """
import sys
from pathlib import Path
output = Path(sys.argv[2])
data = output.with_name("another.json")
data.write_text("{}", encoding="utf-8")
output.symlink_to(data.name)
""")
    with pytest.raises(ValueError):
        rsi.evaluate_with_ab(evaluator, _worktree_fake(tmp_path), tmp_path)


def test_ab_rejects_excessive_result_before_parsing(tmp_path, monkeypatch):
    evaluator = _evaluator_fake(tmp_path, """
import sys
from pathlib import Path
Path(sys.argv[2]).write_text('{"total": 42}', encoding="utf-8")
""")
    monkeypatch.setattr(rsi, "MAX_EVALUATION_BYTES", 8, raising=False)
    with pytest.raises(ValueError):
        rsi.evaluate_with_ab(evaluator, _worktree_fake(tmp_path), tmp_path)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux namespaces")
def test_rsi_suite_sees_only_the_candidate(environment):
    repo, dev, profile = environment
    fakes = Fakes(diff_level(complete=6))
    suite = (sys.executable, "-c",
             "import sys; from pathlib import Path; "
             "assert Path('nivel.json').is_file(); "
             "assert all(not Path(item).exists() for item in sys.argv[1:])",
             str(repo / "nivel.json"), str(dev / rsi.MANIFEST), str(rsi.journal_path(profile)))
    [cycle] = run_fixture(environment, fakes, suite=suite).cycles
    assert cycle.state == "VALIDADO"
    assert len(fakes.evaluations) == 2
    assert rsi.verify_journal(rsi.journal_path(profile)) == 4
    assert git(repo, "status", "--porcelain") == ""


@pytest.mark.skipif(sys.platform != "linux", reason="Linux namespaces")
def test_unavailable_sandbox_stops_rsi_before_generation(environment, monkeypatch):
    from anaconda_harness import sandbox_git

    repo, dev, profile = environment
    fakes = Fakes(diff_level(complete=6))
    monkeypatch.setattr(sandbox_git, "_BWRAP", "/usr/bin/false", raising=False)
    with pytest.raises(ValueError, match="Bubblewrap"):
        rsi.execute_cycle(repo, dev, generate_patch=fakes.generate, evaluate=rsi.evaluate_with_ab,
                          approve_patch=lambda *_: pytest.fail("Unexpected review"), budget=GENEROUS_BUDGET,
                          data_dir=profile)
    assert not fakes.requests
    assert [entry["tipo"] for entry in journal(profile)] == ["inicio", "abortado"]
    assert rsi.verify_journal(rsi.journal_path(profile)) == 2
    assert git(repo, "worktree", "list").count("\n") == 1
