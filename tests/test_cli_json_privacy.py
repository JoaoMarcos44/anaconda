"""Keep sensitive path markers out of public index and plan JSON."""
import json
import os
import subprocess

import pytest

from anaconda_harness import cli


@pytest.fixture
def repository(tmp_path, monkeypatch):
    for name in tuple(os.environ):
        if name.upper().startswith("GIT_"):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_TERMINAL_PROMPT", "0")

    marker = "gh" + "p_" + "SYNTHETIC0123456789abcdefghij"
    repo = tmp_path / ("repo-" + marker)
    sensitive = repo / "src" / marker / "module.py"
    sensitive.parent.mkdir(parents=True)
    sensitive.write_text("value = 1\n", encoding="utf-8")
    (repo / "src" / "safe.py").write_text("value = 2\n", encoding="utf-8")

    def git(*args):
        subprocess.run(["git", "-C", str(repo), "-c", "core.hooksPath=", *args],
                       check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    git("init", "-q")
    git("add", "--all")
    git("-c", "user.name=Synthetic Test", "-c", "user.email=test@example.invalid",
        "commit", "-qm", "fixture")
    return repo, marker


@pytest.mark.parametrize("action", ["--index", "--plan"])
def test_json_hides_sensitive_paths_without_changing_internal_result(repository, tmp_path, capsys, action):
    repo, marker = repository
    args = ["--repo", str(repo), "--scope", "src", "--authorized", action,
            "--ledger-dir", str(tmp_path / "profile")]

    assert cli.main(args) == 0
    public = capsys.readouterr().out
    result = json.loads(public)
    assert marker not in public
    assert result["repository"] == "[caminho oculto]"
    assert result["scope"] == "src"
    assert "src/safe.py" in public
    assert "[caminho oculto]" in public
    if action == "--plan":
        assert any(module["module"] == "[caminho oculto]" for module in result["planning"]["modules"])

    internal = []
    assert cli.main(args, on_json=internal.append) == 0
    assert not capsys.readouterr().out
    assert internal[0]["repository"] == str(repo.resolve())
    assert marker in json.dumps(internal[0])


def test_policy_preview_and_targeted_plan_hide_sensitive_paths(repository, tmp_path, capsys):
    repo, marker = repository
    target = f"src/{marker}/module.py"
    base = ["--repo", str(repo), "--authorized", "--ledger-dir", str(tmp_path / "profile")]
    for action in (["--set-policy", "--allow-path", "src", "--deny-path", f"unused/{marker}", "--send-mode", "deny"],
                   ["--policy"], ["--scope", "src", "--target", "src/safe.py", "--plan"]):
        assert cli.main([*base, *action]) == 0
        public = capsys.readouterr().out
        assert marker not in public
        assert json.loads(public)["repository"] == "[caminho oculto]"
    context = json.loads(public)["context_selection"]
    assert context["targets"] == ["src/safe.py"]
    assert context["origins"][0]["path"] == "src/safe.py"
    assert cli.main([*base, "--scope", "src", "--target", target, "--plan"]) == 1
    assert marker not in capsys.readouterr().err
