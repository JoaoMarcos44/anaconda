"""Exercise scoped Java investigations with committed, inert fixtures."""
import hashlib
import json
import shutil

import pytest

from anaconda_harness import providers
from anaconda_harness import cli, conversation, envelope, terminal
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.ledger import recent_attempts
from anaconda_harness.policy import set_policy

from tests.java_support import PATH, SIGNATURE_PATH, SIGNATURE_SOURCE, SOURCE, _asks_for_java
from tests.java_support import java_cli as java_cli, java_repo as java_repo


def test_cli_sends_java_evidence_and_keeps_original_file(java_repo, monkeypatch):
    repo, profile = java_repo
    sent = []
    proposal = SOURCE.replace("BigDecimal.ONE", "BigDecimal.ZERO")

    def complete(prompt, model, blue, **kwargs):
        sent.append(prompt)
        return proposal, None

    monkeypatch.setattr(providers.codex, "complete", complete)
    answer = []
    args = ["--repo", str(repo), "--scope", "src", "--ledger-dir", str(profile),
            "--authorized", "--format", "json", "--prompt", f"Reescreva calcular() em {PATH}."]
    assert cli.main(args, on_json=answer.append) == 0
    assert answer[0]["answer"] == proposal and answer[0]["selected"] == [PATH]
    prompt, = sent
    assert _asks_for_java(prompt) and "return BigDecimal.ONE;" in prompt
    assert (repo / PATH).read_text(encoding="utf-8") == SOURCE


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_cli_suggests_java_method_when_file_exceeds_budget(tmp_path, monkeypatch, capsys):
    repo = tmp_path / "repo"
    source = SOURCE + "// comentário fora do método\n" * 120
    fixture_repository(repo, {PATH: source}, "Java prompt budget")
    sent = []

    def complete(prompt, model, blue, **kwargs):
        sent.append(prompt)
        return "Proposta Java.", None

    monkeypatch.setattr(providers.codex, "complete", complete)
    args = ["--repo", str(repo), "--scope", "src", "--ledger-dir", str(tmp_path / "profile"),
            "--budget-bytes", "2600", "--format", "json"]
    assert cli.main([*args, "--authorized", "--prompt", f"Confira tudo em {PATH}."]) == 1
    assert not sent
    assert "nomeDoMetodo()" in capsys.readouterr().err

    assert cli.main([*args, "--prompt", f"Confira calcular() em {PATH}."]) == 1
    assert not sent
    for question in (f"Confira calcular() em {PATH}.", f"Confira calcular em {PATH}."):  # the file declares this word
        assert cli.main([*args, "--authorized", "--prompt", question]) == 0
        prompt = sent.pop()
        assert len(prompt.encode("utf-8")) <= 2600
        assert "return BigDecimal.ONE;" in prompt and "comentário fora do método" not in prompt


def test_named_java_file_remains_usable_without_a_jdk(java_repo, monkeypatch):
    repo, profile = java_repo
    monkeypatch.setattr("anaconda_harness.java_context.find_methods", lambda *_: None)
    monkeypatch.setattr(conversation.Prompt, "submit", lambda *_args, **_kwargs: ("Java.", None, {}))
    chat = conversation.Conversation()
    scope = conversation.GitScope(repo, "src", profile)
    settings = conversation.ChatSettings()
    with pytest.raises(ValueError, match="JDK"):
        chat.ask("Confira calcular()", settings, scope, confirm=lambda _: True)
    assert chat.ask(f"Confira calcular() em {PATH}", settings, scope,
                    confirm=lambda _: True)["selected"] == [PATH]


def test_conversation_sends_java_excerpt_and_drops_candidates_when_history_grows(tmp_path, monkeypatch, capsys):
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    path = "src/Alvo.java"
    source = """package demo;
import java.lang.Math;
class Alvo {
    static int calcular() { return Math.abs(auxiliar()); }
    private static int auxiliar() { return -42; }
}
""" + "// linha alheia ao recorte\n" * 950
    fixture_repository(repo, {path: source}, "Java excerpt follow-up")
    calls, sent, confirms = [], [], []

    def find_methods(files, names, root):
        calls.append((files, names, root))
        return {path: {"-": [(1, 2)], "calcular": [(4, 4)], "+": [(5, 5)]}}

    def complete(prompt, *_args, **_kwargs):
        sent.append(prompt)
        return "Java.", None

    monkeypatch.setattr("anaconda_harness.java_context.find_methods", find_methods)
    monkeypatch.setattr(providers.codex, "complete", complete)
    monkeypatch.setattr("builtins.input", lambda _: "sim")
    chat = conversation.Conversation()
    session = terminal.Session(data_dir=profile)
    scope = conversation.GitScope(repo, "src", profile)
    settings = conversation.ChatSettings()
    first = f"Confira calcular() em {path}."

    def message(role, content):
        return json.dumps({"role": role, "content": content}, ensure_ascii=False, separators=(",", ":"))

    def confirm(context):
        confirms.append((context.paths, context.lines, context.text))
        return session.confirm_sources(context)

    first_result = chat.ask(first, settings, scope, confirm=confirm)
    expanded, base = chat.context, chat.context.base_context
    assert expanded.lines == (1, 2, 4, 5) and base.lines == (1, 2, 4)
    assert "linha alheia ao recorte" not in expanded.text
    assert sent == ["\n".join((settings.instructions, expanded.text, message("user", first)))]
    assert confirms == [((path,), (1, 2, 4, 5), expanded.text)]
    preview = capsys.readouterr().out
    assert "Selected lines: 1, 2, 4, 5" in preview
    assert "The size limit may restrict the request to part of these lines." in preview
    first_receipt, = recent_attempts(profile, first_result["attempt_id"])
    assert first_receipt["selection_id"] == hashlib.sha256(expanded.text.encode("utf-8")).hexdigest()

    pair = len(message("user", first).encode("utf-8")) + len(message("assistant", "Java.").encode("utf-8")) + 2
    assert expanded.size_bytes - base.size_bytes > pair
    room = (settings.budget - len(settings.instructions.encode("utf-8")) - base.size_bytes - 2 - pair
            - len(message("user", "").encode("utf-8")))
    follow = "Explique o resultado para a amostra: " + "1, 2, 3, " * 4000
    follow = follow[:room]

    def unexpected_read(*_):
        pytest.fail("A pergunta seguinte deve reutilizar a fonte já autorizada")

    monkeypatch.setattr("anaconda_harness.snapshot.read_inventory", unexpected_read)
    result = chat.ask(follow, settings, scope, confirm=confirm)
    assert len(confirms) == 1
    assert calls == [({path: source}, ("calcular",), repo.resolve())]
    assert (chat.builds, chat.hits) == (1, 1)
    assert envelope.blocks(sent[1], (path,))[path].rows == {n: source.splitlines()[n - 1] for n in (1, 2, 4)}
    assert envelope.AUXILIARY not in sent[1]
    assert json.loads(sent[1].splitlines()[-3])["content"] == first
    assert json.loads(sent[1].splitlines()[-1])["content"] == follow
    receipt, = recent_attempts(profile, result["attempt_id"])
    assert receipt["selection_id"] == hashlib.sha256(base.text.encode("utf-8")).hexdigest()
    assert result["selected"] == [path]
    assert result["prompt_bytes"] == len(sent[1].encode("utf-8")) <= settings.budget

    chat.ask("Qual o valor?", settings, scope, confirm=confirm)
    assert expanded.text in sent[2]
    assert len(confirms) == len(calls) == 1


@pytest.mark.parametrize(("question", "has_jdk", "padding"), [
    ("Confira Alvo.java.", True, 400),
    ("Confira calcular() em Alvo.java.", False, 400),
    ("Confira calcular() em Alvo.java e Outro.java.", True, 400),
    ("Confira calcular().", True, 400),
    ("Confira o método `Alvo.calcular` em Alvo.java.", True, 400),
    ("Confira calcular() em Alvo.java.", True, 0),
])
def test_java_full_file_fallback_scope(tmp_path, monkeypatch, question, has_jdk, padding):
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    path = "src/Alvo.java"
    source = "class Alvo {\n    int calcular() { return 42; }\n}\n" + "// alheia\n" * padding
    fixture_repository(repo, {path: source, "src/Outro.java": "class Outro {}\n"}, "Java fallback controls")

    def find_methods(files, names, _root):
        if has_jdk:
            return {file: {names[0]: [(2, 2)]} if file == path else {} for file in files}
        return None

    monkeypatch.setattr("anaconda_harness.java_context.find_methods", find_methods)
    revision = conversation.GitScope(repo, "src", profile).revision()
    target = conversation._question_target(question)
    context = conversation._build_context(revision, 32_000, target)
    assert context.base_context is None
    if ".calcular" in question or question == "Confira calcular().":
        # R7/R5: without the language sentence the 3-line whole file is no larger than the excerpt, so an
        # unpadded file goes whole (lean, numbered) below.
        assert context.lines == (2,)
    elif context.lines:
        # Full-file fallback retains comments and skips the standalone closing brace.
        assert context.lines == (1, 2, *range(4, 4 + padding)) and " (arquivo)\n" in context.text
    else:
        assert json.loads(context.text.splitlines()[-1])[path] == source


OWNER_PATH = "src/Externa.java"
OWNER_SOURCE = """package exemplo;
class Externa {
    static int calcular() { return auxiliar(); }
    private static int auxiliar() { return 90; }
    static class Interna {
        int calcular() { return 42; }
        int calcular(int n) { return n + 43; }
    }
}
"""


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
@pytest.mark.parametrize(("question", "expected"), [
    ("Confira o método `Externa.Interna.calcular` em Externa.java.", [1, 2, 5, 6, 7]),
    ("Confira o metodo `Externa.calcular`.", [1, 2, 3, 4]),
    ("Confira o method `Externa.Interna.calcular`.", [1, 2, 5, 6, 7]),
    ("Confira o método `Externa.Int€rna.calcular`.", [1, 2, 5, 6, 7]),
])
def test_cli_qualified_java_method_selects_exact_owner_even_when_full_file_fits(java_cli, question, expected):
    repo, run, sent = java_cli
    source = OWNER_SOURCE.replace("Interna", "Int€rna") if "Int€rna" in question else OWNER_SOURCE
    fixture_repository(repo, {OWNER_PATH: source}, "Java method owners")
    assert run(question) == 0
    prompt, = sent
    evidence = envelope.blocks(prompt, (OWNER_PATH,))[OWNER_PATH]
    assert evidence.rows == {line: source.splitlines()[line - 1] for line in expected}
    assert not evidence.meta


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_cli_qualified_java_method_rejects_missing_owner_and_file_collision(java_cli, capsys):
    repo, run, sent = java_cli
    fixture_repository(repo, {OWNER_PATH: OWNER_SOURCE,
                              "src/Other.java": OWNER_SOURCE.replace("package exemplo;", "package outro;")},
                       "Java owner collision")
    assert run("Confira o método `Ausente.calcular` em Externa.java.") == 1
    assert "ausente" in capsys.readouterr().err
    assert run("Confira o método `exemplo.Externa.calcular` em Externa.java.") == 1
    assert "ausente" in capsys.readouterr().err
    assert run("Confira o método `Externa.Interna.calcular`.") == 1
    assert "ambíguo" in capsys.readouterr().err
    assert not sent
    assert run("Confira o método `Externa.Interna.calcular` em Externa.java.") == 0
    assert len(sent) == 1


def test_cli_qualified_java_method_requires_jdk_even_when_file_is_explicit(java_cli, monkeypatch, capsys):
    repo, run, sent = java_cli
    fixture_repository(repo, {OWNER_PATH: OWNER_SOURCE}, "Java owner without JDK")
    monkeypatch.setattr("anaconda_harness.java_context.find_methods", lambda *_: None)
    assert run("Confira o método `Externa.calcular` em Externa.java.") == 1
    assert "JDK" in capsys.readouterr().err
    assert not sent


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
@pytest.mark.parametrize(("second_declaration", "qualified"), [
    ("class Dupe { int calcular(int i) { return i; } }", "Dupe.calcular"),
    ("class Dupe {}", "Dupe.calcular"),
    ("class Dupe {}", "Dupe.Interna.calcular"),
])
def test_cli_qualified_java_method_rejects_repeated_owner(java_cli, capsys, second_declaration, qualified):
    repo, run, sent = java_cli
    path = "src/Dupe.java"
    first = "class Dupe {"
    if ".Interna." in qualified:
        first += " static class Interna { int calcular() { return 1; } } }"
    else:
        first += " int calcular() { return 1; } }"
    fixture_repository(repo, {path: first + "\n" + second_declaration + "\n"
                              + "record Outro(int n) { int dobro() { return n * 2; } }\n"}, "Duplicate Java owner")
    assert run(f"Confira o método `{qualified}` em Dupe.java.") == 1
    assert "classe declarante duplicada" in capsys.readouterr().err
    assert not sent
    assert run("Confira o método `Outro.dobro` em Dupe.java.") == 0
    assert run("Confira calcular() em Dupe.java.") == 0
    assert len(sent) == 2


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_cli_qualified_java_method_cannot_hide_duplicate_owner_behind_another_file(java_cli, capsys):
    repo, run, sent = java_cli
    fixture_repository(repo, {
        "src/Dupe.java": "class Dupe {} class Dupe {}\n",
        "src/Valida.java": "class Dupe { int calcular() { return 1; } }\n",
    }, "Same Java owner in another file")
    assert run("Confira o método `Dupe.calcular`.") == 1
    assert "classe declarante duplicada" in capsys.readouterr().err
    assert not sent
    assert run("Confira o método `Dupe.calcular` em Valida.java.") == 0
    assert len(sent) == 1


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_cli_qualified_java_method_ignores_local_and_anonymous_type_declarations(java_cli):
    repo, run, sent = java_cli
    source = """class Fora {
    static class Dupe {
        int calcular() { return 1; }
    }
    void f() {
        class Dupe { int calcular() { return 91; } }
        Object x = new Object() { int calcular() { return 92; } };
    }
}
"""
    fixture_repository(repo, {"src/Fora.java": source}, "Java lexical owner boundaries")
    assert run("Confira o método `Fora.Dupe.calcular` em Fora.java.") == 0
    assert envelope.blocks(sent[0], ("src/Fora.java",))["src/Fora.java"].rows == {
        line: source.splitlines()[line - 1] for line in (1, 2, 3)}


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_conversation_confirms_only_qualified_java_lines_before_sending(java_cli, tmp_path):
    repo, _, sent = java_cli
    fixture_repository(repo, {OWNER_PATH: OWNER_SOURCE}, "Qualified Java consent")
    source = conversation.GitScope(repo, "src", tmp_path / "profile")
    chat = conversation.Conversation()
    settings = conversation.ChatSettings()
    question = "Confira o método `Externa.Interna.calcular` em Externa.java."
    confirmed = []

    def deny(context):
        confirmed.append((context.paths, context.lines))
        return False

    with pytest.raises(ValueError, match="(?i)cancelado"):
        chat.ask(question, settings, source, confirm=deny)
    assert not sent and confirmed == [((OWNER_PATH,), (1, 2, 5, 6, 7))]
    assert chat.ask(question, settings, source, confirm=lambda _: True)["selected"] == [OWNER_PATH]
    assert len(sent) == 1


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
@pytest.mark.parametrize(("reference", "name"), [
    ("method `Conta.debitar(int)`", "Conta.debitar"),
    ("método `Conta.debitar(double)`", "Conta.debitar"),
    ("método `Conta.ausente(int)`", "Conta.ausente"),
    ("method Conta.debitar(int)", "Conta.debitar"),
    ("Conta.debitar(int)", "Conta.debitar"),
    ("Conta.debitar(String)", "Conta.debitar"),
    ("method `Conta.debitar(URL)`", "Conta.debitar"),
    ("método `Conta.debitar(java.util.List<String> itens)`", "Conta.debitar"),
    ("method `Conta.debitar(@Valid(true) String valor)`", "Conta.debitar"),
    pytest.param("method `Conta.debitar(\n    int valor\n)`", "Conta.debitar", id="multiline-typed"),
])
def test_java_parameterized_signature_never_reuses_approved_selection(java_cli, tmp_path, reference, name):
    repo, _, sent = java_cli
    fixture_repository(repo, {SIGNATURE_PATH: SIGNATURE_SOURCE}, "Java signature in conversation")
    profile = tmp_path / "profile"
    scope = conversation.GitScope(repo, "src", profile)
    chat = conversation.Conversation()
    previews = []

    def confirm(context):
        previews.append(context)
        return True

    first = chat.ask(f"Confira o método `Conta.calcular` em {SIGNATURE_PATH}.",
                     conversation.ChatSettings(), scope, confirm=confirm)
    original_context = chat.context
    receipt, = recent_attempts(profile, first["attempt_id"])
    assert receipt["selection_id"] == hashlib.sha256(previews[0].text.encode("utf-8")).hexdigest()
    assert len(sent) == len(previews) == len(recent_attempts(profile)) == 1

    with pytest.raises(ValueError, match="assinatura") as error:
        chat.ask(f"Confira o {reference}.", conversation.ChatSettings(), scope, confirm=confirm)
    assert f"método `{name}`" in str(error.value) and "sem parênteses" in str(error.value)
    assert len(sent) == len(previews) == len(recent_attempts(profile)) == 1
    assert chat.context is original_context and len(chat.history) == 1

    second = chat.ask(f"Confira o método `Conta.debitar` em {SIGNATURE_PATH}.",
                      conversation.ChatSettings(), scope, confirm=confirm)
    assert len(sent) == len(previews) == len(recent_attempts(profile)) == 2
    assert previews[0].lines == (1, 2) and previews[1].lines == (1, 3, 4)
    receipt, = recent_attempts(profile, second["attempt_id"])
    assert receipt["selection_id"] == hashlib.sha256(previews[1].text.encode("utf-8")).hexdigest()
    assert previews[1].text in sent[1] and "return 1;" not in previews[1].text


@pytest.mark.parametrize(("scope_path", "question"), [
    ("src", "Confira o method `Conta.debitar(int)` em src/Conta.java."),
    (SIGNATURE_PATH, "Confira o método `Conta.ausente(String)`."),
    ("src", "Confira o método `Conta.debitar(int)` em src/Conta.java usando src/referencia.py."),
    ("src", "Confira o método `Conta.debitar(int)`."),
])
def test_java_parameterized_signature_stops_before_initial_consent_or_receipt(
    java_cli, tmp_path, scope_path, question
):
    repo, _, sent = java_cli
    fixture_repository(repo, {SIGNATURE_PATH: SIGNATURE_SOURCE, "src/referencia.py": "def debitar(x): return x\n"},
                       "Initial Java signature")
    profile = tmp_path / "profile"
    confirmations = []
    with pytest.raises(ValueError, match="assinatura"):
        conversation.Conversation().ask(question, conversation.ChatSettings(),
                                        conversation.GitScope(repo, scope_path, profile),
                                        confirm=lambda context: confirmations.append(context) or True)
    assert not confirmations and not sent and not recent_attempts(profile)


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_java_signature_guard_keeps_calls_and_explicit_python_target(java_cli, tmp_path):
    repo, _, sent = java_cli
    python_path = "src/conta.py"
    fixture_repository(repo, {SIGNATURE_PATH: SIGNATURE_SOURCE, python_path: "def debitar(valor): return valor\n"},
                       "Java signature controls")
    profile = tmp_path / "profile"
    scope = conversation.GitScope(repo, "src", profile)
    chat = conversation.Conversation()
    previews = []

    def confirm(context):
        previews.append(context)
        return True

    chat.ask(f"Confira o método `Conta.calcular` em {SIGNATURE_PATH}.",
             conversation.ChatSettings(), scope, confirm=confirm)
    follow_ups = (
        "O que acontece em Conta.debitar(valor)?",
        "E em Conta.debitar(10)?",
        "E em Conta.debitar(VALOR_MAXIMO)?",
        "E em Conta.debitar(Conta.LIMITE)?",
        "E em Conta.debitar(Integer.MAX_VALUE)?",
        "E em Conta.debitar(\n    VALOR_MAXIMO\n)?",
        'E em Conta.debitar("valor")?',
    )
    for question in follow_ups:
        chat.ask(question, conversation.ChatSettings(), scope, confirm=confirm)
    assert len(previews) == 1 and len(sent) == len(recent_attempts(profile)) == 1 + len(follow_ups)

    result = chat.ask(f"Confira o método `Conta.debitar(int)` em {python_path}.",
                      conversation.ChatSettings(), scope, confirm=confirm)
    assert result["selected"] == [python_path]
    assert len(previews) == 2 and len(sent) == len(recent_attempts(profile)) == 2 + len(follow_ups)
    assert "def debitar(valor)" in sent[-1]


def test_java_signature_guard_does_not_treat_quoted_path_as_method(java_cli, tmp_path):
    repo, _, sent = java_cli
    path = "src/Conta(int).java"
    fixture_repository(repo, {path: SIGNATURE_SOURCE}, "Java path with parameter-like name")
    profile = tmp_path / "profile"
    previews = []
    result = conversation.Conversation().ask(f'Confira o arquivo "{path}".', conversation.ChatSettings(),
                                             conversation.GitScope(repo, "src", profile),
                                             confirm=lambda context: previews.append(context) or True)
    assert result["selected"] == [path] and len(previews) == len(sent) == len(recent_attempts(profile)) == 1


def test_question_target_keeps_plain_qualified_calls_and_function_keyword():
    assert conversation._question_target("Confira obj.calcular() e a função `obj.calcular`.") == ((), ("calcular",))
    assert conversation._question_target("Confira o método `Externa.java`.") == ((), ("Externa.java",))
    assert conversation._question_target("Confira `Externa.java`.") == (("Externa.java",), ())


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_cli_plain_java_call_still_matches_by_method_name(java_cli):
    repo, run, sent = java_cli
    fixture_repository(repo, {OWNER_PATH: OWNER_SOURCE + "// fora do recorte\n" * 180}, "Plain Java call")
    assert run("Confira obj.calcular() em Externa.java.", 3200) == 0
    assert list(envelope.blocks(sent[0], (OWNER_PATH,))[OWNER_PATH].rows) == [1, 2, 3, 4, 5, 6, 7]


def test_question_target_rejects_unicode_escape_in_qualified_java_method():
    with pytest.raises(ValueError, match="sem escape Unicode"):
        conversation._question_target(r"Confira o método `Externa.\u0063alcular`.")


@pytest.fixture
def java_helpers(java_cli):
    repo, run, sent = java_cli
    source = """package contas;
class Total {
    public static int calcular() {
        // comentario()
        String exemplo = "literal()";
        return auxiliar() + Outra.externo() + duplicado();
    }
    private static int auxiliar() {
        // {padding}
        return segundoNivel();
    }
    private static int segundoNivel() { return 901; }
    private static int comentario() { return 902; }
    private static int literal() { return 903; }
    private static int externo() { return 904; }
    private static int duplicado() { return 905; }
    private static int duplicado(int valor) { return valor; }
}
class Outra {
    static int externo() { return 906; }
    private static int auxiliar() { return 907; }
}
""".replace("{padding}", "contexto auxiliar " * 24)
    fixture_repository(repo, {PATH: source + "// fora do recorte\n" * 180}, "Direct Java method dependencies")
    return run, sent


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_java_excerpt_includes_direct_callees_at_depth_one(java_helpers, capsys):
    run, sent = java_helpers
    assert run(f"Confira calcular() em {PATH}.", 3500) == 0
    assert json.loads(capsys.readouterr().out)["selected"] == [PATH]
    prompt, = sent
    assert "private static int auxiliar()" in prompt and "return segundoNivel();" in prompt
    # Direct callees, including the arity-compatible overload and the referenced class, join the closure.
    assert all(f"return {value};" in prompt for value in (905, 906))
    assert all(f"return {value};" not in prompt for value in range(901, 905))
    assert "return valor;" not in prompt
    assert "fora do recorte" not in prompt


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_java_excerpt_never_drops_its_closure_to_fit_the_budget(java_helpers, capsys):
    run, sent = java_helpers
    assert run(f"Confira calcular() em {PATH}.", 2400) == 1
    assert "orçamento" in capsys.readouterr().err
    assert not sent


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_java_literal_field_stays_in_the_closure_and_only_its_note_is_optional(java_cli, tmp_path):
    repo, _, sent = java_cli
    source = """package contas;
class Total {
    private static final int PADRAO = 7;
    static Object padrao() {
        return PADRAO;
    }
}
""" + "// fora do recorte\n" * 300
    fixture_repository(repo, {PATH: source}, "Java literal field context")
    scope = conversation.GitScope(repo, "src", tmp_path / "profile")
    question = f"Confira padrao() em {PATH}."
    chat = conversation.Conversation()
    previews = []

    def confirm(preview):
        previews.append(preview)
        return True

    settings = conversation.ChatSettings(budget=3500)
    with pytest.raises(ValueError, match="(?i)cancelado"):
        chat.ask(question, settings, scope, confirm=lambda _: False)
    assert not sent

    chat.ask(question, settings, scope, confirm=confirm)
    expanded, = previews
    assert expanded.lines == (1, 2, 3, 4, 5)  # C4 omits standalone closing braces.
    assert expanded.text in sent[0]
    data = envelope.blocks(expanded.text, expanded.paths)[expanded.paths[0]]
    assert data.meta == (envelope.FIELDS + "3-3",)
    base = expanded.base_context
    assert base.lines == expanded.lines and "PADRAO = 7" in base.text
    base_budget = conversation.Prompt(settings.instructions, base, [{"role": "user", "content": question}]).size()
    result = conversation.Conversation().ask(
        question, conversation.ChatSettings(budget=base_budget), scope, confirm=confirm,
    )
    assert previews[1].text == base.text and base.text in sent[1]
    assert "field_candidate_lines" not in sent[1]
    assert result["prompt_bytes"] == base_budget


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_conversation_reuses_approved_java_subset_after_history_cannot_make_room(java_cli, tmp_path, monkeypatch, capsys):
    repo, _, sent = java_cli
    path = "src/Alvo.java"
    source = """package demo;
class Alvo {
    public static int calcular() {
        return auxiliar();
    }
    private static int auxiliar() {
        return 42;
    }
}
"""
    fixture_repository(repo, {path: source + "// linha alheia ao recorte\n" * 180}, "Java subset budget")
    profile = tmp_path / "profile"
    scope = conversation.GitScope(repo, "src", profile)
    first = "Confira calcular() em Alvo.java."
    follow = "Na mesma análise, explique o valor retornado quando a operação termina normalmente."
    chat = conversation.Conversation()
    # Set the exact boundary from an offline preview so changes to the guide cannot shift it.
    preview = chat.preview(first, conversation.ChatSettings(budget=3500), scope)
    assert preview.prompt_bytes <= 2171
    settings = conversation.ChatSettings(budget=preview.prompt_bytes)
    assert not sent and chat.context is None
    confirms = []
    session = terminal.Session(data_dir=profile)
    monkeypatch.setattr("builtins.input", lambda _: "sim")

    def confirm(context):
        confirms.append(context.lines)
        return session.confirm_sources(context)

    assert chat.ask(first, settings, scope, confirm=confirm)["prompt_bytes"] == settings.budget
    expanded = chat.context
    assert confirms == [(1, 2, 3, 4, 6, 7)]
    assert envelope.AUXILIARY in sent[0]
    assert "The size limit may restrict the request to part of these lines." in capsys.readouterr().out

    def unexpected_build(*_):
        pytest.fail("A recuperação do recorte não deve reler o Git ou chamar o JDK")

    with monkeypatch.context() as patch:
        patch.setattr(conversation, "_build_context", unexpected_build)
        result = chat.ask(follow, settings, scope, confirm=confirm)
        primary = expanded.base_context
        messages = conversation._messages([(first, "Java.")], follow)
        assert sent[1] == conversation.Prompt(settings.instructions, primary, messages).text
        assert primary.lines == expanded.lines
        assert envelope.AUXILIARY not in sent[1]
        receipt, = recent_attempts(profile, result["attempt_id"])
        assert receipt["selection_id"] == hashlib.sha256(primary.text.encode("utf-8")).hexdigest()
        assert result["prompt_bytes"] == len(sent[1].encode("utf-8")) <= settings.budget
        assert chat.context is expanded and len(confirms) == 1

        assert chat.ask("Curto?", settings, scope, confirm=confirm)["prompt_bytes"] <= settings.budget
        assert envelope.AUXILIARY in sent[2]
        assert chat.history == [("Curto?", "Java.")]
        with pytest.raises(ValueError, match="O prompt excede o orçamento"):
            chat.ask("a " * 450, settings, scope, confirm=confirm)
        assert len(confirms) == 1 and len(sent) == 3

    with pytest.raises(ValueError, match="(?i)cancelado"):
        chat.ask("Confira auxiliar() em Alvo.java.", settings, scope, confirm=lambda context: confirms.append(context.lines))
    assert confirms[-1] == (1, 2, 6, 7) and len(sent) == 3
    set_policy(profile, repo, ["src"], [], False)
    with pytest.raises(ValueError, match="política"):
        chat.ask(follow, settings, scope, confirm=confirm)
    assert len(confirms) == 2 and len(sent) == 3


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
@pytest.mark.parametrize("argument", ["7", '"sete"'])
def test_java_excerpt_marks_candidates_regardless_of_argument_type(java_cli, argument):
    repo, run, sent = java_cli
    source = f"""class Total {{
    public static int calcular() {{
        return auxiliar({argument});
    }}
    private static int auxiliar(String entrada) {{
        return entrada.length();
    }}
}}
"""
    fixture_repository(repo, {PATH: source + "// fora do recorte\n" * 180}, "Java candidate types")
    assert run(f"Confira calcular() em {PATH}.", 3500) == 0
    prompt, = sent
    assert envelope.blocks(prompt, (PATH,))[PATH].meta == (envelope.AUXILIARY + "5-7",)
    assert "declarações candidatas por nome e aridade" in prompt
    assert "Verifique a compatibilidade dos tipos" in prompt


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
@pytest.mark.parametrize("declaration", [
    "    static int vizinha = 42; private static int auxiliar() { return 1; }",
    "    private static int auxiliar() { return 1; } static int vizinha = 42;",
])
def test_java_excerpt_keeps_a_called_helper_even_when_its_line_is_shared(java_cli, declaration):
    repo, run, sent = java_cli
    source = f"""class Total {{
    public static int calcular() {{
        return auxiliar() + limpa();
    }}
{declaration}
    private static int limpa() {{ return 2; }}
}}
"""
    fixture_repository(repo, {PATH: source + "// fora do recorte\n" * 180}, "Java shared helper line")
    assert run(f"Confira calcular() em {PATH}.", 3500) == 0
    prompt, = sent
    assert "private static int limpa()" in prompt and "private static int auxiliar()" in prompt
    assert envelope.blocks(prompt, (PATH,))[PATH].meta == (envelope.AUXILIARY + "6-6",)
