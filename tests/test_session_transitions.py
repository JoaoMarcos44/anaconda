"""Real session transitions preserve the right local checkpoint context."""
from __future__ import annotations

from contextlib import nullcontext

import pytest

from anaconda_harness import investigations, terminal, theme
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.policy import set_policy
from anaconda_harness.session_state import resume
from anaconda_harness.terminal import Session


@pytest.fixture
def project(tmp_path):
    repo = tmp_path / "repo"
    fixture_repository(repo, {"src/app.py": "value = 1\n", "other/app.py": "value = 2\n"}, "fixture")
    return repo, tmp_path / "profile"


def test_objective_survives_plain_checkpoint_and_can_be_cleared(project, capsys):
    repo, profile = project
    session = Session(data_dir=profile)
    session.execute(f'/repo "{repo}"')
    session.execute("/escopo src")
    session.execute("/checkpoint objetivo Conferir o valor calculado")
    session.execute("/checkpoint")
    session.execute("/escopo other")
    capsys.readouterr()

    session.execute("/retomar")
    assert session.scope == "src"
    assert "Conferir o valor calculado" in capsys.readouterr().out

    session.execute("/checkpoint sem-objetivo")
    session.execute("/retomar")
    assert "Conferir o valor calculado" not in capsys.readouterr().out
    assert "objective" not in resume(profile, repo)


def test_changing_case_does_not_reuse_previous_case_objective(project, capsys):
    repo, profile = project
    first = investigations.create(profile, repo, "src", authorized=True, hypothesis="Primeira", contract="Contrato")
    second = investigations.create(profile, repo, "src", authorized=True, hypothesis="Segunda", contract="Contrato")
    session = Session(repo=repo, data_dir=profile)
    session.execute("/escopo src")
    session.execute(f"/caso {first['id']}")
    session.execute("/checkpoint objetivo Conferir a primeira hipótese")
    session.execute(f"/caso {second['id']}")
    session.execute("/checkpoint")
    capsys.readouterr()

    session.execute("/retomar")
    assert session.investigation_id == second["id"]
    assert "Conferir a primeira hipótese" not in capsys.readouterr().out
    assert "objective" not in resume(profile, repo)


def test_failed_checkpoint_keeps_the_saved_objective(project):
    repo, profile = project
    session = Session(repo=repo, data_dir=profile)
    session.execute("/escopo src")
    session.execute("/checkpoint objetivo Conferir os limites")

    with pytest.raises(ValueError, match="objetivo local"):
        session.execute("/checkpoint objetivo " + "x" * 241)

    assert resume(profile, repo)["objective"] == "Conferir os limites"
    assert session.scope == "src"


def test_failed_resume_keeps_selected_case_and_conversation(project):
    repo, profile = project
    saved = Session(repo=repo, data_dir=profile)
    saved.execute("/escopo src")
    saved.execute("/checkpoint objetivo Conferir o código")

    case = investigations.create(profile, repo, "other", authorized=True, hypothesis="Hipótese", contract="Contrato")
    current = Session(repo=repo, data_dir=profile)
    current.execute("/escopo other")
    current.execute(f"/caso {case['id']}")
    current.chat.history = [("Pergunta local", "Resposta local")]
    current.chat.approved = True
    set_policy(profile, repo, ["other"], [], False)

    with pytest.raises(ValueError, match="policy"):
        current.execute("/retomar")

    assert current.scope == "other"
    assert current.investigation_id == case["id"]
    assert current.chat.history == [("Pergunta local", "Resposta local")]
    assert current.chat.approved is True


@pytest.mark.parametrize("switch_model", [False, True])
def test_resume_warns_fully_for_restored_model(project, monkeypatch, capsys, switch_model):
    repo, profile = project
    session = Session(repo=repo, data_dir=profile, model="fixture-original")
    monkeypatch.setattr(theme, "mode", lambda *args, **kwargs: theme.Mode(rich=True, color=False))
    monkeypatch.setattr(terminal, "client_present", lambda provider: True)
    monkeypatch.setattr(terminal, "_working", lambda label: nullcontext())
    monkeypatch.setattr(session.chat, "ask", lambda *args, **kwargs: {
        "answer": "Resposta local", "provider_execution": {"evaluation_status": "inconclusive"},
    })

    session.execute("/escopo src")
    session.execute("/checkpoint")
    if switch_model:
        session.execute("/modelo fixture-outro")
    session.ask("Primeira pergunta", authorized=True)
    assert "Identidade do modelo inconclusiva nesta resposta de conversa." in capsys.readouterr().out

    session.execute("/retomar")
    assert session.model == "fixture-original"
    capsys.readouterr()
    session.ask("Pergunta após retomar", authorized=True)
    assert "Identidade do modelo inconclusiva nesta resposta de conversa." in capsys.readouterr().out
