"""Known-ID case resumption through the public console and CLI dispatchers."""
import shutil
import subprocess

import pytest

from anaconda_harness import cli, investigations
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.policy import set_policy
from anaconda_harness.snapshot import _environment, _git_executable
from anaconda_harness.terminal import Session


HYPOTHESIS = "A soma pode ignorar taxas"
NEXT_ACTION = "Conferir arredondamento no contrato"


@pytest.fixture
def paused_case(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    fixture_repository(repo, {"src/app.py": "value = 1\n", "other/app.py": "value = 2\n"}, "UX1")
    profile = tmp_path / "profile"
    case = investigations.create(profile, repo, "src", authorized=True,
                                 hypothesis=HYPOTHESIS, contract="A soma inclui as taxas")
    investigations.update(profile, repo, case["id"], {
        "type": "pause", "stop_reason": "Aguardar contrato", "next_action": NEXT_ACTION,
    }, request_id="pause")
    previous = investigations.create(profile, repo, "src", authorized=True,
                                     hypothesis="Outro caso selecionado", contract="Outro contrato")
    monkeypatch.setattr(Session, "ask", lambda *a, **kw: pytest.fail("unexpected model conversation"))
    monkeypatch.setattr(Session, "audit", lambda *a, **kw: pytest.fail("unexpected audit"))
    return repo, profile, case["id"], previous["id"]


def assert_summary(output, case_id):
    assert f"Caso: {case_id}" in output
    assert "Status: active" in output
    assert f"Hipótese: {HYPOTHESIS}" in output
    assert f"Próxima ação: {NEXT_ACTION}" in output
    assert "/caso" in output


def test_known_id_resumes_in_one_command_with_same_outcome(paused_case, tmp_path, capsys):
    repo, profile, case_id, previous_id = paused_case
    before = investigations.get(profile, case_id)
    backup = tmp_path / "profile-backup"
    shutil.copytree(profile, backup)
    two_step = Session(repo=repo, scope="src", data_dir=profile, investigation_id=previous_id)
    for command in (f"/caso {case_id}", "/caso-retomar"):
        two_step.execute(command)
    expected = investigations.get(profile, case_id)
    capsys.readouterr()

    assert profile.parent == tmp_path and profile.name == "profile"
    shutil.rmtree(profile)
    shutil.copytree(backup, profile)
    direct = Session(repo=repo, scope="src", data_dir=profile, investigation_id=previous_id)
    direct.execute(f"/caso-retomar {case_id}")
    actual = investigations.get(profile, case_id)
    assert direct.investigation_id == case_id
    for key in ("status", "hypothesis", "contract", "next_action", "scope", "commit", "policy", "targets", "configs"):
        assert actual[key] == expected[key]
    assert len(actual["revisions"]) == len(expected["revisions"]) == len(before["revisions"]) + 1
    assert actual["revisions"][-1]["event"] == {"type": "resume"}
    assert_summary(capsys.readouterr().out, case_id)


@pytest.mark.parametrize("explicit_id", [False, True], ids=["selected-case", "known-id"])
def test_already_active_case_shows_context_without_extra_revision(paused_case, capsys, explicit_id):
    repo, profile, case_id, _ = paused_case
    investigations.update(profile, repo, case_id, {"type": "resume"}, request_id="already-active")
    before = investigations.get(profile, case_id)
    session = Session(repo=repo, scope="src", data_dir=profile, investigation_id=case_id)
    session.execute("/caso-retomar" + (f" {case_id}" if explicit_id else ""))
    output = capsys.readouterr().out
    assert "já está ativo" in output
    assert_summary(output, case_id)
    assert investigations.get(profile, case_id)["revisions"] == before["revisions"]


@pytest.mark.parametrize("form", ["case-id", "positional", "matching-ids", "positional-inferred-scope"])
def test_cli_resume_forms_preserve_one_action_and_context(paused_case, capsys, form):
    repo, profile, case_id, _ = paused_case
    before = investigations.get(profile, case_id)
    options = ["--repo", str(repo), "--ledger-dir", str(profile)]
    positional = [case_id] if form != "case-id" else []
    if form == "positional":
        options += ["--scope", "src"]
    elif form != "positional-inferred-scope":
        options += ["--case-id", case_id]
    assert cli.main(["caso-retomar", *positional, *options]) == 0
    assert_summary(capsys.readouterr().out, case_id)
    after = investigations.get(profile, case_id)
    assert after["status"] == "active" and after["next_action"] == NEXT_ACTION
    assert len(after["revisions"]) == len(before["revisions"]) + 1
    assert cli.main(["caso-retomar", *positional, *options]) == 0
    output = capsys.readouterr().out
    assert "já está ativo" in output
    assert_summary(output, case_id)
    assert investigations.get(profile, case_id)["revisions"] == after["revisions"]


def test_missing_next_action_is_explicit_without_inventing_one(paused_case, capsys):
    repo, profile, _, case_id = paused_case
    before = investigations.get(profile, case_id)
    session = Session(repo=repo, scope="src", data_dir=profile)
    session.execute(f"/caso-retomar {case_id}")
    assert "Próxima ação: Não registrada." in capsys.readouterr().out
    assert investigations.get(profile, case_id)["revisions"] == before["revisions"]


def test_cli_conflicting_case_ids_do_not_mutate_either_case(paused_case, capsys):
    repo, profile, case_id, previous_id = paused_case
    before = {iid: investigations.get(profile, iid) for iid in (case_id, previous_id)}
    assert cli.main(["caso-retomar", case_id, "--repo", str(repo), "--ledger-dir", str(profile),
                     "--case-id", previous_id]) == 1
    error = capsys.readouterr().err
    assert "ID" in error and "--case-id" in error
    for iid in before:
        assert investigations.get(profile, iid) == before[iid]


@pytest.mark.parametrize("form", ["case-id", "positional"])
@pytest.mark.parametrize("boundary", ["other-scope", "root-scope", "sibling-directory"])
def test_cli_resume_preserves_explicit_scope_and_directory(paused_case, capsys, form, boundary):
    repo, profile, case_id, _ = paused_case
    before = investigations.get(profile, case_id)
    location = repo / "other" if boundary == "sibling-directory" else repo
    options = ["--repo", str(location), "--ledger-dir", str(profile)]
    if boundary != "sibling-directory":
        options += ["--scope", "other" if boundary == "other-scope" else "."]
    positional = [case_id] if form == "positional" else []
    if form == "case-id":
        options += ["--case-id", case_id]
    assert cli.main(["caso-retomar", *positional, *options]) == 1
    error = capsys.readouterr().err
    assert ("authorized repository directory" if boundary == "sibling-directory" else "escopo") in error
    assert investigations.get(profile, case_id) == before


def test_open_console_does_not_adopt_scope_from_positional_resume_id(paused_case):
    repo, profile, case_id, previous_id = paused_case
    session = Session(repo=repo, scope=".", data_dir=profile, investigation_id=previous_id)
    before = investigations.get(profile, case_id)
    with pytest.raises(ValueError, match="escopo"):
        session.execute(f"/caso-retomar {case_id}")
    assert (session.repo, session.scope, session.investigation_id) == (repo, ".", previous_id)
    assert investigations.get(profile, case_id) == before


@pytest.mark.parametrize("problem, expected_error", [
    ("missing", "unknown investigation ID"),
    ("long-id", "invalid investigation ID"),
    ("invalid-id", "invalid investigation ID"),
    ("scope", "escopo"),
    ("directory", "authorized repository directory"),
    ("repository", "repository differs"),
    ("commit", "desatualizado"),
    ("policy", "desatualizado"),
    ("capacity", "revision limit"),
])
def test_failed_resume_preserves_previous_selection_and_case(
    paused_case, tmp_path, monkeypatch, problem, expected_error,
):
    repo, profile, case_id, previous_id = paused_case
    session = Session(repo=repo, scope="src", data_dir=profile, investigation_id=previous_id)
    requested = case_id
    if problem == "missing":
        requested = "case_missing"
    elif problem == "long-id":
        requested = "x" * 129
    elif problem == "invalid-id":
        requested = "../outside"
    elif problem == "scope":
        session.scope = "other"
    elif problem == "directory":
        session.repo, session.scope = repo / "other", "other"
    elif problem == "repository":
        other = tmp_path / "other-repo"
        fixture_repository(other, {"src/app.py": "value = 1\n"}, "other")
        session.repo = other
    elif problem == "commit":
        (repo / "src/app.py").write_text("value = 3\n", encoding="utf-8")
        for args in (["add", "src/app.py"], ["-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                     "-c", "commit.gpgsign=false", "-c", "core.hooksPath=", "commit", "-qm", "changed"]):
            subprocess.run([_git_executable(), "-C", str(repo), *args], env=_environment(),
                           check=True, capture_output=True, timeout=30)
    elif problem == "policy":
        set_policy(profile, repo, ["src"], [], False)
    elif problem == "capacity":
        monkeypatch.setattr(investigations, "MAX_REVISIONS", len(investigations.get(profile, case_id)["revisions"]))
    before = investigations.get(profile, case_id)
    selection = (session.repo, session.scope, session.investigation_id)
    with pytest.raises(ValueError, match=expected_error):
        session.execute(f"/caso-retomar {requested}")
    assert (session.repo, session.scope, session.investigation_id) == selection
    assert investigations.get(profile, case_id) == before


def test_inspecting_case_and_restoring_checkpoint_do_not_resume(paused_case, capsys):
    repo, profile, case_id, _ = paused_case
    session = Session(repo=repo, scope="src", data_dir=profile)
    before = investigations.get(profile, case_id)
    session.execute(f"/caso {case_id}")
    details = capsys.readouterr().out
    assert HYPOTHESIS in details and NEXT_ACTION in details and "contract" in details
    session.execute("/checkpoint")
    restored = Session(repo=repo, scope="src", data_dir=profile)
    restored.execute("/retomar")
    assert restored.investigation_id == case_id
    assert investigations.get(profile, case_id) == before


def test_resume_without_selection_still_requires_a_case(paused_case):
    repo, profile, _, _ = paused_case
    session = Session(repo=repo, scope="src", data_dir=profile)
    with pytest.raises(ValueError, match="Selecione.*caso"):
        session.execute("/caso-retomar")


def test_help_advertises_optional_case_id(capsys):
    assert cli.main(["ajuda", "caso-retomar"]) == 0
    assert "/caso-retomar [ID]" in capsys.readouterr().out
