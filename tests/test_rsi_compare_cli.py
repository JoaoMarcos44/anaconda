"""Compare only measurements with matching identities in one verified journal."""
import json
from unittest.mock import Mock

import pytest

from anaconda_harness import cli, i18n, rsi


BASE = {"completos": 1, "recall_essencial": 0.75, "precisao": 0.6, "bytes": 800, "falhas": 0, "casos": 2}
PATCH = "patch_" + "7" * 32


def add_run(profile, revision, metrics, **options):
    rsi.record(profile, "inicio", {})
    rsi.record(profile, "base", {
        "commit": revision * 40, "manifesto_sha256": "1" * 64, "avaliador_sha256": "2" * 64,
        "referencias_sha256": "3" * 64, "metricas": metrics, "suite": ["private suite"], **options,
    })
    rsi.record(profile, "ciclo", {
        "patch_id": PATCH, "estado": "VALIDADO", "motivos": ["private explanation"],
        "metricas_base": metrics, "metricas_candidato": {**metrics, "precisao": 0.95, "bytes": 640},
    })
    return rsi.record(profile, "fim", {"ciclos": 1, "parada": "max_ciclos"})


def compare(profile, *args):
    return cli.main(["rsi", "status", "--ledger-dir", str(profile), *args])


def test_compare_measurements_across_commits_checks_the_whole_chain_once(tmp_path, capsys, monkeypatch):
    saved = add_run(tmp_path, "a", BASE)
    tip = add_run(tmp_path, "b", {**BASE, "completos": 2, "recall_essencial": 1})
    opened = Mock(wraps=rsi.journal_stream)
    monkeypatch.setattr(rsi, "journal_stream", opened)
    assert compare(tmp_path, "--compare", "2", "4", "--format", "json", "--checkpoint", "3:" + saved) == 0
    opened.assert_called_once()
    out, err = capsys.readouterr()
    assert not err and "private" not in out
    data = json.loads(out)
    assert data["status"] == "verified" and data["total"] == 8 and data["last_sha256"] == tip
    assert data["checkpoint"]["sha256"] == saved and "recent" not in data
    measurement = data["comparison"]
    assert measurement["from"]["kind"] == "candidate" and measurement["from"]["patch_id"] == PATCH
    assert measurement["to"]["kind"] == "baseline" and measurement["to"]["start_seq"] == 4
    assert measurement["delta"] == {
        "completos": 1, "recall_essencial": 0.25, "precisao": -0.35, "bytes": 160, "falhas": 0,
    }


@pytest.mark.parametrize("language", ["pt", "en"])
def test_compare_shows_direction_and_original_decisions(tmp_path, capsys, language):
    add_run(tmp_path, "a", BASE)
    with i18n.using(language):
        assert compare(tmp_path, "--comparar", "2", "0") == 0
        output = capsys.readouterr().out
        assert "2 → 0" in output and "-35" in output and "+160 bytes" in output
        assert PATCH in output and "VALIDADO" in output and "private" not in output
        assert ("Variação entre as medições" if language == "pt" else "Change between measurements") in output
        assert compare(tmp_path, "--compare", "1", "0") == 0
        output = capsys.readouterr().out
        assert ("Métricas iguais" if language == "pt" else "Identical metrics") in output


@pytest.mark.parametrize("language", ["pt", "en"])
def test_comparison_omits_profile_directories_even_on_a_private_temp_volume(tmp_path, capsys, language):
    profile = tmp_path / "private" / "var" / "project-identifier"
    checkpoint = add_run(profile, "a", BASE)
    with i18n.using(language):
        assert compare(profile, "--compare", "2", "0") == 0
    output, err = capsys.readouterr()
    assert not err and PATCH in output and "VALIDADO" in output
    assert rsi.journal_path(profile).name in output and f"--checkpoint 3:{checkpoint}" in output
    assert "2 → 0" in output and "-35" in output and "+160 bytes" in output
    assert all(text not in output for text in (str(tmp_path), "private", "project-identifier", "suite", "explanation"))


@pytest.mark.parametrize("field,reason", [
    ("manifesto_sha256", "manifest_mismatch"), ("avaliador_sha256", "evaluator_mismatch"),
    ("referencias_sha256", "reference_mismatch"), ("commit", "missing_identity"),
])
def test_disagreement_is_actionable_and_does_not_return_a_delta(tmp_path, capsys, field, reason):
    add_run(tmp_path, "a", BASE)
    add_run(tmp_path, "b", BASE, **{field: "9" * 64 if field != "commit" else "private"})
    with i18n.using("pt"):
        assert compare(tmp_path, "--compare", "0", "4", "--format", "json") == 1
        output = capsys.readouterr().out
        data = json.loads(output)
        assert "private" not in output and "delta" not in output and "comparison" not in data
        assert data["status"] == "incomparable" and data["reason"] == reason and data["message"]
    with i18n.using("en"):
        assert compare(tmp_path, "--compare", "0", "4") == 1
        english = capsys.readouterr().out
        assert english.strip() and data["message"] not in english


def test_comparison_never_exposes_a_partial_journal(tmp_path, capsys):
    add_run(tmp_path, "a", BASE)
    args = ["--compare", "0", "2", "--format", "json"]
    assert compare(tmp_path, "--compare", "0", "3", "--format", "json") == 1
    assert json.loads(capsys.readouterr().out)["status"] == "not_found"
    assert compare(tmp_path, *args, "--checkpoint", "0:" + "0" * 64) == 1
    assert json.loads(capsys.readouterr().out)["status"] == "checkpoint_mismatch"
    with rsi.journal_path(tmp_path).open("ab") as stream:
        stream.write(b"truncated")
    assert compare(tmp_path, *args) == 1
    error = json.loads(capsys.readouterr().out)
    assert error["status"] == "invalid" and "comparison" not in error


@pytest.mark.parametrize("options", [["1"], ["0", "-1"], ["0", "1", "--runs"], ["0", "1", "--run", "0"]])
def test_rejects_invalid_comparison_arguments_before_accessing_a_profile(tmp_path, options):
    profile = tmp_path / "absent"
    with pytest.raises(SystemExit) as exc:
        rsi.main_cli(["status", "--ledger-dir", str(profile), "--compare", *options])
    assert exc.value.code == 2 and not profile.exists()
