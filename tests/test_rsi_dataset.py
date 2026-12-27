"""Offline checks for the identity of the sealed development set between RSI stages."""
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from anaconda_harness import i18n, ledger, rsi
from anaconda_harness.provenance import Reply
from tests.rsi_suite_support import PASSED_SUITE
from tests.test_rsi import CASE_SECRET, Fakes, ab, diff_level, environment, journal
from tests.test_rsi_focus import planning


def update_dataset(dev, *, reseal=True):
    source = dev / "casos" / CASE_SECRET / "a.py"
    source.write_text("x = 2\n", encoding="utf-8")
    if reseal:
        rsi.seal_dataset(dev)


def run(environment, fake, *, review=lambda *_: False, **options):
    repo, dev, profile = environment
    return rsi.execute_cycle(repo, dev, generate_patch=fake.generate, evaluate=fake.evaluate,
                             approve_patch=review, budget=rsi.Budget(2, 10_000, 1.0, 60),
                             data_dir=profile, **options)


@pytest.mark.parametrize("separator", [" ", "\u0085", "\u2028", "\u2029"])
@pytest.mark.parametrize("eol", [b"\n", b"\r\n"])
def test_sealed_unicode_paths_preserve_the_original_manifest_bytes(tmp_path, separator, eol):
    source = tmp_path / f"função{separator}útil.py"
    source.write_text("x = 1\n", encoding="utf-8")
    manifest = rsi.seal_dataset(tmp_path)
    data = manifest.read_bytes().rstrip(b"\r\n") + eol
    manifest.write_bytes(data)
    assert rsi.verify_seal(tmp_path) == sha256(data).hexdigest()
    source.write_text("x = 2\n", encoding="utf-8")
    with pytest.raises(rsi.IntegrityViolation):
        rsi.verify_seal(tmp_path)


def test_a_replaced_manifest_cannot_supply_the_digest_for_earlier_files(tmp_path, monkeypatch):
    source = tmp_path / "sample.py"
    source.write_bytes(b"x = 1\n")
    manifest = rsi.seal_dataset(tmp_path)
    original = manifest.read_bytes()
    read = Path.read_bytes
    open_file = Path.open

    @contextmanager
    def replace_after_read(path, *args, **kwargs):
        with open_file(path, *args, **kwargs) as stream:
            yield stream
        if path == source and args and args[0] == "rb":
            source.write_bytes(b"x = 2\n")
            with monkeypatch.context() as normal:
                normal.setattr(Path, "open", open_file)
                rsi.seal_dataset(tmp_path)

    monkeypatch.setattr(Path, "open", replace_after_read)
    with pytest.raises(rsi.IntegrityViolation):
        rsi.verify_seal(tmp_path)
    assert read(manifest) != original


@pytest.mark.parametrize("language,flag", [("pt", "--previa"), ("en", "--preview")])
@pytest.mark.parametrize("changed", [False, True])
def test_preview_reports_only_a_stable_dataset(planning, capsys, language, flag, changed):
    repo, profile, prepare, plan = planning
    dev = repo.parent / "dev"
    dev.mkdir()
    source = dev / "exemplo.txt"
    source.write_text("first", encoding="utf-8")
    expected = sha256(rsi.seal_dataset(dev).read_bytes()).hexdigest()

    def prepare_plan(*args, **kwargs):
        if changed:
            source.write_text("other", encoding="utf-8")
            rsi.seal_dataset(dev)
        return plan

    prepare.side_effect = prepare_plan
    with i18n.using(language):
        code = rsi.main_cli(["cycle", "--repo", str(repo), "--scope", "pkg", "--dev-set", str(dev),
                             "--ledger-dir", str(profile), flag])
    output = capsys.readouterr()
    if changed:
        changed_set = "conjunto de desenvolvimento mudou" if language == "pt" else "development set changed"
        assert code == 1 and changed_set in output.err
        assert not output.out
    else:
        assert code == 0 and not output.err
        assert f"MANIFESTO.sha256: {expected}" in output.out
    assert not profile.exists()
    rsi.execute_cycle.assert_not_called()
    rsi.implementation.send.assert_not_called()


def test_cli_passes_the_estimated_manifest_even_if_the_dataset_changes_during_confirmation(planning, monkeypatch):
    repo, profile, _, _ = planning
    dev = repo.parent / "dev"
    dev.mkdir()
    source = dev / "case.txt"
    source.write_bytes(b"first")
    rsi.seal_dataset(dev)
    expected = rsi.verify_seal(dev)

    def confirm(_prompt):
        source.write_bytes(b"other")
        rsi.seal_dataset(dev)
        return rsi.CONFIRMATION

    monkeypatch.setattr(rsi.prompt_privacy, "read_line", confirm)
    execute = Mock(return_value=rsi.Report(None, (), "prazo", 0, 0.0))
    monkeypatch.setattr(rsi, "execute_cycle", execute)
    assert rsi.main_cli(["cycle", "--repo", str(repo), "--scope", "pkg", "--dev-set", str(dev),
                         "--ledger-dir", str(profile), "--authorized"]) == 0
    execute.assert_called_once()
    assert execute.call_args.kwargs["expected_manifest"] == expected != rsi.verify_seal(dev)
    rsi.implementation.send.assert_not_called()
    assert not profile.exists()


def test_resealed_dataset_requires_a_new_estimate_and_a_fresh_baseline(environment):
    _, dev, profile = environment
    old = rsi.verify_seal(dev)
    update_dataset(dev)
    current = rsi.verify_seal(dev)
    assert old != current
    fake = Fakes("")
    with pytest.raises(rsi.IntegrityViolation):
        run(environment, fake, expected_manifest=old)
    assert not fake.requests and not fake.evaluations and not ledger.patches(profile)
    assert [entry["tipo"] for entry in journal(profile)] == ["inicio", "abortado"]
    result = run(environment, fake, expected_manifest=current)
    assert len(fake.requests) == 2 and len(fake.evaluations) == 1
    assert result.stop == "max_ciclos" and result.tokens == 20
    entries = journal(profile)
    assert [entry["tipo"] for entry in entries] == ["inicio", "abortado", "inicio", "base", "ciclo", "ciclo", "fim"]
    assert entries[3]["dados"]["manifesto_sha256"] == current
    assert rsi.verify_journal(rsi.journal_path(profile)) == len(entries)


def test_a_new_run_in_the_same_profile_uses_only_its_own_baseline(environment):
    _, dev, profile = environment
    fake = Fakes("")
    old = rsi.verify_seal(dev)

    def measure(_evaluator, _worktree, dataset):
        source = dataset / "casos" / CASE_SECRET / "a.py"
        return ab(5 if source.read_text("utf-8") == "x = 1\n" else 6, 0.8, 0.5, 1000)

    fake.evaluate = measure
    assert run(environment, fake).base.complete == 5
    update_dataset(dev)
    new = rsi.verify_seal(dev)
    assert old != new and run(environment, fake).base.complete == 6
    assert fake.requests[0] == rsi.metrics_request(ab(5, 0.8, 0.5, 1000))
    assert fake.requests[2] == rsi.metrics_request(ab(6, 0.8, 0.5, 1000))
    entries = journal(profile)
    assert [row["dados"]["manifesto_sha256"] for row in entries if row["tipo"] == "base"] == [old, new]
    assert rsi.verify_journal(rsi.journal_path(profile)) == len(entries) == 10


@pytest.mark.parametrize("attempt", [1, 2])
@pytest.mark.parametrize("reseal", [True, False])
def test_change_during_request_preparation_stops_before_submission(environment, monkeypatch, reseal, attempt):
    repo, dev, profile = environment
    fake = Fakes()
    prepared = 0

    def prepare(*args, **kwargs):
        nonlocal prepared
        prepared += 1
        if prepared == attempt:
            update_dataset(dev, reseal=reseal)
        return SimpleNamespace(prompt="sample", estimated_tokens=16)

    send = Mock(return_value=Reply("no patch", {"input_tokens": 12, "output_tokens": 8}, {"estimated_cost_usd": 0.01}))
    monkeypatch.setattr(rsi.implementation, "prepare", prepare)
    monkeypatch.setattr(rsi.implementation, "send", send)
    fake.generate = rsi.implementation_generator(repo, ".", profile, provider="codex", model="test", max_output=16)
    with pytest.raises(rsi.IntegrityViolation):
        run(environment, fake)
    completed = attempt - 1
    assert prepared == attempt and send.call_count == completed and len(fake.evaluations) == 1
    assert [row["estado"] for row in ledger.patches(profile)] == ["REJEITADO"] * completed
    last = journal(profile)[-1]
    assert last["tipo"] == "abortado"
    assert last["dados"] == {"erro": "IntegrityViolation", "ciclos": completed,
                             "tokens": 20 * completed, "custo_usd": 0.01 * completed}


@pytest.mark.parametrize("stage", ["empty", "reply", "decline", "approve", "suite", "collection",
                                  "candidate", "unreadable"])
def test_dataset_changes_abort_the_attempt_and_keep_the_receipt(environment, monkeypatch, stage):
    _, dev, profile = environment
    expected = rsi.verify_seal(dev)
    fake = Fakes("" if stage == "empty" else diff_level(complete=6))
    generate, evaluate = fake.generate, fake.evaluate
    steps = []

    def provider(request):
        steps.append("reply")
        if stage in {"empty", "reply"}:
            update_dataset(dev)
        return generate(request)

    def review(*args):
        steps.append("review")
        if stage in {"decline", "approve"}:
            update_dataset(dev)
        return stage != "decline"

    def suite(*args, require_complete, collect_suite=False):
        assert require_complete is True
        assert collect_suite is ("suite" in steps)
        steps.append("collection" if collect_suite else "suite")
        if stage == steps[-1]:
            update_dataset(dev)
        return SimpleNamespace(code=1, timed_out=False) if stage == "suite" else PASSED_SUITE

    def measure(*args):
        if fake.evaluations:
            steps.append("candidate")
            if stage == "candidate":
                update_dataset(dev)
            elif stage == "unreadable":
                (dev / rsi.MANIFEST).write_bytes(b"\xff")
        return evaluate(*args)

    fake.generate, fake.evaluate = provider, measure
    monkeypatch.setattr(rsi, "execute", suite)
    with pytest.raises(rsi.IntegrityViolation):
        run(environment, fake, review=review)
    phases = ["reply", "review", "suite", "collection", "candidate"]
    last = {"empty": "reply", "approve": "review", "decline": "review", "unreadable": "candidate"}.get(stage, stage)
    assert steps == phases[:phases.index(last) + 1]
    assert len(fake.requests) == 1
    assert [row["estado"] for row in ledger.patches(profile)] == ["REJEITADO"]
    entries = journal(profile)
    assert [entry["tipo"] for entry in entries] == ["inicio", "base", "abortado"]
    assert entries[1]["dados"]["manifesto_sha256"] == expected
    assert entries[-1]["dados"] == {"erro": "IntegrityViolation", "ciclos": 0, "tokens": 10, "custo_usd": 0.01}
    assert rsi.verify_journal(rsi.journal_path(profile)) == len(entries)
