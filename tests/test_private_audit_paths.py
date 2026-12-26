"""Exercise the boundary between preview, the local audit profile and the provider."""
from dataclasses import replace
import json
from unittest.mock import Mock
from uuid import uuid4

import pytest

from anaconda_harness import claude_code, cli, ledger, privacy, prompt_privacy
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.provenance import Reply
from anaconda_harness.repository_actions import RepositoryRequest, run


def private_name(kind):
    marker = "J47x" + uuid4().hex[:18]
    name = {
        "provider": "gh" + "p_" + marker + "LX5a",
        "email": marker + "@contato.invalid",
        "encoded": marker + "%40contato.invalid",
        "assignment": "senha=" + marker,
        "document": "12345678901",
    }[kind]
    return name, name if kind == "document" else marker


def check_profile(profile, marker):
    if profile.exists():
        for entry in profile.rglob("*"):
            assert marker.casefold() not in str(entry.relative_to(profile)).casefold()
            if entry.is_file():
                data = entry.read_bytes()
                for spelling in (marker, marker.upper(), marker.lower()):
                    for codec in ("utf-8", "utf-16-le", "utf-16-be"):
                        assert spelling.encode(codec) not in data


@pytest.fixture
def client(monkeypatch):
    def respond(files, model, **options):
        return Reply(json.dumps({"summary": "Revisão.", "findings": [], "limitations": []}),
                     None, {"reported_model": model})

    review = Mock(side_effect=respond)
    monkeypatch.setattr(claude_code, "review", review)
    return review


def project(tmp_path, place, name):
    repo = tmp_path / (name if place == "root" else "repository")
    scope = "src/" + name if place == "scope" else "src"
    path = scope + "/" + (name if place == "file" else "module") + ".py"
    fixture_repository(repo, {scope + "/safe.py": "x = 1\n", path: "y = 2\n"}, "Revisão local")
    request = RepositoryRequest(action="privacy", repo=repo, profile=tmp_path / "profile",
                                authorized=True, scope=scope, provider="claude-code", model="claude-opus-4-6")
    return request, path


@pytest.mark.parametrize("kind", ["provider", "assignment", "email", "encoded", "document"])
@pytest.mark.parametrize("place", ["root", "scope", "file"])
def test_preview_checks_the_location_and_the_discovered_names_without_sending(tmp_path, kind, place, client):
    name, marker = private_name(kind)
    request, _ = project(tmp_path, place, name)
    preview = run(request)
    assert not preview["allowed_to_send"]
    assert preview["flags"]
    for flag in preview["flags"]:
        assert flag == {"path": "[caminho oculto]", "line": None, "rule": "sensitive_path"}
    assert marker not in json.dumps(preview, ensure_ascii=False)
    client.assert_not_called()
    assert not request.profile.exists()


@pytest.mark.parametrize("action", ["audit", "analyze"])
@pytest.mark.parametrize("kind", ["provider", "assignment", "email", "encoded", "document"])
@pytest.mark.parametrize("place", ["root", "scope"])
def test_a_private_audit_location_is_refused_before_any_profile_or_provider(tmp_path, client, action, place, kind):
    name, marker = private_name(kind)
    request, _ = project(tmp_path, place, name)
    with pytest.raises(prompt_privacy.SensitivePrompt) as exc:
        run(replace(request, action=action))
    assert marker not in repr(exc.value)
    client.assert_not_called()
    assert not request.profile.exists()


@pytest.mark.parametrize("kind", ["provider", "assignment", "email", "encoded", "document"])
def test_a_wider_local_analysis_discards_only_the_private_file(tmp_path, client, kind):
    name, marker = private_name(kind)
    request, path = project(tmp_path, "file", name)
    report = run(replace(request, action="analyze"))
    assert report["coverage"]["scanned"] == ["src/safe.py"]
    assert report["coverage"]["skipped"]["privacy"] == 1
    assert set(report["coverage"]["scanned_git_blobs"]) == {"src/safe.py"}
    assert path not in report["coverage"]["scanned_git_blobs"]
    assert marker not in json.dumps(ledger.load(request.profile, report["audit_id"]))
    assert marker not in json.dumps(report)
    client.assert_not_called()
    check_profile(request.profile, marker)


@pytest.mark.parametrize("kind", ["provider", "assignment", "email", "encoded", "document"])
def test_a_name_discovered_after_argument_parsing_cannot_reach_the_provider(tmp_path, kind, client):
    name, marker = private_name(kind)
    request, _ = project(tmp_path, "file", name)
    with pytest.raises(ValueError, match="^Envio bloqueado pela verificação de privacidade"):
        run(replace(request, action="audit"))
    client.assert_not_called()
    check_profile(request.profile, marker)


@pytest.mark.parametrize("kind", ["provider", "assignment", "email", "encoded", "document"])
@pytest.mark.parametrize("mode", ["--plan", "--index", "--privacy", "--analyze"])
def test_public_commands_never_display_the_discovered_private_name(tmp_path, kind, mode, client, capsys):
    name, marker = private_name(kind)
    request, _ = project(tmp_path, "file", name)
    args = ["--repo", str(request.repo), "--scope", "src", "--authorized", "--ledger-dir", str(request.profile)]
    assert cli.main([*args, mode]) == 0
    captured = capsys.readouterr()
    assert marker not in captured.out + captured.err
    assert "src/safe.py" in captured.out
    if mode == "--privacy":
        assert not json.loads(captured.out)["allowed_to_send"]
    client.assert_not_called()
    check_profile(request.profile, marker)


@pytest.mark.parametrize("name", ["shop", "user@shop", "contato", "private", "trocar_senha", "model2", "report-2026-12-25"])
def test_public_names_round_trip_in_preview_review_and_ledger(tmp_path, name, client):
    request, path = project(tmp_path, "file", name)
    preview = run(request)
    assert set(preview["selected"]) == {path, "src/safe.py"}
    assert preview["allowed_to_send"] and not preview["flags"]
    report = run(replace(request, action="audit", expected_selection=preview["selection_id"]))
    client.assert_called_once()
    assert client.call_args.args[0] == {path: "y = 2\n", "src/safe.py": "x = 1\n"}
    assert ledger.load(request.profile, report["audit_id"])["coverage"]["submitted"] == preview["selected"]



@pytest.mark.parametrize("name", ["senha", "senhas", "passwords"])
def test_secret_file_stems_stay_excluded_even_without_any_value(tmp_path, name, client):
    request, path = project(tmp_path, "file", name)
    preview = run(request)
    assert preview["skipped"] == {"secret": 1}
    assert preview["selected"] == ["src/safe.py"]
    assert path not in json.dumps(preview)
    report = run(replace(request, action="audit", expected_selection=preview["selection_id"]))
    assert report["coverage"]["submitted"] == ["src/safe.py"]
    client.assert_called_once()
    assert client.call_args.args[0] == {"src/safe.py": "x = 1\n"}
    assert path not in json.dumps(ledger.load(request.profile, report["audit_id"]))


@pytest.mark.parametrize("kind", ["provider", "assignment", "email", "encoded", "document"])
@pytest.mark.parametrize("position", ["file", "parent"])
def test_a_private_git_component_is_a_warning_even_with_empty_contents(kind, position):
    name, marker = private_name(kind)
    path = "src/" + name + (".py" if position == "file" else "/module.py")
    assert privacy.display_path(path) == "[caminho oculto]"
    flags = privacy.privacy_flags({path: "", "src/clean.py": "a = 1\n"})
    assert flags == [{"path": "[caminho oculto]", "line": None, "rule": "sensitive_path"}]
    assert marker not in json.dumps(flags)


@pytest.mark.parametrize("field", [
    "repository", "scope", "submitted", "scanned", "git_blobs", "scanned_git_blobs", "digests",
    "targets", "selected", "configs", "omissions", "origins", "dependencies", "files", "allow", "deny",
])
@pytest.mark.parametrize("kind", ["provider", "assignment"])
def test_a_direct_report_cannot_store_a_private_path_even_in_nested_metadata(tmp_path, field, kind):
    name, marker = private_name(kind)
    path = "src/" + name + "/file.py"
    profile = tmp_path / "profile"
    repo = tmp_path / (name if field == "repository" else "repo")
    repo.mkdir()
    report = {"repository": str(repo), "scope": path if field == "scope" else "src", "commit": "a1" * 20,
              "model": "fixture", "findings": [], "method": "static_inspection"}
    if field in {"submitted", "scanned"}:
        report["coverage"] = {field: [path]}
    if field in {"git_blobs", "scanned_git_blobs", "digests"}:
        report["coverage"] = {field: {path: "a1" * 20}}
    if field in {"targets", "selected", "configs"}:
        report["context_selection"] = {field: [path]}
    if field in {"omissions", "origins", "dependencies"}:
        key = {"omissions": "path", "origins": "source", "dependencies": "target"}[field]
        report["context_selection"] = {field: [{key: path}]}
    if field == "files":
        report["forensics"] = {"files": [{"path": path}]}
    if field in {"allow", "deny"}:
        report["policy"] = {field: [path]}
    with pytest.raises(prompt_privacy.SensitivePrompt) as exc:
        ledger.save(profile, report)
    assert marker not in repr(exc.value)
    assert not profile.exists()


@pytest.mark.parametrize("kind", ["provider", "assignment", "email", "encoded", "document"])
def test_a_file_outside_the_approved_budget_is_hidden_in_the_saved_plan(tmp_path, client, kind):
    name, marker = private_name(kind)
    repo = tmp_path / "repo"
    safe, omitted = "src/a.py", "src/z/" + name + "/z.py"
    files = {safe: "x=1\n" * 4000, omitted: "y=2\n" * 4000}
    fixture_repository(repo, files, "Orçamento parcial")
    request = RepositoryRequest(action="privacy", repo=repo, profile=tmp_path / "profile",
                                authorized=True, scope="src", provider="claude-code",
                                model="claude-opus-4-6", budget=26000)
    preview = run(request)
    assert preview["allowed_to_send"] and preview["selected"] == [safe]
    assert preview["selection_status"] == "partial" and preview["skipped"]["prompt_budget"] == 1
    assert marker not in json.dumps(preview)
    report = run(replace(request, action="audit", expected_selection=preview["selection_id"]))
    client.assert_called_once()
    assert client.call_args.args[0] == {safe: files[safe]}
    stored = ledger.load(request.profile, report["audit_id"])
    assert stored == report
    assert stored["coverage"]["submitted"] == [safe]
    visible, hidden = stored["planning"]["modules"]
    assert visible["module"] == "src" and visible["files"] == visible["selected"] == [safe]
    assert hidden["file_count"] == 1 and not hidden["selected"]
    assert hidden["module"] == "[caminho oculto]" and hidden["files"] == ["[caminho oculto]"]
    assert marker not in json.dumps(stored)
    check_profile(request.profile, marker)


@pytest.mark.parametrize("field", [
    "module", "files", "selected", "source", "target", "digests", "finding", "reference",
])
def test_legacy_reports_with_sensitive_locations_cannot_be_exported_or_written(tmp_path, field):
    name, marker = private_name("assignment")
    path = "src/" + name + "/file.py"
    profile = tmp_path / "profile"
    report = {"repository": str(tmp_path), "scope": "src", "commit": "a1" * 20,
              "model": "fixture", "findings": [], "method": "static_inspection"}
    ledger.save(profile, report)
    if field in {"finding", "reference"}:
        finding = {"path": "src/plain.py", "line": 1, "quote": "x=1", "observation": "Soma", "recommendation": "Ver"}
        if field == "finding":
            finding["path"] = path
        else:
            finding["references"] = [{"role": "context", "path": path, "line": 1, "quote": "y=2"}]
        report["findings"] = [finding]
    elif field in {"module", "files", "selected"}:
        report["planning"] = {"modules": [{field: path if field == "module" else [path]}]}
    elif field == "digests":
        report["planning"] = {field: {path: "12" * 32}}
    else:
        report["planning"] = {"local_imports": [{field: path}]}
    store = ledger._store(profile)
    before = store.path.read_bytes()
    with pytest.raises(prompt_privacy.SensitivePrompt):
        ledger.save(profile, report)
    assert store.path.read_bytes() == before
    check_profile(profile, marker)
    if field not in {"finding", "reference"}:
        with store.connect() as db, store.transaction(db):
            db.execute("INSERT INTO anaconda_audits VALUES (?,?)", ("old", json.dumps(report)))
        before = store.path.read_bytes()
        with pytest.raises(prompt_privacy.SensitivePrompt) as exc:
            ledger.load(profile, "old")
        assert marker not in repr(exc.value)
        assert store.path.read_bytes() == before
