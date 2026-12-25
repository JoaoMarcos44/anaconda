"""Reject changes to HEAD before confirmation and show full patch identifiers."""
from __future__ import annotations

import hashlib
import subprocess
from types import SimpleNamespace

import pytest

from anaconda_harness import implementation, ledger, patch_ui
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.snapshot import _environment, _git_executable

DIFF = ("diff --git a/calc.py b/calc.py\n--- a/calc.py\n+++ b/calc.py\n"
        "@@ -1,2 +1,2 @@\n def soma(a, b):\n-    return a - b\n+    return a + b\n")


def git(repo, *args) -> str:
    return subprocess.check_output([_git_executable(), "-C", str(repo), *args], env=_environment(), text=True)


@pytest.fixture
def environment(tmp_path):
    repo = tmp_path / "repo"
    fixture_repository(repo, {"calc.py": "def soma(a, b):\n    return a - b\n"}, "base")
    profile = tmp_path / "perfil"
    commit = git(repo, "rev-parse", "HEAD").strip()
    with ledger.patch_attempt(profile, commit_base=commit,
                              request_sha256=hashlib.sha256(b"pedido").hexdigest()) as patch_id:
        ledger.transition_patch(profile, patch_id, "VALIDADO", diff_sha256=hashlib.sha256(DIFF.encode()).hexdigest(),
                                  files=["calc.py"], outcomes={"diff": DIFF})
    implementation.validated_diff(profile, patch_id)  # The seal and SHA-256 match.
    session = SimpleNamespace(data_dir=profile, repo=repo, reviewed=None)
    return session, patch_id


def count_inputs(monkeypatch, responses=()):
    calls = []
    queued = iter(responses)

    def entry(prompt):
        calls.append(prompt)
        return next(queued)

    monkeypatch.setattr("builtins.input", entry)
    monkeypatch.setattr(patch_ui, "_interactive", lambda: True)
    return calls


def test_changed_head_fails_before_confirmation(environment, monkeypatch):
    session, patch_id = environment
    (session.repo / "outro.txt").write_text("x\n", encoding="utf-8")
    git(session.repo, "add", "outro.txt")
    git(session.repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
        "-c", "commit.gpgsign=false", "-c", "core.hooksPath=", "commit", "-q", "-m", "segundo")
    calls = count_inputs(monkeypatch, ["sim", implementation.short_id(patch_id)])

    with pytest.raises(ValueError, match="HEAD changed"):
        patch_ui.handle_patch(session, "/aplicar", patch_id)

    assert calls == []
    assert ledger.patch_record(session.data_dir, patch_id)["estado"] == "VALIDADO"
    assert "a - b" in (session.repo / "calc.py").read_text(encoding="utf-8")


def test_unchanged_head_confirms_and_applies(environment, monkeypatch, capsys):
    session, patch_id = environment
    calls = count_inputs(monkeypatch, ["sim", implementation.short_id(patch_id)])

    patch_ui.handle_patch(session, "/aplicar", patch_id)

    assert len(calls) == 2
    assert ledger.patch_record(session.data_dir, patch_id)["estado"] == "APLICADO"
    assert "a + b" in (session.repo / "calc.py").read_text(encoding="utf-8")
    assert "HEAD " in capsys.readouterr().out


def test_confirm_diff_before_running_candidate(environment, monkeypatch):
    session, patch_id = environment
    calls = count_inputs(monkeypatch, ["sim", implementation.short_id(patch_id)])
    events = []

    def verify(*_args):
        assert len(calls) == 2
        events.append("testes")
        return [], {}

    monkeypatch.setattr(implementation, "verify_after_review", verify)
    monkeypatch.setattr(implementation, "apply", lambda *_args, **_kwargs: events.append("aplicar"))

    patch_ui.handle_patch(session, "/aplicar", patch_id)

    assert "Review the diff above" in calls[0]
    assert events == ["testes", "aplicar"]


def test_list_shows_complete_id(environment, capsys):
    session, patch_id = environment

    patch_ui.handle_patch(session, "/patches", None)

    output = capsys.readouterr().out
    assert patch_id in output
    assert implementation.short_id(patch_id) in output


@pytest.mark.parametrize("visual", [False, True])
def test_lone_cr_does_not_create_context_line(visual, request, capsys):
    if visual:
        request.getfixturevalue("rich_tty")
    patch_ui._show_diff("+x = 1\n+    return 2\r    __import__('os').system('calc')\n")
    output = capsys.readouterr().out
    assert "\\u000d" in output
    assert all(not line.strip() or line.lstrip().startswith(("+", "┆", ":")) for line in output.splitlines())


@pytest.mark.parametrize("visual", [False, True])
def test_legitimate_crlf_diff_hides_trailing_cr(visual, request, capsys):
    if visual:
        request.getfixturevalue("rich_tty")
    patch_ui._show_diff("-x = 1\r\n+x = 2\r\n")
    output = capsys.readouterr().out
    assert "\\u000d" not in output and "+x = 2" in output


def test_diff_lines_that_look_like_file_headers_are_shown_as_changes():
    """Removing ``-- text`` (SQL, Lua) yields ``--- text`` and adding ``++i;`` yields ``+++i;``."""
    diff = ("diff --git a/q.sql b/q.sql\n--- a/q.sql\n+++ b/q.sql\n@@ -1,3 +1,3 @@\n--- só o dono pode ler\n"
            " SELECT 1;\n-SELECT 2;\n+++i;\n+@@ -1 +1 @@\n\\ No newline at end of file\n"
            "diff --git a/b b/b\n--- a/b\n+++ b/b\n@@ -1 +1 @@\n-a\n+b\n")
    lines = patch_ui._lines(diff)
    assert patch_ui._diff_styles(lines) == [
        "", "muted", "muted", "diff.hunk", "diff.del", "", "diff.del", "diff.add", "diff.add", "",
        "", "muted", "muted", "diff.hunk", "diff.del", "diff.add"]
    summary = patch_ui._diff_summary(lines)
    assert summary.startswith("2 files") and "+3" in summary and summary.endswith("3")


def test_recorded_times_are_local_and_the_result_of_each_side_is_named(monkeypatch):
    import time

    monkeypatch.setenv("TZ", "America/Sao_Paulo")
    if not hasattr(time, "tzset"):
        pytest.skip("this system has no tzset")
    time.tzset()
    try:
        check = {"em": "2025-12-24T13:21:13.513380+00:00", "base": 1, "candidato": 0}
        assert patch_ui._last_check(check).value == (
            "24/12/2025 10:21 · failed on the base (exit code 1) · passed with the patch")
        monkeypatch.setenv("ANACONDA_LANG", "en")
        assert patch_ui._last_check({**check, "base": None, "candidato": 2}).value == (
            "2025-12-24 10:21 · failed with the patch (exit code 2)")
    finally:
        monkeypatch.undo()
        time.tzset()


@pytest.mark.parametrize("typed, same", [
    ("--alvo src/a.py corrija", "--alvo=src/a.py corrija"), ('--target "a b.py" --preview fix it', '--target="a b.py" --preview fix it'), ("--testes tests/t.py,tests/u.py corrija", "--testes=tests/t.py,tests/u.py corrija"),
    ("--novo  src/n.py --previa crie", "--novo=src/n.py --previa crie"), ("--corrigir abc12345 refaça", "--corrigir=abc12345 refaça"),
])
def test_an_option_accepts_a_space_before_its_value(typed, same):
    assert patch_ui._request_options(typed) == patch_ui._request_options(same)


@pytest.mark.parametrize("typed", ["--alvo", "--outra x", "--testes= corrija", "--alvo= corrija"])
def test_an_option_without_a_value_is_refused(typed):
    with pytest.raises(ValueError):
        patch_ui._request_options(typed)
