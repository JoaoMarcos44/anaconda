"""Case-aware checkpoints restore local metadata without starting any work."""
from __future__ import annotations

from contextlib import closing
import sqlite3
import subprocess

import pytest

from anaconda_harness import cli, investigations, terminal
from anaconda_harness.ledger import _store
from anaconda_harness.policy import set_policy
from anaconda_harness.session_state import checkpoint, resume
from anaconda_harness.terminal import Session


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                           "-c", "commit.gpgsign=false", "-c", "core.hooksPath=", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def project(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / "src").mkdir()
    (repo / "src" / "a.py").write_text("value = 1\n", encoding="utf-8")
    git(repo, "add", "src/a.py")
    git(repo, "commit", "-qm", "fixture")
    return repo, tmp_path / "profile"


def case_for(project):
    repo, profile = project
    return investigations.create(profile, repo, "src", authorized=True, hypothesis="h", contract="c")


@pytest.fixture
def reading_project(project):
    repo, profile = project
    source = repo / "src" / "mensal" / "parcelas.py"
    source.parent.mkdir()
    source.write_text("".join(f"registro_{i:03} = {i}\n" for i in range(1, 246)), encoding="utf-8")
    other = repo / "src" / "outro" / "externo.py"
    other.parent.mkdir()
    other.write_text("externo = 1\n", encoding="utf-8")
    git(repo, "add", "src")
    git(repo, "commit", "-qm", "fixture de leitura")
    return repo, profile, "src/mensal/parcelas.py"


def restore_without_reading(session, monkeypatch, capsys):
    capsys.readouterr()
    with monkeypatch.context() as context:
        context.setattr(terminal, "read_source", lambda *a, **kw: pytest.fail("/retomar leu fonte"))
        context.setattr(Session, "audit", lambda *a, **kw: pytest.fail("/retomar iniciou revisão"))
        session.execute("/retomar")
    return capsys.readouterr().out


@pytest.mark.parametrize("pages,selected", [(1, False), (2, True), (3, False)])
def test_checkpoint_restores_next_page_without_source_or_review(reading_project, capsys, monkeypatch, pages, selected):
    repo, profile, path = reading_project
    case = None
    if selected:
        case = investigations.create(profile, repo, "src", authorized=True, hypothesis="Hipótese", contract="Contrato")
    first = Session(repo=repo, scope="src", data_dir=profile, model="fixture-model", budget=12345)
    first.audit_id = "audit_fixture"
    if case:
        first.execute("/caso " + case["id"])
    first.execute("/ler " + path)
    for _ in range(1, pages):
        first.execute("/mais")
    first.execute("/checkpoint")
    with _store(profile).connect() as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM anaconda_session_state").fetchone()
        assert row["read_path"] == path and row["read_next_line"] == pages * 60 + 1
        assert "registro_001" not in str(tuple(row))
    if case:
        before = investigations.get(profile, case["id"])
    restored = Session(repo=repo, data_dir=profile, model="other-model")
    output = restore_without_reading(restored, monkeypatch, capsys)
    assert "registro_" not in output and path not in output
    assert "/mais" in output and f"linha {pages * 60 + 1}" in output
    assert (restored.model, restored.budget, restored.audit_id) == ("fixture-model", 12345, "audit_fixture")
    assert restored.investigation_id == (case["id"] if case else None)
    restored.execute("/mais")
    assert f"registro_{pages * 60 + 1:03} = {pages * 60 + 1}" in capsys.readouterr().out
    if case:
        assert investigations.get(profile, case["id"]) == before


@pytest.mark.parametrize("pages", [0, 5])
def test_checkpoint_does_not_resume_an_absent_or_finished_page(reading_project, capsys, monkeypatch, pages):
    repo, profile, path = reading_project
    first = Session(repo=repo, scope="src", data_dir=profile)
    if pages:
        first.execute("/ler " + path)
        for _ in range(1, pages):
            first.execute("/mais")
    first.execute("/checkpoint")
    restored = Session(repo=repo, data_dir=profile)
    output = restore_without_reading(restored, monkeypatch, capsys)
    assert "registro_" not in output and "/mais" not in output
    restored.execute("/mais")
    assert "Nenhuma página seguinte" in capsys.readouterr().out


@pytest.mark.parametrize("has_page", [False, True])
@pytest.mark.parametrize("keep_open", [False, True])
def test_cli_resume_shows_how_to_reopen_only_when_needed(reading_project, capsys, monkeypatch, has_page, keep_open):
    repo, profile, path = reading_project
    writer = Session(repo=repo, scope="src", data_dir=profile)
    if has_page:
        writer.execute("/ler " + path)
    writer.execute("/checkpoint")
    capsys.readouterr()
    monkeypatch.setattr("builtins.input", lambda _: "/sair")
    args = ["retomar", "--repo", str(repo), "--ledger-dir", str(profile)]
    assert cli.main([*args, "--console"] if keep_open else args) == 0
    output = capsys.readouterr().out
    assert ("--console" in output) == (has_page and not keep_open)
    assert ("/mais" in output) == has_page


def test_legacy_checkpoint_without_reading_columns_migrates_on_save(reading_project, capsys, monkeypatch):
    repo, profile, path = reading_project
    checkpoint(profile, repo, "src", "fixture-model", 100)
    with _store(profile).connect() as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(anaconda_session_state)")}
        for column in ("read_path", "read_next_line"):
            if column in columns:
                conn.execute(f"ALTER TABLE anaconda_session_state DROP COLUMN {column}")
        conn.execute("DROP TABLE anaconda_schema_versions")  # Older releases did not write it.
    session = Session(repo=repo, data_dir=profile)
    restore_without_reading(session, monkeypatch, capsys)
    assert session.model == "fixture-model" and session.page is None
    session.execute("/ler " + path)
    session.execute("/checkpoint")
    with _store(profile).connect() as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(anaconda_session_state)")}
        assert {"read_path", "read_next_line"} <= columns
    restored = Session(repo=repo, data_dir=profile)
    restore_without_reading(restored, monkeypatch, capsys)
    restored.execute("/mais")
    assert "registro_061 = 61" in capsys.readouterr().out


@pytest.mark.parametrize("when", ["before_checkpoint", "after_checkpoint", "after_resume"])
def test_changed_head_never_resumes_old_page(reading_project, capsys, monkeypatch, when):
    repo, profile, path = reading_project
    session = Session(repo=repo, scope="src", data_dir=profile, model="fixture-model", budget=12345)
    session.execute("/ler " + path)

    def change_head():
        (repo / "src" / "a.py").write_text("value = 2\n", encoding="utf-8")
        git(repo, "add", "src/a.py")
        git(repo, "commit", "-qm", "novo commit")

    if when == "before_checkpoint":
        change_head()
    session.execute("/checkpoint")
    if when == "after_checkpoint":
        change_head()
    restored = Session(repo=repo, data_dir=profile)
    restore_without_reading(restored, monkeypatch, capsys)
    assert (restored.model, restored.budget) == ("fixture-model", 12345)
    if when == "after_resume":
        change_head()
    restored.execute("/mais")
    output = capsys.readouterr().out
    assert "registro_" not in output
    assert ("O commit mudou" if when == "after_resume" else "Nenhuma página seguinte") in output


@pytest.mark.parametrize("when", ["before_checkpoint", "after_checkpoint", "after_resume"])
def test_changed_file_policy_does_not_reveal_or_resume_the_page(reading_project, capsys, monkeypatch, when):
    repo, profile, path = reading_project
    session = Session(repo=repo, scope="src", data_dir=profile, model="fixture-model", budget=12345)
    session.execute("/ler " + path)

    def deny_file():
        set_policy(profile, repo, ["src"], [path], False)

    if when == "before_checkpoint":
        deny_file()
    session.execute("/checkpoint")
    if when == "after_checkpoint":
        deny_file()
    restored = Session(repo=repo, data_dir=profile)
    output = restore_without_reading(restored, monkeypatch, capsys)
    assert path not in output and "registro_" not in output
    assert (restored.model, restored.budget) == ("fixture-model", 12345)
    if when == "after_resume":
        deny_file()
        with pytest.raises(ValueError, match="indisponível"):
            restored.execute("/mais")
    else:
        restored.execute("/mais")
        assert "Nenhuma página seguinte" in capsys.readouterr().out


def test_nested_directory_and_invalid_page_state_do_not_expand_access(reading_project, capsys, monkeypatch):
    repo, profile, path = reading_project
    session = Session(repo=repo, scope="src/mensal", data_dir=profile, model="fixture-model", budget=12345)
    session.execute("/ler " + path)
    session.execute("/checkpoint")
    nested = Session(repo=repo / "src" / "mensal", data_dir=profile)
    restore_without_reading(nested, monkeypatch, capsys)
    nested.execute("/mais")
    assert "registro_061 = 61" in capsys.readouterr().out

    invalid = [("src/outro/externo.py", 61), ("../externo.py", 61), ("C:123", 61),
               (path, 0), (path, -1), (path, "invalid"), (path, None), (None, 61)]
    for bad_path, bad_line in invalid:
        with _store(profile).connect() as conn:
            conn.execute("UPDATE anaconda_session_state SET read_path=?, read_next_line=?", (bad_path, bad_line))
        restored = Session(repo=repo / "src" / "mensal", data_dir=profile)
        output = restore_without_reading(restored, monkeypatch, capsys)
        assert "registro_" not in output and "externo.py" not in output
        assert (restored.scope, restored.model, restored.budget) == ("src/mensal", "fixture-model", 12345)
        restored.execute("/mais")
        assert "Nenhuma página seguinte" in capsys.readouterr().out

    other = Session(repo=repo / "src" / "outro", data_dir=profile, model="other-model", budget=999)
    with pytest.raises(ValueError, match="scope|escopo"):
        other.execute("/retomar")
    assert (other.model, other.budget, other.page) == ("other-model", 999, None)


def test_checkpoint_round_trips_case_and_rejects_scope_expansion(project):
    repo, profile = project
    case = case_for(project)
    saved = checkpoint(profile, repo, "src", "fixture-model", 100, investigation_id=case["id"])
    assert saved["investigation_id"] == case["id"]
    restored = resume(profile, repo)
    assert restored["investigation_id"] == case["id"]
    assert restored["investigation_status"] == "active" and restored["investigation_stale"] is False
    with pytest.raises(ValueError, match="scope|escopo"):
        checkpoint(profile, repo, ".", "fixture-model", 100, investigation_id=case["id"])
    with pytest.raises(ValueError, match="authoriz"):
        checkpoint(profile, repo / "src", "src", "fixture-model", 100, investigation_id=case["id"])
    assert resume(profile, repo)["investigation_id"] == case["id"]


def test_legacy_checkpoint_without_case_column_migrates_on_save(project):
    repo, profile = project
    old = checkpoint(profile, repo, "src", "fixture-model", 100)
    with _store(profile).connect() as conn:
        conn.execute("ALTER TABLE anaconda_session_state DROP COLUMN investigation_id")
        conn.execute("DROP TABLE anaconda_schema_versions")  # Older releases did not write it.
    assert resume(profile, repo) == {**old, "current_commit": old["commit"], "stale": False}
    case = case_for(project)
    checkpoint(profile, repo, "src", "fixture-model", 100, investigation_id=case["id"])
    assert resume(profile, repo)["investigation_id"] == case["id"]
    checkpoint(profile, repo, "src", "fixture-model", 100)
    assert "investigation_id" not in resume(profile, repo)


@pytest.mark.parametrize("drift", ["policy", "commit"])
def test_restored_console_displays_stale_case_without_rebasing_or_starting_review(project, capsys, monkeypatch, drift):
    repo, profile = project
    case = case_for(project)
    iid = case["id"]
    investigations.update(profile, repo, iid,
        {"type": "pause", "stop_reason": "Awaiting checks", "next_action": "Inspect caller"}, request_id="pause")
    session = Session(repo=repo, scope="src", data_dir=profile, model="fixture-model")
    session.investigation_id = iid
    session.execute("/checkpoint")
    original = investigations.get(profile, iid)
    if drift == "policy":
        set_policy(profile, repo, ["src"], [], False)
    else:
        (repo / "src" / "a.py").write_text("value = 2\n", encoding="utf-8")
        git(repo, "add", "src/a.py")
        git(repo, "commit", "-qm", "changed")
    monkeypatch.setattr(Session, "audit", lambda *args, **kwargs: pytest.fail("unexpected audit"))
    monkeypatch.setattr(investigations, "update", lambda *args, **kwargs: pytest.fail("unexpected case update"))
    restored = Session(repo=repo, scope="src", data_dir=profile, model="other-model")
    restored.execute("/retomar")
    output = capsys.readouterr().out.casefold()
    assert restored.investigation_id == iid and restored.model == "fixture-model"
    assert iid.casefold() in output and "pausado" in output and "desatualizado" in output
    assert investigations.resume(profile, repo, iid)["stale"] is True
    assert investigations.get(profile, iid)["revisions"] == original["revisions"]


def test_checkpoint_rejects_missing_or_invalid_case_reference(project):
    repo, profile = project
    with pytest.raises(ValueError, match="investigation|case|ID"):
        checkpoint(profile, repo, "src", "fixture-model", 100, investigation_id="investigation_missing")
    case = case_for(project)
    checkpoint(profile, repo, "src", "fixture-model", 100, investigation_id=case["id"])
    with _store(profile).connect() as conn:
        conn.execute("UPDATE anaconda_session_state SET investigation_id=?", ("investigation_missing",))
    with pytest.raises(ValueError, match="investigation|case|ID"):
        resume(profile, repo)


def test_case_list_includes_next_action(project):
    repo, profile = project
    case = case_for(project)
    investigations.update(profile, repo, case["id"],
                          {"type": "set", "fields": {"next_action": "Inspect caller"}}, request_id="next")
    assert investigations.list_for_repo(profile, repo)[0]["next_action"] == "Inspect caller"


def ledger_contents(profile):
    path = _store(profile).path
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
        return tuple(conn.iterdump())


@pytest.mark.parametrize("surface", ["console", "cli"])
@pytest.mark.parametrize("scenario", ["active", "paused", "completed", "empty_next", "stale_policy", "stale_commit", "stale_both", "no_case"])
def test_restore_shows_applicable_case_context_without_side_effects(project, capsys, monkeypatch, surface, scenario):
    repo, profile = project
    hypothesis = "O subtotal inclui o ajuste arredondado."
    action = "Conferir o cálculo de oito parcelas."
    conclusion = "Conferidos os dois totais mensais."
    iid = None
    if scenario != "no_case":
        case = investigations.create(profile, repo, "src", authorized=True, hypothesis=hypothesis, contract="Preservar o subtotal.")
        iid = case["id"]
        if scenario != "empty_next":
            investigations.update(profile, repo, iid, {"type": "set", "fields": {"next_action": action}}, request_id="action")
        if scenario == "paused":
            investigations.update(profile, repo, iid, {"type": "pause", "stop_reason": "Falta a conferência.", "next_action": action}, request_id="pause")
        if scenario == "completed":
            investigations.update(profile, repo, iid, {"type": "complete", "reason": conclusion}, request_id="complete")
    checkpoint(profile, repo, "src", "fixture-model", 100, investigation_id=iid)
    if scenario in {"stale_policy", "stale_both"}:
        set_policy(profile, repo, ["src"], [], False)
    if scenario in {"stale_commit", "stale_both"}:
        (repo / "src" / "a.py").write_text("value = 2\n", encoding="utf-8")
        git(repo, "add", "src/a.py")
        git(repo, "commit", "-qm", "changed")

    before = ledger_contents(profile)
    case_reads = []
    real_resume = investigations.resume

    def counted_resume(*args, **kwargs):
        case_reads.append(args[2])
        return real_resume(*args, **kwargs)

    monkeypatch.setattr(investigations, "resume", counted_resume)
    monkeypatch.setattr(investigations, "update", lambda *args, **kwargs: pytest.fail("unexpected case update"))
    monkeypatch.setattr(Session, "audit", lambda *args, **kwargs: pytest.fail("unexpected audit"))
    monkeypatch.setattr("anaconda_harness.conversation.Conversation.ask", lambda *args, **kwargs: pytest.fail("unexpected transport"))
    if surface == "console":
        Session(repo=repo, data_dir=profile).execute("/retomar")
    else:
        assert cli.main(["retomar", "--repo", str(repo), "--ledger-dir", str(profile)]) == 0
    output = capsys.readouterr().out
    assert ledger_contents(profile) == before
    assert case_reads == ([iid] if iid else [])

    if scenario == "no_case":
        assert "Caso:" not in output and "Hipótese:" not in output and "Próxima ação:" not in output
    else:
        assert iid in output
        if scenario.startswith("stale_"):
            assert "desatualizado: sim" in output.casefold()
            assert "/caso" in output
            assert ("commit" in output.casefold()) == (scenario in {"stale_commit", "stale_both"})
            assert ("política" in output.casefold()) == (scenario in {"stale_policy", "stale_both"})
            assert action not in output
        elif scenario == "completed":
            assert conclusion in output and action not in output
        else:
            assert hypothesis in output
            if scenario == "empty_next":
                assert "não registrada" in output.casefold()
            else:
                assert action in output


def test_restore_escapes_case_text_and_preserves_authorization(project, capsys):
    repo, profile = project
    hypothesis = "Hipótese\x1b[31m\nlinha"
    action = "Conferir\u202echamada"
    case = investigations.create(profile, repo, "src", authorized=True, hypothesis=hypothesis, contract="Preservar o cálculo.")
    investigations.update(profile, repo, case["id"], {"type": "set", "fields": {"next_action": action}}, request_id="action")
    checkpoint(profile, repo, "src", "fixture-model", 100, investigation_id=case["id"])
    before = ledger_contents(profile)
    Session(repo=repo, data_dir=profile).execute("/retomar")
    output = capsys.readouterr().out
    assert "Hipótese\\u001b[31m\\u000alinha" in output
    assert "Conferir\\u202echamada" in output
    with pytest.raises(ValueError, match="authoriz"):
        resume(profile, repo / "src")
    assert ledger_contents(profile) == before
