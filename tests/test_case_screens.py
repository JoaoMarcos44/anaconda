"""What the console shows after each case command, and how long a language choice lasts."""
import json

import pytest

from anaconda_harness import i18n, investigations, theme
from anaconda_harness.display import human_error
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.terminal import Session


@pytest.fixture(autouse=True)
def keep_session_choice():
    before = i18n._choice
    yield
    i18n._choice = before


@pytest.fixture
def rich(monkeypatch):
    monkeypatch.setattr(theme, "mode", lambda stream=None: theme.Mode(rich=True, color=False, unicode=True, width=100))


@pytest.fixture
def case(tmp_path):
    repo, profile = tmp_path / "repo", tmp_path / "perfil"
    fixture_repository(repo, {"src/app.py": "def f(itens=[]):\n    return itens\n"}, "Caso na tela")
    state = investigations.create(profile, repo, "src", authorized=True, hypothesis="Lista compartilhada", contract="Contrato")
    session = Session(repo=repo, scope="src", data_dir=profile)
    session.execute_command("/caso", state["id"])

    def event(request_id, **record):
        path = tmp_path / "evento.json"
        path.write_text(json.dumps({"request_id": request_id, "event": record}), encoding="utf-8")
        session.execute_command("/caso-evento", str(path))

    return session, event


_PAUSE = {"type": "pause", "stop_reason": "aguardando log", "next_action": "ler o log"}


def test_rich_case_commands_show_the_result_instead_of_the_record(case, rich, capsys):
    session, event = case
    capsys.readouterr()
    event("pausa-1", **_PAUSE)
    shown = capsys.readouterr().out
    assert "Evento registrado no caso." in shown and "ler o log" in shown
    assert "request_id" not in shown and len(shown.splitlines()) < 20
    session.execute("/caso-retomar")
    shown = capsys.readouterr().out
    assert "Caso retomado." in shown and len(shown.splitlines()) < 20
    session.execute("/caso-retomar")
    assert "Caso retomado." not in capsys.readouterr().out  # it was already active
    session.execute("/analisar")
    capsys.readouterr()
    session.execute(f"/caso-vincular {session.audit_id}")
    shown = capsys.readouterr().out
    assert f"Análise vinculada ao caso: {session.audit_id}" in shown and len(shown.splitlines()) < 20


def test_plain_case_commands_keep_the_whole_record(case, capsys):
    _, event = case
    capsys.readouterr()
    event("pausa-1", **_PAUSE)
    shown = capsys.readouterr().out
    assert "Evento registrado no caso." not in shown and "pause" in shown and "aguardando log" in shown


@pytest.mark.parametrize("provider, offered", [("codex", False), ("claude-code", True)])
def test_next_step_only_offers_what_the_provider_can_do(case, rich, capsys, provider, offered):
    session, _ = case
    session.provider = provider
    capsys.readouterr()
    session.execute("/caso")
    shown = capsys.readouterr().out
    assert "digite uma pergunta" in shown and ("/auditar" in shown) is offered


def test_unknown_case_event_lists_the_valid_ones(case):
    _, event = case
    with pytest.raises(ValueError) as error:
        event("x-1", type="terminar")
    message = human_error(str(error.value), console=True)
    for name in ("set", "pause", "complete", "resume", "rebase"):
        assert name in message


@pytest.mark.parametrize("one_shot, lasts", [(True, "This applies only to this command."), (False, "This applies to this session.")])
def test_language_choice_says_how_long_it_lasts(tmp_path, capsys, one_shot, lasts):
    session = Session(repo=tmp_path, data_dir=tmp_path / "perfil")
    session.one_shot = one_shot
    session.execute("/idioma en")
    shown = " ".join(capsys.readouterr().out.split())
    assert lasts in shown and "set ANACONDA_LANG=en in your system" in shown
    session.execute("/idioma auto")
    assert "This applies" not in capsys.readouterr().out
    session.execute("/idioma pt")
    shown = " ".join(capsys.readouterr().out.split())
    assert "ANACONDA_LANG=pt" in shown and "This applies" not in shown


@pytest.mark.parametrize("language, expected, absent", [
    ("pt", ("Busca parcial · limite de leitura atingido, limite de tamanho por arquivo excedido em 2 arquivos.",), "reached"),
    ("en", ("Partial search · read limit reached, per-file size limit exceeded in 2 files.",), "atingido"),
])
def test_partial_search_reasons_follow_the_interface_language(monkeypatch, language, expected, absent):
    from anaconda_harness.terminal_reports import _search_scope_hint

    monkeypatch.setenv(i18n.ENVIRONMENT, language)
    shown = i18n.tr(_search_scope_hint({"skipped": {"file_limit": 3, "file_size": 2}}, False).text)
    assert all(text in shown for text in expected) and absent not in shown


def test_lens_signals_follow_the_interface_language(monkeypatch, rich, capsys):
    from anaconda_harness import lens_ui

    monkeypatch.setenv(i18n.ENVIRONMENT, "en")
    lens_ui._rich_auto({"lentes": [{"lente": "injecao", "sinais": ["a.py:3 (sink)", "a.py:9 (wrapper)", "b.py:4 (guard)"]}]})
    shown = capsys.readouterr().out
    assert "lines 3, 9" in shown and "(dangerous call, wrapper function)" in shown and "line 4" in shown and "(guard)" in shown
