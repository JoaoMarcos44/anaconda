"""A local path policy must still work after reopening, without saving sensitive components."""
import json
import os
import sqlite3
import subprocess
import unicodedata
from uuid import uuid4

import pytest
from review_ledger.models import LedgerError

from anaconda_harness import cli, policy
from anaconda_harness.ledger import _store


def secret():
    return "gh" + "p_" + "Zq71" + uuid4().hex


def unchanged(secrets, *values):
    for value in values:
        data = value if isinstance(value, bytes) else str(value).encode("utf-8")
        for marker in secrets:
            for spelling in (marker, marker.lower(), marker.upper()):
                for encoding in ("utf-8", "utf-16-le", "utf-16-be"):
                    assert spelling.encode(encoding) not in data


def no_plaintext(profile, *markers):
    entries = list(profile.rglob("*"))
    assert _store(profile).path in entries
    for path in entries:
        unchanged(markers, path.relative_to(profile))
        if path.is_file():
            unchanged(markers, path.read_bytes())


@pytest.mark.parametrize("place", ["root", "allow", "deny", "both", "all"])
def test_sensitive_policy_components_remain_private_after_reopening(tmp_path, place):
    root, public, private = secret(), secret(), secret()
    repo = tmp_path / ("app-" + root if place in ("all", "root") else "repo")
    repo.mkdir()
    profile = tmp_path / "profile"
    source = "Vendas/Área " + (public if place in ("all", "both", "allow") else "comum")
    hidden = source + "/Straße-" + (private if place in ("all", "both", "deny") else "interno")
    first = policy.set_policy(profile, repo, ["./" + source + "//", "docs"], [hidden], False)
    no_plaintext(profile, root, public, private)
    second = policy.policy_for(profile, repo / ".." / repo.name)
    assert first == second
    for rules in (first, second):
        unchanged((root, public, private), repr(rules), json.dumps(rules.as_dict()))
        assert rules.configured and not rules.allow_send
        assert rules.includes("docs/help.md")
        assert rules.includes(source)
        assert rules.includes(source + "/public.py")
        assert not rules.includes(source + "2/public.py")
        assert not rules.includes(source.swapcase() + "/public.py")
        assert not rules.includes(unicodedata.normalize("NFD", source) + "/public.py")
        assert not rules.includes(hidden)
        assert not rules.includes(hidden + "/nested/data.py")
        assert not rules.includes(source + "/" + hidden.split("/")[-1].upper() + "/data.py")
        assert rules.includes(hidden + "-archive/test.py")
        assert not rules.includes(".")
    assert not policy.policy_for(profile, tmp_path / "unrelated").configured
    assert not policy.policy_for(tmp_path / "other", repo).configured
    no_plaintext(profile, root, public, private)


@pytest.mark.parametrize("sensitive", ["provider", "assignment", "mail", "personal"])
def test_independent_private_rules_never_collapse_onto_the_same_display_value(tmp_path, sensitive):
    def redact(token):
        return {"provider": token, "assignment": "senha=" + token, "mail": token + "@example.invalid",
                "personal": "Nome completo do titular: " + token}[sensitive]
    left, right = (secret() if sensitive == "provider" else "Q17" + uuid4().hex for _ in range(2))
    a, b = ("src/" + redact(t) for t in (left, right))
    repo = tmp_path / "repo"
    profile = tmp_path / "profile"
    repo.mkdir()
    first = policy.set_policy(profile, repo, [a, b], [a], True)
    assert first.includes(b + "/test.py") and not first.includes(a + "/test.py")
    a_loaded = policy.policy_for(profile, repo)
    assert a_loaded == first
    second = policy.set_policy(profile, repo, [a, b], [b], True)
    assert first != second and second == policy.policy_for(profile, repo)
    assert not second.includes(b + "/test.py") and second.includes(a + "/test.py")
    assert second.allow_send and second.configured
    no_plaintext(profile, left, right)
    assert first.as_dict() == second.as_dict() == {
        "allow": ["[caminho oculto]", "[caminho oculto]"], "deny": ["[caminho oculto]"],
        "configured": True, "allow_send": True,
    }


def test_public_policy_keeps_original_storage_shape_and_round_trip(tmp_path):
    repo = tmp_path / "project"
    repo.mkdir()
    profile = tmp_path / "profile"
    allow, deny = ["src", "docs", "private", "Área pública"], ["src/privado", "docs/secrets.md"]
    saved = policy.set_policy(profile, repo, allow, deny, False)
    assert saved.as_dict() == {"allow": allow, "deny": deny, "allow_send": False, "configured": True}
    assert policy.policy_for(profile, repo) == saved
    with _store(profile).connect() as db:
        ((key, a, b, flag),) = db.execute("SELECT * FROM anaconda_scope_policy").fetchall()
        assert key == os.path.normcase(str(repo.resolve()))
        assert json.loads(a) == allow and json.loads(b) == deny and flag == 0


@pytest.mark.parametrize("private_root", [False, True])
def test_private_policy_replacement_rolls_back_on_storage_failure(tmp_path, private_root):
    a, b, root = secret(), secret(), secret()
    repo = tmp_path / (root if private_root else "repo")
    repo.mkdir()
    profile = tmp_path / "profile"
    old = policy.set_policy(profile, repo, ["src"], ["src/" + a], False)
    with _store(profile).connect() as db:
        db.execute("CREATE TRIGGER deny_edit BEFORE UPDATE ON anaconda_scope_policy "
                   "BEGIN SELECT RAISE(ABORT,'blocked'); END")
    with pytest.raises(LedgerError) as failed:
        policy.set_policy(profile, repo, ["src"], ["src/" + b], True)
    assert failed.value.code == "integrity_conflict"
    assert type(failed.value.__cause__) is sqlite3.IntegrityError
    assert str(failed.value.__cause__) == "blocked"
    restored = policy.policy_for(profile, repo)
    assert restored == old and restored.includes("src/" + b)
    assert not restored.includes("src/" + a) and not restored.allow_send
    no_plaintext(profile, a, b, root)


@pytest.mark.parametrize("option", ["--allow-path", "--deny-path"])
def test_cli_preserves_preview_without_persisting_path_tokens(tmp_path, capsys, option):
    root, token = secret(), secret()
    repo = tmp_path / ("project-" + root)
    repo.mkdir()
    profile = tmp_path / "profile"
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    (repo / "app.py").write_text("value = 1\n", encoding="utf-8")
    for command in (["add", "app.py"], ["-c", "user.name=Local", "-c", "user.email=t@example.invalid",
                                        "commit", "-qm", "initial"]):
        subprocess.run(["git", "-C", str(repo), "-c", "core.hooksPath=", *command], check=True,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    base = ["--repo", str(repo), "--ledger-dir", str(profile), "--authorized"]
    rules = ["--allow-path", "."] if option == "--deny-path" else []
    for command in (["--set-policy", *rules, option, "src/" + token, "--send-mode", "deny"], ["--policy"]):
        assert cli.main([*base, *command]) == 0
        shown = capsys.readouterr()
        unchanged((root, token), shown.err, shown.out)
        response = json.loads(shown.out)
        assert response["repository"] == "[caminho oculto]"
        assert response["policy"][option[2:].split("-")[0]] == ["[caminho oculto]"]
    restored = policy.policy_for(profile, repo)
    assert restored.includes("src/" + token + "/file.py") is (option == "--allow-path")
    assert restored.includes("src/file.py") is (option == "--deny-path")
    no_plaintext(profile, root, token)

def test_a_private_policy_change_invalidates_the_selection_even_if_sources_are_identical(tmp_path, capsys):
    from anaconda_harness.experiment_data import fixture_repository

    repo, profile = tmp_path / "repo", tmp_path / "profile"
    fixture_repository(repo, {"src/math.py": "def total(a, b):\n    return a + b\n"}, "Regras em disco")
    left, right = secret(), secret()
    requests, previews = [], []
    for token in (left, right, left):
        saved = policy.set_policy(profile, repo, ["src"], ["src/" + token], False)
        previews.append(saved.as_dict())
        args = ["--repo", str(repo), "--scope", "src", "--privacy", "--authorized", "--ledger-dir", str(profile)]
        assert cli.main(args) == 0
        result = capsys.readouterr()
        unchanged((left, right), result.out, result.err)
        request = json.loads(result.out)
        assert request["selected"] == ["src/math.py"]
        assert not request["allowed_to_send"]
        requests.append(request["selection_id"])
    assert previews[0] == previews[1] == previews[2]
    assert requests[0] == requests[2] != requests[1]
    no_plaintext(profile, left, right)


def test_a_legacy_policy_is_loaded_read_only_and_upgraded_atomically_on_replacement(tmp_path):
    root, before, after = secret(), secret(), secret()
    repo, profile = tmp_path / root, tmp_path / "profile"
    repo.mkdir()
    canonical = os.path.normcase(str(repo.resolve()))
    policy.set_policy(profile, tmp_path / "seed", ["src"], [], False)
    store = _store(profile)
    with store.connect() as db, store.transaction(db):
        db.execute("UPDATE anaconda_scope_policy SET repository = ?, deny_json = ?",
                   (canonical, json.dumps(["src/" + before])))
    contents = store.path.read_bytes()
    loaded = policy.policy_for(profile, repo)
    assert store.path.read_bytes() == contents
    assert loaded.configured and not loaded.includes("src/" + before + "/x")
    assert loaded.includes("src/" + after + "/x")
    unchanged((root, before), repr(loaded), json.dumps(loaded.as_dict()))
    policy.set_policy(profile, repo, ["src"], ["src/" + after], False)
    with store.connect() as db:
        rows = db.execute("SELECT * FROM anaconda_scope_policy").fetchall()
        assert len(rows) == 1
        unchanged((root, before, after), repr([tuple(row) for row in rows]))
    loaded = policy.policy_for(profile, repo)
    assert loaded.configured and loaded.includes("src/" + before + "/x")
    assert not loaded.includes("src/" + after + "/x")


def test_literal_and_protected_rows_for_the_same_repository_never_default_to_send(tmp_path):
    root = secret()
    repo = tmp_path / root
    repo.mkdir()
    profile = tmp_path / "profile"
    policy.set_policy(profile, repo, ["src"], [], False)
    store = _store(profile)
    with store.connect() as db, store.transaction(db):
        db.execute("INSERT INTO anaconda_scope_policy VALUES (?, ?, ?, ?)",
                   (os.path.normcase(str(repo.resolve())), '["."]', '[]', 1))
    with pytest.raises(ValueError, match="ambiguous"):
        policy.policy_for(profile, repo)
    with pytest.raises(ValueError, match="ambiguous"):
        policy.set_policy(profile, repo, ["."], [], True)


@pytest.mark.parametrize("column", ["allow_json", "deny_json"])
@pytest.mark.parametrize("broken", [
    '{"secret":', '[{"secret":1,"secret":2}]', '[{}]', '[null]', '[{"sha256":null,"components":1}]', '[{"sha256":"bad","components":1}]',
    '[{"sha256":"DIGEST","components":1,"other":null}]', '[{"sha256":"DIGEST","components":0}]',
    '[{"sha256":"DIGEST","components":true}]', '[{"sha256":"DIGEST","components":999999999999}]',
    '[{"sha256":"DIGEST","components":1,"components":2}]', '[{"secret":"x","secret":"y"}]',
    '[{"sha256":"UPPER","components":1}]', '[{"sha256":"NOTHEX","components":2}]',
])
def test_ill_formed_stored_rules_stop_before_approval(tmp_path, broken, column):
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    repo.mkdir()
    marker = secret()
    policy.set_policy(profile, repo, ["src"], ["src/" + marker], False)
    data = broken.replace("DIGEST", "a" * 64).replace("UPPER", "A" * 64).replace("NOTHEX", "z" * 64)
    data = data.replace("secret", marker)
    store = _store(profile)
    with store.connect() as db, store.transaction(db):
        db.execute("UPDATE anaconda_scope_policy SET " + column + " = ?", (data,))
    with pytest.raises(ValueError) as caught:
        policy.policy_for(profile, repo)
    unchanged((marker,), str(caught.value), repr(caught.value))
    assert caught.value.__cause__ is None and caught.value.__context__ is None


def test_clear_display_sentinel_cannot_match_a_hidden_rule(tmp_path):
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    repo.mkdir()
    token = secret()
    policy.set_policy(profile, repo, [token], [], False)
    saved = policy.policy_for(profile, repo)
    assert saved.includes(token + "/lib.py")
    assert not saved.includes("[caminho oculto]/lib.py")
    assert not saved.includes("prefix/" + token)
    with pytest.raises(ValueError):
        saved.includes(token + "/../lib.py")
    no_plaintext(profile, token)


def test_a_changed_hidden_rule_marks_a_case_stale_and_requires_a_new_baseline(tmp_path):
    from anaconda_harness import investigations
    from anaconda_harness.experiment_data import fixture_repository

    repo, profile = tmp_path / "repo", tmp_path / "profile"
    fixture_repository(repo, {"src/module.py": "x = 1\n"}, "Local")
    first, other = secret(), secret()
    before = policy.set_policy(profile, repo, ["src"], ["src/" + first], False)
    iid = investigations.create(profile, repo, "src", authorized=True,
                                hypothesis="Verificar a soma.", contract="Conferir a saída.")["id"]
    initial = investigations.resume(profile, repo, iid)
    assert not initial["stale"] and len(initial["baselines"]) == 1
    after = policy.set_policy(profile, repo, ["src"], ["src/" + other], False)
    assert before.as_dict() == after.as_dict()
    changed = investigations.resume(profile, repo, iid)
    assert changed["stale"] and changed["stale_reasons"] == ["policy"] and changed["can_rebase"]
    assert changed["policy"] != changed["current_policy"]
    with pytest.raises(ValueError, match="stale"):
        investigations.update(profile, repo, iid, {"type": "set", "fields": {"targets": ["src/module.py"]}},
                              request_id="stale-attempt")
    investigations.update(profile, repo, iid, {"type": "rebase", "authorized": True}, request_id="approve")
    current = investigations.resume(profile, repo, iid)
    assert not current["stale"] and len(current["baselines"]) == 2
    assert current["policy"] == current["current_policy"] == changed["current_policy"]
    policy.set_policy(profile, repo, ["src"], ["src/" + first], False)
    assert investigations.resume(profile, repo, iid)["stale_reasons"] == ["policy"]
    unchanged((first, other), json.dumps(current), json.dumps(changed))
    no_plaintext(profile, first, other)


@pytest.mark.parametrize("mode", ["local", "simulated"])
def test_reports_only_link_to_a_baseline_with_the_original_hidden_rules(tmp_path, capsys, monkeypatch, mode):
    from anaconda_harness import claude_code, investigations
    from anaconda_harness.experiment_data import fixture_repository
    from anaconda_harness.provenance import Reply

    repo, profile = tmp_path / "repo", tmp_path / "profile"
    files = {"src/module.py": "def soma(x):\n    return x + 1\n"}
    fixture_repository(repo, files, "Origem")
    left, right = secret(), secret()
    calls = []

    def review(selected, model, **options):
        calls.append(selected)
        unchanged((left, right), json.dumps(selected), json.dumps(options))
        return Reply(json.dumps({"summary": "Revisão.", "findings": [], "limitations": []}),
                     None, {"reported_model": model})

    monkeypatch.setattr(claude_code, "review", review)
    args = ["--repo", str(repo), "--scope", "src", "--authorized", "--ledger-dir", str(profile)]
    if mode == "local":
        args.append("--analyze")
    else:
        args.extend(["--provider", "claude-code"])
    reports = []
    for token in (left, right):
        policy.set_policy(profile, repo, ["src"], ["src/" + token], mode != "local")
        if not reports:
            case = investigations.create(profile, repo, "src", authorized=True,
                                         hypothesis="Rever a soma.", contract="Conferir o cálculo.")
        assert cli.main(args) == 0
        output = capsys.readouterr()
        unchanged((left, right), output.out, output.err)
        reports.append(json.loads(output.out))
    assert calls == ([files, files] if mode == "simulated" else [])
    old, new = reports
    assert old["commit"] == new["commit"] == case["commit"]
    assert old["policy"] == case["policy"] != new["policy"]
    assert old["policy"]["deny"] == new["policy"]["deny"] == ["[caminho oculto]"]
    if mode == "simulated":
        assert old["selection_id"] != new["selection_id"]
        assert (old["provider_execution"]["request_configuration_sha256"]
                != new["provider_execution"]["request_configuration_sha256"])
    iid = case["id"]
    with pytest.raises(ValueError, match="^audit commit or policy differs from investigation history$"):
        investigations.link_audit(profile, repo, iid, new["audit_id"], request_id="wrong")
    linked = investigations.link_audit(profile, repo, iid, old["audit_id"], request_id="first")
    assert [item["audit_id"] for item in linked["audits"]] == [old["audit_id"]]
    investigations.update(profile, repo, iid, {"type": "rebase", "authorized": True}, request_id="second")
    both = investigations.link_audit(profile, repo, iid, new["audit_id"], request_id="last")
    assert [item["audit_id"] for item in both["audits"]] == [old["audit_id"], new["audit_id"]]
    unchanged((left, right), json.dumps(both))
    no_plaintext(profile, left, right)


@pytest.mark.parametrize(("language", "command", "flag"), [
    ("pt", "/política", "Envio permitido: não"),
    ("en", "/policy", "Sending allowed: no"),
])
def test_cli_saves_literal_allowances_even_if_git_has_a_single_case_variant(
    tmp_path, capsys, monkeypatch, language, command, flag,
):
    from anaconda_harness import terminal
    from anaconda_harness.experiment_data import fixture_repository

    monkeypatch.setenv("ANACONDA_LANG", language)
    repo, profile = tmp_path / "loja", tmp_path / "profile"
    token = secret()
    other = token[:4] + token[4:].upper()
    fixture_repository(repo, {"src/pay.py": "fee = 2\n", "lib/" + other + "/app.py": "cost = 3\n",
                              "docs/a.py": "a = 1\n", "docs/b.py": "b = 2\n"}, "Fixture")
    args = ["--repo", str(repo), "--ledger-dir", str(profile), "--authorized"]
    setup = ["--set-policy", "--allow-path", str(repo / "SRC"), "--allow-path", ".\\lib\\" + token,
             "--allow-path", "docs/", "--deny-path", "DOCS/A.PY", "--send-mode", "deny"]
    expected = {"allow": ["SRC", "[caminho oculto]", "docs"], "deny": ["DOCS/A.PY"],
                "configured": True, "allow_send": False}
    for action in (setup, ["--policy"]):
        assert cli.main([*args, *action]) == 0
        out, err = capsys.readouterr()
        unchanged((token, other), out, err)
        assert json.loads(out)["policy"] == expected
    rules = policy.policy_for(profile, repo)
    assert rules.includes("SRC/pay.py") and not rules.includes("src/pay.py")
    assert rules.includes("lib/" + token + "/app.py") and not rules.includes("lib/" + other + "/app.py")
    assert not rules.includes("docs/a.py") and rules.includes("docs/b.py")
    assert cli.main([*args, "--scope", "src", "--index"]) == 1
    out, err = capsys.readouterr()
    assert not out and err and "src/pay.py" not in err
    unchanged((token, other), err)
    assert cli.main([*args, "--scope", "docs", "--privacy"]) == 0
    out, err = capsys.readouterr()
    unchanged((token, other), out, err)
    preview = json.loads(out)
    assert not err and preview["selected"] == ["docs/b.py"] and not preview["allowed_to_send"]
    terminal.Session(repo=repo, data_dir=profile).execute(command)
    out, err = capsys.readouterr()
    unchanged((token, other), out, err)
    assert not err and flag in out and "SRC" in out and "DOCS/A.PY" in out and "[caminho oculto]" in out
    no_plaintext(profile, token, other)
