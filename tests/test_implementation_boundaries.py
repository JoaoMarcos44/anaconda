"""Keep patch prompts inside the selected directory and current send policy."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from anaconda_harness import cli, console_ui, implementation, ledger, patch_ui, rsi
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.policy import policy_for
from anaconda_harness.provenance import Reply
from anaconda_harness.terminal import Session


@pytest.fixture
def scoped_repo(tmp_path):
    repo = tmp_path / "repo"
    fixture_repository(repo, {
        "public/app.py": "VALUE = 'AUTHORIZED_SOURCE'\n",
        "public/helper.py": "HELPER = 1\n",
        "internal/business.py": "VALUE = 'OUTSIDE_SOURCE'\n",
        "publicity/other.py": "VALUE = 'PREFIX_NEIGHBOR'\n",
        "internal/test_existing.py": "def test_existing():\n    assert True\n",
    }, "scope fixture")
    return repo, tmp_path / "profile"


def test_prepare_limits_transmitted_map_but_keeps_collision_inventory_local(scoped_repo):
    repo, profile = scoped_repo
    preparation = implementation.prepare(repo / "public", "public/app.py", profile, "Update the value")

    assert preparation.location == (repo / "public").resolve()
    assert preparation.targets == ("public/app.py",)
    assert preparation.mapping == ("public/app.py", "public/helper.py")
    assert "public/helper.py" in preparation.prompt and "AUTHORIZED_SOURCE" in preparation.prompt
    assert "internal/business.py" in preparation.inventory
    assert "internal/test_existing.py" in preparation.inventory
    for outside in ("internal/business.py", "OUTSIDE_SOURCE", "publicity/other.py", "PREFIX_NEIGHBOR"):
        assert outside not in preparation.prompt


@pytest.mark.parametrize("scope", [".", "internal", "publicity"])
def test_prepare_rejects_scope_outside_selected_directory(scoped_repo, scope):
    repo, profile = scoped_repo
    with pytest.raises(ValueError, match="escopo ultrapassa o diretório"):
        implementation.prepare(repo / "public", scope, profile, "Update the value")


def test_root_authorization_keeps_repository_map(scoped_repo):
    repo, profile = scoped_repo
    preparation = implementation.prepare(repo, "public/app.py", profile, "Update the value")
    assert "internal/business.py" in preparation.mapping
    assert "internal/business.py" in preparation.prompt
    assert "OUTSIDE_SOURCE" not in preparation.prompt


@pytest.mark.parametrize("rich", [False, True])
def test_summary_lists_names_sent_only_in_map(scoped_repo, rich, request, capsys):
    if rich:
        request.getfixturevalue("rich_tty")
    repo, profile = scoped_repo
    preparation = implementation.prepare(repo / "public", "public/app.py", profile, "Update the value")
    session = SimpleNamespace(provider="claude-code", model="claude-sonnet-4-6")

    patch_ui._summary(session, preparation)

    output = capsys.readouterr().out
    assert "Map to send" in output
    assert "Authorized directory" in output
    assert all(path in output for path in preparation.mapping)
    assert "internal/business.py" not in output


@pytest.mark.parametrize(("state", "exit_code"), [("VALIDADO", 0), ("REJEITADO", 1)])
def test_nested_cli_sends_only_authorized_names_and_content(scoped_repo, monkeypatch, capsys, state, exit_code):
    repo, profile = scoped_repo
    prompts = []

    def transport(prompt, *_args):
        prompts.append(prompt)
        if state == "VALIDADO":
            diff = ("diff --git a/public/app.py b/public/app.py\n--- a/public/app.py\n+++ b/public/app.py\n"
                    "@@ -1 +1 @@\n-VALUE = 'AUTHORIZED_SOURCE'\n+VALUE = 'updated'\n"
                    "diff --git a/public/test_new.py b/public/test_new.py\nnew file mode 100644\n"
                    "--- /dev/null\n+++ b/public/test_new.py\n@@ -0,0 +1,3 @@\n"
                    "+from public.app import VALUE\n+def test_value():\n+    assert VALUE == 'updated'\n")
            return Reply(json.dumps({"justificativa": "Update the value", "testes_novos": ["public/test_new.py"],
                                     "arquivos_tocados": ["public/app.py", "public/test_new.py"],
                                     "riscos": [], "patch": diff}), {}, {})
        return Reply("synthetic invalid response", {}, {})

    monkeypatch.setattr(implementation, "send", transport)
    code = cli.main(["--repo", str(repo / "public"), "--scope", "public/app.py",
                     "--ledger-dir", str(profile), "--authorized", "implementar", "Update the value"])

    error = capsys.readouterr().err
    assert code == exit_code, error
    assert ledger.patches(profile)[0]["estado"] == state
    assert ("REJECTED" in error) == (exit_code == 1)
    assert len(prompts) == 1 and "AUTHORIZED_SOURCE" in prompts[0]
    assert "public/helper.py" in prompts[0]
    assert "internal/business.py" not in prompts[0] and "OUTSIDE_SOURCE" not in prompts[0]


def test_rsi_generator_rejects_scope_expansion_before_transport(scoped_repo, monkeypatch):
    repo, profile = scoped_repo
    monkeypatch.setattr(implementation, "send", lambda *_args: pytest.fail("unauthorized send"))
    generate = rsi.implementation_generator(repo / "public", ".", profile,
                                           provider="claude-code", model="claude-sonnet-4-6")
    with pytest.raises(ValueError, match="escopo ultrapassa o diretório"):
        generate("Update the value")


@pytest.mark.parametrize("path, rejected", [("public/test_new.py", False), ("internal/test_new.py", True)])
def test_new_tests_cannot_expand_authorized_directory(scoped_repo, path, rejected):
    repo, profile = scoped_repo
    preparation = implementation.prepare(repo / "public", "public/app.py", profile, "Update the value")
    diff = (f"diff --git a/{path} b/{path}\nnew file mode 100644\n--- /dev/null\n+++ b/{path}\n"
            "@@ -0,0 +1,2 @@\n+def test_new():\n+    assert True\n")
    response = json.dumps({"justificativa": "Synthetic test", "arquivos_tocados": [path],
                           "testes_novos": [path], "riscos": []}) + f"\n<<<PATCH\n{diff}PATCH>>>"

    reasons, _, _, _ = implementation._evaluate(preparation, response)

    assert any("fora do diretório autorizado" in reason for reason in reasons) is rejected
    if not rejected:
        assert not reasons


def _policy_cli(repo, profile, *, denied=(), allow_send=True, allowed="."):
    args = ["--repo", str(repo), "--ledger-dir", str(profile), "--authorized", "--set-policy",
            "--allow-path", allowed, "--send-mode", "allow" if allow_send else "deny"]
    for path in denied:
        args += ["--deny-path", path]
    assert cli.main(args) == 0


@pytest.mark.parametrize("change", ["unchanged", "send", "target", "map", "allow"])
def test_confirmation_rechecks_policy_before_any_provider_call(scoped_repo, monkeypatch, change):
    repo, profile = scoped_repo
    _policy_cli(repo, profile)
    session = Session(data_dir=profile, provider="claude-code", model="claude-sonnet-4-6")
    session.select_repository(repo, "public/app.py")
    prompts = []

    def confirm(question):
        assert "Send this patch request" in question
        _policy_cli(repo, profile,
                    denied={"target": ("public/app.py",), "map": ("internal/business.py",)}.get(change, ()),
                    allow_send=change != "send", allowed="public" if change == "allow" else ".")
        return "sim"

    def transport(prompt, *_args):
        prompts.append(prompt)
        return Reply("synthetic invalid response", {}, {})

    monkeypatch.setattr(console_ui, "ask", confirm)
    monkeypatch.setattr(implementation, "send", transport)
    if change == "unchanged":
        session.execute_command("/implementar", "Update the value", authorized=False)
        assert len(prompts) == 1 and "AUTHORIZED_SOURCE" in prompts[0]
        assert len(ledger.patches(profile)) == 1
    else:
        with pytest.raises(ValueError, match="política mudou.*Nada foi enviado"):
            session.execute_command("/implementar", "Update the value", authorized=False)
        assert not prompts
        assert ledger.patches(profile) == []


def test_send_holds_same_lock_used_by_policy_updates(scoped_repo, monkeypatch, capsys):
    repo, profile = scoped_repo
    _policy_cli(repo, profile)
    preparation = implementation.prepare(repo, "public/app.py", profile, "Update the value")
    sends = []

    def transport(prompt, *_args):
        code = cli.main(["--repo", str(repo), "--ledger-dir", str(profile), "--authorized", "--set-policy",
                         "--allow-path", ".", "--send-mode", "deny"])
        assert code != 0
        assert policy_for(profile, repo).allow_send
        sends.append(prompt)
        return Reply("synthetic invalid response", {}, {})

    monkeypatch.setattr(implementation, "send", transport)
    implementation.implement(preparation, provider="claude-code", model="claude-sonnet-4-6",
                              blue=False, data_dir=profile)
    assert len(sends) == 1
    assert "Outro ANACONDA está usando este projeto" in capsys.readouterr().err
