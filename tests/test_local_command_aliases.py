"""A local command must not become a question when pasted or entered without its slash."""
import json
import re
from unittest.mock import Mock

import pytest

from anaconda_harness import cli, console_history, terminal
from anaconda_harness.commands import COMMAND_EXAMPLES
from anaconda_harness.conversation import Conversation, Prompt
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.ledger import load


@pytest.fixture(autouse=True)
def local_only(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("Local command reached chat")

    monkeypatch.setattr(terminal.Session, "ask", unexpected)
    monkeypatch.setattr(Conversation, "ask", unexpected)
    monkeypatch.setattr(Prompt, "submit", unexpected)


@pytest.fixture
def project(tmp_path):
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    fixture_repository(repo, {
        "loja antiga/preco.TS": "export function total() { return 17 }\n",
        "loja antiga/resumo.tsx": "export const resumo = 'total'\n",
        "loja antiga/tributo.mts": "export const imposto = 1\n",
        "loja antiga/frete.cts": "export const frete = 2\n",
        "loja antiga/outro.js": "export const total = 91\n",
        "loja antiga/legado.vb": "Module Total\nEnd Module\n",
        "fora.ts": "export const total = 0\n",
    }, "extensions")
    return terminal.Session(repo=repo, scope="loja antiga", data_dir=profile)


TYPESCRIPT = {"loja antiga/preco.TS", "loja antiga/resumo.tsx", "loja antiga/tributo.mts", "loja antiga/frete.cts"}


@pytest.mark.parametrize("line", [
    "index --language=.TsX --batch 1", "INDEX --lote 1 --linguagem .MTS",
    "indexar --linguagem=.cts", "/index --language\t.ts\t--lote=1",
])
def test_index_keeps_the_extension_family_and_scope(project, line):
    project.execute(line)
    assert set(project.paths) == TYPESCRIPT
    assert project.scope == "loja antiga" and not project.data_dir.exists()


@pytest.mark.parametrize("line", [
    "analyze --language .tsx", "forensics --lote=1 --linguagem=.ts",
    'forense --language .cts "loja antiga"', '/analisar --language .ts "loja antiga"',
])
def test_local_analysis_filters_before_reading_and_records_only_that_selection(project, line):
    project.execute(line)
    report = load(project.data_dir, project.audit_id)
    assert report["scope"] == project.scope == "loja antiga"
    assert report["forensics"]["language_filter"] == ["TypeScript"]
    assert set(report["coverage"]["scanned"]) == TYPESCRIPT
    assert report["resource_usage"]["provider_calls"] == 0


@pytest.mark.parametrize("line", ['analyze "loja antiga/preco.TS"', r'forensics "loja antiga\preco.TS"'])
def test_an_explicit_source_path_is_not_a_sentence(project, line):
    project.execute(line)
    report = load(project.data_dir, project.audit_id)
    assert report["coverage"]["scanned"] == ["loja antiga/preco.TS"]
    assert report["scope"] == "loja antiga/preco.TS" and project.scope == "loja antiga"
    assert report["resource_usage"]["provider_calls"] == 0


@pytest.mark.parametrize("line", ["search --language\t.ts\t--batch=1\ttotal", "/buscar --lote 1 --linguagem=.cts total"])
def test_search_preserves_the_filter_and_query(project, line, capsys):
    project.execute(line)
    out = capsys.readouterr().out
    assert "loja antiga/preco.TS:1" in out and "loja antiga/resumo.tsx:1" in out
    assert not any(name in out for name in ("fora.ts", "outro.js", "legado.vb"))
    assert not project.data_dir.exists() and console_history.history_line(line) is None


@pytest.mark.parametrize("line", ['index --language="Visual Basic"', "/indexar --linguagem 'Visual Basic'"])
def test_quoted_language_name_matches_the_extension_in_the_shell(project, line, capsys):
    args = ["--repo", str(project.repo), "--scope", project.scope, "--ledger-dir", str(project.data_dir)]
    assert cli.main([*args, "--index", "--language=.vb", "--authorized", "--format=json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["language_filter"] == ["Visual Basic"]
    project.execute(line)
    assert list(project.paths) == [item["path"] for item in report["files"]] == ["loja antiga/legado.vb"]


@pytest.mark.parametrize("verb", ["forense", "forensics", "analyze", "analisar"])
def test_shell_keeps_a_quoted_directory_as_one_argument(project, verb, capsys):
    args = ["--repo", str(project.repo), "--ledger-dir", str(project.data_dir)]
    assert cli.main([verb, project.scope, *args, "--language=.mts"]) == 0
    audit = re.search(r"audit_[0-9a-f]{32}", capsys.readouterr().out)
    assert audit
    report = load(project.data_dir, audit[0])
    assert report["scope"] == project.scope
    assert set(report["coverage"]["scanned"]) == TYPESCRIPT


@pytest.mark.parametrize("line", [
    "analyze --batch 0", "forense --language .unknown pasta", "index --linguagem=",
    "forensics --language", "index --batch=1 --lote=2", "index --language='Visual Basic",
])
def test_invalid_filters_stop_before_repository_access(line, monkeypatch):
    state = terminal.Session()
    operation = Mock(side_effect=AssertionError("invalid filter reached repository"))
    monkeypatch.setattr(state, "repository_action", operation)
    with pytest.raises(ValueError, match="language|batch"):
        state.execute(line)
    operation.assert_not_called()


@pytest.mark.parametrize("verb,action", [
    ("orçamento", "prever"), ("ORC\u0327AMENTO", "tokens"), ("budget", "preview"),
])
def test_preview_stays_offline_with_accents_and_preserves_the_question(verb, action, monkeypatch):
    preview = Mock()
    monkeypatch.setattr(terminal.Session, "preview_prompt", preview)
    text = "Como calcular a  taxa em duas moedas?"
    line = f"{verb} {action} {text}"
    terminal.Session().execute(line)
    assert console_history.history_line(line) is None
    assert cli.main([verb, action, text]) == 0
    assert [call.args for call in preview.call_args_list] == [(text,), (text,)]
    assert [call.kwargs for call in preview.call_args_list] == [{"include_tokens": action == "tokens"}] * 2


@pytest.mark.parametrize("line", [
    'anaconda read "loja antiga/preco.TS:61"', r"anaconda ler src\preco.py:61",
    "anaconda search defs:total --language=.py", "anaconda buscar --linguagem=.TS total",
    "anaconda --forensic --language=.py --scope src", "anaconda analyze --batch=2",
    "anaconda indexar --lote 1", "anaconda --search=total --repo . --scope src --authorized",
    "anaconda --repo . --scope src index --language=.TS", "anaconda-audit --search=ready?",
    "anaconda budget preview How does total work?", "anaconda orçamento prever Como total funciona?",
])
def test_pasted_shell_command_cannot_run_against_another_scope_or_become_chat(line, tmp_path):
    state = terminal.Session(repo=tmp_path, scope="outro", data_dir=tmp_path / "profile")
    with pytest.raises(ValueError, match="shell.*Nothing was sent"):
        state.execute(line)
    assert state.scope == "outro" and not state.chat.history and not state.data_dir.exists()
    assert console_history.history_line(line) is None


@pytest.mark.parametrize("language,hint", [("pt", "Rode este comando local no terminal. Nada foi enviado."),
                                            ("en", "Use your shell for this local command. Nothing was sent.")])
def test_one_shot_rejects_a_duplicated_program_name_without_echoing_the_query(monkeypatch, language, hint, capsys):
    monkeypatch.setenv("ANACONDA_LANG", language)
    assert cli.main(["anaconda search defs:total"]) == 1
    captured = capsys.readouterr()
    assert not captured.out and captured.err.strip() == "ANACONDA: " + hint


def test_discussion_and_explicit_questions_are_unchanged(monkeypatch):
    state = terminal.Session()
    messages = []
    monkeypatch.setattr(state, "ask", lambda text, **kw: messages.append(text))
    questions = ["analyze why the price differs", "analyze the behavior of cart.py", "index funds or bonds?", "orçamento mensal de vendas",
                 "forense digital é diferente de revisão?", "anaconda search funciona no Windows?"]
    for line in questions:
        state.execute(line)
    state.execute("/ask anaconda budget preview What does this do?")
    state.execute("/perguntar index --language=.py")
    assert messages == [*questions, "anaconda budget preview What does this do?", "index --language=.py"]


@pytest.mark.parametrize("line", [
    *(shell for _, shell in COMMAND_EXAMPLES.values()),
    'anaconda --repo "loja antiga" budget preview Where does total come from?',
    "ANACONDA --scope=src orçamento tokens Quando fecha?",
    "anaconda-audit --console --provider codex orcamento prever Qual é o total?",
    "anaconda --repo . --scope src plan --from-line=11",
    "anaconda --scope src --privacy --da-linha 42",
    "anaconda-audit --repo=. audit --from-line=81",
    "anaconda --plan --repo=.",
    "anaconda-audit --privacy --scope lib",
    'anaconda.exe --scope "src V2" budget preview Why?',
    "ANACONDA-AUDIT.EXE --scope src --plan",
    "anaconda search --language=.py ready?",
    "anaconda.exe plan --from-line 13",
    "anaconda budget --repo . preview What is next?",
])
def test_pasting_a_shell_example_never_sends_it_or_executes_against_the_current_repo(line, tmp_path, monkeypatch):
    state = terminal.Session(repo=tmp_path, scope="keep", data_dir=tmp_path / "profile")
    action = Mock(side_effect=AssertionError("Unexpected local action"))
    monkeypatch.setattr(state, "execute_command", action)
    with pytest.raises(ValueError, match=r"shell.*Nothing was sent\.") as error:
        state.execute(line)
    assert line not in str(error.value)
    action.assert_not_called()
    assert state.scope == "keep" and state.repo == tmp_path
    assert not state.chat.history and not state.transcript and not state.data_dir.exists()
    assert console_history.history_line(line) is None


@pytest.mark.parametrize("line,expected", [
    ("anaconda plan faz sentido aqui?", "anaconda plan faz sentido aqui?"),
    ("anaconda help accepts more than one language?", "anaconda help accepts more than one language?"),
    ("O que faz anaconda --scope src?", "O que faz anaconda --scope src?"),
    ("/ask anaconda --repo . --plan", "anaconda --repo . --plan"),
    ("/perguntar anaconda.exe --scope src budget preview Como?", "anaconda.exe --scope src budget preview Como?"),
])
def test_explicit_shell_discussion_still_reaches_chat_once(line, expected, monkeypatch):
    state = terminal.Session()
    ask = Mock()
    monkeypatch.setattr(state, "ask", ask)
    state.execute(line)
    ask.assert_called_once()
    assert ask.call_args.args == (expected,)
