"""Saved report exports preserve only the token counts actually reported."""
from contextlib import closing
import sqlite3

import pytest

from anaconda_harness import cli, inspection
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.ledger import _store, load, save
from anaconda_harness.terminal import Session


FIELDS = ("input_tokens", "output_tokens", "cached_input_tokens", "cache_creation_input_tokens",
          "cache_write_input_tokens", "reasoning_output_tokens")
LABELS = {"cached_input_tokens": "Tokens lidos do cache", "cache_creation_input_tokens": "Tokens de criação do cache",
          "cache_write_input_tokens": "Tokens gravados no cache", "reasoning_output_tokens": "Tokens de raciocínio de saída"}
MISSING = object()


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    repo = tmp_path_factory.mktemp("usage-report") / "repo"
    commit = fixture_repository(repo, {"planilha.py": "subtotal = 8\n"}, "Planilha sintética")
    return repo, commit


def ledger_rows(profile):
    path = _store(profile).path
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
        return tuple(conn.iterdump())


@pytest.mark.parametrize("usage, expected", [
    ({"input_tokens": 1000, "output_tokens": 120, "cached_input_tokens": 640,
      "cache_creation_input_tokens": 80, "cache_write_input_tokens": 32, "reasoning_output_tokens": 44},
     (1000, 120, 640, 80, 32, 44)),
    ({"input_tokens": 302, "output_tokens": 90, "cached_input_tokens": 125,
      "cache_write_input_tokens": 13, "reasoning_output_tokens": 17}, (302, 90, 125, None, 13, 17)),
    ({"input_tokens": 98, "output_tokens": 37, "cached_input_tokens": 56,
      "cache_creation_input_tokens": 22}, (98, 37, 56, 22, None, None)),
    ({key: 0 for key in FIELDS}, (0, 0, 0, 0, 0, 0)),
    ({"input_tokens": 11, "output_tokens": 3}, (11, 3, None, None, None, None)),
    (None, (None, None, None, None, None, None)),
    (MISSING, (None, None, None, None, None, None)),
    ({"input_tokens": True, "output_tokens": -2, "cached_input_tokens": False,
      "cache_creation_input_tokens": -3, "cache_write_input_tokens": 1.5, "reasoning_output_tokens": "12"},
     (None, None, None, None, None, None)),
    ({"reasoning_output_tokens": 5}, (None, None, None, None, None, 5)),
    ({"input_tokens": 2**63 + 5}, (2**63 + 5, None, None, None, None, None)),
], ids=["complete", "codex", "claude", "zero", "partial", "none", "legacy", "invalid", "reasoning-only", "large"])
def test_saved_report_markdown_and_tokens_match_provider_usage(project, tmp_path, capsys, usage, expected):
    repo, commit = project
    profile = tmp_path / "perfil"
    report = {"repository": str(repo), "commit": commit, "scope": ".", "provider": "fixture-provider",
              "model": "fixture-model", "started_at": "2026-01-01T00:00:00Z", "finished_at": "2026-01-01T00:01:00Z",
              "summary": "Revisão de planilha.", "limitations": [], "findings": []}
    if usage is not MISSING:
        report["provider_usage"] = usage
    saved = save(profile, report)
    audit_id = saved["audit_id"]
    before = ledger_rows(profile)
    expected_values = dict(zip(FIELDS, expected))
    expected_view = {key: expected_values[key] for key in ("input_tokens", "cached_input_tokens", "output_tokens")}
    expected_view.update({key: expected_values[key] for key in ("cache_creation_input_tokens", "cache_write_input_tokens",
                                                                 "reasoning_output_tokens") if expected_values[key] is not None})

    session = Session(repo=repo, data_dir=profile)
    session.execute("/tokens " + audit_id)
    token_output = capsys.readouterr().out
    view = inspection.inspect_report(profile, repo, audit_id, "tokens")
    assert view["provider_usage"] == expected_view
    assert view["available"] is any(value is not None for value in expected_view.values())
    for key, value in expected_view.items():
        assert f"{key.replace('_', ' ')}: {value if value is not None else 'indisponível'}" in token_output
    if expected_values["reasoning_output_tokens"] is None:
        assert "reasoning output tokens:" not in token_output

    assert cli.main(["--report", audit_id, "--format", "markdown", "--ledger-dir", str(profile)]) == 0
    markdown = capsys.readouterr().out
    def shown(key):
        return "não informado" if expected_values[key] is None else str(expected_values[key])
    assert f"- Tokens informados pelo provedor: entrada {shown('input_tokens')}, saída {shown('output_tokens')}" in markdown
    for key, label in LABELS.items():
        assert f"- {label}: {shown(key)}" in markdown.splitlines()
    assert "tokens totais" not in markdown.casefold() and "total de tokens" not in markdown.casefold()

    destination = tmp_path / "auditoria.md"
    session.execute(f"/exportar {audit_id} {destination}")
    capsys.readouterr()
    assert destination.read_text(encoding="utf-8").rstrip() == markdown.rstrip()
    assert load(profile, audit_id) == saved and ledger_rows(profile) == before
