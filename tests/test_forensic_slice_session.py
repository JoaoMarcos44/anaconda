"""Passive source slices keep their authorized Git and session boundaries."""

from unittest.mock import Mock

import pytest

from anaconda_harness import cli, codex, envelope, terminal
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.policy import set_policy


KOTLIN = "src/Sample.kt"
MARKER = "text_window_without_dependency_analysis"


def _lines(prefix):
    return [f"{prefix} fixture_row_{number:02d}" for number in range(1, 18)]


@pytest.fixture(autouse=True)
def no_real_provider(monkeypatch):
    monkeypatch.setattr(codex, "complete", Mock(side_effect=AssertionError("provider must be mocked")))


@pytest.fixture
def project(tmp_path):
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    sources = {
        "src/sample.rs": _lines("//"),
        KOTLIN: _lines("//"),
        "src/sample.rb": _lines("#"),
        "src/sample.go": _lines("//"),
        "src/sample.ts": _lines("//"),
    }
    files = {path: "\n".join(lines) + "\n" for path, lines in sources.items()}
    # The suspicious assignment is deliberately outside the selected window.
    files["src/private.kt"] = (
        'val password = "' + "Q6pN8rA2vD4z" + '"\n' + "\n".join(_lines("//")[1:]) + "\n"
    )
    files["src/binary.kt"] = "// synthetic binary\n\x00inert\n"
    files["src/settings.json"] = '{"name": "fixture"}\n'
    files["outside/other.kt"] = "// outside_authorized_marker\n"
    commit = fixture_repository(repo, files, "Passive source fixtures")
    (repo / KOTLIN).write_text(files[KOTLIN].replace("fixture_row_09", "WORKTREE_ONLY"), encoding="utf-8")
    return repo, profile, commit, sources


def _preview(repo, profile, path, line, *, authorized=True, extra=()):
    payload = []
    args = ["--repo", str(repo), "--scope", path, "--ledger-dir", str(profile), "--slice", str(line)]
    if authorized:
        args.append("--authorized")
    code = cli.main([*args, *extra], on_json=payload.append)
    return code, payload


@pytest.mark.parametrize(
    ("path", "line", "first", "last"),
    [
        ("src/sample.rs", 1, 1, 5),
        ("src/sample.rs", 9, 5, 13),
        (KOTLIN, 17, 13, 17),
        ("src/sample.rb", 9, 5, 13),
        ("src/sample.go", 2, 1, 6),
        ("src/sample.ts", 16, 12, 17),
    ],
)
def test_cli_returns_bounded_committed_text_window(project, path, line, first, last):
    repo, profile, commit, sources = project
    code, payload = _preview(repo, profile, path, line)

    assert code == 0
    part, = payload
    assert (part["path"], part["commit"], part["criterion"]) == (path, commit, line)
    assert part["lines"] == [{"line": n, "text": sources[path][n - 1]} for n in range(first, last + 1)]
    assert MARKER in part["graph"]["approximations"]


def test_kotlin_session_restores_and_sends_only_approved_head_lines(project, monkeypatch):
    repo, profile, commit, sources = project
    transport = Mock(return_value=("Resposta sintética.", None))
    monkeypatch.setattr(codex, "complete", transport)

    session = terminal.Session(repo=repo, data_dir=profile)
    session.execute(f"/fatiar {KOTLIN}:9")
    assert (session.scope, session.slice_line, session.use_sources) == (KOTLIN, 9, True)
    session.execute("/checkpoint")

    restored = terminal.Session(repo=repo, data_dir=profile)
    restored.execute("/retomar")
    assert (restored.scope, restored.slice_line, restored.use_sources) == (KOTLIN, 9, True)
    confirmations = []
    monkeypatch.setattr(restored, "confirm_sources", lambda context: confirmations.append(context) or False)
    with pytest.raises(ValueError, match="(?i)cancelado"):
        restored.execute("/perguntar Explique esta linha.")
    transport.assert_not_called()

    monkeypatch.setattr(restored, "confirm_sources", lambda context: confirmations.append(context) or True)
    restored.execute("/perguntar Explique esta linha.")
    assert len(confirmations) == 2
    for confirmed in confirmations:
        assert confirmed.paths == (KOTLIN,)
        assert confirmed.lines == tuple(range(5, 14))
        assert confirmed.revision.commit == commit

    transport.assert_called_once()
    prompt = transport.call_args.args[0]
    blocks = envelope.blocks(prompt, (KOTLIN,))
    assert set(blocks) == {KOTLIN}
    assert blocks[KOTLIN].rows == {n: sources[KOTLIN][n - 1] for n in range(5, 14)}
    assert "WORKTREE_ONLY" not in prompt
    assert "fixture_row_04" not in prompt and "fixture_row_14" not in prompt
    assert "outside_authorized_marker" not in prompt


def test_cli_requires_authorization_and_refuses_directory_and_policy_escape(project, capsys):
    repo, profile, _, _ = project
    code, payload = _preview(repo, profile, KOTLIN, 9, authorized=False)
    assert code == 1 and payload == []
    assert "--authorized" in capsys.readouterr().err
    code, payload = _preview(repo / "src", profile, "outside/other.kt", 1)
    assert code == 1 and payload == []
    assert "ultrapassa" in capsys.readouterr().err

    set_policy(profile, repo, ["src"], [KOTLIN], False)
    code, payload = _preview(repo, profile, KOTLIN, 9)
    assert code == 1 and payload == []
    assert "política" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("path", "line", "extra"),
    [
        ("src/settings.json", 1, ("--include-config",)),
        ("src/binary.kt", 1, ()),
        ("src/private.kt", 9, ()),
        (KOTLIN, 0, ()),
        (KOTLIN, 18, ()),
    ],
)
def test_cli_refuses_ineligible_files_and_nonexistent_lines(project, capsys, path, line, extra):
    repo, profile, _, _ = project
    code, payload = _preview(repo, profile, path, line, extra=extra)
    assert code == 1 and payload == []
    output = capsys.readouterr()
    assert "Q6pN8rA2vD4z" not in output.out + output.err
    if path == "src/private.kt":
        assert "privacidade" in output.err


@pytest.mark.parametrize(
    "bad_reference",
    ["src/private.kt:9", "src/binary.kt:1", "src/settings.json:1", "src/sample.rb:18", "outside/other.kt:1"],
)
def test_rejected_session_slice_keeps_previous_selection(project, bad_reference):
    repo, profile, _, _ = project
    session = terminal.Session(repo=repo / "src", scope="src", data_dir=profile)
    session.execute(f"/fatiar {KOTLIN}:9")
    previous = (session.scope, session.slice_line, session.use_sources)

    with pytest.raises(ValueError):
        session.execute(f"/fatiar {bad_reference}")
    assert (session.scope, session.slice_line, session.use_sources) == previous


def test_policy_rejected_session_slice_keeps_previous_selection(project):
    repo, profile, _, _ = project
    session = terminal.Session(repo=repo, data_dir=profile)
    session.execute(f"/fatiar {KOTLIN}:9")
    previous = (session.scope, session.slice_line, session.use_sources)
    set_policy(profile, repo, ["src"], ["src/sample.rs"], False)

    with pytest.raises(ValueError, match="política"):
        session.execute("/fatiar src/sample.rs:9")
    assert (session.scope, session.slice_line, session.use_sources) == previous
