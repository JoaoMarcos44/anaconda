"""Real session transitions preserve the right local checkpoint context."""
from __future__ import annotations

import subprocess
import sys

import pytest

from anaconda_harness import implementation, investigations, ledger, terminal, theme
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.policy import set_policy
from anaconda_harness.session_state import resume
from anaconda_harness.terminal import Session


@pytest.fixture
def project(tmp_path):
    repo = tmp_path / "repo"
    fixture_repository(repo, {"src/app.py": "value = 1\n", "other/app.py": "value = 2\n"}, "fixture")
    return repo, tmp_path / "profile"


@pytest.fixture
def retired_destination(project):
    repo, profile = project
    Session(repo=repo, data_dir=profile, scope="src", use_sources=True).execute("/checkpoint")
    # Recreate the provider field written before the HTTP API was retired.
    with ledger._store(profile).connect() as conn:
        conn.execute("UPDATE anaconda_session_state SET provider='claude'")
    session = Session(repo=repo, data_dir=profile)
    session.execute("/retomar")
    assert session.provider == "claude"
    return session


@pytest.mark.parametrize("provider", ["codex", "claude-code"])
def test_retired_destination_can_be_replaced_and_saved(retired_destination, provider, capsys):
    session = retired_destination
    session.execute("/provedor " + provider)
    session.execute("/orcamento prever Explique src/app.py")
    assert "src/app.py" in capsys.readouterr().out
    assert not session.chat.approved
    session.execute("/checkpoint")
    saved = resume(session.data_dir, session.repo)
    assert (saved["provider"], saved["model"]) == (provider, terminal.DEFAULT_MODELS[provider])


def test_retired_destination_cannot_terminate_a_local_session(retired_destination, capsys):
    session = retired_destination
    for command in ("/plano", "/privacidade", "/auditar"):
        with pytest.raises(ValueError, match="/provedor"):
            session.execute(command)
    session.execute("/ler src/app.py")
    assert "value = 1" in capsys.readouterr().out


def test_retired_destination_does_not_assume_a_login_client(retired_destination, monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))  # no provider executables
    with pytest.raises(ValueError, match="/provedor"):
        retired_destination.execute("/login")


def test_diagnostics_offer_a_supported_destination_for_an_old_checkpoint(retired_destination, capsys):
    retired_destination.execute("/diagnostico")
    output = capsys.readouterr().out
    assert "/provedor claude-code" in output and "/provedor codex" in output
    assert "instalar o Claude (API retirada)" not in output


def test_restored_destination_requires_a_choice_before_patch_consent(retired_destination):
    session = retired_destination
    result = subprocess.run(
        [sys.executable, "-B", "-m", "anaconda_harness", "--console", "--repo", str(session.repo),
         "--ledger-dir", str(session.data_dir), "retomar"],
        input="/implementar Corrigir a soma\n\n/ler src/app.py\n/sair\n",
        text=True, encoding="utf-8", capture_output=True, timeout=45, check=True,
    )
    assert "O destino HTTP deste checkpoint foi retirado." in result.stdout
    assert "/provedor claude-code ou /provedor codex" in result.stdout
    assert "Enviar este pedido de patch?" not in result.stdout
    assert "value = 1" in result.stdout and ledger.patches(session.data_dir) == []
    assert "/login entrar" not in result.stdout


def test_send_rejects_legacy_destination_before_transport(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))  # no provider executables
    with pytest.raises(ValueError, match="O destino HTTP deste checkpoint foi retirado"):
        implementation.send("pedido local", "claude", "fixture-model", False)


@pytest.mark.parametrize("set_goal, clear_goal", [("objetivo", "sem-objetivo"), ("objective", "clear-objective")])
def test_objective_survives_plain_checkpoint_and_can_be_cleared(project, capsys, set_goal, clear_goal):
    repo, profile = project
    session = Session(data_dir=profile)
    session.execute(f'/repo "{repo}"')
    session.execute("/escopo src")
    session.execute(f"/checkpoint {set_goal} Conferir o valor calculado")
    session.execute("/checkpoint")
    session.execute("/escopo other")
    capsys.readouterr()

    session.execute("/retomar")
    assert session.scope == "src"
    assert "Conferir o valor calculado" in capsys.readouterr().out

    session.execute(f"/checkpoint {clear_goal}")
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
    monkeypatch.setattr(session.chat, "ask", lambda *args, **kwargs: {
        "answer": "Resposta local", "provider_execution": {"evaluation_status": "inconclusive"},
    })

    session.execute("/escopo src")
    session.execute("/checkpoint")
    if switch_model:
        session.execute("/modelo fixture-outro")
    session.ask("Primeira pergunta", authorized=True)
    assert "Could not verify the model used for this answer." in capsys.readouterr().out

    session.execute("/retomar")
    assert session.model == "fixture-original"
    capsys.readouterr()
    session.ask("Pergunta após retomar", authorized=True)
    assert "Could not verify the model used for this answer." in capsys.readouterr().out
