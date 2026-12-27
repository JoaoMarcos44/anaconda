"""Walk through the offline A/B dataset workflow with no operator profile."""
import json
from unittest.mock import Mock

import pytest

from anaconda_harness import cli, commands, i18n, profile_cli, rsi
from tests.test_ab_context import ab
from tests.test_rsi_focus import planning


@pytest.fixture
def offline(planning, monkeypatch):
    repo, profile, prepare, plan = planning
    dataset = repo.parent / "São João #1"
    monkeypatch.setattr(profile_cli, "unlocked", Mock(side_effect=AssertionError("unexpected profile access")))
    monkeypatch.setattr(rsi, "evaluate_with_ab", Mock(side_effect=AssertionError("unexpected evaluation")))
    return repo, profile, dataset


@pytest.mark.parametrize("create,check", [("init", "check-cases"), ("exemplo", "validar-casos")])
def test_example_can_be_edited_checked_then_sealed(offline, capsys, create, check):
    repo, profile, dataset = offline
    args = ["--dev-set", str(dataset), "--repo", str(repo), "--format", "json"]
    assert cli.main(["rsi", create, *args]) == 0
    assert json.loads(capsys.readouterr().out) == {"status": "created", "sealed": False}
    assert not (dataset / rsi.MANIFEST).exists()
    case, = ab.load_cases(dataset)
    assert len(case.files) == 2 and case.essential
    original = {p: p.read_bytes() for p in dataset.rglob("*") if p.is_file()}
    assert cli.main(["rsi", check, *args]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data == {
        "status": "valid", "cases": 1, "files": 2, "languages": 1,
        "essential_lines": len(case.essential), "relevant_lines": len(case.essential | case.relevant),
    }
    assert cli.main(["rsi", create, *args]) == 1
    assert json.loads(capsys.readouterr().out)["status"] == "invalid"
    assert {p: p.read_bytes() for p in dataset.rglob("*") if p.is_file()} == original
    assert cli.main(["rsi", "seal", *args]) == 0
    assert json.loads(capsys.readouterr().out)["manifest_sha256"] == rsi.verify_seal(dataset)
    assert cli.main(["rsi", check, *args]) == 0
    assert json.loads(capsys.readouterr().out) == data
    assert not profile.exists()
    rsi.implementation.send.assert_not_called()
    rsi.evaluate_with_ab.assert_not_called()


def test_example_never_writes_inside_the_checkout(offline, capsys):
    repo, _, _ = offline
    folder = repo / "demo"
    assert rsi.main_cli(["init", "--repo", str(repo), "--dev-set", str(folder), "--format", "json"]) == 1
    assert json.loads(capsys.readouterr().out)["status"] == "invalid" and not folder.exists()
    with pytest.raises(SystemExit) as exc:
        rsi.main_cli(["init", "--dev-set", str(folder)])
    assert exc.value.code == 2 and not folder.exists()


@pytest.mark.parametrize("language", ["pt", "en"])
def test_localized_case_diagnostics_identify_only_the_metadata_line(offline, capsys, language):
    repo, _, folder = offline
    with i18n.using(language):
        assert rsi.main_cli(["init", "--repo", str(repo), "--dev-set", str(folder)]) == 0
        hint = capsys.readouterr().out
        assert "check-cases" in hint or "validar-casos" in hint
        args = ["check-cases", "--dev-set", str(folder)]
        assert rsi.main_cli(args) == 0
        text = capsys.readouterr().out
        assert ("Linhas essenciais" if language == "pt" else "Essential lines") in text
        with (folder / "casos.jsonl").open("a", encoding="utf-8") as out:
            out.write("\nprivate raw input\n")
        assert rsi.main_cli(args) == 1
        out, err = capsys.readouterr()
        assert "casos.jsonl" in err and "3" in err and "private" not in err and not out
        assert rsi.main_cli([*args, "--format", "json"]) == 1
        out, err = capsys.readouterr()
        assert "private" not in out and folder.name not in out and not err
        data = json.loads(out)
        assert data["status"] == "invalid" and data["reason"] and data["message"]
        assert data["source"] == "casos.jsonl" and data["line"] == 3


@pytest.mark.parametrize("mode", ["--preview", "--authorized"])
def test_opt_in_case_preflight_stops_before_profile_confirmation_or_preparation(offline, capsys, mode):
    repo, profile, folder = offline
    folder.mkdir()
    (folder / "README.md").write_bytes(b"not a case")
    rsi.seal_dataset(folder)
    args = ["cycle", "--repo", str(repo), "--scope", ".", "--dev-set", str(folder), mode,
            "--check-cases", "--ledger-dir", str(profile)]
    if mode == "--preview":
        args.extend(["--format", "json"])
    assert rsi.main_cli(args) == 1
    out, err = capsys.readouterr()
    if mode == "--preview":
        assert json.loads(out)["status"] == "invalid" and not err
    else:
        assert ".jsonl" in err
    assert not profile.exists()
    rsi.implementation.prepare.assert_not_called()
    rsi.execute_cycle.assert_not_called()


def test_case_preflight_pins_the_checked_set_before_profile_access(planning, monkeypatch, capsys):
    from contextlib import contextmanager

    repo, profile, prepare, _ = planning
    folder = repo.parent / "demo"
    assert rsi.main_cli(["exemplo", "--repo", str(repo), "--dev-set", str(folder)]) == 0
    rsi.seal_dataset(folder)
    capsys.readouterr()
    args = ["ciclo", "--repo", str(repo), "--scope", ".", "--dev-set", str(folder),
            "--previa", "--validar-casos", "--ledger-dir", str(profile), "--format", "json"]
    assert rsi.main_cli(args) == 0
    assert json.loads(capsys.readouterr().out)["manifest_sha256"] == rsi.verify_seal(folder)
    prepare.reset_mock()

    @contextmanager
    def change_while_unlocking(_profile):
        (folder / "casos.jsonl").write_bytes(b"changed")
        rsi.seal_dataset(folder)
        yield

    monkeypatch.setattr(profile_cli, "unlocked", change_while_unlocking)
    assert rsi.main_cli(args) == 1
    assert json.loads(capsys.readouterr().out)["status"] == "invalid"
    prepare.assert_not_called()


def test_case_preflight_requires_a_directory(offline, capsys):
    repo, _, _ = offline
    assert rsi.main_cli(["cycle", "--repo", str(repo), "--scope", ".", "--preview",
                         "--check-cases", "--format", "json"]) == 2
    assert "--dev-set" in json.loads(capsys.readouterr().out)["message"]


@pytest.mark.parametrize("action", ["init", "exemplo", "check-cases", "validar-casos"])
def test_new_dataset_actions_are_routed_to_the_shell(action):
    assert commands.rsi_shell_action("/rsi", action + " --dev-set ../demo") == action
    assert commands.rsi_shell_action("/anaconda", "rsi " + action + " --dev-set ../demo") == action
