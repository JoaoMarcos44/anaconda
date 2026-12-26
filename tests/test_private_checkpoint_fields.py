"""Saving or resuming local metadata cannot disclose private command arguments or Git paths."""
import json
from uuid import uuid4

import pytest

from anaconda_harness import investigations, prompt_privacy, session_state
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.ledger import _store


def credential():
    return "gh" + "p_" + "Y74a" + uuid4().hex


def check_files(profile, marker):
    for entry in profile.rglob("*"):
        assert marker not in str(entry.relative_to(profile))
        if entry.is_file():
            data = entry.read_bytes()
            for variant in (marker, marker.upper(), marker.lower()):
                for codec in ("utf-8", "utf-16-le", "utf-16-be"):
                    assert variant.encode(codec) not in data


def create(tmp, *, root="repo", scope="src", name="main"):
    repo, profile = tmp / root, tmp / "profile"
    path = scope + "/" + name + ".py"
    commit = fixture_repository(repo, {path: "x = 1\ny = 2\n"}, "Dados locais")
    return profile, repo, commit, path


def save_case(profile, repo, scope):
    return investigations.create(profile, repo, scope, authorized=True,
                                 hypothesis="A soma falha.", contract="Exigir o total exato.")


@pytest.mark.parametrize("field", ["scope", "directory", "root"])
@pytest.mark.parametrize("style", ["provider", "label", "email"])
@pytest.mark.parametrize("mode", ["case", "checkpoint"])
def test_required_locations_are_validated_before_writing_the_profile(tmp_path, field, style, mode):
    marker = credential() if style == "provider" else "R19" + uuid4().hex[:13]
    private = {"provider": marker, "label": "senha=" + marker, "email": marker + "@example.invalid"}[style]
    root = "project-" + private if field == "root" else "repo"
    scope = "code/" + private if field != "root" else "src"
    profile, repo, _, _ = create(tmp_path, root=root, scope=scope)
    location = repo / scope if field == "directory" else repo
    with pytest.raises(prompt_privacy.SensitivePrompt) as failure:
        if mode == "case":
            save_case(profile, location, scope)
        else:
            session_state.checkpoint(profile, location, scope, "modelo", 32000)
    assert marker not in repr(failure.value)
    assert not profile.exists()


@pytest.mark.parametrize("template", [
    "{}", "token={}", "JSESSIONID={}", "/privado {}", "private {}", "/private {}", "senha: {}",
    "Código de login: {}", "{}@example.invalid", "foo/{}",
])
def test_sensitive_audit_reference_cannot_replace_a_previous_checkpoint(tmp_path, template):
    marker = credential()
    if template not in ("{}", "foo/{}"):
        marker = "R19" + uuid4().hex[:13]
    profile, repo, _, _ = create(tmp_path)
    first = session_state.checkpoint(profile, repo, "src", "anterior", 5000, audit_id="audit_local")
    db = _store(profile).path
    before = db.read_bytes()
    with pytest.raises(prompt_privacy.SensitivePrompt) as failure:
        session_state.checkpoint(profile, repo, "src", "novo", 4000, audit_id=template.format(marker))
    assert marker not in repr(failure.value)
    assert db.read_bytes() == before
    latest = session_state.resume(profile, repo)
    assert {k: latest[k] for k in first} == first
    check_files(profile, marker)


@pytest.mark.parametrize("template", ["{}", "api_key={}", "senha={}", "{}@example.invalid"])
def test_private_page_paths_are_omitted_without_losing_an_unrelated_objective(tmp_path, template):
    marker = credential() if template == "{}" else "A32" + uuid4().hex[:14]
    profile, repo, commit, path = create(tmp_path, name=template.format(marker))
    goal = "Verificar qual função calcula a soma."
    pointer = {"commit": commit, "path": path, "next_line": 2}
    session_state.checkpoint(profile, repo, "src", "modelo", 12000, page=pointer, objective=goal)
    check_files(profile, marker)
    saved = session_state.resume(profile, repo)
    assert saved["objective"] == goal and "page" not in saved
    assert marker not in json.dumps(saved)
    with _store(profile).connect() as db:
        assert tuple(db.execute("SELECT read_path, read_next_line FROM anaconda_session_state").fetchone()) == (None, None)


@pytest.mark.parametrize("field", ["audit_id", "scope", "read_path"])
def test_old_private_checkpoint_fields_never_reappear_on_resume(tmp_path, field):
    marker = credential()
    profile, repo, commit, path = create(tmp_path)
    pointer = {"commit": commit, "path": path, "next_line": 2}
    session_state.checkpoint(profile, repo, "src", "modelo", 12000, page=pointer)
    store = _store(profile)
    with store.connect() as db, store.transaction(db):
        db.execute("UPDATE anaconda_session_state SET " + field + " = ?", ("src/" + marker,))
    before = store.path.read_bytes()
    if field == "read_path":
        saved = session_state.resume(profile, repo)
        assert "page" not in saved and marker not in json.dumps(saved)
    else:
        with pytest.raises(prompt_privacy.SensitivePrompt) as failure:
            session_state.resume(profile, repo)
        assert marker not in repr(failure.value)
    assert store.path.read_bytes() == before


@pytest.mark.parametrize("field", ["request", "targets", "sources", "configs"])
def test_investigation_revisions_cannot_attach_sensitive_names(tmp_path, field):
    import subprocess

    marker = "B73" + uuid4().hex[:12]
    private = "senha=" + marker
    path = "src/" + private + ("/app.json" if field == "configs" else ".py")
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    fixture_repository(repo, {"src/main.py": "x=1\n", path: "{}\n" if field == "configs" else "a=1\n"}, "Local")
    iid = save_case(profile, repo, "src")["id"]
    request = "token:" + marker if field == "request" else "edit-1"
    if field == "request":
        fields = {"hypothesis": "Somar valores nulos."}
    elif field == "sources":
        oid = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD:" + path], text=True).strip()
        fields = {field: [{"path": path, "start_line": 1, "end_line": 1, "oid": oid}]}
    else:
        fields = {field: [path]}
    before = investigations.get(profile, iid)
    with pytest.raises(prompt_privacy.SensitivePrompt) as failure:
        investigations.update(profile, repo, iid, {"type": "set", "fields": fields}, request_id=request)
    assert marker not in repr(failure.value)
    assert investigations.get(profile, iid) == before
    check_files(profile, marker)


@pytest.mark.parametrize("scope", ["src", "private/docs", "src/login", "Conta pública", "privado", "keys"])
def test_non_sensitive_navigation_and_correlations_still_round_trip(tmp_path, scope):
    profile, repo, commit, path = create(tmp_path, scope=scope)
    iid = save_case(profile, repo, scope)["id"]
    page = {"commit": commit, "path": path, "next_line": 2}
    session_state.checkpoint(profile, repo, scope, "modelo", 12000, page=page,
                             investigation_id=iid, audit_id="audit_example")
    restored = session_state.resume(profile, repo)
    assert restored["page"] == page
    assert restored["scope"] == scope and restored["audit_id"] == "audit_example"
    assert restored["investigation_id"] == iid
    assert not restored["stale"]


@pytest.mark.parametrize("tail", ["shop.py", "loja.ts", "vitrine.java", "util.rs"])
@pytest.mark.parametrize("mode", ["src/", "callers:"])
def test_source_reference_with_an_at_sign_does_not_conceal_a_complete_contact(tail, mode):
    marker = "cliente" + uuid4().hex
    assert not prompt_privacy.sensitive(mode + marker + "@" + tail)
    for domain in ("example.invalid", "sub.example.org", "empresa.com.br"):
        for at in ("@", "%40"):
            text = mode + marker + at + domain + "." + tail.rsplit(".", 1)[1]
            assert prompt_privacy.sensitive(text)


@pytest.mark.parametrize("field", [
    "hypothesis", "contract", "next_action", "stop_reason", "completion_reason",
    "dependencies", "alternatives", "controls", "targets", "configs", "sources",
    "scope", "authorized_directory", "repository", "policy", "baselines",
])
def test_existing_sensitive_case_is_not_exported_listed_or_copied_into_an_update(tmp_path, field):
    profile, repo, _, _ = create(tmp_path)
    iid = save_case(profile, repo, "src")["id"]
    store = _store(profile)
    marker = "R19" + uuid4().hex[:13]
    private = "senha=" + marker
    with store.connect() as db, store.transaction(db):
        state = json.loads(db.execute("SELECT state_json FROM anaconda_investigations").fetchone()[0])
        if field == "sources":
            state[field] = [{"path": "src/" + private}]
        elif field in {"dependencies", "alternatives", "controls", "targets", "configs"}:
            state[field] = ["src/" + private]
        elif field in {"policy", "baselines"}:
            rule = state[field] if field == "policy" else state[field][0]["policy"]
            rule["deny"] = ["src/" + private]
        else:
            state[field] = private
        db.execute("UPDATE anaconda_investigations SET state_json=?", (json.dumps(state),))
    before = store.path.read_bytes()
    for action in (
        lambda: investigations.get(profile, iid),
        lambda: investigations.list_for_repo(profile, repo),
        lambda: investigations.export_state(profile, repo, iid),
        lambda: investigations.update(profile, repo, iid, {"type": "complete", "reason": "Fim."}, request_id="end"),
    ):
        with pytest.raises(prompt_privacy.SensitivePrompt) as failure:
            action()
        assert marker not in repr(failure.value)
        assert store.path.read_bytes() == before


@pytest.mark.parametrize("field", ["event", "fields", "request_id", "event_policy", "checkpoint_policy"])
def test_revisions_cannot_restore_old_sensitive_fields_or_permit_a_partial_update(tmp_path, field):
    profile, repo, _, _ = create(tmp_path)
    iid = save_case(profile, repo, "src")["id"]
    investigations.update(profile, repo, iid, {"type": "set", "fields": {"controls": ["Conferir soma."]}},
                          request_id="add-controls")
    store = _store(profile)
    marker = "R19" + uuid4().hex[:13]
    private = "token:" + marker
    with store.connect() as db, store.transaction(db):
        if field == "request_id":
            db.execute("UPDATE anaconda_investigation_revisions SET request_id=? WHERE revision=2", (private,))
        else:
            column = "checkpoint_json" if field == "checkpoint_policy" else "event_json"
            revision = 2 if field == "fields" else 1
            record = json.loads(db.execute("SELECT " + column + " FROM anaconda_investigation_revisions"
                                           " WHERE revision=?", (revision,)).fetchone()[0])
            if field == "fields":
                record["fields"]["controls"] = ["Conferir soma.", private]
            elif field == "event":
                record["contract"] = private
            else:
                record["policy"]["allow"] = ["src", private]
            db.execute("UPDATE anaconda_investigation_revisions SET " + column + "=? WHERE revision=?",
                       (json.dumps(record), revision))
    before = store.path.read_bytes()
    for action in (
        lambda: investigations.get(profile, iid),
        lambda: investigations.export_state(profile, repo, iid),
        lambda: investigations.update(profile, repo, iid, {"type": "complete", "reason": "Fim."}, request_id="end"),
    ):
        with pytest.raises(prompt_privacy.SensitivePrompt) as failure:
            action()
        assert marker not in repr(failure.value)
        assert store.path.read_bytes() == before


@pytest.mark.parametrize("goal, keep", [
    ("Conferir a soma.", True), ("Como trocar a senha?", True),
    ("/privado R19{}", False), ("senha=R19{}", False), ("R19{}@exemplo.invalid", False),
])
def test_refresh_keeps_only_a_still_valid_objective_on_the_same_commit(tmp_path, goal, keep):
    profile, repo, _, _ = create(tmp_path)
    objective = goal.format(uuid4().hex[:13])
    session_state.checkpoint(profile, repo, "src", "anterior", 5000, objective="Início.")
    store = _store(profile)
    with store.connect() as db, store.transaction(db):
        db.execute("UPDATE anaconda_session_state SET objective=?", (objective,))
    before = store.path.read_bytes()
    assert session_state.resume(profile, repo).get("objective") == (objective if keep else None)
    assert store.path.read_bytes() == before
    session_state.checkpoint(profile, repo, "src", "novo", 6000)
    with store.connect() as db:
        rows = db.execute("SELECT objective FROM anaconda_session_state").fetchall()
        assert [tuple(row) for row in rows] == [(objective if keep else None,)]
    assert session_state.resume(profile, repo)["model"] == "novo"


def test_every_revision_is_checked_even_after_hundreds_of_distinct_safe_values(tmp_path):
    profile, repo, _, _ = create(tmp_path)
    iid = save_case(profile, repo, "src")["id"]
    marker = credential()
    store = _store(profile)
    with store.connect() as db, store.transaction(db):
        checkpoint, stamp = db.execute("SELECT checkpoint_json, recorded_at FROM anaconda_investigation_revisions"
                                       " WHERE revision=1").fetchone()
        db.executemany("INSERT INTO anaconda_investigation_revisions VALUES (?, ?, ?, ?, ?, ?)", (
            (iid, i, f"step-{i}", json.dumps({"type": "set", "fields": {"next_action": f"Revisar o caso {i}."}}),
             stamp, checkpoint) for i in range(2, investigations.MAX_REVISIONS + 1)))
    revisions = investigations.get(profile, iid)["revisions"]
    assert [r["revision"] for r in revisions] == list(range(1, investigations.MAX_REVISIONS + 1))
    assert revisions[-1]["event"]["fields"]["next_action"] == f"Revisar o caso {investigations.MAX_REVISIONS}."
    with store.connect() as db, store.transaction(db):
        db.execute("UPDATE anaconda_investigation_revisions SET event_json=? WHERE revision=?",
                   (json.dumps({"type": "complete", "reason": marker}), investigations.MAX_REVISIONS))
    before = store.path.read_bytes()
    with pytest.raises(prompt_privacy.SensitivePrompt) as failure:
        investigations.export_state(profile, repo, iid)
    assert marker not in repr(failure.value)
    assert store.path.read_bytes() == before
