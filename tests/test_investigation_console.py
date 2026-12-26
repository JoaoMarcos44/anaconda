"""Local investigation commands are shared by the CLI and the console."""
from pathlib import Path
import json
import subprocess

import pytest

from anaconda_harness.commands import parse_command
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.terminal import Session


@pytest.mark.parametrize("line, expected", [
    ("casos", ("/casos", "")),
    ("/caso case_123", ("/caso", "case_123")),
    ("caso-criar novo.json", ("/caso-criar", "novo.json")),
    ("/caso-evento evento.json", ("/caso-evento", "evento.json")),
    ("caso-retomar", ("/caso-retomar", "")),
    ("/caso-vincular audit_123", ("/caso-vincular", "audit_123")),
    ("/caso-exportar progresso.md", ("/caso-exportar", "progresso.md")),
])
def test_case_commands_use_shared_dispatch(line, expected):
    assert parse_command(line) == expected


def test_scope_change_detaches_explicit_active_case(project, tmp_path):
    from anaconda_harness import investigations

    profile = tmp_path / "profile"
    case = investigations.create(profile, project, "src", authorized=True,
                                 hypothesis="Hipótese", contract="Contrato")
    session = Session(repo=project, scope="src", data_dir=profile)
    session.execute_command("/caso", case["id"])
    session.execute_command("/escopo", "src")
    assert session.investigation_id == case["id"]
    session.execute_command("/escopo", "other")
    assert session.investigation_id is None


@pytest.fixture
def project(tmp_path):
    repo = tmp_path / "repo"
    fixture_repository(repo, {"src/app.py": "def f(value, items=[]):\n    assert value > 0\n    return value\n",
                              "other/app.py": "value = 2\n",
                              "pyproject.toml": "[project]\nname = 'fixture'\n"}, "fixture")
    return repo


@pytest.fixture
def selected_subdirectory_case(project, tmp_path):
    from anaconda_harness import investigations

    profile = tmp_path / "profile"
    case = investigations.create(profile, project / "src", "src", authorized=True,
                                 hypothesis="Hipótese", contract="Contrato")
    session = Session(repo=project, data_dir=profile)
    session.execute_command("/repo", str(project / "src"))
    session.execute_command("/caso", case["id"])
    session.paths = ("src/app.py",)
    session.page = {"path": "src/app.py", "next_line": 2}
    session.slice_line = 1
    session.audit_id = "audit_fixture"
    session.chat.history = [("Pergunta local", "Resposta local")]
    session.chat.approved = True
    return session, case


def scope_state(session):
    return (session.repo, session.scope, session.investigation_id, session.audit_id, session.paths,
            session.page.copy() if session.page else None, session.slice_line, tuple(session.chat.history),
            session.chat.approved, session.ast_cache, session.use_sources)


def test_a_dot_is_the_selected_subdirectory(selected_subdirectory_case):
    session, _ = selected_subdirectory_case
    before = scope_state(session)
    session.execute_command("/escopo", ".")
    assert session.scope == "src" and scope_state(session) == before


def test_directory_alias_keeps_the_same_case_and_console_scope(project, tmp_path):
    from anaconda_harness import investigations

    actual, alias = project / "src", project / "SRC"
    if not alias.is_dir():
        try:
            alias.symlink_to(actual, target_is_directory=True)
        except OSError as exc:
            if getattr(exc, "winerror", None) in (1, 50, 1314):
                pytest.skip(f"Windows cannot create this directory link: {exc}")
            raise
    assert alias.samefile(actual)
    profile = tmp_path / "profile"
    case = investigations.create(profile, alias, "src", authorized=True, hypothesis="Test", contract="Test")
    assert investigations.resume(profile, actual, case["id"])["authorized_directory"] == "src"
    session = Session(repo=project, data_dir=profile)
    session.execute_command("/repo", str(alias))
    session.execute_command("/caso", case["id"])
    session.execute_command("/escopo", ".")
    assert session.scope == "src" and session.investigation_id == case["id"]
    with pytest.raises(investigations.OutsideAuthorizedDirectory):
        investigations.resume(profile, project / "other", case["id"])


@pytest.mark.parametrize("scope", ["other"])
def test_scope_outside_subdirectory_preserves_case_and_navigation(selected_subdirectory_case, capsys, scope):
    from anaconda_harness import investigations

    session, case = selected_subdirectory_case
    before = scope_state(session)
    with pytest.raises(ValueError, match="escopo ultrapassa"):
        session.execute_command("/escopo", scope)
    assert scope_state(session) == before
    assert investigations.get(session.data_dir, case["id"]) == case
    capsys.readouterr()
    session.execute_command("/plano", "")
    assert "src/app.py" in capsys.readouterr().out


def test_scope_inside_subdirectory_still_detaches_case(selected_subdirectory_case, capsys):
    session, _ = selected_subdirectory_case
    session.execute_command("/escopo", "src/app.py")
    assert session.scope == "src/app.py"
    assert session.investigation_id is None
    capsys.readouterr()
    session.execute_command("/plano", "")
    assert "src/app.py" in capsys.readouterr().out


def test_scope_missing_repository_preserves_active_case(selected_subdirectory_case, project, tmp_path, capsys):
    session, _ = selected_subdirectory_case
    before = scope_state(session)
    source = project / "src"
    moved = tmp_path / "src-indisponivel"
    source.rename(moved)
    try:
        with pytest.raises(ValueError, match="repositório"):
            session.execute_command("/escopo", "src/app.py")
        assert scope_state(session) == before
    finally:
        moved.rename(source)
    capsys.readouterr()
    session.execute_command("/plano", "")
    assert "src/app.py" in capsys.readouterr().out


def test_scope_is_refused_before_selecting_a_git_repository(tmp_path, monkeypatch):
    # Cycle 5 (item 4): outside a repository /escopo accepted any text; now it says what is missing.
    from anaconda_harness import terminal

    def no_repository(_):
        raise ValueError("no Git repository")

    monkeypatch.setattr(terminal, "repository_root", no_repository)
    session = Session(repo=tmp_path, data_dir=tmp_path / "profile")
    with pytest.raises(ValueError, match="não é um repositório Git"):
        session.execute_command("/escopo", "src")
    assert session.scope != "src"


@pytest.mark.parametrize("scope", ["other"])
def test_cli_plan_still_rejects_scope_outside_subdirectory(project, tmp_path, capsys, scope):
    from anaconda_harness import cli

    assert cli.main(["--repo", str(project / "src"), "--scope", scope, "--authorized",
                     "--plan", "--ledger-dir", str(tmp_path / "profile")]) == 1
    assert "escopo ultrapassa" in capsys.readouterr().err


@pytest.fixture
def paginated_selected_case(tmp_path):
    from anaconda_harness import investigations, ledger

    repo = tmp_path / "repo"
    source = "".join(f"calculo_{i:03d} = {i}\n" for i in range(1, 126))
    commit = fixture_repository(repo, {"src/long.py": source, "other/app.py": "valor = 1\n"}, "fixture")
    profile = tmp_path / "profile"
    case = investigations.create(profile, repo, "src", authorized=True,
                                 hypothesis="Hipótese", contract="Contrato")
    audit = ledger.save(profile, {"repository": str(repo), "commit": commit, "scope": "src",
                                  "model": "fixture-local", "findings": []})
    session = Session(repo=repo, scope="src", data_dir=profile)
    session.execute_command("/repo", str(repo))
    session.execute_command("/caso", case["id"])
    session.execute_command("/indexar", "")
    session.execute_command("/ler", "src/long.py")
    assert session.page and session.page["next_line"] == 61
    session.audit_id = audit["audit_id"]
    session.slice_line = 5
    session.chat.history = [("Pergunta local", "Resposta local")]
    session.chat.approved = True
    return session, repo, case, audit["audit_id"], profile


@pytest.mark.parametrize("reactivate", [False, True], ids=["sources-on", "reactivate-sources"])
def test_same_scope_preserves_pagination_case_and_audit(paginated_selected_case, capsys, reactivate):
    session, _, case, audit_id, _ = paginated_selected_case
    if reactivate:
        session.execute_command("/contexto", "off")
        session.chat.history = [("Pergunta sem fontes", "Resposta local")]
        session.chat.approved = True
    page, paths, cache = session.page.copy(), session.paths, session.ast_cache
    session.execute_command("/escopo", "src")
    assert session.page == page and session.paths == paths and session.ast_cache is cache
    assert session.investigation_id == case["id"] and session.audit_id == audit_id
    assert session.slice_line == 5 and session.use_sources
    if reactivate:
        assert not session.chat.history and not session.chat.approved
    else:
        assert session.chat.history and session.chat.approved
    capsys.readouterr()
    session.execute_command("/mais", "")
    output = capsys.readouterr().out
    assert "calculo_061" in output and "calculo_001" not in output


@pytest.mark.parametrize("scope", [".", "src"])
def test_same_scope_without_case_keeps_existing_navigation_reset(paginated_selected_case, capsys, scope):
    session, _, _, audit_id, _ = paginated_selected_case
    session.execute_command("/caso", "off")
    if scope == ".":
        session.execute_command("/escopo", ".")
        session.execute_command("/indexar", "")
        session.execute_command("/ler", "src/long.py")
        session.audit_id = audit_id
        session.slice_line = 5
    session.chat.history = [("Pergunta local", "Resposta local")]
    session.chat.approved = True
    assert session.investigation_id is None and session.page and session.scope == scope
    session.execute_command("/escopo", scope)
    assert session.page is None and not session.paths and session.slice_line is None
    assert session.audit_id is None and session.chat.history and session.chat.approved
    capsys.readouterr()
    session.execute_command("/mais", "")
    assert "Nenhuma página seguinte" in capsys.readouterr().out


@pytest.mark.parametrize("change", ["scope", "repo"])
def test_changed_scope_or_repository_clears_pagination(paginated_selected_case, tmp_path, capsys, change):
    session, _, _, _, _ = paginated_selected_case
    if change == "scope":
        session.execute_command("/escopo", "src/long.py")
    else:
        other = tmp_path / "other-repo"
        fixture_repository(other, {"src/other.py": "valor = 2\n"}, "outra fixture")
        session.execute_command("/repo", str(other))
    assert session.investigation_id is None and session.audit_id is None
    assert session.page is None and not session.paths and session.slice_line is None
    assert not session.chat.history and not session.chat.approved
    capsys.readouterr()
    session.execute_command("/mais", "")
    assert "Nenhuma página seguinte" in capsys.readouterr().out


def test_rejected_scope_preserves_real_page_and_audit(paginated_selected_case, capsys):
    from anaconda_harness import investigations

    session, repo, _, audit_id, profile = paginated_selected_case
    case = investigations.create(profile, repo / "src", "src", authorized=True,
                                 hypothesis="Hipótese", contract="Contrato")
    session.execute_command("/repo", str(repo / "src"))
    session.execute_command("/caso", case["id"])
    session.execute_command("/indexar", "")
    session.execute_command("/ler", "src/long.py")
    session.audit_id = audit_id
    before = scope_state(session)
    with pytest.raises(ValueError, match="escopo ultrapassa"):
        session.execute_command("/escopo", "other")
    assert scope_state(session) == before
    capsys.readouterr()
    session.execute_command("/mais", "")
    assert "calculo_061" in capsys.readouterr().out


def test_same_repository_preserves_real_page_and_audit(paginated_selected_case, capsys):
    session, repo, _, _, _ = paginated_selected_case
    before = scope_state(session)
    session.execute_command("/repo", str(repo))
    assert scope_state(session) == before
    capsys.readouterr()
    session.execute_command("/mais", "")
    assert "calculo_061" in capsys.readouterr().out


def write_json(tmp_path, name, data):
    path = tmp_path / name
    path.write_text(json.dumps(data), encoding="utf-8")
    return str(path)


def test_local_case_lifecycle_and_progress_export(project, tmp_path, capsys, monkeypatch):
    from anaconda_harness import investigations
    from anaconda_harness import codex, claude_code

    monkeypatch.setattr(codex, "complete", lambda *a, **kw: pytest.fail("provider called"))
    monkeypatch.setattr(claude_code, "complete", lambda *a, **kw: pytest.fail("provider called"))
    session = Session(repo=project, scope="src", data_dir=tmp_path / "profile")
    creation = write_json(tmp_path, "create.json", {
        "hypothesis": "O valor pode estar incorreto", "contract": "O valor deve ser positivo",
        "budgets": {"provider_calls": 2},
    })
    session.execute_command("/caso-criar", creation, authorized=True)
    case_id = session.investigation_id
    assert case_id
    event = write_json(tmp_path, "event.json", {"request_id": "step-1", "event": {
        "type": "set", "fields": {"next_action": "Conferir contrato", "targets": ["src/app.py"],
                                    "configs": ["pyproject.toml"]},
    }})
    session.execute_command("/caso-evento", event)
    session.execute_command("/caso-evento", event)
    state = investigations.resume(session.data_dir, project, case_id)
    assert state["next_action"] == "Conferir contrato"
    assert state["targets"] == ["src/app.py"]
    context = investigations.audit_context(session.data_dir, project, case_id)
    assert context["configs"] == ["pyproject.toml"]
    assert context["next_action"] == "Conferir contrato"
    pause = write_json(tmp_path, "pause.json", {"request_id": "pause-1", "event": {
        "type": "pause", "stop_reason": "Aguardando contrato", "next_action": "Conferir contrato",
    }})
    session.execute_command("/caso-evento", pause)
    assert investigations.resume(session.data_dir, project, case_id)["status"] == "paused"
    with pytest.raises(ValueError, match="paused"):
        investigations.audit_context(session.data_dir, project, case_id)
    session.execute_command("/caso-retomar", "")
    assert investigations.resume(session.data_dir, project, case_id)["status"] == "active"
    session.execute_command("/casos", "")
    assert case_id in capsys.readouterr().out
    output = tmp_path / "progress.md"
    session.execute_command("/caso-exportar", str(output))
    rendered = output.read_text(encoding="utf-8").replace("\\_", "_")
    assert case_id in rendered and "Conferir contrato" in rendered
    assert "O valor pode estar incorreto" in rendered
    with pytest.raises(ValueError, match="existe"):
        session.execute_command("/caso-exportar", str(output))


def test_selection_requires_same_repository_and_scope(project, tmp_path):
    from anaconda_harness import investigations

    profile = tmp_path / "profile"
    state = investigations.create(profile, project, "src", authorized=True,
                                  hypothesis="Hipótese", contract="Contrato")
    case_id = state["id"]
    session = Session(repo=project, scope="other", data_dir=profile)
    with pytest.raises(ValueError, match="escopo"):
        session.execute_command("/caso", case_id)
    assert session.investigation_id is None
    session.execute_command("/escopo", "src")
    session.execute_command("/caso", case_id)
    assert session.investigation_id == case_id
    session.execute_command("/caso", "off")
    assert session.investigation_id is None
    with pytest.raises(ValueError, match="caso"):
        session.execute_command("/caso-retomar", "")
    session.execute_command("/caso", case_id)
    session.select_repository(project / "other")
    assert session.investigation_id is None
    with pytest.raises(ValueError):
        session.execute_command("/caso", case_id)


def test_creation_requires_explicit_authorization(project, tmp_path, monkeypatch):
    session = Session(repo=project, scope="src", data_dir=tmp_path / "profile")
    creation = write_json(tmp_path, "create.json", {"hypothesis": "Hipótese", "contract": "Contrato"})
    monkeypatch.setattr("builtins.input", lambda _: "não")
    with pytest.raises(ValueError, match="Cancelado. Nada foi registrado."):
        session.execute_command("/caso-criar", creation)
    assert session.investigation_id is None
    assert not session.data_dir.exists()


def test_one_shot_commands_select_case_and_adopt_its_scope(project, tmp_path, capsys):
    from anaconda_harness import cli, investigations

    profile = tmp_path / "profile"
    creation = write_json(tmp_path, "create.json", {"hypothesis": "Hipótese", "contract": "Contrato"})
    opts = ["--repo", str(project), "--ledger-dir", str(profile)]
    assert cli.main(["caso-criar", creation, *opts, "--scope", "src", "--authorized"]) == 0
    case_id = investigations.list_for_repo(profile, project)[0]["id"]
    event = write_json(tmp_path, "event.json", {"request_id": "next", "event": {
        "type": "set", "fields": {"next_action": "Verificar origem"},
    }})
    assert cli.main(["/caso-evento", event, *opts, "--case-id", case_id]) == 0
    assert investigations.resume(profile, project, case_id)["next_action"] == "Verificar origem"
    assert cli.main(["checkpoint", *opts, "--case-id", case_id]) == 0
    capsys.readouterr()
    assert cli.main(["retomar", *opts]) == 0
    assert case_id in capsys.readouterr().out
    capsys.readouterr()
    assert cli.main(["/caso", *opts, "--scope", "other", "--case-id", case_id]) != 0
    assert "escopo" in capsys.readouterr().err


def test_terminal_initial_case_adopts_scope_and_rejects_mismatch(project, tmp_path):
    from anaconda_harness import investigations
    from anaconda_harness.terminal import session

    profile = tmp_path / "profile"
    case = investigations.create(profile, project, "src", authorized=True,
                                 hypothesis="Hipótese", contract="Contrato")
    event = write_json(tmp_path, "event.json", {"request_id": "selected", "event": {
        "type": "set", "fields": {"next_action": "Ler o contrato"}}})
    assert session(data_dir=profile, repo=project, case_id=case["id"], command=("/caso-evento", event)) == 0
    assert investigations.resume(profile, project, case["id"])["next_action"] == "Ler o contrato"
    with pytest.raises(ValueError, match="escopo"):
        session(data_dir=profile, repo=project, scope="other", case_id=case["id"], command=("/caso", ""))


def test_case_event_rejects_target_outside_scope(project, tmp_path):
    from anaconda_harness import investigations

    profile = tmp_path / "profile"
    case = investigations.create(profile, project, "src", authorized=True,
                                 hypothesis="Hipótese", contract="Contrato")
    session = Session(repo=project, scope="src", data_dir=profile, investigation_id=case["id"])
    event = write_json(tmp_path, "event.json", {"request_id": "outside", "event": {
        "type": "set", "fields": {"targets": ["other/app.py"]},
    }})
    with pytest.raises(ValueError):
        session.execute_command("/caso-evento", event)
    assert investigations.resume(profile, project, case["id"])["targets"] == []


def test_stale_paused_case_needs_explicit_rebase(project, tmp_path):
    from anaconda_harness import investigations
    from anaconda_harness.snapshot import _environment, _git_executable

    profile = tmp_path / "profile"
    case = investigations.create(profile, project, "src", authorized=True,
                                 hypothesis="Hipótese", contract="Contrato")
    session = Session(repo=project, scope="src", data_dir=profile, investigation_id=case["id"])
    pause = write_json(tmp_path, "pause.json", {"request_id": "pause", "event": {
        "type": "pause", "stop_reason": "Aguardar", "next_action": "Revisar"}})
    session.execute_command("/caso-evento", pause)
    (project / "src/app.py").write_text("value = 3\n", encoding="utf-8")
    for args in (["add", "src/app.py"], ["-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                 "-c", "commit.gpgsign=false", "-c", "core.hooksPath=", "commit", "-qm", "revision"]):
        subprocess.run([_git_executable(), "-C", str(project), *args], env=_environment(),
                       check=True, capture_output=True, timeout=30)
    with pytest.raises(ValueError, match="desatualizado"):
        session.execute_command("/caso-retomar", "")
    event = write_json(tmp_path, "resume.json", {"request_id": "resume", "event": {"type": "resume"}})
    with pytest.raises(ValueError, match="desatualizado"):
        session.execute_command("/caso-evento", event)
    rebase = write_json(tmp_path, "rebase.json", {"request_id": "rebase", "event": {"type": "rebase", "authorized": True}})
    session.execute_command("/caso-evento", rebase)
    session.execute_command("/caso-retomar", "")
    state = investigations.resume(profile, project, case["id"])
    assert not state["stale"] and state["status"] == "active" and state["next_action"] == "Revisar"


def test_linked_audit_export_contains_case_and_graph(project, tmp_path, capsys):
    from anaconda_harness import cli, investigations
    from anaconda_harness.claims import claim_graph
    from anaconda_harness.ledger import audit_attempt
    from anaconda_harness.workflow import transition

    profile = tmp_path / "profile"
    case = investigations.create(profile, project, "src", authorized=True,
                                 hypothesis="Hipótese de revisão", contract="Contrato esperado")
    opts = ["--repo", str(project), "--scope", "src", "--ledger-dir", str(profile), "--authorized", "--analyze"]
    assert cli.main(opts) == 0
    first = json.loads(capsys.readouterr().out)
    finding_id = first["findings"][0]["finding_id"]
    transition(profile, finding_id, "UNDER_REVIEW", "Decisão registrada na primeira auditoria")
    evidence = write_json(tmp_path, "evidence.json", {"audit_id": first["audit_id"], "commit": first["commit"],
        "records": [{"id": "evidence-1", "finding_id": finding_id, "kind": "reviewer_note",
                     "relation": "supports", "source": "parecer sintético", "text": "Evidência da primeira",
                     "receipt": {"status": "not_run", "reason": "recibo sintético da primeira"}}]})
    claim_graph(profile, first["audit_id"], Path(evidence), repository=project)
    assert cli.main(opts) == 0
    second = json.loads(capsys.readouterr().out)
    session = Session(repo=project, scope="src", data_dir=profile, investigation_id=case["id"])
    session.execute_command("/caso-vincular", first["audit_id"])
    session.execute_command("/caso-vincular", second["audit_id"])
    with pytest.raises(RuntimeError, match="falha sintética"):
        with audit_attempt(profile, selection_id="sintetica", commit=case["commit"], provider="fixture",
                           model="modelo", started_at="2026-01-01T00:00:00Z", execution={}) as attempt_id:
            investigations.register_attempt(profile, project, case["id"], attempt_id, request_id="attempt-1")
            raise RuntimeError("falha sintética")
    dest = tmp_path / "dossie.md"
    session.execute_command("/caso-exportar", str(dest))
    content = dest.read_text(encoding="utf-8").replace("\\_", "_")
    assert first["audit_id"] in content and second["audit_id"] in content and case["id"] in content
    assert "Decisão registrada na primeira auditoria" in content and "Evidência da primeira" in content
    assert "recibo sintético da primeira" in content and attempt_id in content
    assert content.count("# ANACONDA — Registro de investigação") == 1
    assert content.count("# ANACONDA — Relatório de revisão estática") == 2
    assert content.index("Hipótese de revisão") < content.index("# ANACONDA — Relatório de revisão estática")
    assert content.rindex("# ANACONDA — Relatório de revisão estática") < content.index("## Histórico e procedência do caso")
