"""Develop a small CLI from scratch without contacting any provider."""
from difflib import unified_diff
import json
import re
import subprocess
import sys
from unittest.mock import Mock

import pytest

from anaconda_harness import cli, codex, implementation, ledger, patch_ui, project, terminal
from anaconda_harness.commands import parse_command


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    parent = tmp_path / "area de trabalho"
    parent.mkdir()
    monkeypatch.setattr(codex, "complete", Mock(side_effect=AssertionError("envio não esperado")))
    return parent, tmp_path / "profile"


def _options(parent, profile):
    return ["--repo", str(parent), "--ledger-dir", str(profile)]


@pytest.mark.parametrize("verb", ["criar", "create"])
def test_preview_in_a_non_git_folder_never_writes_or_sends(workspace, capsys, verb):
    parent, profile = workspace
    args = [*_options(*workspace), verb, "--previa", "soma", "Somar inteiros", "--authorized"]
    assert cli.main(args) == 0
    text = capsys.readouterr().out
    assert "soma/app.py" in text and "tests/test_app.py" in text and "Local Python project preview" in text
    assert "Nothing was created, sent or executed" in text
    assert not list(parent.iterdir()) and not profile.exists()


def test_new_project_only_selects_its_own_folder_and_never_overwrites(workspace, capsys):
    parent, profile = workspace
    state = terminal.Session(repo=parent, data_dir=profile)
    state.execute("/criar soma")
    assert state.repo == (parent / "soma").resolve() and state.scope == "."
    assert "python -m soma" in capsys.readouterr().out
    original = (state.repo / "soma/app.py").read_bytes()
    assert cli.main([*_options(*workspace), "criar", "soma"]) != 0
    assert (state.repo / "soma/app.py").read_bytes() == original and not profile.exists()


def test_sentence_is_not_a_project_command():
    assert parse_command("criar uma calculadora simples") is None
    assert parse_command("create a calculator") is None


def test_missing_repair_details_stop_the_request_before_confirmation(workspace, monkeypatch, capsys):
    parent, profile = workspace
    root = project.create(parent, "shop").root
    state = terminal.Session(repo=root, scope=".", data_dir=profile)
    ordinary = implementation.prepare(root, ".", profile, "Fix the total")
    monkeypatch.setattr(implementation, "prepare", Mock(return_value=ordinary))
    with pytest.raises(ValueError, match="Repair details are missing"):
        state.execute("/implement --repair=1234abcd Fix the total")
    assert "Destination" not in capsys.readouterr().out
    codex.complete.assert_not_called()


def test_multi_module_preview_matches_exact_initial_request_without_writing(workspace, monkeypatch, capsys):
    parent, profile = workspace
    options = [*_options(*workspace), "criar", "soma", "--novo", r".\soma\calculo.py",
               "--new-file", "soma/entrada.py", "Aceite inteiros negativos."]
    assert cli.main([*options, "--previa"]) == 0
    out = capsys.readouterr().out
    assert "soma/calculo.py" in out and "soma/entrada.py" in out and "soma/app.py" in out
    size = int(re.search(r"([\d,]+) bytes UTF-8", out)[1].replace(",", ""))
    assert not list(parent.iterdir()) and not profile.exists()
    send = Mock(return_value=(_invalid_proposal(), {}))
    monkeypatch.setattr(codex, "complete", send)
    assert cli.main([*options, "--authorized"]) == 1
    text = send.call_args.args[0]
    assert "soma/calculo.py" in text and "soma/entrada.py" in text
    assert "Implement the Python application in soma/app.py" in text
    assert "tests/test_soma_cli.py" in text
    assert "Aceite inteiros negativos." in text and len(text.encode("utf-8")) == size
    record, = ledger.patches(profile)
    assert record["estado"] == "REJEITADO"
    assert not (parent / "soma/soma/entrada.py").exists()
    assert not (parent / "soma/soma/calculo.py").exists()


def _invalid_proposal():
    return json.dumps({"justificativa": "Só teste", "arquivos_tocados": ["tests/test_novo.py"],
                       "testes_novos": ["tests/test_novo.py"], "riscos": [],
                       "patch": "diff --git a/tests/test_novo.py b/tests/test_novo.py\nnew file mode 100644\n"
                                "--- /dev/null\n+++ b/tests/test_novo.py\n@@ -0,0 +1 @@\n+def test_x(): assert True\n"})


@pytest.mark.parametrize("extra", [
    ["--novo", "soma/app.py"], ["--novo", "soma/APP.py"], ["--novo", "soma/test_extra.py"],
    ["--novo", "soma/extra.py", "--novo", "soma/EXTRA.py"], ["--novo", "soma/deep/modulo.py"],
    ["--novo", "externo/extra.py"], ["--novo", "soma/../outro.py"],
    [arg for i in range(5) for arg in ("--novo", f"soma/modulo{i}.py")],
])
def test_bad_extra_modules_are_rejected_before_the_initial_commit(workspace, extra):
    assert cli.main([*_options(*workspace), "--authorized", "criar", "soma", *extra, "Somar valores"]) != 0
    assert not list(workspace[0].iterdir()) and not workspace[1].exists()


def test_initial_proposal_cannot_be_tests_only(workspace, monkeypatch):
    send = Mock(return_value=(_invalid_proposal(), {}))
    monkeypatch.setattr(codex, "complete", send)
    assert cli.main([*_options(*workspace), "--authorized", "criar", "soma", "Somar valores"]) == 1
    record, = ledger.patches(workspace[1])
    assert record["estado"] == "REJEITADO"
    assert any("módulo inicial" in reason for reason in record["desfechos"]["motivos"])


@pytest.mark.parametrize("words", [
    ["criar", "soma", "Implemente o programa"],
    ["criar", "soma", "--scope", "src"],
    ["criar", "soma", "--novo", "src/extra.py"],
    ["criar", "soma", "--novo", "soma/extra.py", "--authorized"],
    ["criar", "soma", "--model", "gpt-6.2-astra", "--effort", "persistent", "--authorized", "Criar CLI"],
    ["criar", "soma", "--alvo", "app.py"],
    ["criar", "soma", "--testes", "tests"],
    ["criar", "--previa"],
    ["criar", "../soma"],
])
def test_invalid_or_unauthorized_create_fails_before_writing(workspace, words):
    assert cli.main([*_options(*workspace), *words]) != 0
    assert not list(workspace[0].iterdir()) and not workspace[1].exists()


def test_console_preview_and_cancel_keep_the_template_local(workspace, capsys, monkeypatch):
    parent, profile = workspace
    state = terminal.Session(repo=parent, data_dir=profile)
    request = "--novo=soma/calculo.py soma Somar inteiros."
    state.execute("/criar --previa " + request)
    assert "soma/calculo.py" in capsys.readouterr().out
    assert state.repo == parent and not list(parent.iterdir())
    monkeypatch.setattr(patch_ui.console_ui, "ask", lambda _: "")
    with pytest.raises(patch_ui.Cancelled):
        state.execute("/criar " + request)
    assert state.repo == parent / "soma" and (state.repo / "soma/app.py").is_file()
    assert not (state.repo / "soma/calculo.py").exists() and not profile.exists()
    codex.complete.assert_not_called()


def _patch(repo):
    path = "soma/app.py"
    original = (repo / path).read_text("utf-8")
    modified = "def run(args: list[str]) -> str:\n    return str(sum(map(int, args)))\n"
    diff = f"diff --git a/{path} b/{path}\n" + "".join(unified_diff(
        original.splitlines(True), modified.splitlines(True), "a/" + path, "b/" + path))
    test = "tests/test_soma.py"
    diff += (f"diff --git a/{test} b/{test}\nnew file mode 100644\n--- /dev/null\n+++ b/{test}\n"
             "@@ -0,0 +1,4 @@\n+from soma.app import run\n+\n+def test_soma():\n"
             "+    assert run(['3', '-2']) == '1'\n")
    return json.dumps({"justificativa": "Soma de inteiros", "arquivos_tocados": [path, test],
                       "testes_novos": [test], "riscos": [], "patch": diff})


def test_candidate_failure_remains_inspectable_without_applying_or_resending(workspace, monkeypatch, capsys):
    parent, profile = workspace
    root = parent / "soma"
    send = Mock(side_effect=lambda *a, **kw: (_patch(root).replace("sum(map(int, args))", "len(args)"), {}))
    monkeypatch.setattr(codex, "complete", send)
    assert cli.main([*_options(*workspace), "criar", "soma", "Some inteiros", "--authorized"]) == 0
    record, = ledger.patches(profile)
    pid = record["id"]
    args = [*_options(root, profile), "--yes-i-reviewed", pid]
    assert cli.main([*args, "testar", pid]) == 1
    assert f"--repair={implementation.short_id(pid)}" in capsys.readouterr().err
    failure = ledger.patch_record(profile, pid)
    assert failure["estado"] == "REJEITADO" and failure["desfechos"]["testes"]["codigo"] == 1
    assert "ultima_verificacao" not in failure["desfechos"]
    capsys.readouterr()
    assert cli.main(["--ledger-dir", str(profile), "patches", pid]) == 0
    out = capsys.readouterr().out
    assert "REJECTED" in out and "Candidate tests" in out and "len(args)" in out
    assert cli.main([*args, "aplicar", pid]) == 1
    assert (root / "soma/app.py").read_text("utf-8") == project.initial_source("soma")
    assert not (root / "tests/test_soma.py").exists()
    send.assert_called_once()


def test_repair_reuses_the_exact_red_test_without_sending_pytest_output(workspace, monkeypatch, capsys):
    parent, profile = workspace
    root = parent / "soma"
    marker = "DETALHE_EXCLUSIVO_DO_RELATORIO_LOCAL"
    sent = []

    def answer(prompt, *args, **kwargs):
        sent.append(prompt)
        value = json.loads(_patch(root))
        if len(sent) == 1:
            value["patch"] = value["patch"].replace("sum(map(int, args))", "len(args)")
        elif len(sent) == 3:
            value["patch"] = value["patch"].split("diff --git a/tests/")[0]
            value["arquivos_tocados"] = ["soma/app.py"]
            value["testes_novos"] = []
        else:
            value["patch"] = value["patch"].replace("== '1'", "== '2'")
        return json.dumps(value), {}

    monkeypatch.setattr(codex, "complete", answer)
    assert cli.main([*_options(*workspace), "criar", "soma", "Some inteiros", "--authorized"]) == 0
    pid = ledger.patches(profile)[0]["id"]
    flags = _options(root, profile)
    with monkeypatch.context() as local:
        real = implementation.execute

        def run(*args, **options):
            result = real(*args, **options)
            return implementation.Outcome(result.code, result.output + marker, result.elapsed, result.timed_out)

        local.setattr(implementation, "execute", run)
        assert cli.main([*flags, "testar", pid, "--yes-i-reviewed", pid]) == 1
    original = ledger.patch_record(profile, pid)
    assert marker in original["desfechos"]["testes"]["saida"]
    capsys.readouterr()
    command = [*flags, "implementar", "--scope", ".", "--corrigir", implementation.short_id(pid),
               "Some os valores, não a quantidade."]
    assert cli.main([*command, "--previa"]) == 0
    preview = capsys.readouterr().out
    assert pid in preview and "tests/test_soma.py" in preview and marker not in preview
    state = terminal.Session(repo=root, scope=".", data_dir=profile)
    state.execute(f"/implementar --corrigir={pid} --previa Some os valores, não a quantidade.")
    assert pid in capsys.readouterr().out
    assert len(sent) == 1 and ledger.patches(profile) == [original]
    assert cli.main([*command, "--authorized"]) == 1
    assert ledger.patches(profile)[0]["estado"] == "REJEITADO"
    command[command.index("--corrigir")] = "--repair"
    assert cli.main([*command, "--authorized"]) == 0
    assert len(sent) == 3 and sent[1] == sent[2]
    assert marker not in sent[1] and pid not in sent[1] and "len(args)" in sent[1]
    assert "Some os valores" in sent[1] and "tests/test_soma.py" in sent[1]
    fixed = ledger.patches(profile)[0]
    assert fixed["estado"] == "VALIDADO" and fixed["id"] != pid
    assert fixed["desfechos"]["corrige"] == pid
    assert fixed["desfechos"]["diff"] == json.loads(_patch(root))["patch"]
    assert fixed["desfechos"]["testes_solicitados"] == ["tests/test_app.py"]
    assert ledger.patch_record(profile, pid) == original
    capsys.readouterr()
    assert cli.main(["patches", fixed["id"], "--ledger-dir", str(profile)]) == 0
    assert pid in capsys.readouterr().out
    assert (root / "soma/app.py").read_text("utf-8") == project.initial_source("soma")
    assert cli.main([*flags, "aplicar", fixed["id"], "--yes-i-reviewed", fixed["id"]]) == 0
    assert (root / "tests/test_soma.py").is_file() and len(sent) == 3
    assert ledger.patch_record(profile, pid) == original


def test_changed_initial_source_cannot_be_sent_under_the_template_consent(workspace, monkeypatch):
    parent, profile = workspace
    create = project.create

    def changed(directory, name):
        monkeypatch.setattr(project, "initial_source", lambda _: "def run(args): return 'outro texto'\n")
        return create(directory, name)

    monkeypatch.setattr(project, "create", changed)
    assert cli.main([*_options(*workspace), "criar", "soma", "Some inteiros", "--authorized"]) == 1
    assert (parent / "soma/soma/app.py").is_file() and not profile.exists()
    codex.complete.assert_not_called()


def test_create_generate_review_test_and_apply_are_separate(workspace, monkeypatch, capsys):
    parent, profile = workspace
    root = parent / "soma"
    (parent / "outro.py").write_text("FORA_DO_PROJETO = 10\n", encoding="utf-8")

    def answer(prompt, model, blue, *, effort, schema, execution):
        assert "Somar inteiros" in prompt and "TARGET: soma/app.py" in prompt
        assert "outro.py" not in prompt and "FORA_DO_PROJETO" not in prompt
        assert model == "gpt-6.3-astra" and effort == "persistent"
        return _patch(root), {}

    client = Mock(side_effect=answer)
    monkeypatch.setattr(codex, "complete", client)
    monkeypatch.setattr(patch_ui, "_interactive", lambda: False)
    run = Mock(wraps=implementation.execute)
    monkeypatch.setattr(implementation, "execute", run)
    assert cli.main([*_options(*workspace), "criar", "soma", "Somar inteiros", "--authorized",
                     "--model", "gpt-6.3-astra", "--effort", "persistent"]) == 0
    assert client.call_count == 1 and not run.called
    record, = ledger.patches(profile)
    pid = record["id"]
    assert record["estado"] == "VALIDADO"
    capsys.readouterr()
    assert cli.main(["patches", implementation.short_id(pid), "--ledger-dir", str(profile)]) == 0
    details = capsys.readouterr().out
    assert pid in details and record["commit_base"] in details and "diff --git a/soma/app.py" in details
    assert "sum(map(int, args))" in details and not run.called
    assert ledger.patch_record(profile, pid) == record
    original = (root / "soma/app.py").read_bytes()
    commit = implementation._head(root)
    args = _options(root, profile)
    assert cli.main([*args, "testar", pid]) != 0
    assert cli.main([*args, "testar", pid, "--yes-i-reviewed", "patch_" + "0" * 32]) != 0
    run.assert_not_called()
    reviewed = [*args, "--yes-i-reviewed", pid]
    assert cli.main([*reviewed, "testar", pid]) == 0
    assert "without applying" in capsys.readouterr().out.casefold()
    assert run.call_count == 2
    assert "tests/test_app.py" in run.call_args.args[0]
    assert "tests/test_soma.py" in run.call_args.args[0]
    tested = ledger.patch_record(profile, pid)
    assert tested["estado"] == "VALIDADO" and tested["transicoes"] == record["transicoes"]
    assert tested["desfechos"]["ultima_verificacao"]["base"] == 1
    assert tested["desfechos"]["ultima_verificacao"]["candidato"] == 0
    assert tested["diff_sha256"] == record["diff_sha256"]
    assert cli.main(["patches", pid, "--ledger-dir", str(profile)]) == 0
    inspected = capsys.readouterr().out
    assert "Last local check" in inspected and "failed on the base (exit code 1) · passed with the patch" in inspected
    assert run.call_count == 2 and ledger.patch_record(profile, pid) == tested
    assert (root / "soma/app.py").read_bytes() == original and not (root / "tests/test_soma.py").exists()
    assert cli.main([*reviewed, "aplicar", pid]) == 0
    assert "no candidate code has been executed" not in capsys.readouterr().out
    assert run.call_count == 4
    assert ledger.patch_record(profile, pid)["estado"] == "APLICADO"
    assert implementation._head(root) == commit
    assert (root / "soma/app.py").read_bytes() != original and (root / "tests/test_soma.py").is_file()
    assert client.call_count == 1


def test_multi_module_program_through_codex_subprocess(tmp_path, monkeypatch, capsys):
    """Exercise login, catalog, effort, patch, review and execution with an offline CLI fixture."""
    monkeypatch.chdir(tmp_path)
    root, profile = tmp_path / "soma", tmp_path / "profile"
    script = tmp_path / "client.py"
    script.write_text('''import json, sys
from pathlib import Path
args = sys.argv[1:]
home = Path(__file__).parent
if args[-2:] == ["login", "status"]:
    print("Logged in using ChatGPT")
elif args[-2:] == ["debug", "models"]:
    print(json.dumps({"models": [{"slug": "gpt-6.3-astra", "priority": 1, "visibility": "list",
                                  "supported_reasoning_levels": [{"effort": "persistent"}]}]}))
else:
    assert "exec" in args and args[args.index("--model")+1] == "gpt-6.3-astra"
    assert 'model_reasoning_effort="persistent"' in args and "--ephemeral" in args
    assert args[args.index("--sandbox")+1] == "read-only" and not list(Path.cwd().iterdir())
    with (home / "sent").open("xb") as sent:
        sent.write(sys.stdin.buffer.read())
    Path(args[args.index("-o")+1]).write_bytes((home / "proposal.json").read_bytes())
    print(json.dumps({"type": "turn.completed"}))
''', encoding="utf-8")
    binary = [sys.executable, "-I", "-S", str(script)]
    monkeypatch.setattr(codex, "verified_binary", lambda: (binary, "3" * 64))
    files = {
        "soma/app.py": "from .calculo import somar\n\n\ndef run(args: list[str]) -> str:\n    return str(somar(args))\n",
        "soma/calculo.py": "def somar(args):\n    return sum(map(int, args))\n",
        "tests/test_soma_cli.py": "from soma.app import run\n\n\ndef test_soma():\n    assert run(['3', '-2']) == '1'\n",
    }
    diff = ""
    for path, source in files.items():
        before = project.initial_source("soma") if path == "soma/app.py" else ""
        diff += f"diff --git a/{path} b/{path}\n"
        if not before:
            diff += "new file mode 100644\n"
        diff += "".join(unified_diff(before.splitlines(True), source.splitlines(True),
                                     f"a/{path}" if before else "/dev/null", f"b/{path}"))
    response = {"justificativa": "Soma", "arquivos_tocados": list(files),
                "testes_novos": ["tests/test_soma_cli.py"], "riscos": [], "patch": diff}
    (tmp_path / "proposal.json").write_text(json.dumps(response), encoding="utf-8")
    args = [*_options(tmp_path, profile), "criar", "soma", "--novo", "soma/calculo.py", "Somar inteiros.",
            "--model", "gpt-6.3-astra", "--effort", "persistent"]
    assert cli.main([*args, "--previa"]) == 0
    size = int(re.search(r"([\d,]+) bytes UTF-8", capsys.readouterr().out)[1].replace(",", ""))
    assert not (tmp_path / "sent").exists() and not root.exists()
    assert cli.main([*args, "--authorized"]) == 0
    sent = (tmp_path / "sent").read_bytes()
    assert len(sent) == size and b"soma/calculo.py" in sent and b"TARGET: soma/app.py" in sent
    record, = ledger.patches(profile)
    assert record["estado"] == "VALIDADO"
    assert record["recibo_provedor"]["requested_reasoning_effort"] == "persistent"
    pid = record["id"]
    capsys.readouterr()
    assert cli.main(["patches", pid, "--ledger-dir", str(profile)]) == 0
    details = capsys.readouterr().out
    assert "gpt-6.3-astra" in details and "persistent" in details
    flags = [*_options(root, profile), "--yes-i-reviewed", pid]
    assert cli.main([*flags, "testar", pid]) == 0
    assert (root / "soma/app.py").read_text("utf-8") == project.initial_source("soma")
    assert not (root / "soma/calculo.py").exists() and not (root / "tests/test_soma_cli.py").exists()
    assert cli.main([*flags, "aplicar", pid]) == 0
    checks = ledger.patch_record(profile, pid)["desfechos"]
    assert checks["testes_base"]["codigo"] == 1 and checks["testes"]["codigo"] == 0
    assert "soma/calculo.py" not in checks["testes"]["comando"]
    program = subprocess.run([sys.executable, "-B", "-m", "soma", "3", "-2"], cwd=root,
                             capture_output=True, timeout=15, check=True)
    assert program.stdout.strip() == b"1"
