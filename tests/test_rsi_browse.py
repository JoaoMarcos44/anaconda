"""Browse verified runs and inspect dataset changes without changing either one."""
from hashlib import sha256
import json

import pytest

from anaconda_harness import i18n, rsi


def status(profile, *options):
    return rsi.main_cli(["status", "--ledger-dir", str(profile), *options])


def test_list_runs_pages_by_start_across_new_appends(tmp_path, monkeypatch, capsys):
    rsi.record(tmp_path, "inicio", {"extra": "private detail"})
    rsi.record(tmp_path, "ciclo", {"estado": "REJEITADO", "motivos": ["private detail"]})
    rsi.record(tmp_path, "inicio", {})
    rsi.record(tmp_path, "abortado", {"ciclos": 0, "erro": "KeyboardInterrupt", "tokens": 12})
    rsi.record(tmp_path, "inicio", {})
    digest = rsi.record(tmp_path, "fim", {"ciclos": 0, "parada": "prazo", "tokens": 0, "custo_usd": 0})
    path = rsi.journal_path(tmp_path)
    original = path.read_bytes()
    seen = []
    entry_hash = rsi._entry_hash

    def checked(entry):
        seen.append(entry["seq"])
        return entry_hash(entry)

    monkeypatch.setattr(rsi, "_entry_hash", checked)
    args = ["--runs", "--format", "json", "--limit", "2", "--checkpoint", "5:" + digest]
    assert status(tmp_path, *args) == 0
    output = capsys.readouterr().out
    assert "private detail" not in output and "recent" not in output
    page = json.loads(output)
    assert page["status"] == "verified" and page["total"] == 6 and page["total_runs"] == 3
    assert seen == list(range(6)) and path.read_bytes() == original
    assert [(row["start_seq"], row["state"], row["tokens"]) for row in page["runs"]] == [
        (4, "finished", 0), (2, "aborted", 12),
    ]
    assert page["next_before"] == 2
    rsi.record(tmp_path, "inicio", {})
    assert status(tmp_path, *args, "--before", str(page["next_before"])) == 0
    earlier = json.loads(capsys.readouterr().out)
    assert earlier["total_runs"] == 4 and earlier["next_before"] is None
    assert [(row["start_seq"], row["state"], row["tokens"]) for row in earlier["runs"]] == [
        (0, "incomplete", None),
    ]
    assert earlier["runs"][0]["rejected"] == 1


def test_runs_verify_the_suffix_and_checkpoint_before_releasing_a_page(tmp_path, capsys):
    rsi.record(tmp_path, "inicio", {})
    rsi.record(tmp_path, "inicio", {})
    args = ["--runs", "--before", "1", "--format", "json"]
    assert status(tmp_path, *args, "--checkpoint", "0:" + "f" * 64) == 1
    error = json.loads(capsys.readouterr().out)
    assert error["status"] == "checkpoint_mismatch" and "runs" not in error
    with rsi.journal_path(tmp_path).open("ab") as stream:
        stream.write(b"broken\n")
    assert status(tmp_path, *args) == 1
    error = json.loads(capsys.readouterr().out)
    assert error["status"] == "invalid" and "runs" not in error


def test_empty_index_and_invalid_paging_do_not_create_a_profile(tmp_path, capsys):
    profile = tmp_path / "absent"
    assert status(profile, "--execucoes", "--antes", "0", "--format", "json") == 0
    page = json.loads(capsys.readouterr().out)
    assert page["total_runs"] == 0 and page["next_before"] is None and page["runs"] == []
    assert status(profile, "--before", "1", "--format", "json") == 2
    assert json.loads(capsys.readouterr().out)["status"] == "invalid"
    for options in (["--run", "latest"], ["--before", "-1"], ["--before", "latest"], ["--before", "9" * 21]):
        with pytest.raises(SystemExit) as exc:
            status(profile, "--runs", *options)
        assert exc.value.code == 2
    assert not profile.exists()


@pytest.mark.parametrize("language", ["pt", "en"])
def test_run_listing_shows_known_totals_and_offers_the_previous_page(tmp_path, capsys, language):
    for _ in range(3):
        rsi.record(tmp_path, "inicio", {})
    rsi.record(tmp_path, "fim", {"ciclos": 0, "tokens": 19, "custo_usd": 0.02})
    with i18n.using(language):
        assert status(tmp_path, "--execucoes", "--limite", "2") == 0
    text = capsys.readouterr().out
    assert "--before 1" in text and "--run 2" in text and "--run 1" in text
    assert "19 tokens" in text
    assert ("consumo final desconhecido" if language == "pt" else "final usage unknown") in text
    assert ("concluída" if language == "pt" else "finished") in text


@pytest.mark.parametrize("command,flag", [("verify", "--changes"), ("verificar", "--mudancas")])
def test_verification_can_report_counts_without_exposing_files(tmp_path, command, flag, capsys):
    for name in ("same", "changed", "removed"):
        (tmp_path / ("private-" + name)).write_bytes(b"before")
    manifest = rsi.seal_dataset(tmp_path)
    original = manifest.read_bytes()
    digest = sha256(original).hexdigest()
    args = [command, "--dev-set", str(tmp_path), flag, "--format", "json"]
    assert rsi.main_cli(args) == 0
    assert json.loads(capsys.readouterr().out) == {
        "status": "verified", "files": 3, "added": 0, "removed": 0, "modified": 0,
        "unchanged": 3, "manifest_sha256": digest,
    }
    (tmp_path / "private-changed").write_bytes(b"after")
    (tmp_path / "private-removed").unlink()
    (tmp_path / "private-added").write_bytes(b"more")
    assert rsi.main_cli(args) == 1
    assert json.loads(capsys.readouterr().out) == {
        "status": "changed", "files": 3, "added": 1, "removed": 1, "modified": 1,
        "unchanged": 1, "manifest_sha256": digest,
    }
    assert manifest.read_bytes() == original
    for language in ("pt", "en"):
        with i18n.using(language):
            assert rsi.main_cli(args[:-2]) == 1
        text = capsys.readouterr().out
        assert digest in text and "private-" not in text
        assert ("Alterados" if language == "pt" else "Modified") in text


def test_changes_rejects_unreadable_manifest_without_offering_counts(tmp_path, capsys):
    (tmp_path / rsi.MANIFEST).write_bytes(b"not a manifest\n")
    assert rsi.main_cli(["verify", "--dev-set", str(tmp_path), "--changes", "--format", "json"]) == 1
    error = json.loads(capsys.readouterr().out)
    assert error["status"] == "invalid" and "added" not in error and "manifest_sha256" not in error
