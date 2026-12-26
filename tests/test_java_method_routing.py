"""Java method proposals, quoted names and target routing."""
import io
import json
import shutil
import subprocess
import sys

import pytest

from anaconda_harness import providers
from anaconda_harness import cli, conversation, envelope, java_context
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.ledger import recent_attempts
from anaconda_harness.policy import set_policy

from tests.java_support import PATH, SOURCE, _asks_for_java
from tests.java_support import java_cli as java_cli, java_repo as java_repo


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_cli_blocks_missing_java_method_in_explicit_file(java_cli, capsys):
    repo, run, sent = java_cli
    fixture_repository(repo, {PATH: SOURCE}, "Named Java method")
    assert run(f"Confira ausente() em {PATH}.") == 1
    assert "ausente" in capsys.readouterr().err
    assert not sent


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
@pytest.mark.parametrize("reference", [
    "novo método normalizar()", "novo metodo normalizar()", "new method normalizar()",
    "novo método `normalizar`", "novo método `normalizar()`", "new method `normalizar()`",
])
def test_cli_proposes_new_java_method_in_explicit_file(java_repo, monkeypatch, reference):
    repo, profile = java_repo
    committed = (repo / PATH).read_bytes()
    sent, results = [], []

    def complete(prompt, model, blue, **kwargs):
        sent.append(prompt)
        return "Proposta Java.", None

    monkeypatch.setattr(providers.codex, "complete", complete)
    question = f"Implemente um {reference} em {PATH}."
    args = ["--repo", str(repo), "--scope", "src", "--ledger-dir", str(profile),
            "--authorized", "--format", "json", "--prompt", question]
    assert cli.main(args, on_json=results.append) == 0
    prompt, = sent
    result, = results
    assert result["answer"] == "Proposta Java." and result["selected"] == [PATH]
    assert result["prompt_bytes"] == len(prompt.encode("utf-8")) <= 32000
    assert _asks_for_java(prompt) and "return BigDecimal.ONE;" in prompt
    assert "convertido" not in prompt and "def auxiliar" not in prompt
    assert (repo / PATH).read_bytes() == committed
    receipt, = recent_attempts(profile, result["attempt_id"])
    assert receipt["commit"] == result["commit"] and receipt["selection_id"]


@pytest.mark.parametrize("reference", [
    "novo método normalizar()", "novo metodo normalizar()", "new method normalizar()",
    "novo método `normalizar`", "novo método `normalizar()`", "new method `normalizar()`",
])
def test_cli_proposes_new_java_method_in_preselected_file(java_repo, monkeypatch, reference):
    repo, profile = java_repo
    sent, results = [], []
    monkeypatch.setattr(providers.codex, "complete",
                        lambda prompt, *_args, **_kwargs: (sent.append(prompt) or "Java.", None))
    args = ["--repo", str(repo), "--scope", PATH, "--ledger-dir", str(profile),
            "--format", "json", "--prompt", f"Implemente um {reference}."]

    assert cli.main(args) == 1
    assert not sent
    assert cli.main([*args, "--authorized"], on_json=results.append) == 0
    assert results[0]["selected"] == [PATH] and len(sent) == 1
    assert "return BigDecimal.ONE;" in sent[0] and "convertido" not in sent[0]
    assert len(sent[0].encode("utf-8")) <= 32000
    receipt, = recent_attempts(profile, results[0]["attempt_id"])
    assert receipt["commit"] == results[0]["commit"] and receipt["selection_id"]


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_preselected_java_proposal_keeps_exact_scope_and_existing_symbol_checks(tmp_path, monkeypatch, capsys):
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    directory = "src/Falso.java"
    untracked = "src/NaoRastreado.java"
    fixture_repository(repo, {
        PATH: SOURCE,
        f"{directory}/Unico.java": "class Unico { int normalizar() { return 1; } }\n",
        "src/Outro.py": "def calcular():\n    return 1\n",
        "src/privado/Segredo.java": "class Segredo {}\n",
    }, "Preselected Java method boundaries")
    (repo / untracked).write_text("class NaoRastreado {}\n", encoding="utf-8")
    set_policy(profile, repo, ["src"], ["src/privado"], True)
    sent = []
    monkeypatch.setattr(providers.codex, "complete",
                        lambda prompt, *_args, **_kwargs: (sent.append(prompt) or "Java.", None))

    def run(scope, question):
        return cli.main(["--repo", str(repo), "--scope", scope, "--ledger-dir", str(profile),
                         "--authorized", "--format", "json", "--prompt", question])

    proposal = "Implemente um novo método normalizar()"
    assert run(PATH, proposal + " usando calcular().") == 0
    assert run(PATH, proposal + " usando o método `Total.calcular`.") == 0
    assert len(sent) == 2 and all("return BigDecimal.ONE;" in prompt for prompt in sent)
    for scope, question in (
        (PATH, proposal + " usando ausente()."),
        (PATH, proposal + " e confira normalizar()."),
        (PATH, "Implemente normalizar()."),
        (PATH, proposal + " e um novo método revisar()."),
        (PATH, proposal + " em um novo arquivo."),
        (PATH, proposal + " para uma classe nova."),
        (PATH, "Implement a new method normalizar() in a new Java file."),
        (PATH, "Implemente um novo método `Total.normalizar`."),
        (PATH, "Proponha um novo arquivo src/Novo.java."),
        (directory, proposal),
        (untracked, proposal),
        ("src/privado/Segredo.java", proposal),
        ("src/Outro.py", proposal),
        ("src/contas", proposal),
    ):
        assert run(scope, question) == 1, (scope, question)
        assert capsys.readouterr().err
    assert len(sent) == 2


def test_preselected_java_proposal_requires_jdk_to_verify_other_methods(java_repo, monkeypatch, capsys):
    repo, profile = java_repo
    sent = []
    monkeypatch.setattr("anaconda_harness.java_context.find_methods", lambda *_args: None)
    monkeypatch.setattr(providers.codex, "complete",
                        lambda prompt, *_args, **_kwargs: (sent.append(prompt) or "Java.", None))
    args = ["--repo", str(repo), "--scope", PATH, "--ledger-dir", str(profile), "--authorized",
            "--format", "json", "--prompt", "Implemente um novo método normalizar() usando ausente()."]
    assert cli.main(args) == 1
    assert "JDK" in capsys.readouterr().err and not sent


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_preselected_java_proposal_does_not_authorize_later_missing_method(java_repo, monkeypatch):
    repo, profile = java_repo
    sent, confirmations = [], []
    monkeypatch.setattr(providers.codex, "complete",
                        lambda prompt, *_args, **_kwargs: (sent.append(prompt) or "Java.", None))
    chat = conversation.Conversation()
    scope = conversation.GitScope(repo, PATH, profile)

    def confirm(context):
        confirmations.append(context.paths)
        return True

    chat.ask("Implemente um novo método normalizar().", conversation.ChatSettings(), scope, confirm=confirm)
    with pytest.raises(ValueError, match="ausente"):
        chat.ask("Explique normalizar().", conversation.ChatSettings(), scope, confirm=confirm)
    assert confirmations == [(PATH,)] and len(sent) == 1


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_preselected_java_proposal_does_not_enable_large_file_exception(tmp_path, monkeypatch, capsys):
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    path = "src/Grande.java"
    source = "class Grande { int base() { return 8; } }\n" + "// preenchimento\n" * 4000
    fixture_repository(repo, {path: source}, "Explicit large Java file")
    sent = []
    monkeypatch.setattr(providers.codex, "complete",
                        lambda prompt, *_args, **_kwargs: (sent.append(prompt) or "Java.", None))
    args = ["--repo", str(repo), "--scope", path, "--ledger-dir", str(profile), "--authorized", "--format", "json"]
    assert cli.main([*args, "--prompt", "Implemente um novo método normalizar() usando o método `Grande.base`."]) == 1
    assert capsys.readouterr().err and not sent
    assert cli.main([*args, "--prompt", f"Confira o método `Grande.base` em {path}."]) == 0
    assert len(sent) == 1 and "base()" in sent[0]


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_console_new_java_method_requires_confirmation(java_repo, monkeypatch, capsys):
    repo, profile = java_repo
    sent = []
    monkeypatch.setattr(providers.codex, "complete",
                        lambda prompt, *_args, **_kwargs: (sent.append(prompt) or "Proposta Java.", None))
    question = f"Implemente um novo método normalizar() em {PATH}."
    monkeypatch.setattr(sys, "stdin", io.StringIO(
        f"/perguntar {question}\nnão\n/perguntar {question}\nsim\n/sair\n"))
    assert cli.main(["--console", "--repo", str(repo), "--scope", "src", "--ledger-dir", str(profile)]) == 0
    output = capsys.readouterr().out
    assert output.count("Use these sources for this chat?") == 2 and "Cancelled. Nothing was sent." in output
    assert output.count(PATH) >= 2 and "Proposta Java." in output
    assert len(sent) == len(recent_attempts(profile)) == 1


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_cli_new_java_method_keeps_existing_symbol_resolution(java_cli, capsys):
    repo, run, sent = java_cli
    fixture_repository(repo, {PATH: SOURCE}, "New Java method with existing targets")
    for question in (
        f"Implemente um novo método normalizar() em {PATH} usando calcular().",
        f"Implemente um novo método `normalizar` em {PATH} usando o método `Total.calcular`.",
    ):
        assert run(question) == 0
    assert len(sent) == 2 and all("return BigDecimal.ONE;" in prompt for prompt in sent)
    for question in (
        f"Implemente um novo método normalizar() em {PATH} usando ausente().",
        f"Implemente um novo método normalizar() em {PATH} e confira normalizar().",
        f"Implemente um novo método parecido com ausente() em {PATH}.",
        f"Confira normalizar() em {PATH}.",
    ):
        assert run(question) == 1
        assert capsys.readouterr().err
    assert len(sent) == 2


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_cli_new_method_exception_requires_one_explicit_java_file(java_cli, capsys):
    repo, run, sent = java_cli
    other = "src/contas/Outro.java"
    python = "src/contas/outro.py"
    fixture_repository(repo, {PATH: SOURCE, other: "class Outro {}\n", python: "def calcular():\n    return 1\n"},
                       "New method target boundaries")
    for question in (
        "Implemente um novo método normalizar().",
        f"Implemente um novo método normalizar() em {PATH} e {other}.",
        f"Implemente um novo método normalizar() em {python}.",
        f"Implemente um novo método `Total.normalizar` em {PATH}.",
    ):
        assert run(question) == 1
        assert capsys.readouterr().err
    assert not sent


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_cli_new_java_method_obeys_budget_scope_and_privacy(java_cli, tmp_path, capsys):
    repo, run, sent = java_cli
    long_source = SOURCE + "// comentário externo\n" * 200
    secret_source = 'class Sigilo { String api_key = "valor-ficticio-local-1234"; }\n'
    fixture_repository(repo, {PATH: long_source, "src/Sigilo.java": secret_source,
                              "fora/Outro.java": "class Outro {}\n"}, "New method safety")
    assert run(f"Implemente um novo método normalizar() em {PATH}.", 2600) == 1
    assert "orçamento" in capsys.readouterr().err
    assert run("Implemente um novo método normalizar() em fora/Outro.java.") == 1
    assert capsys.readouterr().err
    assert run("Implemente um novo método normalizar() em src/Sigilo.java.") == 1
    assert "privacidade" in capsys.readouterr().err
    assert not sent and not recent_attempts(tmp_path / "profile")


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
@pytest.mark.parametrize(("symbol", "notation"), [
    ("calcular$total", "{symbol}()"),
    ("calcular$total", "método `{symbol}`"),
    ("calcular\u20actotal", "{symbol}()"),
    ("calcular\u20actotal", "método `{symbol}`"),
    ("\u203fcalcular", "obj.{symbol}()"),
    ("calcular\u0301total", "obj.{symbol}()"),
    ("calcular\u200ctotal", "{symbol}()"),
])
def test_cli_matches_full_java_identifier(java_cli, capsys, symbol, notation):
    repo, run, sent = java_cli
    suffix_path = "src/contas/Sufixo.java"
    fixture_repository(repo, {PATH: SOURCE.replace("calcular", symbol),
                              suffix_path: "class Sufixo { int total() { return 2; } }"}, "Java identifier")
    assert run(f"Confira {notation.format(symbol=symbol)}.") == 0
    assert json.loads(capsys.readouterr().out)["selected"] == [PATH]
    assert len(sent) == 1


def test_question_target_keeps_qualified_calls_and_rejects_invalid_identifier_prefix():
    question = f"Confira obj.calcular(), função `auxiliar` e 9\u20actotal() em `{PATH}`."
    assert conversation._question_target(question) == ((PATH,), ("auxiliar", "calcular"))


@pytest.fixture
def java_escaped_method(java_cli):
    repo, run, sent = java_cli
    source = SOURCE.replace("calcular", r"\u0063alcular") + "// fora do recorte\n" * 180
    suffix = 'class Sufixo { int u0063alcular() { return 91; } }\n'
    fixture_repository(repo, {PATH: source, "src/Sufixo.java": suffix}, "Java Unicode escape reference")
    return run, sent


@pytest.mark.parametrize("reference", [
    r"\u0063alcular()", r"obj.\u0063alcular()", r"calc\uu0075lar()",
    r"método `\u0063alcular`", r"\u0063alcular() em src/contas/Total.java", r'"\u0063alcular()"',
])
def test_cli_rejects_escaped_java_method_without_sending(java_escaped_method, capsys, reference):
    run, sent = java_escaped_method
    assert run(f"Confira {reference}.", 3200) == 1
    assert "Use o identificador como lido pelo JDK, sem escape" in capsys.readouterr().err
    assert not sent


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_cli_selects_escaped_java_declaration_by_decoded_name(java_escaped_method, capsys):
    run, sent = java_escaped_method
    assert run("Confira calcular().", 3200) == 0
    assert json.loads(capsys.readouterr().out)["selected"] == [PATH]
    prompt, = sent
    assert r"\u0063alcular()" in prompt and "fora do recorte" not in prompt


@pytest.mark.parametrize(("question", "expected"), [
    (r'Confira "src\u0063alcular\Total.java".', (("src/u0063alcular/Total.java",), ())),
    (r"Confira src\u0063alcular\Total.java.", (("src/u0063alcular/Total.java",), ())),
    (r"Explique o escape \u0063 de Java.", ((), ())),
    (r"Confira obj.u0063alcular().", ((), ("u0063alcular",))),
    (r"Confira método `\u006Z`.", ((), ())),
])
def test_question_target_requires_complete_escape_in_method_syntax(question, expected):
    assert conversation._question_target(question) == expected


def test_question_target_keeps_quoted_windows_path_with_escaped_call_like_name():
    question = r'Confira o arquivo "src\u0063alcular().json" e o método `calcular`.'
    assert conversation._question_target(question) == (("src/u0063alcular().json",), ("calcular",))


def test_question_target_keeps_escape_check_outside_quoted_windows_path():
    question = r'Confira o arquivo "src\u0063alcular().json" e \u0063alcular().'
    with pytest.raises(ValueError, match="identificador como lido pelo JDK"):
        conversation._question_target(question)


def test_question_target_does_not_join_method_notation_across_path():
    question = r'Confira o método "src\u0063alcular().json" `rotulo`.'
    assert conversation._question_target(question) == (("src/u0063alcular().json",), ())


@pytest.mark.parametrize(("question", "expected"), [
    ('Confira o arquivo "src/Exemplo().java".', (("src/Exemplo().java",), ())),
    ('Confira calcular() no arquivo "src/Exemplo().java".', (("src/Exemplo().java",), ("calcular",))),
    ("Confira A.java$total() no arquivo A.java.", (("A.java",), ("java$total",))),
])
def test_question_target_distinguishes_method_calls_from_quoted_paths(question, expected):
    assert conversation._question_target(question) == expected


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
@pytest.mark.parametrize(("question", "budget", "lines"), [
    ('Confira o arquivo "src/Exemplo().java".', 32000, ()),
    ('Confira calcular() no arquivo "src/Exemplo().java".', 3200, (1, 2)),
])
def test_conversation_keeps_quoted_java_path_with_parentheses(java_cli, tmp_path, question, budget, lines):
    repo, _, sent = java_cli
    path = "src/Exemplo().java"
    source = "class Exemplo {\n    int calcular() { return 42; }\n}\n" + "// fora do recorte\n" * 180
    fixture_repository(repo, {path: source}, "Java path with parentheses")
    scope = conversation.GitScope(repo, "src", tmp_path / "profile")
    confirmed = []

    def confirm(context):
        assert not sent
        confirmed.append((context.paths, context.lines))
        return True

    result = conversation.Conversation().ask(question, conversation.ChatSettings(budget=budget),
                                            scope, confirm=confirm)
    assert result["selected"] == [path] and confirmed == [((path,), lines)]
    prompt, = sent
    assert len(prompt.encode("utf-8")) == result["prompt_bytes"] <= budget
    if lines:
        assert envelope.blocks(prompt, (path,))[path].rows == {1: "class Exemplo {",
                                                              2: "    int calcular() { return 42; }"}
    else:
        assert json.loads(prompt.splitlines()[-2]) == {path: source}


def test_conversation_sends_authorized_quoted_windows_path_with_call_like_name(java_cli, tmp_path):
    repo, _, sent = java_cli
    path = "src/u0063alcular().json"
    fixture_repository(repo, {path: '{"fixture":42}\n'}, "Quoted scoped Windows path")
    scope = conversation.GitScope(repo, path, tmp_path / "profile", include_config=True)
    confirmed = []

    def confirm(context):
        confirmed.append(context.paths)
        return True

    result = conversation.Conversation().ask(r'Confira o arquivo "src\u0063alcular().json".',
                                            conversation.ChatSettings(), scope, confirm=confirm)
    assert result["selected"] == [path] and confirmed == [(path,)]
    prompt, = sent
    assert '|{"fixture":42}' in prompt


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_cli_preserves_qualified_java_identifier_when_path_prefix_matches(java_cli, capsys):
    repo, run, sent = java_cli
    path = "src/A.java"
    source = """class A {
    int java$total() { return 42; }
    int $total() { return 91; }
}
"""
    fixture_repository(repo, {path: source + "// fora do recorte\n" * 180}, "Java target and path prefix overlap")
    assert run("Confira A.java$total() no arquivo A.java.", 3200) == 0
    assert json.loads(capsys.readouterr().out)["selected"] == [path]
    prompt, = sent
    assert "java$total() { return 42; }" in prompt
    assert "return 91;" not in prompt


def test_unscoped_conversation_preserves_escaped_call_as_prose(tmp_path, monkeypatch):
    sent = []

    def complete(prompt, model, blue, **kwargs):
        sent.append(prompt)
        return "Java.", None

    monkeypatch.setattr(providers.codex, "complete", complete)
    conversation.Conversation().ask(r'Explique o literal "\u0063alcular()".', conversation.ChatSettings(),
                                    data_dir=tmp_path / "profile")
    prompt, = sent
    assert r"\\u0063alcular()" in prompt


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_cli_does_not_claim_unique_java_method_when_a_candidate_has_syntax_errors(java_cli, capsys):
    repo, run, sent = java_cli
    broken = "src/contas/Outro.java"
    fixture_repository(repo, {PATH: SOURCE, broken: "class Outro { int calcular() { return 2; } int erro = ; }"},
                       "Java syntax error")
    assert run("Confira calcular().") == 1
    assert "sintaxe" in capsys.readouterr().err
    assert not sent
    assert run(f"Confira calcular() em {broken}.") == 1
    assert "sintaxe" in capsys.readouterr().err
    assert not sent
    assert run(f"Confira calcular() em {PATH}.") == 0
    assert json.loads(capsys.readouterr().out)["selected"] == [PATH]
    assert len(sent) == 1


def test_incomplete_nested_java_keeps_the_file_but_does_not_claim_a_method(java_cli, monkeypatch, capsys):
    repo, run, sent = java_cli
    file = "src/Probe.java"
    source = "class Probe {\n int sample() { return 1; }\n" + "class A {\n" * 1200
    fixture_repository(repo, {file: source}, "Incomplete nested classes")
    monkeypatch.setattr(java_context, "select", lambda *a, **k: "java")
    monkeypatch.setattr(java_context, "capture", lambda *a, **k: pytest.fail("unnecessary JVM"))
    assert run(f"Confira sample() em {file}.") == 1
    assert "sintaxe" in capsys.readouterr().err and not sent
    assert run(f"Explique `sample` em `{file}`") == 0
    assert json.loads(capsys.readouterr().out)["selected"] == [file]
    prompt, = sent
    assert prompt.count("class A {") == 1200 and "return 1;" in prompt


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_java_named_target_matches_declaration_and_keeps_overloads(java_repo, monkeypatch):
    from anaconda_harness.java_context import find_methods

    repo, profile = java_repo
    indexes = find_methods({PATH: SOURCE, "src/Exemplo.java": 'class Exemplo { String s = "calcular()"; }'},
                           ("calcular", "misturar"), repo)
    assert indexes[PATH]["calcular"] == [(6, 8), (10, 12)]
    assert indexes["src/Exemplo.java"] == {}
    assert "misturar" not in indexes[PATH]

    sent = []
    def fake_submit(prompt, settings, **kwargs):
        sent.append(prompt.sources)
        return "Proposta Java.", None, {}

    monkeypatch.setattr(conversation.Prompt, "submit", fake_submit)
    ctx = conversation.GitScope(repo, "src", profile)
    result = conversation.Conversation().ask("Confira calcular()", conversation.ChatSettings(), ctx,
                                              confirm=lambda _: True)
    assert result["selected"] == [PATH]
    assert _asks_for_java(sent[0].text)


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_java_ambiguous_method_needs_a_file_and_preview_keeps_original_lines(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    padding = "".join(f"    // comentário {i}\n" for i in range(120))
    source = SOURCE.replace("    // misturar()", padding + "    // misturar()")
    fixture_repository(repo, {PATH: source, "src/outra/Total.java": SOURCE.replace("package contas", "package outra")},
                       "Java ambiguity")
    scope = conversation.GitScope(repo, "src", tmp_path / "profile")
    chat = conversation.Conversation()
    sent = []
    def fake_submit(prompt, *_args, **_kwargs):
        sent.append(prompt)
        return "Proposta Java.", None, {}

    monkeypatch.setattr(conversation.Prompt, "submit", fake_submit)
    with pytest.raises(ValueError, match="ambíguo"):
        chat.ask("Confira calcular()", conversation.ChatSettings(), scope, confirm=lambda _: True)
    question = f"Confira o método `calcular` em {PATH}"
    settings = conversation.ChatSettings(budget=2600)
    with pytest.raises(ValueError, match="(?i)cancelado"):
        chat.ask(question, settings, scope, confirm=lambda _: False)
    assert not sent
    result = chat.ask(question, settings, scope, confirm=lambda _: True)
    prompt, = sent
    assert result["selected"] == [PATH] and result["prompt_bytes"] <= settings.budget
    observed = envelope.blocks(prompt.sources.text, (PATH,))[PATH].rows
    assert observed[1] == "package contas;" and observed[2] == "import java.math.BigDecimal;"
    assert observed[127] == "        return BigDecimal.ONE;"
    assert observed[131] == "        return BigDecimal.valueOf(unidades);"
    assert "comentário" not in prompt.sources.text


@pytest.mark.skipif(not shutil.which("javac"), reason="JDK indisponível")
def test_java_proposal_compiles_in_isolation(tmp_path):
    source = tmp_path / "Total.java"
    source.write_text(SOURCE.replace("BigDecimal.ONE", "BigDecimal.ZERO"), encoding="utf-8")
    compiled = tmp_path / "output"
    compiled.mkdir()
    process = subprocess.run([shutil.which("javac"), "-J-Xmx128m", "-proc:none", "-encoding",
                              "UTF-8", "-d", str(compiled), str(source)], cwd=tmp_path,
                             capture_output=True, timeout=30)
    assert process.returncode == 0, process.stderr.decode("utf-8", errors="replace")
    assert (compiled / "contas/Total.class").is_file()


def test_find_methods_rejects_spans_past_the_last_physical_line(monkeypatch):
    from anaconda_harness import java_context

    source = ("class Sample { void sample() {} }\n/* fim */").ljust(100)
    assert len(source) == 100 and len(source.splitlines()) == 2
    monkeypatch.setattr(java_context, "select", lambda *_args, **_kwargs: "java")
    monkeypatch.setattr(java_context, "capture",
                        lambda _argv, _work, _payload, read, *_args, **_kwargs:
                        read(io.BytesIO(b"0\tsample\t40\t40\n")))
    assert java_context.find_methods({"Sample.java": source}, ("sample",), ".") is None


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
@pytest.mark.parametrize("others", [{}, {"src/Bom.java": "class Bom { int g() { return 1; } }\n"}], ids=["alone", "with-valid"])
def test_broken_java_file_only_blocks_names_that_it_may_declare(java_cli, capsys, others):
    """One template or fixture with a syntax error must not refuse every question about the other files."""
    repo, run, sent = java_cli
    fixture_repository(repo, {"src/total.py": "def somar(a, b):\n    return a + b\n",
                              "src/Quebrado.java": "class Quebrado {\n  int outro( { return 1; }\n", **others}, "Broken Java")
    assert run("Por que somar() falha?") == 0
    prompt, = sent
    assert "return a + b" in prompt and "Quebrado" not in prompt
    capsys.readouterr()
    assert run("Por que outro() falha?") == 1
    assert "erro de sintaxe" in capsys.readouterr().err and len(sent) == 1
