"""Exercise history and checkpoint restoration through the real local CLI."""

import json
from pathlib import Path
import subprocess
import sys

from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.ledger import _store


def test_narrow_resume_reports_corrupt_active_analysis(tmp_path):
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    fixture_repository(repo, {"src/app.py": "value = 1\n"}, "fixture")
    entry = Path(__file__).resolve().parents[1] / "harness.py"

    def cli(*args, commands=None):
        return subprocess.run([sys.executable, "-B", str(entry), *map(str, args), "--ledger-dir", str(profile)],
                              cwd=tmp_path, input=commands, capture_output=True, text=True, encoding="utf-8", timeout=60)

    written = cli("--console", "--repo", repo,
                  commands="/escopo src\n/analisar\n/checkpoint\n/sair\n")
    assert written.returncode == 0 and "Checkpoint salvo" in written.stdout

    store = _store(profile)
    with store.connect() as conn, store.transaction(conn):
        audit_id, raw = conn.execute("SELECT audit_id, report_json FROM anaconda_audits").fetchone()
        report = json.loads(raw)
        report["model"] = "altered-fixture-model"
        conn.execute("UPDATE anaconda_audits SET report_json=? WHERE audit_id=?", (json.dumps(report), audit_id))

    history = cli("historico", "--repo", repo / "src")
    assert history.returncode != 0 and "integridade" in (history.stdout + history.stderr).lower()

    for command in ("/relatorio", "/achados", "/retomar"):
        resumed = cli("--console", "--repo", repo / "src",
                      commands=f"{command}\n/ler src/app.py\n/sair\n")
        assert resumed.returncode == 0
        assert "integridade" in (resumed.stdout + resumed.stderr).lower()
        assert "Sessão retomada" not in resumed.stdout
        assert "value = 1" in resumed.stdout
