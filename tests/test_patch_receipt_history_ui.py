"""A later rejected verification must not make an older success look current."""
from hashlib import sha256
from types import SimpleNamespace

import pytest

from anaconda_harness import i18n, implementation, ledger, patch_ui, sandbox_git


COMMIT = "a" * 40
DIFF = ("diff --git a/calc.py b/calc.py\n--- a/calc.py\n+++ b/calc.py\n"
        "@@ -1 +1 @@\n-old\n+new\n")
NEW_TEST = "tests/test_new.py"
NEW_DIFF = (f"diff --git a/{NEW_TEST} b/{NEW_TEST}\nnew file mode 100644\n"
            f"--- /dev/null\n+++ b/{NEW_TEST}\n@@ -0,0 +1 @@\n+def test_new(): assert True\n")


def result(code, output, *, timed_out=False):
    return {"codigo": code, "saida": output, "tempo": 0.1, "estourou_prazo": timed_out}


@pytest.fixture
def reviewed_patch(tmp_path, monkeypatch, request):
    options = getattr(request, "param", {})
    profile, repo = tmp_path / "profile", tmp_path / "repo"
    repo.mkdir()
    new = [NEW_TEST] if options.get("new_test") else []
    diff = DIFF + (NEW_DIFF if new else "")
    patch_id = ledger.record_patch(profile, commit_base=COMMIT, request_sha256="b" * 64,
                                   files=["calc.py", *new], diff_sha256=sha256(diff.encode()).hexdigest())
    outcomes = {"diff": diff, "testes_solicitados": ["tests/test_calc.py"], "arquivos_novos": new}
    if options.get("old_output"):
        outcomes["testes"] = result(0, "OLD_CANDIDATE_OUTPUT")
    ledger.transition_patch(profile, patch_id, "VALIDADO", outcomes=outcomes)
    session = SimpleNamespace(data_dir=profile, repo=repo, reviewed=patch_id, one_shot=False)
    monkeypatch.setattr(patch_ui, "repository_root", lambda path: repo)
    monkeypatch.setattr(implementation, "repository_root", lambda path: repo)
    monkeypatch.setattr(implementation, "_head", lambda root: COMMIT)
    return session, patch_id


def run_test(session, patch_id, monkeypatch, reasons, outcomes):
    monkeypatch.setattr(implementation, "_verify_in_worktree", lambda *args: (reasons, outcomes))
    patch_ui.handle_patch(session, "/testar", patch_id)


def inspect(session, patch_id, capsys, language):
    capsys.readouterr()
    with i18n.using(language):
        patch_ui.handle_patch(session, "/patches", patch_id)
    return " ".join(capsys.readouterr().out.split())


@pytest.mark.parametrize("visual", [False, True], ids=["plain", "rich"])
@pytest.mark.parametrize("language, previous, current", [
    ("en", "Previous successful local check", "Recorded candidate tests"),
    ("pt", "Conferência local anterior aprovada", "Testes registrados do patch"),
])
@pytest.mark.parametrize("outcome", [
    result(1, "CURRENT_FAILURE"),
    result(-1, "CURRENT_FAILURE", timed_out=True),
    result(sandbox_git.UNPROVEN_CODE, "CURRENT_FAILURE: skipped"),
], ids=["failure", "timeout", "skipped"])
def test_rejected_retest_shows_older_success_as_historical(
    reviewed_patch, monkeypatch, capsys, request, visual, language, previous, current, outcome,
):
    if visual:
        request.getfixturevalue("rich_tty")
    session, patch_id = reviewed_patch
    run_test(session, patch_id, monkeypatch, [], {"testes": result(0, "FIRST_SUCCESS")})
    before = ledger.patch_record(session.data_dir, patch_id)
    with pytest.raises(ValueError):
        run_test(session, patch_id, monkeypatch, ["CURRENT_REASON"], {"testes": outcome})
    rejected = ledger.patch_record(session.data_dir, patch_id)

    text = inspect(session, patch_id, capsys, language)

    assert rejected["estado"] == "REJEITADO"
    assert rejected["desfechos"]["ultima_verificacao"] == before["desfechos"]["ultima_verificacao"]
    assert rejected["transicoes"][:-1] == before["transicoes"]
    assert ledger.verify_patch(rejected)["status"] == "verified"
    assert "CURRENT_REASON" in text and text.index("CURRENT_REASON") < text.index(previous)
    assert previous in text and current in text and "CURRENT_FAILURE" in text
    assert "Last local check" not in text and "Última conferência" not in text


@pytest.mark.parametrize("reviewed_patch, stage, extra", [
    ({}, "candidate application", {"aplicacao": result(1, "APPLY_ERROR")}),
    ({"new_test": True}, "base application", {"aplicacao_base": result(1, "APPLY_ERROR")}),
    ({"new_test": True}, "candidate application after base", {"testes_base": result(1, "BASE_TEST"),
                                                                "aplicacao": result(1, "APPLY_ERROR")}),
], indirect=["reviewed_patch"])
@pytest.mark.parametrize("language, headline, base_label", [
    ("en", "during verification", "Recorded tests on the base"),
    ("pt", "durante a verificação", "Testes registrados na base"),
])
def test_application_failure_does_not_claim_candidate_tests_ran(
    reviewed_patch, monkeypatch, capsys, stage, extra, language, headline, base_label,
):
    session, patch_id = reviewed_patch
    first = {"testes": result(0, "FIRST_SUCCESS")}
    if ledger.patch_record(session.data_dir, patch_id)["desfechos"]["arquivos_novos"]:
        first["testes_base"] = result(1, "FIRST_BASE_FAILURE")
    run_test(session, patch_id, monkeypatch, [], first)
    with i18n.using(language):
        with pytest.raises(ValueError) as failure:
            run_test(session, patch_id, monkeypatch, ["git apply failed"], extra)
        assert headline in i18n.tr(str(failure.value))
    assert "after reviewed tests" not in str(failure.value)

    text = inspect(session, patch_id, capsys, language)
    assert "git apply failed" in text
    assert ("Previous successful local check" if language == "en" else "Conferência local anterior aprovada") in text
    assert "Candidate tests" not in text and "Testes do patch" not in text
    assert (base_label in text) == ("testes_base" in extra)


@pytest.mark.parametrize("reviewed_patch", [{"old_output": True}], indirect=True)
@pytest.mark.parametrize("language, label", [
    ("en", "Earlier candidate tests"), ("pt", "Testes anteriores do patch"),
])
def test_preexecution_failure_does_not_present_a_stored_test_as_current(
    reviewed_patch, monkeypatch, capsys, language, label,
):
    session, patch_id = reviewed_patch
    run_test(session, patch_id, monkeypatch, [], {"testes": result(0, "FIRST_SUCCESS")})
    with pytest.raises(ValueError):
        run_test(session, patch_id, monkeypatch, ["git apply failed"], {"aplicacao": result(1, "APPLY_ERROR")})

    record = ledger.patch_record(session.data_dir, patch_id)
    text = inspect(session, patch_id, capsys, language)
    assert record["desfechos"]["testes"]["saida"] == "OLD_CANDIDATE_OUTPUT"
    assert label in text and "OLD_CANDIDATE_OUTPUT" in text
    assert "Candidate tests:" not in text and "Testes do patch:" not in text


@pytest.mark.parametrize("reviewed_patch", [{"new_test": True}], indirect=True)
def test_base_only_failure_does_not_claim_a_candidate_test(reviewed_patch, monkeypatch, capsys):
    session, patch_id = reviewed_patch
    first = {"testes_base": result(1, "FIRST_BASE"), "testes": result(0, "FIRST_SUCCESS")}
    run_test(session, patch_id, monkeypatch, [], first)
    with pytest.raises(ValueError):
        run_test(session, patch_id, monkeypatch, ["BASE_REASON"], {"testes_base": result(0, "BASE_OUTPUT")})

    text = inspect(session, patch_id, capsys, "en")
    assert "BASE_REASON" in text and "Previous successful local check" in text
    assert "Recorded tests on the base" in text and "BASE_OUTPUT" in text
    assert "Candidate tests:" not in text


@pytest.mark.parametrize("reviewed_patch", [{"new_test": True, "old_output": True}], indirect=True)
def test_base_failure_shows_both_records_without_claiming_the_old_candidate_is_current(
    reviewed_patch, monkeypatch, capsys,
):
    session, patch_id = reviewed_patch
    first = {"testes_base": result(1, "FIRST_BASE"), "testes": result(0, "FIRST_SUCCESS")}
    run_test(session, patch_id, monkeypatch, [], first)
    with pytest.raises(ValueError):
        run_test(session, patch_id, monkeypatch, ["BASE_REASON"], {"testes_base": result(0, "BASE_OUTPUT")})

    text = inspect(session, patch_id, capsys, "en")
    assert "BASE_REASON" in text and "Previous successful local check" in text
    assert "Recorded candidate tests" in text and "OLD_CANDIDATE_OUTPUT" in text
    assert "Recorded tests on the base" in text and "BASE_OUTPUT" in text
    assert "Candidate tests:" not in text


def test_interruption_preserves_last_completed_receipt_and_success_replaces_it(
    reviewed_patch, monkeypatch, capsys,
):
    session, patch_id = reviewed_patch
    run_test(session, patch_id, monkeypatch, [], {"testes": result(0, "FIRST_SUCCESS")})
    before = ledger.patch_record(session.data_dir, patch_id)

    def interrupted(*args):
        raise KeyboardInterrupt

    monkeypatch.setattr(implementation, "_verify_in_worktree", interrupted)
    with pytest.raises(KeyboardInterrupt):
        patch_ui.handle_patch(session, "/testar", patch_id)
    assert ledger.patch_record(session.data_dir, patch_id) == before
    text = inspect(session, patch_id, capsys, "en")
    assert "Last local check" in text and "Previous successful local check" not in text

    monkeypatch.setattr("anaconda_harness.ledger_patches._now", lambda: "2099-01-01T00:00:00+00:00")
    run_test(session, patch_id, monkeypatch, [], {"testes": result(0, "SECOND_SUCCESS")})
    after = ledger.patch_record(session.data_dir, patch_id)
    assert after["estado"] == "VALIDADO" and after["transicoes"] == before["transicoes"]
    assert after["desfechos"]["ultima_verificacao"]["em"] == "2099-01-01T00:00:00+00:00"
    assert ledger.verify_patch(after)["status"] == "verified"
    text = inspect(session, patch_id, capsys, "en")
    assert "Last local check" in text and "Previous successful local check" not in text
