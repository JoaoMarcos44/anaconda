"""Stored local AST quotes compare as physical lines without weakening other evidence."""
import json
import subprocess

import pytest

from anaconda_harness import cli
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.ledger import _store, load, save
from anaconda_harness.reporting import compare_evidence
from anaconda_harness.snapshot import Snapshot
from anaconda_harness.terminal import Session


PATH = "src/calculo.py"


@pytest.mark.parametrize("use_lens", [False, True])
def test_compare_uses_the_recorded_file_within_scope_and_ignores_review_lenses(tmp_path, capsys, use_lens):
    repo, profile = tmp_path / "repo", tmp_path / "perfil"
    fixture_repository(repo, {PATH: "assert saldo\n", "loja/outro.py": "assert total\n"}, "Loja")
    session = Session(repo=repo, data_dir=profile)
    session.execute("/escopo src" if not use_lens else f"/escopo {PATH}")
    session.execute(f"/analisar {PATH}")
    if use_lens:
        session.execute("/investigar CWE-89")
        assert session.lenses
    capsys.readouterr()
    selected = session.scope, session.audit_id, session.lenses
    session.execute("/comparar")
    output = capsys.readouterr().out
    assert "same_line" in output and PATH in output
    assert (session.scope, session.audit_id, session.lenses) == selected
    session.execute("/escopo loja")
    with pytest.raises(ValueError, match="escopo"):
        session.execute("/comparar " + selected[1])


def commit(repo, message):
    def git(*args):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)

    git("add", "--", ".")
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false",
        "-c", "core.hooksPath=", "commit", "--no-gpg-sign", "-qm", message)


def analyze(repo, profile, capsys):
    results = []
    code = cli.main(["--repo", str(repo), "--scope", PATH, "--authorized", "--analyze", "--rule", "ANA104",
                     "--ledger-dir", str(profile)], on_json=results.append)
    captured = capsys.readouterr()
    assert code == 0, captured.err
    report, = results
    assert report["method"] == "static_ast" and report["provider"] == "local"
    assert report["resource_usage"]["provider_calls"] == 0
    return report


def compare(repo, profile, audit_id, capsys):
    results = []
    code = cli.main(["--repo", str(repo), "--scope", PATH, "--authorized", "--compare", audit_id,
                     "--ledger-dir", str(profile)], on_json=results.append)
    captured = capsys.readouterr()
    assert code == 0, captured.err
    return results[0]["findings"][0]


@pytest.mark.parametrize("line,eol", [
    ("texto='semana\fmensal'; assert saldo", "\n"),
    ("assert saldo # calendário\fmensal a", "\r\n"),
    ("texto='semana\x85mensal'; assert saldo", "\r"),
    ("texto='semana\u2028mensal'; assert saldo", "\n"),
    ("assert saldo # calendário\u2029mensal a", "\r\n"),
    ("assert saldo # calendário mensal a", "\n"),
    ("assert saldo # calendário\f", "\n"),
])
def test_saved_ast_quote_compares_same_moved_and_changed(tmp_path, capsys, line, eol):
    repo, profile = tmp_path / "repo", tmp_path / "perfil"
    original_commit = fixture_repository(repo, {PATH: line + eol}, "Cálculo sintético")
    report = analyze(repo, profile, capsys)
    audit_id = report["audit_id"]
    assert report["commit"] == original_commit and report["findings"][0]["quote"] == line
    assert load(profile, audit_id) == report

    result = compare(repo, profile, audit_id, capsys)
    assert (result["status"], result["matching_lines"], result["matching_occurrences"]) == ("same_line", [1], 1)
    (repo / PATH).write_bytes((eol + line + eol).encode("utf-8"))
    commit(repo, "Mover linha")
    result = compare(repo, profile, audit_id, capsys)
    assert (result["status"], result["matching_lines"], result["matching_occurrences"]) == ("moved_line", [2], 1)
    (repo / PATH).write_bytes((eol + line.replace("assert saldo", "assert total") + eol).encode("utf-8"))
    commit(repo, "Alterar cálculo")
    result = compare(repo, profile, audit_id, capsys)
    assert (result["status"], result["matching_lines"], result["matching_occurrences"]) == ("evidence_changed", [], 0)
    assert load(profile, audit_id) == report


def test_local_quote_with_overlapping_occurrences_remains_ambiguous(tmp_path, capsys):
    repo, profile = tmp_path / "repo", tmp_path / "perfil"
    line = "assert saldo # calendário\fmensal a"
    fixture_repository(repo, {PATH: line + "\r"}, "Cálculo sintético")
    report = analyze(repo, profile, capsys)
    assert line[0] == line[-1] == "a" and report["findings"][0]["quote"] == line
    (repo / PATH).write_bytes((line + line[1:] + "\r").encode("utf-8"))
    commit(repo, "Sobrepor citações")
    result = compare(repo, profile, report["audit_id"], capsys)
    assert (result["status"], result["matching_lines"], result["matching_occurrences"]) == ("ambiguous", [1], 2)
    assert load(profile, report["audit_id"]) == report


def test_local_quote_output_remains_escaped_in_console_and_json(tmp_path, capsys):
    repo, profile = tmp_path / "repo", tmp_path / "perfil"
    fixture_repository(repo, {PATH: "texto='semana\u2028mensal'; assert saldo\n"}, "Cálculo sintético")
    report = analyze(repo, profile, capsys)
    audit_id = report["audit_id"]
    args = ["--repo", str(repo), "--scope", PATH, "--authorized", "--compare", audit_id, "--ledger-dir", str(profile)]
    assert cli.main(args) == 0
    output = capsys.readouterr().out
    assert "\u2028" not in output and r"\u2028" in output
    assert json.loads(output)["findings"][0]["quote"] == report["findings"][0]["quote"]
    Session(repo=repo, scope=PATH, data_dir=profile).execute("/comparar " + audit_id)
    output = capsys.readouterr().out
    assert "\u2028" not in output and r"\u2028" in output and "same_line" in output


def sample_report(repo, quote="assert 1"):
    return {"repository": str(repo), "commit": "a" * 40, "scope": "src", "provider": "local", "method": "static_ast",
            "findings": [{"path": "src/calculo.py", "line": 1, "quote": quote}]}


@pytest.mark.parametrize("provider,method", [("codex-exec", "static_ast"), ("local", "external"), (None, None)])
@pytest.mark.parametrize("separator", ["\f", "\x85", "\u2028", "\u2029"])
def test_external_or_legacy_non_ast_quote_rules_remain_unchanged(tmp_path, provider, method, separator):
    quote = "antes" + separator + "depois"
    report = sample_report(tmp_path, quote)
    report.update(provider=provider, method=method)
    snap = Snapshot(tmp_path, "b" * 40, "src", {"src/calculo.py": quote + "\n"}, {})
    with pytest.raises(ValueError, match="invalid finding evidence"):
        compare_evidence(report, snap)


@pytest.mark.parametrize("separator", ["\f", "\x85", "\u2028", "\u2029"])
def test_local_report_does_not_relax_additional_reference_rules(tmp_path, separator):
    report = sample_report(tmp_path)
    report["findings"][0]["references"] = [{"role": "context", "path": "src/contexto.py", "line": 1,
                                           "quote": "antes" + separator + "depois"}]
    snap = Snapshot(tmp_path, "b" * 40, "src", {"src/calculo.py": "assert 1\n"}, {})
    with pytest.raises(ValueError, match="invalid finding evidence"):
        compare_evidence(report, snap)


@pytest.mark.parametrize("separator", ["\0", "\r", "\n"])
def test_local_primary_quote_still_rejects_nul_and_physical_newlines(tmp_path, separator):
    report = sample_report(tmp_path, "antes" + separator + "depois")
    snap = Snapshot(tmp_path, "b" * 40, "src", {"src/calculo.py": "assert 1\n"}, {})
    with pytest.raises(ValueError, match="invalid finding evidence"):
        compare_evidence(report, snap)


def test_local_quote_does_not_expand_scope_or_change_external_validation(tmp_path):
    quote = "antes\u2028depois"
    report = sample_report(tmp_path, quote)
    report["findings"][0]["path"] = "fora/calculo.py"
    snap = Snapshot(tmp_path, "b" * 40, "src", {"fora/calculo.py": quote}, {})
    assert compare_evidence(report, snap)["findings"][0]["status"] == "out_of_coverage"
    answer = {"summary": "Análise.", "limitations": [], "findings": [{
        "path": "fora/calculo.py", "line": 1, "quote": quote, "observation": "Observação.", "recommendation": "Confira."}]}
    with pytest.raises(ValueError, match="citação"):
        cli.verify(answer, {"fora/calculo.py": quote})
    with pytest.raises(ValueError, match="repository"):
        compare_evidence(report, Snapshot(tmp_path / "outro", "b" * 40, "src", {}, {}))


def remove_seal(profile, audit_id):
    store = _store(profile)
    with store.connect() as conn, store.transaction(conn):
        metadata = json.loads(conn.execute("SELECT report_json FROM anaconda_audits WHERE audit_id=?", (audit_id,)).fetchone()[0])
        metadata.pop("evidence_seal")
        conn.execute("UPDATE anaconda_audits SET report_json=? WHERE audit_id=?", (json.dumps(metadata), audit_id))
        conn.execute("DELETE FROM anaconda_audit_seals WHERE audit_id=?", (audit_id,))


def test_unsealed_local_ast_report_is_still_rejected(tmp_path, capsys):
    repo, profile = tmp_path / "repo", tmp_path / "perfil"
    fixture_repository(repo, {PATH: "assert saldo # calendário\fmensal\n"}, "Cálculo sintético")
    audit_id = analyze(repo, profile, capsys)["audit_id"]
    remove_seal(profile, audit_id)
    with pytest.raises(ValueError, match="Selo de integridade ausente"):
        load(profile, audit_id)
    args = ["--repo", str(repo), "--scope", PATH, "--authorized", "--compare", audit_id, "--ledger-dir", str(profile)]
    assert cli.main(args) == 1
    assert "Selo de integridade ausente" in capsys.readouterr().err


def test_saved_trivial_assertion_still_compares_after_rule_change(tmp_path, capsys):
    repo, profile = tmp_path / "repo", tmp_path / "perfil"
    quote = "assert 1 # calendário\u2028mensal"
    sha = fixture_repository(repo, {PATH: quote + "\n"}, "Asserção histórica")
    historical = sample_report(repo, quote)
    historical.update(commit=sha, scope=PATH, model="anaconda-ast/1")
    historical["findings"][0].update(rule_id="ANA104", column=1, observation="Asserção removível.",
                                     recommendation="Confira a condição.")
    saved = save(profile, historical)
    audit_id = saved["audit_id"]

    assert analyze(repo, profile, capsys)["findings"] == []
    assert compare(repo, profile, audit_id, capsys)["status"] == "same_line"
    (repo / PATH).write_bytes(("\n" + quote + "\n").encode("utf-8"))
    commit(repo, "Mover asserção histórica")
    result = compare(repo, profile, audit_id, capsys)
    assert (result["status"], result["matching_lines"]) == ("moved_line", [2])
    assert load(profile, audit_id) == saved


def test_legacy_external_report_still_compares_without_mutation(tmp_path, capsys):
    repo, profile = tmp_path / "repo", tmp_path / "perfil"
    sha = fixture_repository(repo, {PATH: "assert 1\n"}, "Cálculo sintético")
    old = {"repository": str(repo), "commit": sha, "scope": PATH, "model": "fixture-model", "findings": [{
        "path": PATH, "line": 1, "quote": "assert 1", "observation": "Observação.", "recommendation": "Confira."}]}
    stored = save(profile, old)
    audit_id = stored["audit_id"]
    remove_seal(profile, audit_id)
    legacy = load(profile, audit_id)
    assert "evidence_seal" not in legacy
    assert compare(repo, profile, audit_id, capsys)["status"] == "same_line"
    assert load(profile, audit_id) == legacy
