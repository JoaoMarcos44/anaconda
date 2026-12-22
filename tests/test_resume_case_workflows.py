"""Real Git workflows for case selection and session restoration."""
from __future__ import annotations

import os
import subprocess

import pytest

from anaconda_harness import investigations
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.policy import set_policy
from anaconda_harness.snapshot import _environment, _git_executable
from anaconda_harness.terminal import Session


@pytest.fixture
def project(tmp_path):
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    fixture_repository(repo, {"src/app.py": "value = 1\n",
                              "other/app.py": "".join(f"value_{n} = {n}\n" for n in range(1, 75))}, "fixture")
    case = investigations.create(profile, repo / "src", "src", authorized=True,
                                 hypothesis="Conferir valor", contract="Manter o contrato")
    return repo, profile, case


@pytest.mark.parametrize("report_scope", ["src", "other"])
def test_restore_case_checkpoint_respects_narrower_repository_directory(project, report_scope):
    repo, profile, case = project
    analyzer = Session(repo=repo, data_dir=profile)
    analyzer.execute(f"/analisar {report_scope}")
    audit_id = analyzer.audit_id
    assert audit_id
    writer = Session(repo=repo, scope="src", data_dir=profile)
    writer.execute(f"/caso {case['id']}")
    writer.execute(f"/relatorio {audit_id}")
    writer.execute("/checkpoint")

    restored = Session(repo=repo / "src", scope="src", data_dir=profile)
    restored.execute("/retomar")
    assert restored.investigation_id == case["id"]
    assert restored.audit_id == (audit_id if report_scope == "src" else None)
    if report_scope == "src":
        restored.execute("/relatorio")
    else:
        with pytest.raises(ValueError, match="/relatorio ID_DA_ANÁLISE"):
            restored.execute("/relatorio")


def test_failed_restoration_and_case_selection_leave_session_usable(project, capsys):
    repo, profile, _ = project
    set_policy(profile, repo, ["."], [], False)
    first = investigations.create(profile, repo, "src", authorized=True, hypothesis="Primeira", contract="Contrato")
    second = investigations.create(profile, repo, "other", authorized=True, hypothesis="Segunda", contract="Contrato")
    session = Session(repo=repo, scope="src", data_dir=profile)
    session.execute(f"/caso {first['id']}")
    session.execute("/checkpoint")
    session.execute("/escopo other")
    session.execute(f"/caso {second['id']}")
    session.execute("/ler other/app.py")
    assert session.page["next_line"] == 61
    capsys.readouterr()
    set_policy(profile, repo, ["other"], [], False)

    with pytest.raises(ValueError, match="policy"):
        session.execute("/retomar")
    for command in ("/caso", "/caso-retomar"):
        with pytest.raises(ValueError, match="escopo"):
            session.execute(f"{command} {first['id']}")
    assert (session.scope, session.investigation_id) == ("other", second["id"])
    session.execute("/mais")
    page = capsys.readouterr().out
    assert "value_61 = 61" in page and "value_1 = 1" not in page

    set_policy(profile, repo, ["."], [], False)
    session.execute("/retomar")
    assert (session.scope, session.investigation_id) == ("src", first["id"])
    session.execute("/caso-retomar")
    assert investigations.get(profile, first["id"])["status"] == "active"


def test_stale_case_can_be_inspected_restored_and_rebased_after_failed_resume(project):
    repo, profile, case = project
    case_id = case["id"]
    investigations.update(profile, repo, case_id,
                          {"type": "pause", "stop_reason": "Pausa", "next_action": "Conferir"},
                          request_id="pause")
    other = investigations.create(profile, repo, "src", authorized=True, hypothesis="Outra", contract="Contrato")
    session = Session(repo=repo, scope="src", data_dir=profile)
    session.execute(f"/caso {case_id}")
    session.execute("/checkpoint")
    session.execute(f"/caso {other['id']}")
    before = investigations.get(profile, case_id)
    (repo / "src/app.py").write_text("value = 3\n", encoding="utf-8")
    git = [_git_executable(), "-C", str(repo)]
    subprocess.run([*git, "add", "src/app.py"], check=True, capture_output=True, env=_environment(), timeout=30)
    subprocess.run([*git, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                    "-c", "commit.gpgsign=false", "-c", f"core.hooksPath={os.devnull}", "commit", "-qm", "change"],
                   check=True, capture_output=True, env=_environment(), timeout=30)

    with pytest.raises(ValueError, match="desatualizado"):
        session.execute(f"/caso-retomar {case_id}")
    assert session.investigation_id == other["id"]
    assert investigations.get(profile, case_id) == before
    session.execute(f"/caso {case_id}")
    session.execute("/retomar")
    assert session.investigation_id == case_id
    assert investigations.get(profile, case_id) == before

    investigations.update(profile, repo, case_id, {"type": "rebase", "authorized": True}, request_id="rebase")
    session.execute("/caso-retomar")
    assert investigations.get(profile, case_id)["status"] == "active"


def test_checkpoints_are_kept_separate_when_switching_repositories(project, tmp_path):
    repo, profile, case = project
    other_repo = tmp_path / "second-repo"
    fixture_repository(other_repo, {"src/app.py": "value = 2\n"}, "second")
    other = investigations.create(profile, other_repo, "src", authorized=True,
                                  hypothesis="Segunda", contract="Contrato")
    session = Session(repo=repo, scope="src", data_dir=profile)
    session.execute(f"/caso {case['id']}")
    session.execute("/checkpoint")
    session.execute(f'/repo "{other_repo}"')
    session.execute("/escopo src")
    session.execute(f"/caso {other['id']}")

    for command in ("/caso", "/caso-retomar"):
        with pytest.raises(ValueError, match="repository differs"):
            session.execute(f"{command} {case['id']}")
    with pytest.raises(ValueError, match="no session checkpoint"):
        session.execute("/retomar")
    assert (session.repo, session.scope, session.investigation_id) == (other_repo, "src", other["id"])
    session.execute("/caso-retomar")
    session.execute("/checkpoint")

    session.execute(f'/repo "{repo}"')
    session.execute("/retomar")
    assert (session.repo, session.scope, session.investigation_id) == (repo, "src", case["id"])
    session.execute(f'/repo "{other_repo}"')
    session.execute("/retomar")
    assert (session.repo, session.scope, session.investigation_id) == (other_repo, "src", other["id"])
