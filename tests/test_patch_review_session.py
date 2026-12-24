"""Exercise reviewed patches in a disposable Git checkout with real pytest runs."""
import hashlib
import json
import os
import subprocess
import sys

import pytest

from anaconda_harness import implementation, ledger, sandbox_git
from anaconda_harness.experiment_data import fixture_repository


def _local_patch(repo, profile, module):
    path = module + ".py"
    request = f"Corrija a soma em {path}."
    preparation = implementation.prepare(repo, path, profile, request, [f"tests/test_{module}.py"])
    patch = (f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
             "@@ -1,2 +1,2 @@\n def soma(a, b):\n-    return a - b\n+    return a + b\n")
    header = {"justificativa": request, "arquivos_tocados": [path], "testes_novos": [], "riscos": []}
    reasons, diff, _, checks = implementation._evaluate(
        preparation, json.dumps(header) + "\n<<<PATCH\n" + patch + "PATCH>>>")
    assert not reasons and diff == patch
    with ledger.patch_attempt(profile, commit_base=preparation.commit,
                              request_sha256=hashlib.sha256(request.encode()).hexdigest()) as patch_id:
        ledger.transition_patch(profile, patch_id, "VALIDADO", files=[path], outcomes={"diff": diff, **checks},
                                diff_sha256=hashlib.sha256(diff.encode()).hexdigest())
    return patch_id


# The console runs in another process, where the rule in conftest.py does not apply.
@pytest.mark.skipif(sys.platform == "linux" and not os.path.lexists(sandbox_git._BWRAP),
                    reason="Install the bubblewrap package to run this test.")
def test_initial_review_does_not_replace_confirmation_for_the_next_patch(tmp_path):
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    sources = {}
    for module in ("frete", "total"):
        sources[f"{module}.py"] = "def soma(a, b):\n    return a - b\n"
        sources[f"tests/test_{module}.py"] = (
            f"from {module} import soma\n\n\ndef test_soma():\n    assert soma(2, 3) == 5\n")
    fixture_repository(repo, sources, "loja")
    first, second = (_local_patch(repo, profile, module) for module in ("frete", "total"))
    result = subprocess.run(
        [sys.executable, "-B", "-m", "anaconda_harness", "--console", "--repo", str(repo),
         "--ledger-dir", str(profile), "aplicar", first, "--yes-i-reviewed", first],
        cwd=repo, input=f"/aplicar {second}\n/sair\n", text=True, encoding="utf-8",
        capture_output=True, timeout=90, check=True,
    )
    applied = ledger.patch_record(profile, first)
    assert applied["estado"] == "APLICADO" and applied["desfechos"]["testes"]["codigo"] == 0
    assert "return a + b" in (repo / "frete.py").read_text(encoding="utf-8")
    assert ledger.patch_record(profile, second)["estado"] == "VALIDADO"
    assert (repo / "total.py").read_text(encoding="utf-8") == sources["total.py"]
    assert "Applying requires confirmation in an interactive terminal" in result.stdout
