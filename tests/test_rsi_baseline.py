"""The local RSI baseline needs consent and leaves no operator profile behind."""
from contextlib import contextmanager
from hashlib import sha256
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from anaconda_harness import i18n, profile_cli, rsi
from tests.test_rsi import BASE, CASE_SECRET, Fakes, ab, environment, journal


PRIVATE = "synthetic-private-evaluator-diagnostic"


@pytest.fixture
def baseline(environment, tmp_path, monkeypatch):
    repo, dev, profile = environment
    fake = Fakes()
    unexpected = Mock(side_effect=AssertionError("unexpected provider, suite, or profile access"))
    monkeypatch.setattr(rsi, "evaluate_with_ab", fake.evaluate)
    monkeypatch.setattr(rsi.implementation, "prepare", unexpected)
    monkeypatch.setattr(rsi.implementation, "send", unexpected)
    monkeypatch.setattr(rsi, "execute", unexpected)
    monkeypatch.setattr(rsi, "record", unexpected)
    monkeypatch.setattr(rsi, "patch_attempt", unexpected)
    monkeypatch.setattr(profile_cli, "unlocked", unexpected)
    for name in ("HOME", "USERPROFILE", "ANACONDA_HOME", "CODEX_HOME", "CLAUDE_CONFIG_DIR"):
        monkeypatch.setenv(name, str(profile))
    return SimpleNamespace(repo=repo, dev=dev, profile=profile, fake=fake, unexpected=unexpected)


def arguments(repo, dev, action="baseline", *extra):
    return [action, "--repo", str(repo), "--dev-set", str(dev), "--format", "json", *extra]


def confirmation(repo):
    return "MEDIR " + rsi._head(repo)[:12]


def accepted(monkeypatch, repo):
    read = Mock(return_value=confirmation(repo))
    monkeypatch.setattr(rsi.prompt_privacy, "read_line", read)
    return read


def result(code, capsys, expected_code, expected_status, *, private=()):
    out, err = capsys.readouterr()
    assert code == expected_code
    data = json.loads(out)
    assert data["status"] == expected_status
    for value in private:
        assert str(value) not in out + err
    return data, err


def test_baseline_confirms_identified_inputs_before_worktrees_and_cleans_them(baseline, monkeypatch, capsys):
    repo, dev = baseline.repo, baseline.dev
    commit = rsi._head(repo)
    manifest = rsi.verify_seal(dev)
    expected = "MEDIR " + commit[:12]
    events, folders = [], []
    original_head, original_seal = rsi._head, rsi.verify_seal
    original_worktree, original_read = rsi.with_worktree, rsi.prompt_privacy.read_line

    def head(root):
        value = original_head(root)
        events.append("commit")
        return value

    def verify(folder):
        value = original_seal(folder)
        events.append("manifest")
        return value

    def answer(prompt):
        assert "commit" in events and "manifest" in events and "worktree" not in events
        events.append("confirmation")
        # input(prompt) writes its prompt to stdout. A JSON command must redirect it.
        print(prompt, end="")
        return expected

    @contextmanager
    def worktree(*args, **kwargs):
        assert "confirmation" in events
        events.append("worktree")
        with original_worktree(*args, **kwargs) as folder:
            folders.append(folder)
            yield folder

    read = Mock(wraps=original_read)
    monkeypatch.setattr(rsi, "_head", head)
    monkeypatch.setattr(rsi, "verify_seal", verify)
    monkeypatch.setattr(rsi, "with_worktree", worktree)
    monkeypatch.setattr(rsi.prompt_privacy, "read_line", read)
    monkeypatch.setattr("builtins.input", answer)
    code = rsi.main_cli(arguments(repo, dev, "baseline", "--deadline", "60", "--manifest-sha256", manifest))
    measured, err = result(code, capsys, 0, "measured", private=[CASE_SECRET])

    data = ab(BASE["completos"], BASE["recall"], BASE["precisao"], BASE["bytes"])
    expected_fields = {
        "schema_version": 1, "source": "local_baseline", "commit": commit, "manifest_sha256": manifest,
        "evaluator_sha256": sha256((repo / rsi.EVALUATOR).read_bytes()).hexdigest(),
        "reference_sha256": rsi._reference_digest(data), "metrics": rsi.Metrics.from_ab(data).to_record(),
    }
    assert all(measured.get(key) == value for key, value in expected_fields.items())
    assert expected in err and err.strip()
    read.assert_called_once()
    assert len(baseline.fake.evaluations) == 1 and len(folders) >= 2
    assert all(not folder.exists() for folder in folders)
    assert not baseline.fake.evaluations[0][0].exists()
    assert not baseline.profile.exists() and not (repo / ".anaconda").exists()
    baseline.unexpected.assert_not_called()


@pytest.mark.parametrize("action,flag", [("baseline", "--deadline"), ("base", "--prazo")])
def test_aliases_accept_relative_paths_and_the_pinned_manifest(baseline, monkeypatch, capsys, action, flag):
    repo, dev = baseline.repo, baseline.dev
    manifest = rsi.verify_seal(dev)
    expected = confirmation(repo)
    read = Mock(return_value=expected)
    monkeypatch.setattr(rsi.prompt_privacy, "read_line", read)
    monkeypatch.chdir(repo.parent)
    code = rsi.main_cli(arguments(repo.name, dev.name, action, flag, "60", "--manifest-sha256", manifest))
    data, _ = result(code, capsys, 0, "measured", private=[CASE_SECRET])
    assert data["commit"] == rsi._head(repo) and data["manifest_sha256"] == manifest
    read.assert_called_once()
    assert not baseline.profile.exists()
    baseline.unexpected.assert_not_called()


@pytest.mark.parametrize("answer", ["no", "lowercase", "whitespace", "eof"])
def test_refusal_or_eof_does_not_open_a_worktree(baseline, monkeypatch, capsys, answer):
    expected = confirmation(baseline.repo)
    response = {"no": "no", "lowercase": expected.lower(), "whitespace": " " + expected}.get(answer)
    read = Mock(side_effect=EOFError) if answer == "eof" else Mock(return_value=response)
    worktree = Mock(side_effect=AssertionError("worktree opened before consent"))
    monkeypatch.setattr(rsi.prompt_privacy, "read_line", read)
    monkeypatch.setattr(rsi, "with_worktree", worktree)
    code = rsi.main_cli(arguments(baseline.repo, baseline.dev, "baseline", "--deadline", "60"))
    result(code, capsys, 1, "cancelled", private=[baseline.repo, baseline.dev, CASE_SECRET])
    read.assert_called_once()
    worktree.assert_not_called()
    assert not baseline.fake.evaluations and not baseline.profile.exists()


@pytest.mark.parametrize("seconds", ["0", "-1", "nan", "inf", "-inf", "1e309"])
def test_invalid_deadline_is_rejected_without_confirmation_or_worktree(baseline, monkeypatch, capsys, seconds):
    read = Mock(side_effect=AssertionError("unexpected confirmation"))
    worktree = Mock(side_effect=AssertionError("unexpected worktree"))
    monkeypatch.setattr(rsi.prompt_privacy, "read_line", read)
    monkeypatch.setattr(rsi, "with_worktree", worktree)
    code = rsi.main_cli(arguments(baseline.repo, baseline.dev, "base", "--prazo=" + seconds))
    result(code, capsys, 2, "invalid", private=[baseline.repo, baseline.dev, CASE_SECRET])
    read.assert_not_called()
    worktree.assert_not_called()
    assert not baseline.profile.exists()


@pytest.mark.parametrize("change", ["mismatch", "unsealed"])
def test_invalid_manifest_is_rejected_before_confirmation(baseline, monkeypatch, capsys, change):
    repo, dev = baseline.repo, baseline.dev
    extra = ["--manifest-sha256", "0" * 64] if change == "mismatch" else []
    if change == "unsealed":
        (dev / "casos" / CASE_SECRET / "a.py").write_text("changed\n", encoding="utf-8")
    read = Mock(side_effect=AssertionError("unexpected confirmation"))
    worktree = Mock(side_effect=AssertionError("unexpected worktree"))
    monkeypatch.setattr(rsi.prompt_privacy, "read_line", read)
    monkeypatch.setattr(rsi, "with_worktree", worktree)
    code = rsi.main_cli(arguments(repo, dev, "baseline", "--deadline", "60", *extra))
    result(code, capsys, 1, "invalid", private=[repo, dev, CASE_SECRET])
    read.assert_not_called()
    worktree.assert_not_called()
    assert not baseline.profile.exists()


@pytest.mark.parametrize("change", ["commit", "manifest", "resealed"])
def test_changed_inputs_during_confirmation_do_not_start_a_worktree(baseline, monkeypatch, capsys, change):
    repo, dev = baseline.repo, baseline.dev
    expected = confirmation(repo)
    original_head = rsi._head
    changed = [False]

    def head(root):
        return "f" * 40 if changed[0] and change == "commit" else original_head(root)

    def answer(_prompt):
        changed[0] = True
        if change != "commit":
            (dev / "casos" / CASE_SECRET / "a.py").write_text("changed\n", encoding="utf-8")
            if change == "resealed":
                rsi.seal_dataset(dev)
        return expected

    worktree = Mock(side_effect=AssertionError("worktree opened for changed inputs"))
    monkeypatch.setattr(rsi, "_head", head)
    monkeypatch.setattr(rsi, "with_worktree", worktree)
    monkeypatch.setattr(rsi.prompt_privacy, "read_line", answer)
    code = rsi.main_cli(arguments(repo, dev, "baseline", "--deadline", "60"))
    result(code, capsys, 1, "invalid", private=[repo, dev, CASE_SECRET])
    worktree.assert_not_called()
    assert not baseline.fake.evaluations and not baseline.profile.exists()


@pytest.mark.parametrize("problem", ["deadline", "exception", "missing", "inconsistent", "breakdown"])
def test_evaluator_failures_are_sanitized_and_remove_temporaries(baseline, monkeypatch, capsys, problem):
    repo, dev = baseline.repo, baseline.dev
    folders = []

    def evaluate(evaluator, worktree, dataset):
        folders.extend((evaluator, worktree))
        if problem == "deadline":
            raise rsi._DeadlineReached(PRIVATE)
        if problem == "exception":
            raise RuntimeError(f"{PRIVATE} {repo} {CASE_SECRET}")
        if problem == "missing":
            return {}
        data = ab(BASE["completos"], BASE["recall"], BASE["precisao"], BASE["bytes"])
        if problem == "inconsistent":
            data["agregados"]["geral"]["anaconda"]["completos"] += 1
        else:
            data["agregados"]["por_linguagem"]["py"]["anaconda"]["bytes_total"] += 1
        return data

    monkeypatch.setattr(rsi, "evaluate_with_ab", evaluate)
    accepted(monkeypatch, repo)
    code = rsi.main_cli(arguments(repo, dev, "baseline", "--deadline", "60"))
    result(code, capsys, 1, "deadline" if problem == "deadline" else "failed",
           private=[repo, dev, CASE_SECRET, PRIVATE])
    assert len(folders) == 2 and all(not path.exists() for path in folders)
    assert not baseline.profile.exists()


def test_subprocess_output_is_not_exposed_when_the_evaluator_fails(environment, monkeypatch, capsys):
    repo, dev, profile = environment
    accepted(monkeypatch, repo)
    execute = Mock(return_value=SimpleNamespace(code=3, timed_out=False, output=f"{PRIVATE} {CASE_SECRET} {repo}"))
    monkeypatch.setattr(rsi, "execute", execute)
    code = rsi.main_cli(arguments(repo, dev, "baseline", "--deadline", "60"))
    result(code, capsys, 1, "failed", private=[repo, dev, CASE_SECRET, PRIVATE])
    execute.assert_called_once()
    assert not profile.exists()


@pytest.mark.parametrize("language,action,flag", [
    ("pt", "base", "--validar-casos"), ("en", "baseline", "--check-cases"),
])
def test_text_baseline_describes_identity_isolation_and_results(baseline, monkeypatch, capsys, language, action, flag):
    from anaconda_harness.rsi_example import create_example

    repo, dev = baseline.repo, baseline.dev.parent / "São João"
    create_example(dev)
    rsi.seal_dataset(dev)
    measured = ab(1, 1.0, 1.0, 200, cases=1)
    measured["casos"][0].update(id="exemplo-python", linguagem="python")
    groups = measured["agregados"]["por_linguagem"]
    groups["python"] = groups.pop("py")
    evaluate = Mock(return_value=measured)
    monkeypatch.setattr(rsi, "evaluate_with_ab", evaluate)
    accepted(monkeypatch, repo)
    with i18n.using(language):
        code = rsi.main_cli([action, "--repo", str(repo), "--dev-set", str(dev), flag, "--prazo", "60.25"])
        out, err = capsys.readouterr()
        assert i18n.tr(rsi._ISOLATION) in err
    assert code == 0
    evaluate.assert_called_once()
    assert rsi._head(repo) in err and rsi.verify_seal(dev) in err and confirmation(repo) in err
    assert ("60,25 s" if language == "pt" else "60.25 s") in err
    assert ("Digite MEDIR" if language == "pt" else "Type MEDIR") in err
    assert ("Métricas da base" if language == "pt" else "Baseline metrics") in out
    assert ("Casos completos 1/1" if language == "pt" else "Complete cases 1/1") in out
    assert ("SHA-256 do avaliador" if language == "pt" else "Evaluator SHA-256") in out
    assert CASE_SECRET not in out + err and not baseline.profile.exists()
    baseline.unexpected.assert_not_called()


def test_invalid_ab_preflight_never_prompts_or_opens_worktrees(baseline, monkeypatch, capsys):
    read = Mock(side_effect=AssertionError("unexpected confirmation"))
    worktree = Mock(side_effect=AssertionError("unexpected worktree"))
    monkeypatch.setattr(rsi.prompt_privacy, "read_line", read)
    monkeypatch.setattr(rsi, "with_worktree", worktree)
    code = rsi.main_cli(arguments(baseline.repo, baseline.dev, "baseline", "--check-cases"))
    report, err = result(code, capsys, 1, "invalid", private=[CASE_SECRET, baseline.dev])
    assert report["reason"] == "invalid_record" and not err
    read.assert_not_called()
    worktree.assert_not_called()
    baseline.unexpected.assert_not_called()


def test_baseline_excludes_confirmation_time_and_stops_before_late_evaluation(baseline, monkeypatch, capsys):
    now = [0.0]
    real_freeze = rsi.freeze_evaluator

    def answer(_prompt):
        now[0] = 600.0
        return confirmation(baseline.repo)

    def freeze(*args):
        frozen = real_freeze(*args)
        now[0] += 1.0
        return frozen

    monkeypatch.setattr(rsi.prompt_privacy, "read_line", answer)
    monkeypatch.setattr(rsi, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(rsi, "freeze_evaluator", freeze)
    code = rsi.main_cli(arguments(baseline.repo, baseline.dev, "base", "--prazo", "1"))
    result(code, capsys, 1, "deadline", private=[CASE_SECRET])
    assert now == [601.0] and not baseline.fake.evaluations
    baseline.unexpected.assert_not_called()


def test_local_baseline_matches_a_fictitious_cycle_without_sending(environment, monkeypatch, capsys):
    repo, dev, profile = environment
    fake = Fakes()
    send = Mock(side_effect=AssertionError("no provider request expected"))
    monkeypatch.setattr(rsi, "evaluate_with_ab", fake.evaluate)
    monkeypatch.setattr(rsi.implementation, "send", send)
    accepted(monkeypatch, repo)
    code = rsi.main_cli(arguments(repo, dev, "baseline", "--deadline", "60"))
    measured, _ = result(code, capsys, 0, "measured", private=[CASE_SECRET])
    assert not profile.exists()

    generate = Mock(side_effect=AssertionError("reservation should stop before generation"))
    report = rsi.execute_cycle(repo, dev, generate_patch=generate, evaluate=fake.evaluate,
                               approve_patch=lambda *_: pytest.fail("unexpected review"),
                               budget=rsi.Budget(1, 1, 1, 60), data_dir=profile, reserve_tokens=2)
    assert report.stop == "max_tokens_previsto" and not report.cycles
    [base] = [entry["dados"] for entry in journal(profile) if entry["tipo"] == "base"]
    assert measured["metrics"] == report.base.to_record() == base["metricas"]
    assert measured["commit"] == base["commit"]
    assert measured["manifest_sha256"] == base["manifesto_sha256"]
    assert measured["evaluator_sha256"] == base["avaliador_sha256"]
    assert measured["reference_sha256"] == base["referencias_sha256"]
    assert len(fake.evaluations) == 2
    generate.assert_not_called()
    send.assert_not_called()
