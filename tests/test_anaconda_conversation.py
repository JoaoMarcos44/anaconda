"""Exercise conversation routing, provider protocols and context reuse without an account."""
from dataclasses import replace
import io
import json
import subprocess
import sys
from unittest.mock import Mock

import pytest

from anaconda_harness import providers
from anaconda_harness import repository_actions
from anaconda_harness import cli, conversation, terminal
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.policy import set_policy


@pytest.fixture
def git_scope(tmp_path):
    repo = tmp_path / "fixture"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "src").mkdir()
    (repo / "src" / "contador.py").write_text("return_value = 41\n", encoding="utf-8")
    (repo / "fora.py").write_text("only_outside_scope = 1\n", encoding="utf-8")
    commit(repo)
    return GitScope(repo, "src", tmp_path / "profile")


def commit(repo):
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                    "-c", "core.hooksPath=", "-c", "commit.gpgsign=false", "commit", "-qm", "fixture"], check=True)


@pytest.fixture
def codex(monkeypatch):
    transport = Mock(return_value=("Texto do modelo.", {"cached_input_tokens": 0}))
    monkeypatch.setattr(providers.codex, "complete", transport)
    return transport


def test_console_reads_commands_and_questions_through_codex_subprocess(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    log = tmp_path / "submitted.jsonl"
    child = tmp_path / "provider.py"
    child.write_text(
        "import json, os, pathlib, sys\n"
        "args = sys.argv[1:]\n"
        "assert '--output-schema' not in args and args[-1] == '-'\n"
        "assert 'include_environment_context=false' in args\n"
        "assert 'forced_login_method=\"chatgpt\"' in args and 'model_provider=\"openai\"' in args\n"
        "assert not {'OPENAI_API_KEY','OPENAI_BASE_URL','CODEX_ACCESS_TOKEN','CODEX_REFRESH_TOKEN_URL_OVERRIDE'} & os.environ.keys()\n"
        "assert '--ephemeral' in args and args[args.index('--sandbox') + 1] == 'read-only'\n"
        "assert args[args.index('--cyber-access-program') + 1] == 'daybreak_blue'\n"
        "assert not list(pathlib.Path.cwd().iterdir())\n"
        "prompt = sys.stdin.buffer.read().decode('utf-8')\n"
        f"with pathlib.Path({str(log)!r}).open('a', encoding='utf-8') as f: print(json.dumps(prompt), file=f)\n"
        "pathlib.Path(args[args.index('-o')+1]).write_bytes(b'/sair\\nresposta\\x1b[2J')\n"
        "print(json.dumps({'type':'turn.completed','usage':{'cached_input_tokens':7}}))\n", encoding="utf-8")
    monkeypatch.setattr(providers.codex, "verified_binary", lambda: ([sys.executable, str(child)], "a" * 64))
    monkeypatch.setattr(providers.codex, "_login_status", lambda *_: True)
    monkeypatch.setenv("OPENAI_BASE_URL", "https://example.invalid")
    monkeypatch.setenv("CODEX_REFRESH_TOKEN_URL_OVERRIDE", "https://example.invalid")
    monkeypatch.setattr(sys, "stdin", io.StringIO(
        "/daybreak on\n/comando-inexistente\nplano extra\nComo funciona?\nExplique de novo\n/perguntar /sair\n/cache\nsair\n"))
    monkeypatch.chdir(tmp_path)
    assert cli.main([]) == 0
    printed = capsys.readouterr().out
    assert "Unknown command" in printed and "Goodbye." in printed and "Use /plan [--from-line=N]." in printed
    assert "Tokens read from cache: 7" in printed
    assert "/sair\nresposta\\u001b[2J" in printed and "\x1b" not in printed
    prompts = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert len(prompts) == 3
    assert prompts[1].startswith(prompts[0] + "\n") and prompts[2].startswith(prompts[1] + "\n")
    assert [json.loads(p.splitlines()[-1])["content"] for p in prompts] == ["Como funciona?", "Explique de novo", "/sair"]
    assert len(cli.recent_attempts(tmp_path / ".anaconda")) == 3


def test_context_reuses_blobs_rechecks_revision_and_excludes_dirty_and_out_of_scope(git_scope, codex, monkeypatch):
    reader = Mock(wraps=conversation.read_inventory)
    monkeypatch.setattr("anaconda_harness.snapshot.read_inventory", reader)
    chat, settings = Conversation(), ChatSettings()
    confirm = Mock(return_value=True)
    first = chat.ask("Primeira pergunta?", settings, git_scope, confirm=confirm)
    path = git_scope.location / "src" / "contador.py"
    path.write_text("changed_after_commit = 42\n", encoding="utf-8")
    second = chat.ask("Mais detalhes?", settings, git_scope, confirm=confirm)
    assert first["commit"] == second["commit"] and second["selected"] == ["src/contador.py"]
    assert (chat.builds, chat.hits, reader.call_count, confirm.call_count) == (1, 1, 1, 1)
    for call in codex.call_args_list:
        assert "return_value = 41" in call.args[0]
        assert "changed_after_commit" not in call.args[0] and "only_outside_scope" not in call.args[0]
    commit(git_scope.location)
    last = chat.ask("Qual versão?", settings, git_scope, confirm=confirm)
    assert first["commit"] != last["commit"] and reader.call_count == confirm.call_count == 2
    assert "changed_after_commit = 42" in codex.call_args.args[0]
    assert all(s not in codex.call_args.args[0] for s in ("return_value = 41", "Mais detalhes?", "Primeira pergunta?"))


@pytest.mark.parametrize("change", ["policy", "commit"])
def test_changed_context_during_confirmation_aborts_send(git_scope, codex, change):
    def confirm(context):
        assert context.paths == ("src/contador.py",)
        if change == "policy":
            set_policy(git_scope.profile, git_scope.location, ["src"], [], False)
        else:
            (git_scope.location / "src" / "novo.py").write_text("a = 2\n", encoding="utf-8")
            commit(git_scope.location)
        return True

    chat = Conversation()
    with pytest.raises(ValueError, match="contexto mudou"):
        chat.ask("pergunta", ChatSettings(), git_scope, confirm=confirm)
    codex.assert_not_called()
    assert not chat.history and chat.context is None and not chat.approved


def test_head_changed_during_confirmation_retains_last_response(git_scope, monkeypatch, capsys):
    repo = git_scope.location
    (repo / "src" / "outro.py").write_text("outro_valor = 2\n", encoding="utf-8")
    commit(repo)
    usage = {"input_tokens": 11, "output_tokens": 3, "cached_input_tokens": 7,
             "cache_creation_input_tokens": 13}
    submit = Mock(return_value=("Resposta anterior.", usage,
                                {"provider_execution": {"usage_source": "result", "elapsed_ms": 43}}))
    monkeypatch.setattr(conversation.Prompt, "submit", submit)
    session = terminal.Session(repo=repo, scope="src", data_dir=git_scope.profile, use_sources=True,
                               provider="claude-code", model=conversation.DEFAULT_MODELS["claude-code"])

    def confirm(context):
        if context.paths == ("src/outro.py",):
            assert not session.chat.history and not session.chat.approved
            (repo / "fora.py").write_text("updated_outside_scope = 2\n", encoding="utf-8")
            commit(repo)
        return True

    consent = Mock(side_effect=confirm)
    monkeypatch.setattr(session, "confirm_sources", consent)

    def reported_cache():
        capsys.readouterr()
        session.execute("/cache")
        fields = ("Last prompt:", "Local duration (ms)", "Input tokens", "Uncached input tokens",
                  "Output tokens", "Tokens read", "Tokens written", "Total input tokens", "Codex input", "Partial usage")
        return [line for line in capsys.readouterr().out.splitlines() if line.startswith(fields)]

    session.ask("Explique src/contador.py.")
    before = reported_cache()
    size = session.chat.last_prompt_bytes
    assert "Total input tokens: 31" in before
    assert "Local duration (ms): 43" in before
    with pytest.raises(ValueError, match="O contexto mudou"):
        session.ask("Explique src/outro.py.")

    assert reported_cache() == before
    assert session.chat.last_usage is usage and session.chat.last_prompt_bytes == size
    assert session.chat.last_usage_source == "result" and session.chat.last_provider == "claude-code"
    assert session.chat.binding is None and session.chat.context is None
    assert not session.chat.history and not session.chat.approved
    assert consent.call_count == 2 and submit.call_count == 1


def test_denied_send_and_subsequent_policy_change_discard_prior_scope(git_scope, codex):
    chat, settings = Conversation(), ChatSettings()
    with pytest.raises(ValueError, match="(?i)cancelado"):
        chat.ask("turno recusado", settings, git_scope, confirm=lambda _: False)
    codex.assert_not_called()
    assert not git_scope.profile.exists()
    chat.ask("turno permitido", settings, git_scope, confirm=lambda _: True)
    set_policy(git_scope.profile, git_scope.location, ["src"], [], False)
    with pytest.raises(ValueError, match="política"):
        chat.ask("turno bloqueado", settings, git_scope, confirm=lambda _: True)
    assert not chat.history and chat.context is None and codex.call_count == 1
    chat.ask("conversa avulsa", settings)
    assert "turno permitido" not in codex.call_args.args[0] and "return_value" not in codex.call_args.args[0]


def test_cli_question_only_uses_authorized_scope_and_never_falls_through_to_audit(git_scope, codex, capsys):
    opts = ["--repo", str(git_scope.location), "--scope", "src", "--ledger-dir", str(git_scope.profile)]
    for args in (["--prompt", ""], [*opts, "--prompt", "pergunta"], [*opts, "--authorized", "--prompt", " "],
                 [*opts, "--authorized", "--plan", "pergunta"], ["--report", "audit_id", "pergunta"],
                 ["--prompt", "um", "dois"], ["--scope", "src", "pergunta"], ["--format", "text", "--doctor"],
                 [*opts, "--authorized", "--expect-selection", "0" * 64, "pergunta"]):
        assert cli.main(args) == 1
        assert capsys.readouterr().err
    codex.assert_not_called()
    assert not git_scope.profile.exists()
    assert cli.main(["pergunta livre"]) == 0
    assert capsys.readouterr().out.strip() == "Texto do modelo."
    assert cli.main([*opts, "--authorized", "--prompt", "Qual valor?", "--format", "json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["selected"] == ["src/contador.py"] and data["provider_usage"] == {"cached_input_tokens": 0}
    assert data["prompt_bytes"] == len(codex.call_args.args[0].encode("utf-8"))
    assert len(cli.recent_attempts(git_scope.profile)) == 1


def test_cli_answer_on_a_legacy_redirected_stream(codex, monkeypatch):
    codex.return_value = ("Emojis e 日本語.", None)
    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding="cp1252")
    monkeypatch.setattr(sys, "stdout", stream)
    assert cli.main(["--prompt", "pergunta"]) == 0
    stream.flush()
    assert raw.getvalue().decode("cp1252").strip() == r"Emojis e \u65e5\u672c\u8a9e."


def test_session_config_change_and_clear_require_fresh_consent(git_scope, codex, monkeypatch, capsys):
    state = terminal.Session(data_dir=git_scope.profile)
    confirm = Mock(return_value=True)
    monkeypatch.setattr(state, "confirm_sources", confirm)
    for line in (f"/repo {git_scope.location}", "/escopo src", "primeira", "/modelo fixture", "segunda",
                 "/contexto off", "terceira", "/contexto on", "quarta", "/limpar", "/perguntar \"quinta\""):
        state.execute(line)
    assert confirm.call_count == 4 and codex.call_count == 5
    for index in range(1, codex.call_count):
        text = codex.call_args_list[index].args[0]
        assert "Texto do modelo." not in text
        assert ("src/contador.py" in text) == (index != 2)
    assert json.loads(text.splitlines()[-1])["content"] == '"quinta"'
    state.execute("/cache")
    assert "Tokens read from cache: 0" in capsys.readouterr().out


def test_failed_or_unsafe_turn_does_not_poison_history_or_reach_provider(codex):
    chat, settings = Conversation(), ChatSettings()
    codex.side_effect = [("resposta válida", None), ValueError("falha temporária"), ("  ", None), ("depois", None)]
    chat.ask("início", settings)
    for question in ("falha do serviço", "resposta vazia", 'password = "fixture-sensivel-1234"'):
        with pytest.raises(ValueError):
            chat.ask(question, settings)
    chat.ask("continuar", settings)
    assert chat.history == [("início", "resposta válida"), ("continuar", "depois")]
    assert codex.call_count == 4 and chat.last_usage is None
    assert all(word not in codex.call_args.args[0] for word in ("falha do serviço", "resposta vazia", "fixture-sensivel"))


def test_sensitive_assignment_in_seeded_history_stops_before_provider(codex):
    history = [("início", 'const LOCAL-A_P_I_K_E_Y: str = "inert-marker-value"')]
    settings = ChatSettings()
    chat = Conversation(history=history.copy(), binding=(settings, None))
    with pytest.raises(ValueError, match="possível segredo") as error:
        chat.ask("continuar", settings)
    assert "inert-marker-value" not in str(error.value)
    assert chat.history == history
    codex.assert_not_called()


@pytest.mark.parametrize(("exitcode", "message"), [
    (0, "Codex confirmed the local ChatGPT login."),
    (1, "Codex could not confirm the local ChatGPT login."),
])
def test_login_spelling_and_command_stay_local(exitcode, message, codex, monkeypatch, capsys):
    script = f"import sys; print('Logged in using ChatGPT'); print('upstream-private-detail'); sys.exit({exitcode})"
    monkeypatch.setattr(providers.codex, "executable", lambda: [sys.executable, "-c", script])
    assert cli.main(["codex", "login", "status"]) == exitcode
    assert cli.main(["/login"]) == exitcode
    output = capsys.readouterr()
    printed = output.out + output.err
    assert printed.count(message) == 2 and "upstream-private-detail" not in printed
    codex.assert_not_called()


def test_new_policy_filters_previously_approved_files_and_history(git_scope, codex):
    extra = git_scope.location / "src" / "anterior.py"
    extra.write_text("private_in_new_policy = 2\n", encoding="utf-8")
    commit(git_scope.location)
    chat, settings = Conversation(), ChatSettings()
    approved = Mock(return_value=True)
    chat.ask("primeira pergunta", settings, git_scope, confirm=approved)
    assert "private_in_new_policy" in codex.call_args.args[0]
    set_policy(git_scope.profile, git_scope.location, ["src"], ["src/anterior.py"], True)
    last = chat.ask("segunda pergunta", settings, git_scope, confirm=approved)
    assert approved.call_count == 2 and last["selected"] == ["src/contador.py"]
    assert "private_in_new_policy" not in codex.call_args.args[0]
    assert "primeira pergunta" not in codex.call_args.args[0]


def test_flagged_source_and_busy_profile_block_provider(git_scope, codex):
    with repository_actions.audit_lock(git_scope.profile):
        with pytest.raises(ValueError, match="Outro ANACONDA"):
            Conversation().ask("pergunta", ChatSettings(), git_scope, confirm=lambda _: True)
    (git_scope.location / "src" / "contador.py").write_text('api_key = "fixture-sensitive-1234"\n', encoding="utf-8")
    commit(git_scope.location)
    with pytest.raises(ValueError, match="privacidade"):
        Conversation().ask("pergunta", ChatSettings(), git_scope, confirm=lambda _: True)
    codex.assert_not_called()


def test_budget_counts_utf8_and_evicts_whole_oldest_turns(codex):
    chat, settings = Conversation(), ChatSettings()
    measure = chat.ask("olá", settings)["prompt_bytes"]
    chat.clear()
    tight = replace(settings, budget=measure)
    assert chat.ask("olá", tight)["prompt_bytes"] == measure
    assert chat.ask("olá", tight)["prompt_bytes"] == measure and len(chat.history) == 1
    with pytest.raises(ValueError, match="orçamento"):
        chat.ask("oláá", tight)
    chat.clear()
    for i in range(conversation.MAX_PAIRS + 2):
        chat.ask(f"pergunta {i}", settings)
    assert len(chat.history) == conversation.MAX_PAIRS and chat.history[0][0] == "pergunta 2"


def test_claude_native_history_and_reported_cache_usage(git_scope, monkeypatch):
    from anaconda_harness.provenance import Reply

    replies = [Reply("resposta do Claude", usage, {"reported_model": "fixture"}) for usage in
               ({"cache_creation_input_tokens": 73}, {"cached_input_tokens": 73}, None)]
    client = Mock(side_effect=replies)
    monkeypatch.setattr(providers.claude_code, "complete", client)
    chat = Conversation()
    settings = ChatSettings(provider="claude-code", model="fixture")
    first = chat.ask("pergunta um", settings, git_scope, confirm=lambda _: True)
    second = chat.ask("pergunta dois", settings, git_scope)
    assert first["provider_usage"] == {"cache_creation_input_tokens": 73}
    assert second["provider_usage"] == {"cached_input_tokens": 73}
    assert client.call_args_list[1].args[0].startswith(client.call_args_list[0].args[0])
    assert "src/contador.py" in client.call_args.args[0] and client.call_args.kwargs == {"authorized": True, "retries": 2}
    assert chat.ask("mais uma", settings, git_scope)["provider_usage"] is None


@pytest.mark.parametrize("in_directory", [False, True])
def test_sensitive_path_is_withheld_from_preview_audit_and_chat(git_scope, codex, monkeypatch, capsys, in_directory):
    marker = "gh" + "p_" + "SYNTHETIC0123456789abcdefghij"
    path = ("src/" + marker + "/module.py") if in_directory else ("src/" + marker + ".py")
    source = git_scope.location / path
    source.parent.mkdir(exist_ok=True)
    source.write_text("value = 1\n", encoding="utf-8")
    commit(git_scope.location)
    args = ["--repo", str(git_scope.location), "--scope", path, "--authorized",
            "--ledger-dir", str(git_scope.profile)]
    audit = Mock(return_value=({"summary": "ok", "findings": [], "limitations": []}, None))
    monkeypatch.setattr(providers.codex, "review", audit)
    assert cli.main([*args, "--privacy"]) == 0
    preview_text = capsys.readouterr().out
    preview = json.loads(preview_text)
    assert not preview["allowed_to_send"] and marker not in preview_text
    assert any(flag["rule"] == "sensitive_path" for flag in preview["flags"])
    for command in ("/plano", "/indexar", "/privacidade"):
        assert cli.main([command, *args]) == 0
        assert marker not in capsys.readouterr().out
    assert cli.main(args) == 1
    assert cli.main([*args, "--prompt", "Qual o valor?"]) == 1
    assert cli.main([*args, "--slice", "1", "--prompt", "Qual o valor?"]) == 1
    audit.assert_not_called()
    codex.assert_not_called()
    out = capsys.readouterr()
    assert marker not in out.out + out.err


def test_explicit_target_gets_priority_and_changing_it_renews_consent(git_scope, codex):
    folder = git_scope.location / "src"
    for i in range(40):
        (folder / f"a{i:02}.py").write_text("n = 0\n", encoding="utf-8")
    target = folder / "objetivo.py"
    target.write_text("def atualizar(d, novos):\n    copia = d.copy()\n    copia.update(novos)\n    return copia\n", encoding="utf-8")
    commit(git_scope.location)
    chat = Conversation()
    confirm = Mock(return_value=True)
    result = chat.ask("Avalie atualizar() no arquivo src/objetivo.py.", ChatSettings(), git_scope, confirm=confirm)
    assert result["selected"] == ["src/objetivo.py"] and "copia.update(novos)" in codex.call_args.args[0]
    chat.ask("E o retorno?", ChatSettings(), git_scope, confirm=confirm)
    assert confirm.call_count == 1
    chat.ask("Confira a00.py", ChatSettings(), git_scope, confirm=confirm)
    assert confirm.call_count == 2
    with pytest.raises(ValueError, match="escopo"):
        chat.ask("Confira fora.py", ChatSettings(), git_scope, confirm=confirm)
    assert codex.call_count == 3


@pytest.mark.parametrize(("suffix", "source"), [
    (".go", 'package contas\nfunc calcular() string { return "rótulo" }\n'),
    (".rs", 'fn calcular() -> &\'static str { "rótulo" }\n'),
])
def test_symbol_uses_exact_generic_file_scope(tmp_path, codex, suffix, source):
    repo = tmp_path / "repo"
    path = f"src/total{suffix}"
    head = fixture_repository(repo, {path: source, f"src/vizinho{suffix}": "// vizinho\n"}, "Escopo de arquivo")
    (repo / path).write_bytes(b"// alteracao local\n")
    scope = GitScope(repo, path, tmp_path / "profile")
    confirm = Mock(return_value=True)
    settings = ChatSettings()

    result = Conversation().ask("Explique calcular().", settings, scope, confirm=confirm)

    confirm.assert_called_once()
    codex.assert_called_once()
    preview, = confirm.call_args.args
    assert preview.paths == (path,) and preview.lines == ()
    assert result["selected"] == [path] and result["commit"] == preview.revision.commit == head
    assert preview.text.splitlines()[0].startswith("Fontes Git") and "Use " not in preview.text.splitlines()[0]  # R7
    assert json.loads(preview.text.splitlines()[-1]) == {path: source}
    prompt = codex.call_args.args[0]
    assert preview.text in prompt and "alteracao local" not in prompt and "vizinho" not in prompt
    assert result["prompt_bytes"] == len(prompt.encode("utf-8")) <= settings.budget


@pytest.fixture
def repeated_symbol_scope(git_scope):
    folder = git_scope.location / "src"
    (folder / "alvo.py").write_text("def calcular():\n    return 17\n\ndef revisar():\n    return 23\n",
                                  encoding="utf-8")
    (folder / "outro.py").write_text("def calcular():\n    return 99\n", encoding="utf-8")
    commit(git_scope.location)
    return git_scope


@pytest.mark.parametrize(("symbols", "repeat"), [
    ("calcular()", "E calcular()?"),
    ("calcular() e revisar()", "E revisar() e calcular()?"),
])
def test_repeating_same_symbols_keeps_approved_file_and_receipt(repeated_symbol_scope, codex, symbols, repeat):
    scope = repeated_symbol_scope
    chat, settings = Conversation(), ChatSettings()
    confirm = Mock(return_value=True)
    first = f"Confira {symbols} em src/alvo.py."
    initial = chat.ask(first, settings, scope, confirm=confirm)
    follow_up = chat.ask(repeat, settings, scope, confirm=confirm)

    assert initial["selected"] == follow_up["selected"] == ["src/alvo.py"]
    assert (chat.builds, chat.hits, confirm.call_count, codex.call_count) == (1, 1, 1, 2)
    assert chat.history == [(first, initial["answer"]), (repeat, follow_up["answer"])]
    prompt = codex.call_args.args[0]
    assert "return 17" in prompt and "return 99" not in prompt
    assert len(prompt.encode("utf-8")) == follow_up["prompt_bytes"]
    first_receipt, = cli.recent_attempts(scope.profile, initial["attempt_id"])
    last_receipt, = cli.recent_attempts(scope.profile, follow_up["attempt_id"])
    assert first_receipt["selection_id"] == last_receipt["selection_id"]


@pytest.mark.parametrize("approve", [True, False])
def test_repeating_subset_or_unapproved_symbols_resolves_again(repeated_symbol_scope, codex, approve):
    scope = repeated_symbol_scope
    chat, settings = Conversation(), ChatSettings()
    confirm = Mock(return_value=approve)
    if approve:
        chat.ask("Confira calcular() e revisar() em src/alvo.py.", settings, scope, confirm=confirm)
    else:
        with pytest.raises(ValueError, match="(?i)cancelado"):
            chat.ask("Confira calcular() em src/alvo.py.", settings, scope, confirm=confirm)

    # R8 fail-soft: the ambiguous name resolves again as a question naming nothing, confirmed again.
    if approve:
        chat.ask("E calcular()?", settings, scope, confirm=confirm)
    else:
        with pytest.raises(ValueError, match="(?i)cancelado"):
            chat.ask("E calcular()?", settings, scope, confirm=confirm)
    general = Mock(return_value=False)
    with pytest.raises(ValueError, match="(?i)cancelado"):
        Conversation().ask("Conte sobre o projeto.", settings, scope, confirm=general)

    assert chat.hits == 0 and len(chat.history) == int(approve)  # A new target clears the history.
    assert set(confirm.call_args.args[0].paths) == set(general.call_args.args[0].paths)
    assert confirm.call_count == 2 and codex.call_count == 2 * int(approve)


def test_history_uses_utf8_budget_and_omits_sensitive_responses(codex, monkeypatch):
    monkeypatch.setattr(conversation, "MAX_HISTORY_BYTES", 13)
    chat, settings = Conversation(), ChatSettings()
    codex.return_value = ("á" * 4, None)
    chat.ask("um", settings)
    chat.ask("dois", settings)
    assert chat.history == [("dois", "á" * 4)]
    secret = 'password = "valor-ficticio-local"'
    codex.return_value = (secret, None)
    chat.ask("x", settings)
    codex.return_value = ("ok", None)
    chat.ask("z", settings)
    assert secret not in codex.call_args.args[0]
    with pytest.raises(ValueError, match="bytes"):
        chat.ask("é" * 200000, settings)


def test_multiple_named_files_and_quoted_paths_fit_in_the_same_question(git_scope, codex):
    folder = git_scope.location / "src"
    (folder / "outro item.py").write_text("def medir():\n    return 2\n", encoding="utf-8")
    commit(git_scope.location)
    result = Conversation().ask('Compare "src/outro item.py" e src/contador.py.', ChatSettings(), git_scope,
                                confirm=lambda _: True)
    assert set(result["selected"]) == {"src/outro item.py", "src/contador.py"}
    assert "return 2" in codex.call_args.args[0] and "return_value = 41" in codex.call_args.args[0]


def test_named_ineligible_file_cannot_silently_send_helpers(git_scope, codex):
    with pytest.raises(ValueError, match="Arquivo citado ausente"):
        Conversation().ask("Explique o arquivo README.md", ChatSettings(), git_scope, confirm=lambda _: True)
    codex.assert_not_called()


@pytest.fixture
def question_path_scope(git_scope):
    files = {
        "src/leste/total.py": "side = 'leste'\n",
        "src/oeste/total.py": "side = 'oeste'\n",
        "src/pasta com espaco/nota final.py": "note = 'fixture'\n",
        "src/pasta com espaco/nota (final), v1.py": "note = 'fixture'\n",
        "src/unico.py": "value = 1\n",
        "outros/unico.py": "value = 2\n",
    }
    for name, content in files.items():
        file = git_scope.location / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content, encoding="utf-8")
    commit(git_scope.location)
    return git_scope


@pytest.mark.parametrize(("question", "selected"), [
    ("Explique src/oeste/total.py", ("src/oeste/total.py",)),
    ("Explique src/oeste/total.py:linha", ("src/oeste/total.py",)),
    ("Explique src/oeste/total.py:12", ("src/oeste/total.py",)),
    ("Explique arquivo:src/oeste/total.py", ("src/oeste/total.py",)),
    ("Explique leste/total.py", ("src/leste/total.py",)),
    ('Explique "src/pasta com espaco/nota final.py"', ("src/pasta com espaco/nota final.py",)),
    ("Explique arquivo:'src/pasta com espaco/nota final.py'.", ("src/pasta com espaco/nota final.py",)),
    ("Explique unico.py", ("src/unico.py",)),
    (r"Explique src\oeste\total.py", ("src/oeste/total.py",)),
    (r"Explique (src\oeste\total.py).", ("src/oeste/total.py",)),
    (r"Explique src\oeste\total.py?", ("src/oeste/total.py",)),
    (r"Explique src\oeste\total.py!", ("src/oeste/total.py",)),
    (r"Explique src\oeste\total.py:", ("src/oeste/total.py",)),
    (r"Explique src\oeste\total.py:12.", ("src/oeste/total.py",)),
    (r"Explique arquivo:src\oeste\total.py.", ("src/oeste/total.py",)),
    (r"Explique arquivo:'src\oeste\total.py'.", ("src/oeste/total.py",)),
    (r"Explique file:src\oeste\total.py.", ("src/oeste/total.py",)),
    (r"Explique caminho:src\oeste\total.py.", ("src/oeste/total.py",)),
    (r"Explique path:src\oeste\total.py.", ("src/oeste/total.py",)),
    (r"Leia https://example.invalid/docs e src\oeste\total.py.", ("src/oeste/total.py",)),
    (r"Explique leste\total.py", ("src/leste/total.py",)),
    (r"Explique src\\leste\\total.py", ("src/leste/total.py",)),
    (r"Compare src\leste\total.py e src\oeste\total.py", ("src/leste/total.py", "src/oeste/total.py")),
    (r"Compare (src\leste\total.py), src\oeste\total.py.", ("src/leste/total.py", "src/oeste/total.py")),
    (r"Compare src\leste\total.py;src\oeste\total.py.", ("src/leste/total.py", "src/oeste/total.py")),
    (r'Explique "src\pasta com espaco\nota final.py"', ("src/pasta com espaco/nota final.py",)),
    (r"Explique arquivo:'src\pasta com espaco\nota final.py'.", ("src/pasta com espaco/nota final.py",)),
    (r'Explique "src\pasta com espaco\nota final.py:12"', ("src/pasta com espaco/nota final.py",)),
    (r'Explique "src\pasta com espaco\nota (final), v1.py"', ("src/pasta com espaco/nota (final), v1.py",)),
    (r"Explique 'src\pasta com espaco\nota final.py'", ("src/pasta com espaco/nota final.py",)),
    (r"Explique `src\oeste\total.py`", ("src/oeste/total.py",)),
    (r"Explique src/oeste\total.py", ("src/oeste/total.py",)),
    (r"Explique .\src\oeste\total.py", ("src/oeste/total.py",)),
    (r"Compare src\oeste\total.py e src/oeste/total.py", ("src/oeste/total.py",)),
])
def test_question_explicit_paths_preview_exact_files_without_sending(question_path_scope, codex, question, selected):
    confirm = Mock(return_value=False)
    with pytest.raises(ValueError, match="(?i)cancelado"):
        Conversation().ask(question, ChatSettings(), question_path_scope, confirm=confirm)
    confirm.assert_called_once()
    assert confirm.call_args.args[0].paths == selected
    assert confirm.call_args.args[0].lines == ()
    codex.assert_not_called()


@pytest.mark.parametrize("question", [
    "Explique total.py",
    "Explique ausente/unico.py",
    "Explique outros/unico.py",
    r"Explique ausente\unico.py",
    r"Explique outros\unico.py",
    r"Explique C:\projeto\unico.py",
    r"Explique C:unico.py",
    r"Explique \\servidor\compartilhado\unico.py",
    r"Explique \src\unico.py",
    r"Explique ..\src\unico.py",
    r"Explique src\..\unico.py",
    r'Explique "ausente\unico.py"',
    r'Explique "ausente\bad?unico.py"',
    r'Explique "ausente\bad:unico.py"',
    r'Explique "ausente\bad*unico.py"',
    r"Explique 'ausente\unico.py'",
    r"Explique arquivo:'src\unico.py?'",
    r'Explique arquivo:"src\unico.py?"',
    r"Compare src\leste\total.py,src\oeste\total.py.",
    "Explique C:/projeto/unico.py",
])
def test_question_invalid_explicit_paths_never_reach_confirmation_or_transport(question_path_scope, codex, question):
    confirm = Mock(return_value=False)
    with pytest.raises(ValueError):
        Conversation().ask(question, ChatSettings(), question_path_scope, confirm=confirm)
    confirm.assert_not_called()
    codex.assert_not_called()


def test_question_explicit_current_directory_does_not_fall_back_to_basename(question_path_scope, codex):
    confirm = Mock(return_value=False)
    root_scope = replace(question_path_scope, scope=".")
    with pytest.raises(ValueError, match="(?i)cancelado"):
        Conversation().ask("Explique contador.py", ChatSettings(), root_scope, confirm=confirm)
    assert confirm.call_args.args[0].paths == ("src/contador.py",)
    confirm.reset_mock()
    with pytest.raises(ValueError):
        Conversation().ask(r"Explique .\contador.py", ChatSettings(), root_scope, confirm=confirm)
    confirm.assert_not_called()
    codex.assert_not_called()


@pytest.mark.parametrize("question", [
    r"Explique ausente\bad?unico.py",
    r"Explique ausente\bad:unico.py",
    r"Explique ausente\bad*unico.py",
    r"Explique src\unico.py\ausente",
    r"Explique src\unico.py:extra",
    r"Explique src\unico.py:12:extra",
])
def test_question_malformed_windows_path_stops_before_confirmation(question_path_scope, codex, question):
    confirm = Mock(return_value=False)
    with pytest.raises(ValueError):
        Conversation().ask(question, ChatSettings(), question_path_scope, confirm=confirm)
    codex.assert_not_called()
    confirm.assert_not_called()


@pytest.mark.parametrize("question", [
    r"Explique faltante?prefixo\unico.py",
    r"Explique faltante*prefixo\unico.py",
    r"Explique faltante:prefixo\unico.py",
    r"Explique faltante\prefixo\unico.py",
])
def test_question_invalid_windows_prefix_cannot_turn_into_an_existing_path(question_path_scope, codex, question):
    source = question_path_scope.location / "src" / "prefixo" / "unico.py"
    source.parent.mkdir()
    source.write_text("value = 3\n", encoding="utf-8")
    commit(question_path_scope.location)
    confirm = Mock(return_value=False)
    with pytest.raises(ValueError, match="(?i)cancelado"):
        Conversation().ask(r"Explique prefixo\unico.py", ChatSettings(), question_path_scope, confirm=confirm)
    assert confirm.call_args.args[0].paths == ("src/prefixo/unico.py",)
    confirm.reset_mock()
    with pytest.raises(ValueError):
        Conversation().ask(question, ChatSettings(), question_path_scope, confirm=confirm)
    codex.assert_not_called()
    confirm.assert_not_called()


@pytest.fixture
def punctuation_path_scope(git_scope):
    folder = git_scope.location / "src" / "notas"
    folder.mkdir()
    (folder / "abril.py").write_text("value = 0\n", encoding="utf-8")
    for mark in ("@", "&", "+", "~", "=", "%", "#", "$", "'"):
        (folder / f"total{mark}abril.py").write_text("value = 1\n", encoding="utf-8")
    commit(git_scope.location)
    return git_scope


@pytest.mark.parametrize("mark", ["@", "&", "+", "~", "=", "%", "#", "$", "'"])
@pytest.mark.parametrize("quoted", [False, True])
def test_windows_filename_punctuation_preserves_full_target(punctuation_path_scope, codex, mark, quoted):
    literal = rf"src\notas\total{mark}abril.py"
    question = f'Leia "{literal}".' if quoted else f"Leia {literal}."
    confirm = Mock(return_value=False)
    with pytest.raises(ValueError, match="(?i)cancelado"):
        Conversation().ask(question, ChatSettings(), punctuation_path_scope, confirm=confirm)
    confirm.assert_called_once()
    assert confirm.call_args.args[0].paths == (f"src/notas/total{mark}abril.py",)
    codex.assert_not_called()


@pytest.mark.parametrize("quoted", [False, True])
def test_windows_missing_punctuation_filename_never_offers_basename(punctuation_path_scope, codex, quoted):
    literal = r"src\notas\nao@abril.py"
    question = f'Leia "{literal}".' if quoted else f"Leia {literal}."
    confirm = Mock(return_value=False)
    with pytest.raises(ValueError):
        Conversation().ask(question, ChatSettings(), punctuation_path_scope, confirm=confirm)
    codex.assert_not_called()
    confirm.assert_not_called()


@pytest.mark.parametrize("mark", ["@", "=", "&", "~"])
def test_windows_directory_punctuation_preserves_full_target(punctuation_path_scope, codex, mark):
    folder = punctuation_path_scope.location / "src" / f"caixa{mark}marco"
    folder.mkdir()
    (folder / "abril.py").write_text("value = 2\n", encoding="utf-8")
    commit(punctuation_path_scope.location)
    confirm = Mock(return_value=False)
    with pytest.raises(ValueError, match="(?i)cancelado"):
        Conversation().ask(rf"Leia src\caixa{mark}marco\abril.py.", ChatSettings(), punctuation_path_scope, confirm=confirm)
    assert confirm.call_args.args[0].paths == (f"src/caixa{mark}marco/abril.py",)
    codex.assert_not_called()


@pytest.fixture
def comma_path_scope(punctuation_path_scope):
    target = punctuation_path_scope.location / "src" / "notas" / "total,abril.py"
    target.write_text("value = 4\n", encoding="utf-8")
    commit(punctuation_path_scope.location)
    return punctuation_path_scope


@pytest.mark.parametrize("question", [
    r"Leia src\notas\total,abril.py.",
    r"Leia src\notas\nao,abril.py.",
    r"Compare src\notas\total@abril.py,src\notas\abril.py.",
    r'Leia C:"src\notas\abril.py".',
    r"Leia C:'src\notas\abril.py'.",
    r'Leia C:"abril.py".',
    r'Leia src\notas\total"abril.py".',
    r"Leia src\notas\total'abril.py'.",
])
def test_ambiguous_windows_boundaries_stop_before_confirmation(comma_path_scope, codex, question):
    confirm = Mock(return_value=False)
    with pytest.raises(ValueError):
        Conversation().ask(question, ChatSettings(), comma_path_scope, confirm=confirm)
    codex.assert_not_called()
    confirm.assert_not_called()


def test_ambiguous_windows_comma_stops_when_both_readings_exist(comma_path_scope, codex):
    folder = comma_path_scope.location / "src" / "notas" / "total@abril.py,src" / "notas"
    folder.mkdir(parents=True)
    (folder / "abril.py").write_text("value = 5\n", encoding="utf-8")
    commit(comma_path_scope.location)
    confirm = Mock(return_value=False)
    with pytest.raises(ValueError):
        Conversation().ask(r"Leia src\notas\total@abril.py,src\notas\abril.py.", ChatSettings(), comma_path_scope,
                           confirm=confirm)
    codex.assert_not_called()
    confirm.assert_not_called()


@pytest.mark.parametrize("question", [
    r'Leia C:"src\notas\abril.py',
    r'Leia src\notas\total"abril.py',
    r'Leia "src\notas\abril.py',
    r"Leia `src\notas\abril.py",
])
def test_unclosed_windows_quotes_stop_before_confirmation(comma_path_scope, codex, question):
    confirm = Mock(return_value=False)
    with pytest.raises(ValueError):
        Conversation().ask(question, ChatSettings(), comma_path_scope, confirm=confirm)
    codex.assert_not_called()
    confirm.assert_not_called()


@pytest.mark.parametrize(("question", "expected"), [
    (r'Leia "src\notas\total,abril.py".', ("src/notas/total,abril.py",)),
    (r'Compare "src\notas\total@abril.py","src\notas\abril.py".', ("src/notas/abril.py", "src/notas/total@abril.py")),
    (r"Compare src\notas\total@abril.py, src\notas\abril.py.", ("src/notas/abril.py", "src/notas/total@abril.py")),
    (r"Leia src\notas\abril.py,", ("src/notas/abril.py",)),
    (r'Leia arquivo:"src\notas\abril.py".', ("src/notas/abril.py",)),
    (r"Leia src\notas\total'abril.py.", ("src/notas/total'abril.py",)),
])
def test_windows_boundary_disambiguation_controls(comma_path_scope, codex, question, expected):
    confirm = Mock(return_value=False)
    with pytest.raises(ValueError, match="(?i)cancelado"):
        Conversation().ask(question, ChatSettings(), comma_path_scope, confirm=confirm)
    assert confirm.call_args.args[0].paths == expected
    codex.assert_not_called()


def test_single_letter_label_needs_space_before_quoted_posix_path(comma_path_scope, codex):
    confirm = Mock(return_value=False)
    with pytest.raises(ValueError):
        Conversation().ask('Leia x:"src/notas/abril.py".', ChatSettings(), comma_path_scope, confirm=confirm)
    confirm.assert_not_called()
    with pytest.raises(ValueError, match="(?i)cancelado"):
        Conversation().ask('Leia x: "src/notas/abril.py".', ChatSettings(), comma_path_scope, confirm=confirm)
    assert confirm.call_args.args[0].paths == ("src/notas/abril.py",)
    codex.assert_not_called()


def test_posix_comma_without_space_remains_supported(question_path_scope, codex):
    confirm = Mock(return_value=False)
    with pytest.raises(ValueError, match="(?i)cancelado"):
        Conversation().ask("Compare src/leste/total.py,src/oeste/total.py.", ChatSettings(), question_path_scope,
                           confirm=confirm)
    assert confirm.call_args.args[0].paths == ("src/leste/total.py", "src/oeste/total.py")
    codex.assert_not_called()


@pytest.fixture
def accounting_path_scope(tmp_path):
    repo = tmp_path / "accounting"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    for name in ("abril.py", "maio.py", "total,abril.py"):
        path = repo / "src" / "meses" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("parcelas = 1\n", encoding="utf-8")
    commit(repo)
    return GitScope(repo, "src", tmp_path / "profile")


@pytest.mark.parametrize(("question", "selected"), [
    (r"Explique a diferença dos conjuntos A\B,C.", {"src/meses/abril.py", "src/meses/maio.py", "src/meses/total,abril.py"}),
    (r"Explique A\B,C usando src/meses/abril.py.", {"src/meses/abril.py"}),
    (r"Qual é o sentido de \n,\t dentro de um texto?", {"src/meses/abril.py", "src/meses/maio.py", "src/meses/total,abril.py"}),
])
def test_plain_notation_keeps_selected_sources(accounting_path_scope, codex, question, selected):
    confirm = Mock(return_value=False)
    with pytest.raises(ValueError, match="(?i)cancelado"):
        Conversation().ask(question, ChatSettings(), accounting_path_scope, confirm=confirm)
    confirm.assert_called_once()
    assert set(confirm.call_args.args[0].paths) == selected
    codex.assert_not_called()


@pytest.mark.parametrize("question", [
    r"Compare src\meses\abril.py,src\meses\maio.py.",
    r"Explique A\B.py,C.",
    r"Explique A\B,C.py.",
    r"Leia arquivo A\B,C.",
    r"Leia file:A\B,C.",
])
def test_file_like_ambiguous_notation_stops_before_confirmation(accounting_path_scope, codex, question):
    confirm = Mock(return_value=False)
    with pytest.raises(ValueError):
        Conversation().ask(question, ChatSettings(), accounting_path_scope, confirm=confirm)
    codex.assert_not_called()
    confirm.assert_not_called()


def test_plain_notation_keeps_the_latest_explicit_context(accounting_path_scope, codex):
    chat, settings = Conversation(), ChatSettings()
    confirm = Mock(return_value=False)
    questions = (r"Explique A\B,C.", r"Explique A\B,C usando src/meses/abril.py.", r"E quanto a A\B,C?")
    expected = ({"src/meses/abril.py", "src/meses/maio.py", "src/meses/total,abril.py"},
                {"src/meses/abril.py"}, {"src/meses/abril.py"})
    for question, selected in zip(questions, expected):
        with pytest.raises(ValueError, match="(?i)cancelado"):
            chat.ask(question, settings, accounting_path_scope, confirm=confirm)
        assert set(confirm.call_args.args[0].paths) == selected
    assert confirm.call_count == 3 and (chat.builds, chat.hits) == (2, 1)
    codex.assert_not_called()


@pytest.fixture
def continuity_scope(git_scope):
    files = {
        "src/bom.py": "def somente():\n    return 7\n",
        "src/leste/total.py": "def calcular():\n    return 1\n",
        "src/oeste/total.py": "def calcular():\n    return 2\n",
        "src/grande.py": "bloco = '" + ("x" * 12000) + "'\n",
    }
    for name, text in files.items():
        path = git_scope.location / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    commit(git_scope.location)
    expected = {"src/contador.py", "src/bom.py", "src/leste/total.py", "src/oeste/total.py"}
    return git_scope, expected


@pytest.fixture
def declined_context(monkeypatch):
    submit = Mock(side_effect=AssertionError("Transporte proibido"))
    monkeypatch.setattr(conversation.Prompt, "submit", submit)
    return Mock(return_value=False)


@pytest.mark.parametrize(("question", "error"), [
    ("Explique ausente.py.", "Arquivo citado"),
    ("Explique total.py.", "Mais de um arquivo tem o nome total.py"),
    ("Explique src/grande.py.", "or.amento"),
])
def test_failed_target_does_not_poison_the_next_general_question(continuity_scope, declined_context, question, error):
    scope, expected = continuity_scope
    settings = replace(ChatSettings(), budget=len(ChatSettings().instructions.encode("utf-8")) + 2000)
    chat = Conversation()
    with pytest.raises(ValueError, match=error):
        chat.ask(question, settings, scope, confirm=declined_context)
    declined_context.assert_not_called()
    with pytest.raises(ValueError, match="(?i)cancelado"):
        chat.ask("Conte sobre o projeto.", settings, scope, confirm=declined_context)
    assert set(declined_context.call_args.args[0].paths) == expected
    assert (chat.builds, chat.hits, chat.approved) == (1, 0, False)


def test_absent_name_sends_what_a_general_question_sends(continuity_scope, declined_context):
    # R8 fail-soft: an absent name no longer fails; the confirmation lists the general selection.
    scope, expected = continuity_scope
    settings = replace(ChatSettings(), budget=len(ChatSettings().instructions.encode("utf-8")) + 2000)
    with pytest.raises(ValueError, match="(?i)cancelado"):
        Conversation().ask("Explique naoexiste().", settings, scope, confirm=declined_context)
    assert set(declined_context.call_args.args[0].paths) == expected


def test_ambiguous_name_sends_each_definition(continuity_scope, declined_context):
    scope, _ = continuity_scope
    settings = replace(ChatSettings(), budget=len(ChatSettings().instructions.encode("utf-8")) + 2000)
    with pytest.raises(ValueError, match="(?i)cancelado"):
        Conversation().ask("Explique calcular().", settings, scope, confirm=declined_context)
    sent = declined_context.call_args.args[0]
    assert set(sent.paths) == {"src/leste/total.py", "src/oeste/total.py"}
    assert "definições com o mesmo nome" in sent.notes[0]


@pytest.mark.parametrize("previously_approved", [False, True])
def test_failed_target_does_not_reuse_prior_context_or_consent(continuity_scope, declined_context, previously_approved):
    scope, expected = continuity_scope
    settings = replace(ChatSettings(), budget=len(ChatSettings().instructions.encode("utf-8")) + 2000)
    chat = Conversation()
    with pytest.raises(ValueError, match="(?i)cancelado"):
        chat.ask("Explique src/bom.py.", settings, scope, confirm=declined_context)
    assert declined_context.call_args.args[0].paths == ("src/bom.py",)
    if previously_approved:
        # Model earlier consent without allowing a transport call.
        chat.approved = True
    with pytest.raises(ValueError, match="Arquivo citado"):
        chat.ask("Explique ausente.py.", settings, scope, confirm=declined_context)
    for question in ("Conte sobre o projeto.", "E agora?"):
        with pytest.raises(ValueError, match="(?i)cancelado"):
            chat.ask(question, settings, scope, confirm=declined_context)
        assert set(declined_context.call_args.args[0].paths) == expected
    assert (chat.builds, chat.hits, chat.approved) == (2, 1, False)
    with pytest.raises(ValueError, match="(?i)cancelado"):
        chat.ask("Explique src/bom.py.", settings, scope, confirm=declined_context)
    assert declined_context.call_args.args[0].paths == ("src/bom.py",)
    assert declined_context.call_count == 4 and (chat.builds, chat.hits) == (3, 1)


@pytest.mark.parametrize("change", ["commit", "scope"])
def test_failed_target_then_new_revision_still_asks_for_consent(continuity_scope, declined_context, change):
    scope, expected = continuity_scope
    settings = replace(ChatSettings(), budget=len(ChatSettings().instructions.encode("utf-8")) + 2000)
    chat = Conversation()
    with pytest.raises(ValueError, match="Arquivo citado"):
        chat.ask("Explique ausente.py.", settings, scope, confirm=declined_context)
    if change == "commit":
        (scope.location / "src" / "bom.py").write_text("def somente():\n    return 8\n", encoding="utf-8")
        commit(scope.location)
    else:
        scope = replace(scope, scope="src/leste")
        expected = {"src/leste/total.py"}
    with pytest.raises(ValueError, match="(?i)cancelado"):
        chat.ask("Conte sobre o projeto.", settings, scope, confirm=declined_context)
    assert set(declined_context.call_args.args[0].paths) == expected
    assert declined_context.call_count == 1 and (chat.builds, chat.hits, chat.approved) == (1, 0, False)
