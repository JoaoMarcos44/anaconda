"""Check implementation, application and dismissal using synthetic patches."""
from __future__ import annotations

from contextlib import closing, redirect_stderr, redirect_stdout
import io
import json
import os
import sqlite3
import stat
import subprocess
from unittest.mock import patch
from types import SimpleNamespace

import pytest

from anaconda_harness import cli, implementation, kept_files, ledger
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.kept_files import Kept
from anaconda_harness.provenance import Reply
from anaconda_harness.snapshot import _environment, _git_executable


CALC = "def soma(a, b):\n    return a - b\n"
FILES = {
    "calc.py": CALC,
    "tests/test_base.py": "from calc import soma\n\n\ndef test_existe():\n    assert callable(soma)\n",
    "benchmarks/avaliador.py": "LIMIAR = 1\n",
}
DIFF_CALC = ("diff --git a/calc.py b/calc.py\n--- a/calc.py\n+++ b/calc.py\n"
             "@@ -1,2 +1,2 @@\n def soma(a, b):\n-    return a - b\n+    return a {op} b\n")
DIFF_TEST = ("diff --git a/tests/test_soma_novo.py b/tests/test_soma_novo.py\nnew file mode 100644\n"
              "--- /dev/null\n+++ b/tests/test_soma_novo.py\n@@ -0,0 +1,5 @@\n+from calc import soma\n+\n+\n"
              "+def test_soma():\n+    assert soma(2, 3) == 5\n")
DIFF_PROTECTED = ("diff --git a/benchmarks/avaliador.py b/benchmarks/avaliador.py\n--- a/benchmarks/avaliador.py\n"
                  "+++ b/benchmarks/avaliador.py\n@@ -1 +1 @@\n-LIMIAR = 1\n+LIMIAR = 0\n")


def response(diff: str) -> str:
    header = {"justificativa": "Corrige a soma.", "arquivos_tocados": ["calc.py"],
                 "testes_novos": ["tests/test_soma_novo.py"], "riscos": []}
    return json.dumps(header) + "\n<<<PATCH\n" + diff.rstrip("\n") + "\nPATCH>>>"


GOOD = response(DIFF_CALC.format(op="+") + DIFF_TEST)


@pytest.fixture
def environment(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    repo = tmp_path / "repo"
    fixture_repository(repo, FILES, "base")
    return repo, tmp_path / "perfil"


def git(repo, *args) -> str:
    return subprocess.check_output([_git_executable(), "-C", str(repo), *args], env=_environment(), text=True)


def run_fixture(args, entries=(), *, text=GOOD, interactive=True):
    sends, output, error = [], io.StringIO(), io.StringIO()
    queued = iter(entries)

    def entry(_prompt):
        try:
            return next(queued)
        except StopIteration:
            raise EOFError from None

    def transport(prompt, model, blue, *, schema=None, execution=None):
        sends.append((prompt, model, schema))
        return text, {"input_tokens": 10, "output_tokens": 5}

    with patch("builtins.input", side_effect=entry), \
         patch("anaconda_harness.codex.complete", side_effect=transport), \
         patch("anaconda_harness.patch_ui._interactive", return_value=interactive), \
         redirect_stdout(output), redirect_stderr(error):
        code = cli.main(list(args))
    return code, output.getvalue(), error.getvalue(), sends


def base(repo, profile, *extra):
    return ["--repo", str(repo), "--scope", ".", "--ledger-dir", str(profile), *extra]


def console(repo, profile, entries, **kwargs):
    return run_fixture(base(repo, profile, "--console"), entries, **kwargs)


def unique_patch(profile) -> dict:
    records = ledger.patches(profile)
    assert len(records) == 1
    return records[0]


def test_implement_confirms_sends_and_validates_without_execution_or_tree_changes(environment, monkeypatch):
    repo, profile = environment
    monkeypatch.setattr(implementation, "execute",
                        lambda *a, **k: pytest.fail("/implementar não pode executar código do candidato"))
    code, out, err, sends = console(repo, profile, ["/implementar corrigir a soma", "sim", "/sair"])
    assert code == 0, err
    assert len(sends) == 1 and "corrigir a soma" in sends[0][0] and "TARGET: calc.py" in sends[0][0]
    assert "bytes" in out and "tokens" in out and "calc.py" in out
    record = unique_patch(profile)
    assert record["estado"] == "VALIDADO"
    assert record["desfechos"]["testes_solicitados"] == []
    assert "testes" not in record["desfechos"]
    assert "+    return a + b" in out and "VALIDATED" in out
    assert "Nothing was applied or executed" in out
    assert (repo / "calc.py").read_text("utf-8") == CALC
    assert not (repo / "tests" / "test_soma_novo.py").exists()
    assert git(repo, "worktree", "list").count("\n") == 1


def test_declined_implementation_neither_sends_nor_records(environment):
    repo, profile = environment
    code, out, err, sends = console(repo, profile, ["/implementar corrigir a soma", "não", "/sair"])
    assert sends == []
    assert "Nothing was sent" in out
    assert ledger.patches(profile) == []


def test_send_policy_blocks_implementation(environment):
    repo, profile = environment
    code, _, err, _ = run_fixture(["--repo", str(repo), "--ledger-dir", str(profile), "--authorized", "--set-policy",
                               "--allow-path", ".", "--send-mode", "deny"])
    assert code == 0, err
    _, out, _, sends = console(repo, profile, ["/implementar corrigir a soma", "sim", "/sair"])
    assert sends == [] and "bloqueia o envio" in out


def test_protected_file_patch_rejected_end_to_end(environment):
    repo, profile = environment
    _, out, _, sends = console(repo, profile, ["/implementar baixar o limiar", "sim", "/sair"],
                                text=response(DIFF_PROTECTED + DIFF_TEST))
    assert len(sends) == 1
    record = unique_patch(profile)
    assert record["estado"] == "REJEITADO"
    assert any("arquivo protegido: benchmarks/avaliador.py" in m for m in record["desfechos"]["motivos"])
    assert "arquivo protegido" in out
    assert (repo / "benchmarks" / "avaliador.py").read_text("utf-8") == "LIMIAR = 1\n"


def test_failing_tests_reject_patch(environment):
    repo, profile = environment
    console(repo, profile, ["/implementar corrigir a soma", "sim", "/sair"],
            text=response(DIFF_CALC.format(op="*") + DIFF_TEST))
    patch_id = unique_patch(profile)["id"]
    _, out, _, _ = console(repo, profile,
                           [f"/aplicar {patch_id}", "sim", patch_id[6:14], "/sair"])
    record = unique_patch(profile)
    assert record["estado"] == "REJEITADO"
    assert record["desfechos"]["testes"]["codigo"] != 0
    assert "REJECTED" in out


@pytest.mark.parametrize("field", [
    "justificativa", "riscos", "testes_novos", "arquivos_tocados", "diff", "contact", "yaml",
    "removed_shell", "config_list", "inline_env", "config_call", "personal_data",
    "comment_password", "comment_code", "cookie_header",
])
def test_sensitive_proposal_is_never_displayed_or_saved(environment, field):
    from uuid import uuid4

    repo, profile = environment
    marker = "synthetic" + uuid4().hex
    header, patch = GOOD.split("\n<<<PATCH\n")
    data = json.loads(header)
    if field == "diff":
        patch = patch.replace("+    return a + b", f"+    api_key = '{marker}'")
    elif field == "contact":
        patch = patch.replace("+    return a + b", f"+    return a + b  # {marker}@example.invalid")
    elif field == "yaml":
        patch = patch.replace("calc.py", "ci.yml").replace("+    return a + b", f"+password: {marker}")
    elif field == "config_list":
        patch = patch.replace("calc.py", "cfg.json").replace("+    return a + b", f'+  "api_key": ["{marker}"],')
    elif field == "config_call":
        patch = patch.replace("+    return a + b", f"+    return settings.get('api_key', '{marker}')")
    elif field == "personal_data":
        patch = patch.replace("+    return a + b", f"+    profile.set('cpf', '{marker}')")
    elif field in {"comment_password", "comment_code", "cookie_header"}:
        label = {"comment_password": "Senha atual: ", "comment_code": "Código de login: ", "cookie_header": "JSESSIONID="}
        patch = patch.replace("+    return a + b", f"+    return a + b  # {label[field]}{marker}")
    elif field == "inline_env":
        patch = patch.replace("+    return a + b", f"+    return a + b  # env API_TOKEN={marker} deploy")
    elif field == "removed_shell":
        patch = patch.replace("calc.py", "run.sh").replace("-    return a - b", f"-API_KEY={marker}")
    elif field == "justificativa":
        data[field] = "minha senha é " + marker
    else:
        data[field] = ["token=" + marker]
    text = json.dumps(data) + "\n<<<PATCH\n" + patch
    code, out, err, sends = console(repo, profile, ["/implementar corrigir a soma", "sim", "/sair"], text=text)
    assert code == 0 and len(sends) == 1
    record = unique_patch(profile)
    assert record["estado"] == "REJEITADO"
    assert not record["desfechos"].get("diff") and not record["desfechos"].get("resposta")
    assert "privacidade" in " ".join(record["desfechos"]["motivos"])
    assert marker not in out + err + json.dumps(record)
    for entry in profile.rglob("*"):
        assert marker not in entry.name
        if entry.is_file():
            content = entry.read_bytes()
            for encoding in ("utf-8", "utf-16-le", "utf-16-be"):
                assert marker.encode(encoding) not in content


def test_malformed_response_rejected(environment):
    repo, profile = environment
    console(repo, profile, ["/implementar corrigir a soma", "sim", "/sair"], text="sem patch")
    assert unique_patch(profile)["estado"] == "REJEITADO"


def test_new_file_must_be_test(environment):
    repo, profile = environment
    new = DIFF_TEST.replace("tests/test_soma_novo.py", "tests/ajuda.py")
    console(repo, profile, ["/implementar corrigir a soma", "sim", "/sair"],
            text=response(DIFF_CALC.format(op="+") + new))
    record = unique_patch(profile)
    assert record["estado"] == "REJEITADO"
    assert any("não é teste" in m for m in record["desfechos"]["motivos"])


def validate(repo, profile) -> str:
    console(repo, profile, ["/implementar corrigir a soma", "sim", "/sair"])
    record = unique_patch(profile)
    assert record["estado"] == "VALIDADO"
    return record["id"]


def test_apply_requires_two_confirmations_and_changes_only_worktree(environment):
    repo, profile = environment
    pid = validate(repo, profile)
    head = git(repo, "rev-parse", "HEAD")
    _, out, err, sends = console(repo, profile, [f"/aplicar {pid}", "sim", pid[6:14], "/sair"])
    assert sends == []
    assert "return a + b" in (repo / "calc.py").read_text("utf-8")
    assert (repo / "tests" / "test_soma_novo.py").exists()
    assert git(repo, "rev-parse", "HEAD") == head
    assert git(repo, "diff", "--cached", "--name-only") == ""
    assert unique_patch(profile)["estado"] == "APLICADO"
    assert "APPLIED" in out


def test_apply_rejects_wrong_short_id(environment):
    repo, profile = environment
    pid = validate(repo, profile)
    _, out, _, _ = console(repo, profile, [f"/aplicar {pid[6:14]}", "sim", "00000000", "/sair"])
    assert (repo / "calc.py").read_text("utf-8") == CALC
    assert unique_patch(profile)["estado"] == "VALIDADO"
    assert "Nothing was applied." in out


def test_apply_rejects_changed_head(environment):
    repo, profile = environment
    pid = validate(repo, profile)
    (repo / "outro.py").write_text("X = 1\n", encoding="utf-8")
    git(repo, "add", "outro.py")
    git(repo, "-c", "user.name=F", "-c", "user.email=f@example.invalid", "commit", "-qm", "novo")
    _, out, _, _ = console(repo, profile, [f"/aplicar {pid}", "sim", pid[6:14], "/sair"])
    assert "HEAD changed" in out
    assert (repo / "calc.py").read_text("utf-8") == CALC
    assert unique_patch(profile)["estado"] == "VALIDADO"


def test_apply_rejects_modified_record(environment):
    repo, profile = environment
    pid = validate(repo, profile)
    record = unique_patch(profile)
    outcomes = {**record["desfechos"], "diff": record["desfechos"]["diff"].replace("a + b", "a ** b")}
    with closing(sqlite3.connect(ledger._store(profile).path)) as conn, conn:
        conn.execute("UPDATE anaconda_patches SET desfechos=? WHERE id=?", (json.dumps(outcomes), pid))
    _, out, _, _ = console(repo, profile, [f"/aplicar {pid}", "sim", pid[6:14], "/sair"])
    assert "integridade" in out
    assert (repo / "calc.py").read_text("utf-8") == CALC


def test_apply_requires_interactive_terminal(environment):
    repo, profile = environment
    pid = validate(repo, profile)
    _, out, _, _ = console(repo, profile, [f"/aplicar {pid}", "sim", pid[6:14], "/sair"], interactive=False)
    assert "--yes-i-reviewed" in out
    assert (repo / "calc.py").read_text("utf-8") == CALC


def test_discard_and_list(environment):
    repo, profile = environment
    pid = validate(repo, profile)
    _, out, _, _ = console(repo, profile, ["/patches", f"/descartar {pid}", "/patches", f"/aplicar {pid}", "/sair"])
    assert pid[6:14] in out and "DISCARDED" in out
    assert unique_patch(profile)["estado"] == "DESCARTADO"
    assert (repo / "calc.py").read_text("utf-8") == CALC


def test_cli_implement_without_authorization_sends_nothing(environment):
    repo, profile = environment
    code, _, err, sends = run_fixture(base(repo, profile, "implementar", "corrigir a soma"), ["sim"])
    assert code != 0 and "--authorized" in err
    assert sends == [] and ledger.patches(profile) == []


def test_cli_authorized_implement_and_apply_with_review_acknowledgment(environment):
    repo, profile = environment
    code, _, err, sends = run_fixture(base(repo, profile, "--authorized", "--testes", "tests/test_base.py",
                                        "implementar", "corrigir a soma"))
    assert code == 0, err
    assert len(sends) == 1
    record = unique_patch(profile)
    assert record["estado"] == "VALIDADO"
    assert record["desfechos"]["testes_solicitados"] == ["tests/test_base.py"]
    assert "testes" not in record["desfechos"]
    pid = record["id"]
    code, _, err, _ = run_fixture(["--repo", str(repo), "--ledger-dir", str(profile), "aplicar", pid], interactive=False)
    assert code != 0 and "--yes-i-reviewed" in err
    code, _, err, _ = run_fixture(["--repo", str(repo), "--ledger-dir", str(profile), "--authorized", "aplicar", pid],
                              interactive=False)
    assert code != 0
    code, _, err, _ = run_fixture(["--repo", str(repo), "--ledger-dir", str(profile), "--yes-i-reviewed", pid[6:14],
                               "aplicar", pid], interactive=False)
    assert code != 0 and (repo / "calc.py").read_text("utf-8") == CALC
    code, _, err, _ = run_fixture(["--repo", str(repo), "--ledger-dir", str(profile), "--yes-i-reviewed", pid,
                               "aplicar", pid], interactive=False)
    assert code == 0, err
    assert "return a + b" in (repo / "calc.py").read_text("utf-8")
    record = unique_patch(profile)
    assert record["estado"] == "APLICADO"
    assert "tests/test_base.py" in record["desfechos"]["testes"]["comando"]


def test_cli_new_module_runs_red_and_green_only_after_review(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    repo, profile = tmp_path / "repo", tmp_path / "perfil"
    fixture_repository(repo, {
        "pkg/__init__.py": "# pacote de exemplo\n",
        "tests/test_base.py": "def test_base():\n    assert True\n",
    }, "base")
    module = "def answer():\n    return 42\n"
    test = "from pkg.novo import answer\n\n\ndef test_answer():\n    assert answer() == 42\n"
    diff = ("diff --git a/pkg/novo.py b/pkg/novo.py\nnew file mode 100644\n"
            "--- /dev/null\n+++ b/pkg/novo.py\n@@ -0,0 +1,2 @@\n+def answer():\n+    return 42\n"
            "diff --git a/tests/test_novo.py b/tests/test_novo.py\nnew file mode 100644\n"
            "--- /dev/null\n+++ b/tests/test_novo.py\n@@ -0,0 +1,5 @@\n+from pkg.novo import answer\n"
            "+\n+\n+def test_answer():\n+    assert answer() == 42\n")
    reply = json.dumps({"justificativa": "Cria o módulo solicitado.",
                        "arquivos_tocados": ["pkg/novo.py", "tests/test_novo.py"],
                        "testes_novos": ["tests/test_novo.py"], "riscos": [], "patch": diff})
    commands = []
    execute = implementation.execute

    def observe(command, *args, **kwargs):
        commands.append(list(command))
        return execute(command, *args, **kwargs)

    monkeypatch.setattr(implementation, "execute", observe)
    head = git(repo, "rev-parse", "HEAD")
    code, _, err, sends = run_fixture(base(repo, profile, "--authorized", "implementar", "--novo",
                                           "pkg/novo.py", "Criar módulo"), text=reply)
    assert code == 0, err
    assert len(sends) == 1 and "pkg/novo.py" in sends[0][0]
    record = unique_patch(profile)
    assert record["estado"] == "VALIDADO" and record["desfechos"]["diff"] == diff
    assert commands == []
    assert not (repo / "pkg" / "novo.py").exists()
    assert not (repo / "tests" / "test_novo.py").exists()

    patch_id = record["id"]
    code, _, err, _ = run_fixture(["--repo", str(repo), "--ledger-dir", str(profile), "aplicar", patch_id],
                                  interactive=False)
    assert code != 0 and "--yes-i-reviewed" in err
    assert commands == [] and unique_patch(profile)["estado"] == "VALIDADO"
    assert not (repo / "pkg" / "novo.py").exists()
    assert not (repo / "tests" / "test_novo.py").exists()

    code, _, err, _ = run_fixture(["--repo", str(repo), "--ledger-dir", str(profile), "--yes-i-reviewed", patch_id,
                                   "aplicar", patch_id], interactive=False)
    assert code == 0, err
    record = unique_patch(profile)
    assert record["estado"] == "APLICADO" and record["desfechos"]["diff"] == diff
    red, green = record["desfechos"]["testes_base"], record["desfechos"]["testes"]
    assert red["codigo"] == 2 and not red["estourou_prazo"]
    assert "ModuleNotFoundError" in red["saida"] and "pkg.novo" in red["saida"]
    assert green["codigo"] == 0 and not green["estourou_prazo"]
    assert commands == [red["comando"], green["comando"]]
    assert all(command[-1] == "tests/test_novo.py" and "pkg/novo.py" not in command for command in commands)
    assert (repo / "pkg" / "novo.py").read_text("utf-8") == module
    assert (repo / "tests" / "test_novo.py").read_text("utf-8") == test
    assert git(repo, "status", "--porcelain", "--untracked-files=all").splitlines() == [
        "?? pkg/novo.py", "?? tests/test_novo.py"]
    assert git(repo, "rev-parse", "HEAD") == head
    assert git(repo, "diff", "--cached", "--name-only") == ""
    assert sum(line.startswith("worktree ") for line in git(repo, "worktree", "list", "--porcelain").splitlines()) == 1


def test_cli_rejects_patch_options_on_unrelated_commands(environment):
    repo, profile = environment
    code, _, err, _ = run_fixture(base(repo, profile, "--authorized", "--yes-i-reviewed", "patch_" + "0" * 32,
                                   "implementar", "x"))
    assert code != 0
    code, _, err, _ = run_fixture(base(repo, profile, "--testes", "tests", "aplicar", "patch_" + "0" * 32))
    assert code != 0


def test_claude_code_reuses_conversation_transport(environment):
    repo, profile = environment
    calls = []

    def complete(prompt, model, *, authorized=False, retries=0):
        calls.append(authorized)
        return Reply(GOOD, None, {"requested_model": model, "reported_model": model})

    with patch("anaconda_harness.claude_code.complete", side_effect=complete):
        code, _, err, sends = run_fixture(base(repo, profile, "--authorized", "--provider", "claude-code",
                                            "--model", "fixture-model", "implementar", "corrigir a soma"))
    assert code == 0, err
    assert calls == [True] and sends == []
    assert unique_patch(profile)["recibo_provedor"]["identity_status"] == "matched"


DIFF_TRIVIAL = ("diff --git a/tests/test_trivial_novo.py b/tests/test_trivial_novo.py\nnew file mode 100644\n"
                "--- /dev/null\n+++ b/tests/test_trivial_novo.py\n@@ -0,0 +1,3 @@\n+from calc import soma\n"
                "+def test_t():\n+    assert callable(soma)\n")


def test_new_test_passing_on_baseline_rejected(environment):
    repo, profile = environment
    console(repo, profile, ["/implementar corrigir a soma", "sim", "/sair"],
            text=response(DIFF_CALC.format(op="+") + DIFF_TRIVIAL))
    patch_id = unique_patch(profile)["id"]
    console(repo, profile, [f"/aplicar {patch_id}", "sim", patch_id[6:14], "/sair"])
    record = unique_patch(profile)
    assert record["estado"] == "REJEITADO"
    assert any("não falha na base" in m for m in record["desfechos"]["motivos"])
    assert record["desfechos"]["testes_base"]["codigo"] == 0


def test_valid_patch_records_red_baseline(environment):
    repo, profile = environment
    patch_id = validate(repo, profile)
    console(repo, profile, [f"/aplicar {patch_id}", "sim", patch_id[6:14], "/sair"])
    on_baseline = unique_patch(profile)["desfechos"]["testes_base"]
    assert set(on_baseline) == {"codigo", "saida", "tempo", "estourou_prazo", "comando"}
    assert on_baseline["estourou_prazo"] is False
    assert on_baseline["codigo"] in (1, 2)
    assert on_baseline["comando"][-1] == "tests/test_soma_novo.py"


def _calc_diff(body: str) -> str:
    return ("diff --git a/calc.py b/calc.py\n--- a/calc.py\n+++ b/calc.py\n"
            f"@@ -1,2 +1,2 @@\n def soma(a, b):\n-    return a - b\n+    {body}\n")


@pytest.mark.parametrize("body, reason", [
    # Static review cannot resolve a computed name. pytest never reports a result in this process.
    ('import os; getattr(os, "_ex" + "it")(0)', "antes de o pytest concluir"),
    ('exec("import os; os._ex" + "it(0)")', "antes de o pytest concluir"),
    # pytest exits with 0 when every test is skipped.
    ('from _pytest.outcomes import Skipped; raise Skipped("x")', "sem GREEN"),
])
def test_candidate_cannot_fake_a_passing_suite(environment, body, reason):
    repo, profile = environment
    console(repo, profile, ["/implementar corrigir a soma", "sim", "/sair"], text=response(_calc_diff(body) + DIFF_TEST))
    record = unique_patch(profile)
    assert record["estado"] == "VALIDADO", record["desfechos"]
    pid = record["id"]
    _, out, _, _ = console(repo, profile, [f"/aplicar {pid}", "sim", pid[6:14], "/sair"])
    record = unique_patch(profile)
    assert record["estado"] == "REJEITADO" and reason in record["motivo"]
    assert record["desfechos"]["testes_base"]["codigo"] == 1
    assert "APPLIED" not in out and (repo / "calc.py").read_text("utf-8") == CALC


def test_a_new_test_that_ends_the_process_is_not_red(environment):
    repo, profile = environment
    test = ("diff --git a/tests/test_soma_novo.py b/tests/test_soma_novo.py\nnew file mode 100644\n"
            "--- /dev/null\n+++ b/tests/test_soma_novo.py\n@@ -0,0 +1,6 @@\n+import os\n+from calc import soma\n"
            "+if soma(2, 3) != 5:\n+    getattr(os, \"_ex\" + \"it\")(1)\n+def test_soma():\n+    assert soma(2, 3) == 5\n")
    console(repo, profile, ["/implementar corrigir a soma", "sim", "/sair"], text=response(DIFF_CALC.format(op="+") + test))
    pid = unique_patch(profile)["id"]
    console(repo, profile, [f"/aplicar {pid}", "sim", pid[6:14], "/sair"])
    record = unique_patch(profile)
    assert record["estado"] == "REJEITADO" and "sem RED" in record["motivo"]
    assert (repo / "calc.py").read_text("utf-8") == CALC


def _clear(repo) -> bool:
    return subprocess.run([_git_executable(), "-C", str(repo), "diff", "--quiet"], env=_environment()).returncode == 0


def test_apply_to_crlf_tree_with_lf_index(environment):
    repo, profile = environment
    pid = validate(repo, profile)
    (repo / "calc.py").write_bytes(CALC.replace("\n", "\r\n").encode("utf-8"))
    implementation.apply(profile, repo, pid)
    final = (repo / "calc.py").read_bytes()
    assert b"return a + b" in final
    assert final.count(b"\r\n") == final.count(b"\n")
    assert unique_patch(profile)["estado"] == "APLICADO"


DIFF_BASE = ("diff --git a/tests/test_base.py b/tests/test_base.py\n--- a/tests/test_base.py\n+++ b/tests/test_base.py\n"
             "@@ -2,4 +2,4 @@\n \n \n def test_existe():\n-    assert callable(soma)\n+    assert callable(soma) is True\n")


@pytest.mark.parametrize("crlf", ["calc.py", "tests/test_base.py"])
def test_each_file_of_a_mixed_tree_keeps_its_line_endings(environment, crlf):
    """Git for Windows writes CRLF in a checkout, and an editor may save some of the files with LF."""
    repo, _ = environment
    (repo / crlf).write_bytes(FILES[crlf].replace("\n", "\r\n").encode("utf-8"))
    files, existing = ["calc.py", "tests/test_base.py", "tests/test_soma_novo.py"], ["calc.py", "tests/test_base.py"]
    parts = implementation._parts(repo, files, existing, DIFF_CALC.format(op="+") + DIFF_BASE + DIFF_TEST)
    kept = Kept(repo, existing, files[2:])
    assert [part.existing for part in parts] == [[crlf], [path for path in existing if path != crlf]]
    for part in parts:
        assert implementation._check_tree(repo, part.options, part.existing) == []
        assert implementation._git(repo, [*part.options, "apply", "-"], part.diff.encode()).code == 0
    for path, changed in (("calc.py", b"return a + b"), ("tests/test_base.py", b"is True"), ("tests/test_soma_novo.py", b"soma(2, 3)")):
        final = (repo / path).read_bytes()
        assert changed in final and final.count(b"\r\n") == (final.count(b"\n") if path in {crlf, "tests/test_soma_novo.py"} else 0)
    assert kept.put_back() == [] and (repo / crlf).read_bytes() == FILES[crlf].replace("\n", "\r\n").encode("utf-8")
    assert not (repo / "tests/test_soma_novo.py").exists()


def test_a_part_that_fails_undoes_the_first_one(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    repo, profile = tmp_path / "repo", tmp_path / "perfil"
    fixture_repository(repo, {**FILES, "util.py": "TAXA = 1\n"}, "base")
    util = "diff --git a/util.py b/util.py\n--- a/util.py\n+++ b/util.py\n@@ -1 +1 @@\n-TAXA = 1\n+TAXA = 2\n"
    answer = response(DIFF_CALC.format(op="+") + util + DIFF_TEST).replace('["calc.py"]', '["calc.py", "util.py"]')
    console(repo, profile, ["/implementar --alvo=calc.py --alvo=util.py corrigir a soma", "sim", "/sair"], text=answer)
    record = unique_patch(profile)
    assert record["estado"] == "VALIDADO", record["motivo"]
    (repo / "calc.py").write_bytes(CALC.replace("\n", "\r\n").encode("utf-8"))
    real, calls = implementation._git, []

    def git_that_stops(root, args, stdin=None):
        if "apply" in args and "--check" not in args and "-R" not in args:
            calls.append(args)
            if len(calls) == 2:
                return SimpleNamespace(code=1, output="falha simulada", timed_out=False)
        return real(root, args, stdin)
    monkeypatch.setattr(implementation, "_git", git_that_stops)
    with pytest.raises(ValueError, match="falha simulada"):
        implementation.apply(profile, repo, record["id"])
    assert (repo / "calc.py").read_bytes() == CALC.replace("\n", "\r\n").encode("utf-8") and not (repo / "tests/test_soma_novo.py").exists()
    monkeypatch.setattr(implementation, "_git", real)
    assert implementation.apply(profile, repo, record["id"])["estado"] == "APLICADO"
    assert b"a + b\r\n" in (repo / "calc.py").read_bytes() and (repo / "util.py").read_bytes() == b"TAXA = 2\n"


def test_a_commit_with_crlf_accepts_the_plain_lines_of_the_model(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    repo, profile = tmp_path / "repo", tmp_path / "perfil"
    fixture_repository(repo, {**FILES, "calc.py": CALC.replace("\n", "\r\n")}, "base")
    assert git(repo, "ls-files", "--eol", "calc.py").startswith("i/crlf")
    pid = validate(repo, profile)
    assert implementation.verify_after_review(profile, repo, pid)[0] == []
    implementation.apply(profile, repo, pid)
    assert (repo / "calc.py").read_bytes() == b"def soma(a, b):\r\n    return a + b\r\n"


def test_only_the_lines_of_a_crlf_file_change():
    diff = DIFF_CALC.format(op="+") + DIFF_TEST
    changed = implementation.with_crlf(diff, lambda path: path == "calc.py")
    assert changed == diff.replace(" def soma(a, b):\n", " def soma(a, b):\r\n").replace("return a - b\n", "return a - b\r\n").replace("return a + b\n", "return a + b\r\n")
    assert implementation.with_crlf(changed, lambda path: path == "calc.py") == changed and implementation.with_crlf(diff, lambda path: False) == diff
    unfinished = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1,2 +1,2 @@\n--- a\n-x\n\\ No newline at end of file\n+++ b\n+y\n\\ No newline at end of file\n"
    assert implementation.with_crlf(unfinished, lambda path: True) == unfinished.replace("--- a\n-x", "--- a\r\n-x").replace("+++ b\n+y", "+++ b\r\n+y")


def test_apply_rejects_local_changes_to_target(environment):
    repo, profile = environment
    pid = validate(repo, profile)
    dirty = CALC + "\n# local\n"
    (repo / "calc.py").write_bytes(dirty.encode("utf-8"))
    with pytest.raises(ValueError, match="alterações locais"):
        implementation.apply(profile, repo, pid)
    assert (repo / "calc.py").read_bytes() == dirty.encode("utf-8")
    assert not (repo / "tests" / "test_soma_novo.py").exists()
    assert unique_patch(profile)["estado"] == "VALIDADO"


def test_apply_rejects_existing_new_file(environment):
    repo, profile = environment
    pid = validate(repo, profile)
    (repo / "tests" / "test_soma_novo.py").write_bytes(b"X = 1\n")
    with pytest.raises(ValueError, match="já existem"):
        implementation.apply(profile, repo, pid)
    assert (repo / "calc.py").read_text("utf-8") == CALC
    assert unique_patch(profile)["estado"] == "VALIDADO"


def test_apply_rolls_back_on_state_change(environment, monkeypatch):
    repo, profile = environment
    pid = validate(repo, profile)
    monkeypatch.setattr(implementation, "transition_patch", lambda *a, **k: None)
    with pytest.raises(ValueError, match="estado do patch mudou"):
        implementation.apply(profile, repo, pid)
    assert _clear(repo)
    assert (repo / "calc.py").read_text("utf-8") == CALC
    assert not (repo / "tests" / "test_soma_novo.py").exists()


def test_apply_rolls_back_and_reraises_ledger_error(environment, monkeypatch):
    repo, profile = environment
    pid = validate(repo, profile)

    def failure(*a, **k):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(implementation, "transition_patch", failure)
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        implementation.apply(profile, repo, pid)
    assert _clear(repo)
    assert not (repo / "tests" / "test_soma_novo.py").exists()
    assert unique_patch(profile)["estado"] == "VALIDADO"


def test_discard_reports_current_state(environment):
    repo, profile = environment
    pid = validate(repo, profile)
    implementation.discard(profile, pid)
    with pytest.raises(ValueError, match="já foi descartado"):
        implementation.discard(profile, pid)


def test_distinguish_unknown_and_ambiguous_ids(environment):
    _, profile = environment
    with pytest.raises(ValueError, match=r"ID curto desconhecido\. Consulte /patches\."):
        implementation.resolve_id(profile, "deadbeef")
    for digit in "01":
        with patch("anaconda_harness.ledger_patches.uuid4", return_value=SimpleNamespace(hex="deadbeef" + digit * 24)):
            ledger.record_patch(profile, commit_base="a" * 40, request_sha256="b" * 64)
    with pytest.raises(ValueError, match=r"ambíguo \(2 patches\)"):
        implementation.resolve_id(profile, "deadbeef")


LONG_CALC = CALC + "".join(f"\n\ndef f{i}():\n    return {i}\n" for i in range(12))
DIFF_LONG = ("diff --git a/calc.py b/calc.py\n--- a/calc.py\n+++ b/calc.py\n@@ -1,5 +1,5 @@\n def soma(a, b):\n"
             "-    return a - b\n+    return a + b\n \n \n def f0():\n")


@pytest.mark.parametrize("flag", ["--assume-unchanged", "--skip-worktree"])
def test_apply_rejects_local_changes_that_git_hides(tmp_path, monkeypatch, flag):
    monkeypatch.chdir(tmp_path)
    repo, profile = tmp_path / "repo", tmp_path / "perfil"
    fixture_repository(repo, {**FILES, "calc.py": LONG_CALC}, "base")
    console(repo, profile, ["/implementar corrigir a soma", "sim", "/sair"], text=response(DIFF_LONG + DIFF_TEST))
    pid = unique_patch(profile)["id"]
    git(repo, "update-index", flag, "calc.py")
    local = (LONG_CALC + "\n# edição local\n").encode("utf-8")
    (repo / "calc.py").write_bytes(local)
    assert _clear(repo)  # Git sees no change
    with pytest.raises(ValueError, match="ocultam alterações locais"):
        implementation.apply(profile, repo, pid)
    assert (repo / "calc.py").read_bytes() == local
    assert not (repo / "tests" / "test_soma_novo.py").exists()
    assert unique_patch(profile)["estado"] == "VALIDADO"


@pytest.mark.parametrize("setting", ["fix", "error-all", "warn"])
def test_apply_writes_the_reviewed_bytes_despite_local_whitespace_settings(environment, setting):
    repo, profile = environment
    spaced = DIFF_TEST.replace("soma(2, 3) == 5\n", "soma(2, 3) == 5   \n")
    assert spaced != DIFF_TEST
    console(repo, profile, ["/implementar corrigir a soma", "sim", "/sair"],
            text=response(DIFF_CALC.format(op="+") + spaced))
    git(repo, "config", "apply.whitespace", setting)
    implementation.apply(profile, repo, unique_patch(profile)["id"])
    assert (repo / "tests" / "test_soma_novo.py").read_bytes().endswith(b"== 5   \n")
    assert unique_patch(profile)["estado"] == "APLICADO"


@pytest.mark.parametrize("diff, reason", [
    ("diff --git a/calc.py b/novo.py\nsimilarity index 100%\nrename from calc.py\nrename to novo.py\n", "renomeação"),
    ('diff --git "a/a\\303\\247.py" "b/a\\303\\247.py"\n--- a\n+++ b\n@@ -1 +1 @@\n-x\n+y\n', "cabeçalho diff --git inválido"),
    (DIFF_CALC.format(op="+").replace("\n", "\r\n"), "CRLF recusado"),
])
def test_an_answer_with_a_refused_header_stays_in_the_history(tmp_path, monkeypatch, diff, reason):
    """The person paid for the answer: it is kept as refused, with the reason."""
    monkeypatch.chdir(tmp_path)
    repo, profile = tmp_path / "repo", tmp_path / "perfil"
    fixture_repository(repo, FILES, "base")
    console(repo, profile, ["/implementar --alvo=calc.py corrigir a soma", "sim", "/sair"], text=response(diff))
    record = unique_patch(profile)
    assert record["estado"] == "REJEITADO" and reason in record["motivo"]
    assert record["desfechos"]["diff"].startswith("diff --git ") and record["desfechos"]["uso"] and record["desfechos"]["resposta"]


def test_a_file_saved_with_lf_keeps_it_when_the_repository_asks_for_autocrlf(environment):
    git(repo := environment[0], "config", "core.autocrlf", "true")
    (repo / "calc.py").write_bytes(FILES["calc.py"].replace("\n", "\r\n").encode("utf-8"))
    files = ["calc.py", "tests/test_base.py"]
    for part in implementation._parts(repo, files, files, DIFF_CALC.format(op="+") + DIFF_BASE):
        assert implementation._git(repo, [*part.options, "apply", "-"], part.diff.encode()).code == 0
    base = (repo / "tests/test_base.py").read_bytes()
    assert b"is True" in base and b"\r" not in base and b"return a + b\r\n" in (repo / "calc.py").read_bytes()


def _interrupted(environment, monkeypatch, *, at: str, error=KeyboardInterrupt):
    """Stop an application before Git writes, after it wrote one file, or after all of them."""
    repo, profile = environment
    pid, real = validate(repo, profile), implementation._git

    def git_that_stops(root, args, stdin=None):
        if "apply" in args and "--check" not in args and root == repo:
            if at == "half":
                (repo / "calc.py").write_bytes(b"def soma(a, b):\n    ret")
            elif at == "end":
                assert real(root, args, stdin).code == 0
            raise error
        return real(root, args, stdin)
    monkeypatch.setattr(implementation, "_git", git_that_stops)
    return repo, profile, pid, real


@pytest.mark.parametrize("at", ["start", "half", "end"])
@pytest.mark.parametrize("error", [KeyboardInterrupt, OSError("disco cheio")])
def test_an_interrupted_application_leaves_the_project_as_it_was(environment, monkeypatch, at, error):
    repo, profile, pid, real = _interrupted(environment, monkeypatch, at=at, error=error)
    before = {path.relative_to(repo): path.read_bytes() for path in repo.rglob("*") if path.is_file() and ".git" not in path.parts}
    mode = (repo / "calc.py").stat().st_mode
    with pytest.raises(error if isinstance(error, type) else type(error)):
        implementation.apply(profile, repo, pid)
    assert {path.relative_to(repo): path.read_bytes() for path in repo.rglob("*") if path.is_file() and ".git" not in path.parts} == before
    assert (repo / "calc.py").stat().st_mode == mode and unique_patch(profile)["estado"] == "VALIDADO"
    monkeypatch.setattr(implementation, "_git", real)
    assert implementation.apply(profile, repo, pid)["estado"] == "APLICADO"


def test_a_file_that_cannot_return_is_named(environment, monkeypatch):
    repo, profile, pid, _ = _interrupted(environment, monkeypatch, at="half")
    monkeypatch.setattr(kept_files, "_TRIES", 1)
    monkeypatch.setattr(kept_files, "_write", lambda path, before: (_ for _ in ()).throw(PermissionError("em uso")))
    with pytest.raises(ValueError, match=r"não voltaram ao que eram: calc\.py\. Revise com git diff"):
        implementation.apply(profile, repo, pid)


def test_ctrl_c_after_the_record_keeps_the_application(environment, monkeypatch):
    repo, profile = environment
    pid, real = validate(repo, profile), implementation.transition_patch

    def recorded(*args, **kwargs):
        real(*args, **kwargs)
        raise KeyboardInterrupt
    monkeypatch.setattr(implementation, "transition_patch", recorded)
    assert implementation.apply(profile, repo, pid)["estado"] == "APLICADO" and "a + b" in (repo / "calc.py").read_text("utf-8")


@pytest.mark.parametrize("written", [["calc.py"], ["tests/test_soma_novo.py"], ["calc.py", "tests/test_soma_novo.py"]])
@pytest.mark.parametrize("crlf", [False, True])
def test_an_application_that_a_closed_window_stopped_is_completed(environment, written, crlf):
    """Without power or with the window closed, nothing can return the files. The next /apply recognizes them."""
    repo, profile = environment
    pid = validate(repo, profile)
    diff = DIFF_CALC.format(op="+") + DIFF_TEST
    assert implementation._git(repo, ["apply", "-"], implementation._blocks_of(diff, written).encode()).code == 0
    if crlf:
        for path in written:
            (repo / path).write_bytes((repo / path).read_bytes().replace(b"\n", b"\r\n"))
    _, out, _, _ = console(repo, profile, [f"/aplicar {pid}", "sim", pid[6:14], "/sair"])
    assert "was interrupted. These files already have its changes: " + ", ".join(written) in " ".join(out.split())
    assert unique_patch(profile)["estado"] == "APLICADO" and "a + b" in (repo / "calc.py").read_text("utf-8")
    assert (repo / "tests/test_soma_novo.py").is_file()


@pytest.mark.parametrize("change", ["return a + b  # meu", "return a * b"])
def test_an_edit_of_the_person_is_refused_before_the_review_and_the_tests(environment, change):
    repo, profile = environment
    pid = validate(repo, profile)
    (repo / "calc.py").write_text(f"def soma(a, b):\n    {change}\n", encoding="utf-8")
    code, out, _, _ = console(repo, profile, [f"/aplicar {pid}", "/sair"])
    assert "alterações locais suas: calc.py." in out and "Review the diff above" not in out and change in (repo / "calc.py").read_text("utf-8")
    assert unique_patch(profile)["estado"] == "VALIDADO"
    (repo / "calc.py").write_text(CALC, encoding="utf-8")
    (repo / "tests/test_soma_novo.py").write_text("# meu\n", encoding="utf-8")
    _, out, _, _ = console(repo, profile, [f"/aplicar {pid}", "/sair"])
    assert "já existem no projeto: tests/test_soma_novo.py." in out and (repo / "tests/test_soma_novo.py").read_text("utf-8") == "# meu\n"


def test_the_folders_of_new_files_leave_with_them(tmp_path):
    (tmp_path / "a").mkdir()
    kept = Kept(tmp_path, [], ["a/b/c/novo.py", "a/outro.py"])
    (tmp_path / "a/b/c").mkdir(parents=True)
    (tmp_path / "a/b/c/novo.py").write_text("x")
    assert kept.put_back() == [] and (tmp_path / "a").is_dir() and not (tmp_path / "a/b").exists()
    (tmp_path / "a/b").mkdir()
    (tmp_path / "a/b/da_pessoa.txt").write_text("fica")
    assert kept.put_back() == [] and (tmp_path / "a/b/da_pessoa.txt").is_file()


@pytest.mark.parametrize("system, expected_checks", [("posix", 3), ("nt", 4)])
def test_a_second_ctrl_c_does_not_stop_the_return(tmp_path, monkeypatch, system, expected_checks):
    monkeypatch.setattr(kept_files, "os", SimpleNamespace(name=system))
    (tmp_path / "a.py").write_bytes(b"antes\r\n")
    kept, real, calls = Kept(tmp_path, ["a.py"], []), kept_files._write, []

    def interrupted(path, before):
        calls.append(path)
        if len(calls) < 3:
            path.write_bytes(b"meio")
            raise KeyboardInterrupt
        real(path, before)
    monkeypatch.setattr(kept_files, "_write", interrupted)
    (tmp_path / "a.py").unlink()
    assert kept.put_back() == [] and (tmp_path / "a.py").read_bytes() == b"antes\r\n"
    assert len(calls) == expected_checks  # Windows checks once more after a possible late write.


@pytest.mark.parametrize("contents", [b"antes\r\n", b"meio\n"])
def test_put_back_restores_permissions_even_if_the_original_bytes_are_already_back(tmp_path, contents):
    path = tmp_path / "a.py"
    path.write_bytes(b"antes\r\n")
    before = stat.S_IMODE(path.stat().st_mode)
    kept = Kept(tmp_path, [path.name], [])
    try:
        path.write_bytes(contents)
        os.chmod(path, stat.S_IREAD)
        assert stat.S_IMODE(path.stat().st_mode) != before
        assert kept.put_back() == []
        assert stat.S_IMODE(path.stat().st_mode) == before
        assert path.read_bytes() == b"antes\r\n"
    finally:
        os.chmod(path, before)


def test_a_retry_after_interrupted_chmod_finishes_restoring_a_read_only_file(tmp_path, monkeypatch):
    path = tmp_path / "a.py"
    path.write_bytes(b"antes\n")
    writable = stat.S_IMODE(path.stat().st_mode)
    os.chmod(path, stat.S_IREAD)
    before = stat.S_IMODE(path.stat().st_mode)
    kept = Kept(tmp_path, [path.name], [])
    os.chmod(path, writable)
    path.unlink()
    attempts = []

    def interrupt_once(file, mode, **options):
        if file == path:
            attempts.append(file.read_bytes())
            if len(attempts) == 1:
                raise KeyboardInterrupt
        return os.chmod(file, mode, **options)

    try:
        with monkeypatch.context() as patched:
            patched.setattr(kept_files, "chmod", interrupt_once)
            assert kept.put_back() == []
        assert attempts == [b"antes\n", b"antes\n"]
        assert stat.S_IMODE(path.stat().st_mode) == before
    finally:
        os.chmod(path, writable)


def test_a_write_that_arrives_late_on_windows_is_undone(tmp_path, monkeypatch):
    (tmp_path / "a.py").write_bytes(b"antes\n")
    kept = Kept(tmp_path, ["a.py"], [])
    monkeypatch.setattr(kept_files, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(kept_files, "time", SimpleNamespace(sleep=lambda _: (tmp_path / "a.py").write_bytes(b"tarde\n")))
    assert kept.put_back() == [] and (tmp_path / "a.py").read_bytes() == b"antes\n"


@pytest.mark.parametrize("state, why", [("APLICADO", "já foi aplicado ao projeto"), ("DESCARTADO", "já foi descartado"), ("REJEITADO", r"rejeitado e não pode .* /patches 0123abcd\."), ("PROPOSTO", "não recebeu uma resposta")])
def test_a_closed_patch_says_what_happened(state, why):
    import re
    assert re.search(why, implementation._closed("patch_0123abcd" + "0" * 24, state))


def test_many_files_with_local_changes_are_not_all_named():
    assert implementation._named(["a", "b"]) == "a, b" and implementation._named(list("abcdefg")) == "a, b, c, d, e, …"
