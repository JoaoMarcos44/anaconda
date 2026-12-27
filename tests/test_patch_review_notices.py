"""A saved diff, a document check and a test plan require different review notices."""
from contextlib import nullcontext
import hashlib
from types import SimpleNamespace

import pytest

from anaconda_harness import i18n, implementation, ledger, patch_kind, patch_ui
from anaconda_harness.experiment_data import fixture_repository
from tests.test_patch_ui import DIFF, count_inputs, git


@pytest.fixture
def proposal(tmp_path, monkeypatch):
    def fail(*args, **kwargs):
        pytest.fail("A patch without a test plan must not execute any test command")

    monkeypatch.setattr(implementation, "execute", fail)
    checks = []
    monkeypatch.setattr(patch_ui, "_working", lambda text: checks.append(i18n.tr(text)) or nullcontext())

    def create(*, document=False, previous=False, partial=False, empty_plan=False):
        profile, repo = tmp_path / "profile", tmp_path / "repo"
        name = "README.md" if document else "calc.py"
        source = "def soma(a, b):\n    return a - b\n"
        files = {name: source}
        diff = DIFF.replace("calc.py", name)
        outcomes = {}
        if document:
            outcomes.update(pedido=patch_kind.DOCUMENTS, testes_solicitados=[], arquivos_novos=[])
        if empty_plan:
            outcomes.update(testes_solicitados=[], arquivos_novos=[])
        if previous:
            outcomes["testes"] = {"codigo": 0, "tempo": 1.0, "estourou_prazo": False,
                                   "comando": ["python", "-m", "pytest", "tests/test_archived.py"]}
        if partial:
            files["second.py"] = source
            diff += DIFF.replace("calc.py", "second.py")
        head = fixture_repository(repo, files, "before")
        with ledger.patch_attempt(profile, commit_base=head, request_sha256="a" * 64) as patch_id:
            ledger.transition_patch(profile, patch_id, "VALIDADO", files=list(files),
                                    diff_sha256=hashlib.sha256(diff.encode()).hexdigest(),
                                    outcomes={"diff": diff, **outcomes})
        if partial:
            (repo / name).write_text(source.replace("a - b", "a + b"), encoding="utf-8")
        session = SimpleNamespace(data_dir=profile, repo=repo, reviewed=None, one_shot=False)
        return session, patch_id, checks

    return create


@pytest.mark.parametrize("language, warning, question, checking", [
    ("en", "No test plan was saved", "without running tests", "Checking the saved patch"),
    ("pt", "Nenhum plano de testes foi salvo", "sem rodar testes", "Conferindo o patch salvo"),
])
@pytest.mark.parametrize("previous", [False, True])
def test_legacy_apply_warns_before_consent_even_with_a_past_success(
    proposal, monkeypatch, capsys, language, warning, question, checking, previous,
):
    session, patch_id, checks = proposal(previous=previous)
    original = ledger.patch_record(session.data_dir, patch_id)
    prompts = count_inputs(monkeypatch, ["yes", implementation.short_id(patch_id)])
    entry = input

    def answer(prompt):
        if not prompts:
            before = " ".join(capsys.readouterr().out.split())
            assert warning in before and ("tests/test_archived.py" in before) == previous
            assert "awaiting diff review" not in before and "aguardando a revisão" not in before
            assert question in prompt and not checks
        return entry(prompt)

    monkeypatch.setattr("builtins.input", answer)
    with i18n.using(language):
        patch_ui.handle_patch(session, "/aplicar", patch_id)
    assert len(prompts) == 2 and len(checks) == 1 and checking in checks[0]
    record = ledger.patch_record(session.data_dir, patch_id)
    assert record["estado"] == "APLICADO" and ledger.verify_patch(record)["status"] == "verified"
    assert record["desfechos"].get("testes") == original["desfechos"].get("testes")
    assert "ultima_verificacao" not in record["desfechos"]
    assert "a + b" in (session.repo / "calc.py").read_text(encoding="utf-8")
    assert git(session.repo, "rev-parse", "HEAD").strip() == record["commit_base"]
    assert git(session.repo, "diff", "--cached", "--name-only") == ""


@pytest.mark.parametrize("answers", [[""], ["yes", ""], ["yes", "invalid"]])
def test_stopping_legacy_recovery_preserves_the_existing_partial_changes(proposal, monkeypatch, capsys, answers):
    session, patch_id, checks = proposal(partial=True)
    before = ledger.patch_record(session.data_dir, patch_id)
    prompts = count_inputs(monkeypatch, answers)
    with pytest.raises(ValueError) as failure:
        patch_ui.handle_patch(session, "/aplicar", patch_id)
    assert "without running tests" in prompts[0] and not checks
    if not answers[-1]:
        assert isinstance(failure.value, patch_ui.Cancelled) and "No additional changes" in str(failure.value)
    else:
        assert "does not match" in str(failure.value) and "Nothing was applied." not in str(failure.value)
    out = " ".join(capsys.readouterr().out.split())
    assert "already have its changes: calc.py" in out and "the tests run" not in out
    assert ledger.patch_record(session.data_dir, patch_id) == before
    assert "a + b" in (session.repo / "calc.py").read_text(encoding="utf-8")
    assert "a - b" in (session.repo / "second.py").read_text(encoding="utf-8")


def test_non_interactive_legacy_review_requires_the_exact_id_and_preserves_the_warning(proposal, monkeypatch, capsys):
    session, patch_id, checks = proposal()
    monkeypatch.setattr(patch_ui, "_interactive", lambda: False)
    session.reviewed = implementation.short_id(patch_id)
    with pytest.raises(ValueError, match="must match the full patch ID"):
        patch_ui.handle_patch(session, "/aplicar", patch_id)
    session.reviewed = patch_id
    with pytest.raises(ValueError, match="does not contain a test plan"):
        patch_ui.handle_patch(session, "/testar", patch_id)
    assert not checks
    assert ledger.patch_record(session.data_dir, patch_id)["estado"] == "VALIDADO"
    capsys.readouterr()
    patch_ui.handle_patch(session, "/aplicar", patch_id)
    out = " ".join(capsys.readouterr().out.split())
    assert out.index("No test plan was saved") < out.index("APPLIED")
    assert len(checks) == 1 and "Running reviewed tests" not in checks[0]


@pytest.mark.parametrize("test_only", [False, True])
def test_a_modern_empty_plan_for_code_cannot_use_the_legacy_exception(proposal, monkeypatch, capsys, test_only):
    session, patch_id, checks = proposal(empty_plan=True)
    prompts = count_inputs(monkeypatch, ["yes", implementation.short_id(patch_id)])
    with pytest.raises(ValueError, match="REJECTED"):
        patch_ui.handle_patch(session, "/testar" if test_only else "/aplicar", patch_id)
    assert "without running tests" not in prompts[0] and "No test plan was saved" not in capsys.readouterr().out
    assert ledger.patch_record(session.data_dir, patch_id)["estado"] == "REJEITADO"
    assert "a - b" in (session.repo / "calc.py").read_text(encoding="utf-8")


@pytest.mark.parametrize("change", ["head", "staged"])
def test_legacy_confirmation_cannot_authorize_a_later_checkout_change(proposal, monkeypatch, change):
    session, patch_id, checks = proposal()
    original = ledger.patch_record(session.data_dir, patch_id)
    prompts = count_inputs(monkeypatch, ["yes", implementation.short_id(patch_id)])
    entry = input
    state = []

    def answer(prompt):
        reply = entry(prompt)
        if len(prompts) == 2:
            (session.repo / "calc.py").write_text("local_edit = True\n", encoding="utf-8")
            git(session.repo, "add", "calc.py")
            if change == "head":
                git(session.repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                    "-c", "commit.gpgsign=false", "-c", "core.hooksPath=", "commit", "-q", "-m", "later")
            state.extend((git(session.repo, "rev-parse", "HEAD"), git(session.repo, "show", ":calc.py")))
        return reply

    monkeypatch.setattr("builtins.input", answer)
    with pytest.raises(ValueError, match="HEAD" if change == "head" else "calc.py"):
        patch_ui.handle_patch(session, "/aplicar", patch_id)
    assert len(prompts) == 2 and "without running tests" in prompts[0]
    assert ledger.patch_record(session.data_dir, patch_id) == original
    assert [git(session.repo, "rev-parse", "HEAD"), git(session.repo, "show", ":calc.py")] == state
    assert (session.repo / "calc.py").read_text(encoding="utf-8") == "local_edit = True\n"


def test_document_check_is_not_described_as_a_test_or_a_missing_plan(proposal, monkeypatch, capsys):
    session, patch_id, checks = proposal(document=True)
    prompts = count_inputs(monkeypatch, ["yes", implementation.short_id(patch_id)])
    patch_ui.handle_patch(session, "/aplicar", patch_id)
    out = " ".join(capsys.readouterr().out.split())
    assert "Only documents change" in out and "No test plan was saved" not in out
    assert "Apply the patch" in prompts[0] and "tests" not in prompts[0]
    assert len(checks) == 1 and "Checking the document patch" in checks[0]
    record = ledger.patch_record(session.data_dir, patch_id)
    assert record["estado"] == "APLICADO" and record["desfechos"]["aplicacao"]["codigo"] == 0
    assert "testes" not in record["desfechos"]


@pytest.mark.parametrize("at", ["question", "id", "verification"])
def test_interrupting_recovery_preserves_files_and_the_retry_command(proposal, monkeypatch, capsys, at):
    from anaconda_harness import terminal

    review, patch_id, checks = proposal(partial=True)
    session = terminal.Session(data_dir=review.data_dir, repo=review.repo)
    command = f"/apply {implementation.short_id(patch_id)}"
    record = ledger.patch_record(session.data_dir, patch_id)
    before = {name: (session.repo / name).read_bytes() for name in record["arquivos"]}

    def stop(*args, **kwargs):
        raise KeyboardInterrupt

    count_inputs(monkeypatch, ["yes", implementation.short_id(patch_id)] * 2)
    if at == "question":
        monkeypatch.setattr(patch_ui.console_ui, "agreed", stop)
    elif at == "id":
        monkeypatch.setattr(patch_ui.console_ui, "agreed", lambda question: True)
        monkeypatch.setattr(patch_ui.console_ui, "ask", stop)
    else:
        monkeypatch.setattr(implementation, "verify_after_review", stop)

    with i18n.using("en"):
        assert session.execute(command) is None
    shown = " ".join(capsys.readouterr().out.split())
    assert "already have its changes: calc.py" in shown
    assert "No additional changes were made." in shown and "Nothing was applied." not in shown
    assert session.failed_line == command
    assert len(checks) == (1 if at == "verification" else 0)
    assert ledger.patch_record(session.data_dir, patch_id) == record
    assert {name: (session.repo / name).read_bytes() for name in before} == before
    with pytest.raises(KeyboardInterrupt):
        session.execute(command, interactive=False)


@pytest.mark.parametrize("reviewed", [None, "wrong-patch"])
def test_non_interactive_recovery_does_not_deny_prior_changes(proposal, monkeypatch, reviewed):
    session, patch_id, checks = proposal(partial=True)
    session.reviewed = reviewed
    monkeypatch.setattr(patch_ui, "_interactive", lambda: False)
    with pytest.raises(ValueError) as failure:
        patch_ui.handle_patch(session, "/aplicar", patch_id)
    message = str(failure.value)
    assert "--yes-i-reviewed" in message and "Nothing was applied." not in message
    assert not checks
    assert "a + b" in (session.repo / "calc.py").read_text(encoding="utf-8")
    assert "a - b" in (session.repo / "second.py").read_text(encoding="utf-8")


@pytest.mark.parametrize("stage", ["initial", "shell"])
@pytest.mark.parametrize("language, status", [
    ("en", "No additional changes were made."), ("pt", "Nenhuma outra mudança foi feita."),
])
def test_recovery_interrupts_use_the_same_notice_on_startup_and_in_the_shell(
        proposal, monkeypatch, capsys, stage, language, status):
    from anaconda_harness import cli, terminal, terminal_dispatch

    review, patch_id, checks = proposal(partial=True)
    before = ledger.patch_record(review.data_dir, patch_id)

    def stop(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(implementation, "verify_after_review", stop)
    monkeypatch.setenv("ANACONDA_LANG", language)
    with i18n.using(language):
        if stage == "shell":
            rc = cli.main(["--repo", str(review.repo), "--ledger-dir", str(review.data_dir),
                           "apply", patch_id, "--yes-i-reviewed", patch_id])
            captured = capsys.readouterr()
            assert rc == 130, captured
            notice = captured.err
        else:
            session = terminal.Session(data_dir=review.data_dir, repo=review.repo)
            session.reviewed = patch_id
            monkeypatch.setattr(patch_ui.console_ui, "interactive_terminal", lambda: True)
            assert terminal_dispatch.initial_command(session, ("/aplicar", patch_id), None, authorized=False) is None
            assert session.reviewed is None and session.failed_line == f"{i18n.usage('/apply')} {patch_id}"
            notice = capsys.readouterr().out
    assert status in " ".join(notice.split())
    assert len(checks) == 1
    assert ledger.patch_record(review.data_dir, patch_id) == before
    assert "a + b" in (review.repo / "calc.py").read_text(encoding="utf-8")
    assert "a - b" in (review.repo / "second.py").read_text(encoding="utf-8")
