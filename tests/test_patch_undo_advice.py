"""Undo advice must match the current files, even in another console."""
from __future__ import annotations

import pytest

from anaconda_harness import apply_answer, i18n, implementation, terminal
from anaconda_harness.experiment_data import fixture_repository
from tests.test_implementation import CALC, FILES, git, validate

_NEW = "tests/test_soma_novo.py"
_LOCAL = b"# local draft\r\n"


@pytest.fixture
def applied(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    fixture_repository(repo, {**FILES, "widget.ts": "export function label() { return 1; }\n"}, "synthetic calculation")
    patch_id = validate(repo, profile)
    assert implementation.apply(profile, repo, patch_id)["estado"] == "APLICADO"
    (repo / "tests/notes.txt").write_bytes(_LOCAL)
    return repo, profile, patch_id


def _advice(repo, profile, lang, capsys):
    capsys.readouterr()
    with i18n.using(lang):
        terminal.Session(repo=repo, data_dir=profile).execute("undo" if lang == "en" else "desfaça")
    return " ".join(capsys.readouterr().out.split())


@pytest.mark.parametrize("lang", ["pt", "en"])
@pytest.mark.parametrize("path", ["calc.py", _NEW])
def test_undo_with_a_later_edit_never_recommends_whole_file_removal(applied, capsys, lang, path):
    repo, profile, patch_id = applied
    (repo / path).write_bytes((repo / path).read_bytes() + _LOCAL)
    before = {name: (repo / name).read_bytes() for name in ("calc.py", _NEW, "tests/notes.txt")}
    output = _advice(repo, profile, lang, capsys)
    assert "git --literal-pathspecs restore" not in output
    assert "manually remove" not in output and "apague os caminhos" not in output
    assert path in output and f"/patches {implementation.short_id(patch_id)}" in output
    assert ("conflict" if lang == "en" else "conflito") in output.lower()
    assert all((repo / name).read_bytes() == data for name, data in before.items())
    assert git(repo, "diff", "--cached", "--name-only") == ""


def test_undo_in_another_project_never_suggests_deleting_its_untracked_file(applied, tmp_path, capsys):
    _, profile, patch_id = applied
    repo = tmp_path / "other"
    fixture_repository(repo, {"calc.py": CALC}, "another project")
    (repo / _NEW).parent.mkdir()
    (repo / _NEW).write_bytes(_LOCAL)
    output = _advice(repo, profile, "en", capsys)
    assert "git --literal-pathspecs restore" not in output and "manually remove" not in output
    assert "commit" in output and implementation.short_id(patch_id) in output
    assert (repo / _NEW).read_bytes() == _LOCAL


@pytest.mark.parametrize("lang", ["pt", "en"])
def test_undo_of_an_unchanged_patch_is_still_manual_and_path_specific(applied, capsys, lang):
    repo, profile, patch_id = applied
    before = {name: (repo / name).read_bytes() for name in ("calc.py", _NEW, "tests/notes.txt")}
    output = _advice(repo, profile, lang, capsys)
    assert "git --literal-pathspecs restore -- calc.py" in output and _NEW in output
    assert implementation.short_id(patch_id) in output
    assert ("manually remove" if lang == "en" else "apague os caminhos") in output
    assert "tests/notes.txt" not in output
    assert all((repo / name).read_bytes() == data for name, data in before.items())


@pytest.mark.parametrize("command", ["undo the last patch", "desfaça o último patch"])
def test_explicit_patch_undo_does_not_write_an_unrelated_answer(applied, command, capsys):
    repo, profile, patch_id = applied
    answer = "```ts\nexport function label() { return 2; }\n```"
    session = terminal.Session(repo=repo, data_dir=profile, last_answer=answer)
    file = repo / "widget.ts"
    before = file.read_bytes()
    plan = apply_answer.plan(session, path="widget.ts")
    assert plan.files and not plan.refused
    apply_answer.write(session, repo, plan)
    after = file.read_bytes()
    assert after == before.replace(b"return 1", b"return 2")
    capsys.readouterr()
    session.execute(command)
    assert file.read_bytes() == after
    assert implementation.short_id(patch_id) in capsys.readouterr().out
    session.execute("undo")
    assert file.read_bytes() == before
