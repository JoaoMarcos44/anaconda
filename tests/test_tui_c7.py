"""Check display changes while preserving exception contracts, JSON and exit codes."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from anaconda_harness import cli, codex, display, implementation, investigations, ledger, motion, patch_ui, terminal
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.review import TIMEOUT_SECONDS, ProviderError
from anaconda_harness.snapshot import _environment, _git_executable

DIFF = ("diff --git a/calc.py b/calc.py\n--- a/calc.py\n+++ b/calc.py\n"
        "@@ -1,2 +1,2 @@\n def soma(a, b):\n-    return a - b\n+    return a + b\n")


def git(repo, *args) -> str:
    return subprocess.check_output([_git_executable(), "-C", str(repo), *args], env=_environment(), text=True)


class FakeWaiting:
    """Records the crow's labels and when it starts and stops."""
    events: list = []

    def __init__(self, label, **kw):
        FakeWaiting.events.append(("start", label))
        self.active = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        FakeWaiting.events.append(("stop",))

    @contextmanager
    def paused(self):
        yield


@pytest.fixture
def crow(monkeypatch):
    FakeWaiting.events = []
    monkeypatch.setattr(motion, "Waiting", FakeWaiting)
    return FakeWaiting.events


@pytest.fixture
def environment(tmp_path):
    repo = tmp_path / "repo"
    fixture_repository(repo, {"calc.py": "def soma(a, b):\n    return a - b\n"}, "base")
    profile = tmp_path / "perfil"
    commit = git(repo, "rev-parse", "HEAD").strip()
    with ledger.patch_attempt(profile, commit_base=commit,
                              request_sha256=hashlib.sha256(b"pedido").hexdigest()) as patch_id:
        ledger.transition_patch(profile, patch_id, "VALIDADO", diff_sha256=hashlib.sha256(DIFF.encode()).hexdigest(),
                                  files=["calc.py"], outcomes={"diff": DIFF, "arquivos_novos": [],
                                                             "testes_solicitados": ["tests/test_calc.py"]})
    session = SimpleNamespace(data_dir=profile, repo=repo, reviewed=None)
    return session, patch_id


def responses(monkeypatch, values):
    queued = iter(values)
    monkeypatch.setattr("builtins.input", lambda prompt: next(queued))
    monkeypatch.setattr(patch_ui, "_interactive", lambda: True)


@pytest.fixture
def case_repo(tmp_path):
    repo = tmp_path / "repo"
    fixture_repository(repo, {"src/app.py": "value = 1\n"}, "c7")
    profile = tmp_path / "profile"
    case = investigations.create(profile, repo, "src", authorized=True,
                                 hypothesis="A soma ignora taxas", contract="A soma inclui as taxas")
    return repo, profile, case["id"]


# Item 1 keeps tabs and CRLF readable and escapes control characters.


def test_answer_expands_tabs_and_crlf_but_escapes_loose_cr_and_esc(capsys):
    display.print_answer("a\tb\r\nc\rd\x1b[31m")
    assert capsys.readouterr().out == "a   b\nc\\u000dd\\u001b[31m\n"


def test_diff_expands_tabs(capsys):
    patch_ui._show_diff("+\tx = 1\n-\x1b[2J\n")
    out = capsys.readouterr().out
    assert "+   x = 1" in out and "\\u0009" not in out and "\\u001b[2J" in out


def test_read_page_expands_tabs(tmp_path, capsys):
    repo = tmp_path / "repo"
    fixture_repository(repo, {"a.py": "\tx = 1\nif x:\n\ty = 2\n"}, "tabs")  # ESC: the inventory withholds it
    terminal.Session(repo=repo, data_dir=tmp_path / "p").execute("/ler a.py")
    out = capsys.readouterr().out
    assert "│     x = 1" in out and "│     y = 2" in out and "\\u0009" not in out


# ---------------------------------------------------------------- items 2, 3 and 4: /aplicar


def _failed(*_args):
    output = "x" * 2000 + "FIM\x1b[2J"
    return (["testes reprovados (código 1)"],
            {"testes": {"codigo": 1, "saida": output, "tempo": 1.5, "estourou_prazo": False}})


def test_reviewed_test_timeout_is_explained_in_english(environment, monkeypatch, crow):
    from anaconda_harness import i18n

    session, patch_id = environment
    responses(monkeypatch, ["yes", implementation.short_id(patch_id)])
    monkeypatch.setattr(implementation, "verify_after_review", lambda *_: (["testes excederam o prazo de 300 s"], {}))
    with i18n.using("en"), pytest.raises(ValueError) as caught:
        patch_ui.handle_patch(session, "/aplicar", patch_id)
    assert "tests timed out after 300 s" in str(caught.value)
    assert "testes excederam" not in str(caught.value)


def test_rejected_apply_shows_situation_output_and_next_step(environment, monkeypatch, capsys, crow):
    session, patch_id = environment
    responses(monkeypatch, ["sim", implementation.short_id(patch_id)])
    monkeypatch.setattr(implementation, "verify_after_review", _failed)
    with pytest.raises(ValueError) as caught:
        patch_ui.handle_patch(session, "/aplicar", patch_id)
    message = str(caught.value)
    assert message.startswith("Patch REJECTED after reviewed tests: testes reprovados (código 1)")
    assert "Next: /implement again, adjusting the request or --tests=PATH." in message
    out = capsys.readouterr().out
    assert "exit code 1 in 1.5 s" in out and "(last 1500 characters)" in out
    assert "FIM\\u001b[2J" in out and "\x1b" not in out


def test_apply_runs_the_reviewed_tests_under_the_crow_after_confirming(environment, monkeypatch, crow):
    session, patch_id = environment
    order = []
    queued = iter(["sim", implementation.short_id(patch_id)])
    monkeypatch.setattr("builtins.input", lambda prompt: order.append("input") or next(queued))
    monkeypatch.setattr(patch_ui, "_interactive", lambda: True)
    monkeypatch.setattr(implementation, "verify_after_review",
                        lambda *a: (order.append(("testes", list(crow))), ([], {}))[1])
    monkeypatch.setattr(implementation, "apply", lambda *a, **k: order.append("aplicar"))
    patch_ui.handle_patch(session, "/aplicar", patch_id)
    assert order[:2] == ["input", "input"]
    assert order[2][0] == "testes" and order[2][1][-1][1].startswith("Running reviewed tests")
    assert order[3] == "aplicar"


def test_implement_asks_the_provider_under_the_crow(tmp_path, monkeypatch, crow, capsys):
    preparation = SimpleNamespace(root=tmp_path, commit="c" * 40, bytes=10, estimated_tokens=3, tests=(),
                                  preview=False, repair=None,
                                  targets=("calc.py",), mapping=("calc.py",), location=tmp_path,
                                  new_files=(), neighbors=(), suggested_tests=(), withheld=(), excerpts={}, kind="", has_python=True, out_of_reach=False)
    monkeypatch.setattr(implementation, "prepare", lambda *a, **k: preparation)
    calls = []

    def implement(*a, **k):
        calls.append(list(crow))
        return SimpleNamespace(patch_id="patch_" + "a" * 32, state="VALIDADO", response=None, reasons=(), diff=DIFF,
                               tests=None)
    monkeypatch.setattr(implementation, "implement", implement)
    session = terminal.Session(repo=tmp_path, data_dir=tmp_path / "profile", model="gpt-x")
    patch_ui.handle_patch(session, "/implementar", "corrigir", authorized=True)
    assert calls[0][-1][0] == "start" and calls[0][-1][1].startswith("Requesting patch from Codex CLI")
    short = implementation.short_id("patch_" + "a" * 32)
    assert f"Next: /test {short}, /apply {short} or /discard {short}" in capsys.readouterr().out


def test_applied_patch_lists_files_and_how_to_review_or_undo(environment, monkeypatch, capsys):
    session, patch_id = environment
    responses(monkeypatch, ["sim", implementation.short_id(patch_id)])
    monkeypatch.setattr(implementation, "verify_after_review", lambda *a: ([], {}))
    patch_ui.handle_patch(session, "/aplicar", patch_id)
    out = capsys.readouterr().out
    assert "Changed files: calc.py" in out and "Review: git diff" in out
    expected = "Undo (sh/Bash): git --literal-pathspecs restore -- calc.py" if os.name == "posix" \
        else "Undo: git --literal-pathspecs restore -- calc.py"
    assert expected in out
    assert "a + b" in (session.repo / "calc.py").read_text(encoding="utf-8")


def test_applied_files_come_from_the_record_and_are_quoted(environment):
    session, _ = environment
    changed, new = patch_ui._applied_files(session.repo, {"arquivos": ["calc.py", "dir com espaço/novo.py"]})
    assert (changed, new) == (["calc.py"], ["dir com espaço/novo.py"])
    blocks = patch_ui._undo_blocks(["calc.py", "a b.py"], ["dir com espaço/novo.py"])
    text = "\n".join(str(getattr(b, "text", "")) + str(getattr(b, "value", "")) for b in blocks)
    if os.name == "posix":
        assert "git --literal-pathspecs restore -- calc.py 'a b.py'" in text
    else:
        assert 'Undo: git --literal-pathspecs restore -- calc.py "a b.py"' in text
    assert "manually remove the paths listed under New files" in text


# Item 5 covers case and checkpoint errors.


@pytest.mark.parametrize("raw, shown", [
    ("unknown investigation ID", "ID de caso não encontrado. Use /casos para ver os IDs."),
    ("no session checkpoint for this repository", "Nenhum checkpoint neste repositório. Salve um com /checkpoint."),
    ("investigation is paused", "O caso está pausado. Use /caso-retomar ID."),
    ("stale investigation: commit or policy changed; explicitly rebase first",
     "O caso está desatualizado (commit ou política mudou). Confira /caso."),
    ("stale investigation must be rebased before resuming",
     "O caso está desatualizado (commit ou política mudou). Confira /caso."),
])
def test_case_errors_are_shown_in_portuguese(raw, shown):
    assert display.human_error(raw, console=True) == shown
    assert "investigation" not in display.human_error(raw, console=False)


def test_case_error_keeps_the_exception_text(case_repo):
    repo, profile, _ = case_repo
    session = terminal.Session(repo=repo, scope="src", data_dir=profile)
    with pytest.raises(ValueError, match="unknown investigation ID"):
        session.execute("/caso investigation_missing")


# ---------------------------------------------------------------- items 6, 7 and 8: cases


def test_case_rich_is_a_summary(case_repo, capsys, rich_tty):
    repo, profile, case_id = case_repo
    terminal.Session(repo=repo, scope="src", data_dir=profile).execute(f"/caso {case_id}")
    out = capsys.readouterr().out
    for text in ("Hipótese", "A soma ignora taxas", "Objetivo", "A soma inclui as taxas", "Escopo", "atual",
                 "Auditorias", "Tentativas", "Limites", "sem limite", "Próxima ação", "não registrada",
                 "Tudo: /caso-exportar"):
        assert text in out
    assert "baselines" not in out and "authorized" not in out


def test_case_plain_keeps_the_raw_state(case_repo, capsys):
    repo, profile, case_id = case_repo
    terminal.Session(repo=repo, scope="src", data_dir=profile).execute(f"/caso {case_id}")
    assert "baselines" in capsys.readouterr().out


@pytest.mark.parametrize("rich", [False, True])
def test_cases_list_in_portuguese(case_repo, capsys, request, rich):
    if rich:
        request.getfixturevalue("rich_tty")
    repo, profile, case_id = case_repo
    investigations.update(profile, repo, case_id, {"type": "pause", "stop_reason": "x", "next_action": "y"},
                          request_id="p")
    investigations.create(profile, repo, "src", authorized=True, hypothesis="Outra", contract="Outro")
    terminal.Session(repo=repo, scope="src", data_dir=profile).execute("/casos")
    out = capsys.readouterr().out
    assert "Situação" in out and "pausado" in out and "ativo" in out and "Próxima ação" in out
    assert "não registrada" in out and "ID" in out
    assert "paused" not in out and "next action" not in out and "status" not in out


def test_checkpoint_resume_in_portuguese(case_repo, capsys):
    repo, profile, case_id = case_repo
    session = terminal.Session(repo=repo, scope="src", data_dir=profile)
    session.execute(f"/caso {case_id}")
    session.execute("/checkpoint")
    capsys.readouterr()
    terminal.Session(repo=repo, data_dir=profile).execute("/retomar")
    out = capsys.readouterr().out
    assert f"Caso: {case_id} · situação: ativo · desatualizado: não" in out
    assert "Próxima ação: não registrada" in out


def test_case_scope_mismatch_names_both_scopes(case_repo):
    repo, profile, case_id = case_repo
    session = terminal.Session(repo=repo, scope=".", data_dir=profile)
    with pytest.raises(ValueError) as caught:
        session.execute_command("/caso", case_id)
    assert str(caught.value) == (f'Este caso usa o escopo "src"; a sessão está em ".". '
                                 f"Use /escopo src e repita /caso {case_id}.")


def test_case_scope_mismatch_from_the_shell_names_the_cli_form(case_repo, capsys):
    repo, profile, case_id = case_repo
    assert cli.main(["caso", case_id, "--repo", str(repo), "--scope", "src/app.py", "--ledger-dir", str(profile)]) == 1
    err = capsys.readouterr().err
    assert 'Este caso usa o escopo "src"; a sessão está em "src/app.py".' in err
    assert f"Use anaconda caso {case_id} --repo CAMINHO --scope src." in err and "/escopo" not in err


# ---------------------------------------------------------------- items 9 and 10: provider and CLI


def _timeout(seconds, data):
    """A real capture() timeout: a child that sleeps past the deadline (local, no provider)."""
    import time
    from anaconda_harness import processes
    with pytest.raises(ProviderError) as caught:
        processes.capture([sys.executable, "-c", "import time; time.sleep(30)"], ".", data, lambda s: s.read(),
                          time.monotonic() + seconds, label="Codex")
    return caught.value


def test_capture_annotates_the_real_deadline_and_stage():
    check, request = _timeout(1, b""), _timeout(2, b"prompt")
    assert str(check) == str(request) == "Codex excedeu o limite de execução." and check.kind == "timeout"
    assert (check.timeout_seconds, check.timeout_stage) == (1, "check")
    assert (request.timeout_seconds, request.timeout_stage) == (2, "request")


def test_timeout_during_conversation(monkeypatch):
    session = terminal.Session()
    error = ProviderError("timeout", "Codex excedeu o limite de execução.")
    error.timeout_seconds, error.timeout_stage = TIMEOUT_SECONDS, "request"

    def ask(*a, **k):
        raise error
    monkeypatch.setattr(session.chat, "ask", ask)
    with pytest.raises(ProviderError) as caught:
        session.ask("pergunta")
    assert str(caught.value) == "Codex excedeu o limite de execução."  # Preserve the original exception.
    text = terminal._error_blocks(caught.value)[0].text
    assert text == (f"ANACONDA: O Codex não respondeu em {TIMEOUT_SECONDS} s. Nada entrou na conversa. "
                    "↑ recupera a pergunta; para enviar menos, use /escopo ou /orcamento.")


def test_login_check_timeout_is_neutral_with_its_own_deadline(monkeypatch):
    session = terminal.Session()
    error = ProviderError("timeout", "Codex excedeu o limite de execução.")
    error.timeout_seconds, error.timeout_stage = 10, "check"
    monkeypatch.setattr(session.chat, "ask", lambda *a, **k: (_ for _ in ()).throw(error))
    with pytest.raises(ProviderError) as caught:
        session.ask("pergunta")
    assert terminal._error_blocks(caught.value)[0].text == (
        "ANACONDA: O Codex não respondeu em 10 s. Tente de novo; veja /diagnostico.")
    bare = ProviderError("timeout", "Codex excedeu o limite de execução.")  # no deadline known
    assert terminal._error_blocks(bare)[0].text == "ANACONDA: O Codex não respondeu no prazo. Tente de novo; veja /diagnostico."


def test_rate_limit_and_failure_during_conversation():
    raw = "Você atingiu o limite de uso do seu plano no Codex. Ele volta às 23:20. Para continuar agora, use /provedor claude-code."
    assert display.human_error(raw, console=True) == raw
    assert display.human_error(raw, console=False) == raw.replace("/provedor", "--provider")
    failure = "O Codex registrou uma falha durante a revisão. O provedor recusou a solicitação."
    shown = display.human_error(failure, console=True, conversation=True)
    assert "conversa" in shown and "revisão" not in shown and "auditoria" not in shown
    assert display.human_error(failure, console=True) == failure


def test_checksum_hint_inside_doctor_does_not_point_to_doctor():
    raw = "O executável de Codex difere do checksum esperado. Confira ANACONDA_CODEX_SHA256 na distribuição oficial."
    shown = display.human_error(raw, console=True, in_doctor=True)
    assert shown == raw + " Comum após atualizar o Codex. Nada foi enviado."


def test_cli_login_and_checksum_messages():
    shown = display.human_error("O Codex não confirmou o login pelo ChatGPT. Use /login entrar no ANACONDA.",
                                console=False)
    assert shown == "O Codex não confirmou o login pelo ChatGPT. Rode anaconda login entrar."
    raw = "O executável de Codex difere do checksum esperado. Confira ANACONDA_CODEX_SHA256 na distribuição oficial."
    assert display.human_error(raw, console=False) == (
        raw + " Comum após atualizar o Codex. Nada foi enviado. Veja anaconda diagnostico.")


# ---------------------------------------------------------------- items 11, 12 and 13: conversation


def _answer(text="Veja src/a.py:12.\n```\ncodigo()\n```", **extra):
    return {"answer": text, "provider": "codex", "model": "gpt-x", "commit": "abcdef1234567890",
            "selected": ["src/a.py"], "prompt_bytes": 2048,
            "provider_execution": {"evaluation_status": "inconclusive"}, **extra}


def test_rich_answer_has_header_code_indent_footer_and_short_repeat_warning(monkeypatch, capsys, rich_tty, crow):
    session = terminal.Session()
    monkeypatch.setattr(session.chat, "ask", lambda *a, **k: _answer())
    session.ask("primeira")
    first = capsys.readouterr().out
    session.ask("segunda")
    second = capsys.readouterr().out
    assert "── Answer · Codex CLI · gpt-x" in first
    assert "  ```\n    codigo()\n  ```" in first  # without colour the fences stay
    assert "Sources: 1 file · 2,048 UTF-8 bytes · commit abcdef123456" in first
    assert "/read src/a.py:12" in first and "/clear" in first
    assert "Could not verify the model used for this answer." in first
    assert "Could not verify the model used for this answer." not in second
    assert "Model identity still unverified." in second
    assert crow[0] == ("start", "Contacting Codex CLI · Ctrl+C cancels")  # item 16


@pytest.mark.parametrize("reset", ["/limpar", "/modelo gpt-y", "/provedor claude-code"])
def test_full_identity_warning_returns_after_reset(monkeypatch, capsys, rich_tty, crow, reset):
    session = terminal.Session()
    session.ask = terminal.Session.ask.__get__(session)
    monkeypatch.setattr(terminal.Conversation, "ask", lambda *a, **k: _answer())
    session.ask("primeira")
    session.execute(reset)
    capsys.readouterr()
    session.ask("segunda")
    assert "Could not verify the model used for this answer." in capsys.readouterr().out


def test_rich_answer_marks_citations_in_accent(rich_tty):
    blocks = terminal._answer_blocks(_answer(), "codex", "gpt-x")
    parts = [part for block in blocks for part in getattr(block, "parts", ())]
    assert ("accent", "src/a.py:12") in parts


def test_plain_answer_is_unchanged(monkeypatch, capsys):
    session = terminal.Session()
    monkeypatch.setattr(session.chat, "ask", lambda *a, **k: _answer("texto"))
    session.ask("pergunta")
    assert capsys.readouterr().out == "Could not verify the model used for this answer.\ntexto\n"


@pytest.mark.parametrize("command", ["/config on", "/contexto on", "/modelo gpt-y", "/orcamento 1000",
                                     "/skill threat-modeling"])
def test_restart_notice_only_with_history(command, capsys):
    session = terminal.Session()
    session.chat.history.append(("p", "r"))
    session.execute(command)
    notice = ("A new chat started." if command.startswith(("/skill", "/modelo", "/contexto", "/orcamento"))
              else "A conversa recomeçou: as perguntas anteriores não serão enviadas.")
    assert notice in capsys.readouterr().out
    session.execute(command.replace(" on", " off") if " on" in command else command)
    assert notice not in capsys.readouterr().out


def test_case_switch_announces_restart(case_repo, capsys):
    repo, profile, case_id = case_repo
    session = terminal.Session(repo=repo, scope="src", data_dir=profile)
    session.chat.history.append(("p", "r"))
    session.execute(f"/caso {case_id}")
    assert "A conversa recomeçou" in capsys.readouterr().out


def test_secret_answer_is_announced_as_not_kept(monkeypatch, capsys):
    session = terminal.Session()
    monkeypatch.setattr(session.chat, "ask", lambda *a, **k: {"answer": 'password = "Sentinela-Nao-Real-123"'})
    session.ask("pergunta")
    assert "Possible sensitive data. This answer was left out of chat history." in capsys.readouterr().out


def test_sources_confirmation_rich_shows_size_ranges_and_scope(capsys, rich_tty, monkeypatch):
    session = terminal.Session(budget=32_000)
    context = SimpleNamespace(
        revision=SimpleNamespace(root="repo", commit="c" * 40, scope="src"), paths=("src/a.py",),
        reference_paths=(), lines_by_path=(("src/a.py", (1, 2, 4, 5, 6, 7, 8, 9)),), restorable=(),
        may_reduce=False, size_bytes=4200, notes=())
    prompts = []
    monkeypatch.setattr("anaconda_harness.console_ui.ask", lambda prompt: prompts.append(prompt) or "yes")
    assert session.confirm_sources(context) is True
    out = capsys.readouterr().out
    assert "4,200 of 32,000 UTF-8 bytes" in out and "1–2, 4–9" in out
    assert "Use these sources for this chat?" in out
    assert "Approval covers future questions in this chat. Use /context off to stop." in out
    assert prompts == ["Type yes to send (Enter cancels): "]


def test_later_questions_say_the_approved_sources_are_reused(monkeypatch, capsys, rich_tty, crow):
    session = terminal.Session()
    monkeypatch.setattr(session.chat, "ask", lambda *a, **k: _answer(selected=["a.py", "b.py"]))
    session.ask("pergunta")
    assert "Using approved sources (2 files)." in capsys.readouterr().out


# ---------------------------------------------------------------- item 14: CLI --authorized


def test_cli_authorized_question_reports_what_was_sent_on_stderr(tmp_path, monkeypatch, capsys):
    repo = tmp_path / "repo"
    fixture_repository(repo, {"src/a.py": "x = 1\n"}, "cli")
    monkeypatch.setattr(cli.Conversation, "ask", lambda *a, **k: {**_answer("resposta"), "provider_execution": {}})
    code = cli.main(["--repo", str(repo), "--scope", "src", "--authorized", "--prompt", "Explique o cálculo",
                     "--ledger-dir", str(tmp_path / "p")])
    captured = capsys.readouterr()
    assert code == 0 and captured.out == "resposta\n"
    assert "ANACONDA: enviado ao Codex CLI: 1 arquivo · 2 KB · commit abcdef123456" in captured.err


# ---------------------------------------------------------------- item 15: /diagnostico


_DOCTOR = {"python": {"version": "3.12"}, "executables": {"codex": {"available": True, "path": "codex"}},
           "providers": {"codex": {"cli_available": True, "checksum_configured": False}}}


def _no_binary(monkeypatch):
    raw = "O executável de Codex difere do checksum esperado. Confira ANACONDA_CODEX_SHA256 na distribuição oficial."
    for name in ("logged_in", "verified_binary", "executable"):  # a divergent checksum would fail here
        monkeypatch.setattr(codex, name, lambda *a, **k: pytest.fail("o diagnóstico não inicia nem confere o binário"))
    return raw


def test_doctor_console_says_yes_no_and_a_verdict_without_starting_the_client(monkeypatch, capsys):
    _no_binary(monkeypatch)
    monkeypatch.setattr(terminal, "doctor", lambda: _DOCTOR)
    terminal.Session().execute("/diagnostico")
    out = capsys.readouterr().out
    assert "True" not in out and "False" not in out and "sim" in out and "não" in out
    assert out.rstrip().endswith("Codex CLI instalado. Login: confira com /login")
    assert "/diagnostico" not in out


def test_doctor_verdict_when_the_client_is_missing(monkeypatch, capsys):
    _no_binary(monkeypatch)
    missing = {**_DOCTOR, "providers": {"codex": {"cli_available": False, "checksum_configured": False}}}
    monkeypatch.setattr(terminal, "doctor", lambda: missing)
    terminal.Session().execute("/diagnostico")
    assert "Falta instalar o Codex CLI: rode npm install -g @openai/codex" in capsys.readouterr().out


def test_doctor_json_is_unchanged(monkeypatch, capsys):
    monkeypatch.setattr(cli, "doctor", lambda: _DOCTOR)
    assert cli.main(["--doctor"]) == 0
    assert json.loads(capsys.readouterr().out) == _DOCTOR


# ---------------------------------------------------------------- item 16: textos


def test_config_and_daybreak_explain_themselves(capsys, rich_tty):
    session = terminal.Session()
    session.execute("/config on")
    out = capsys.readouterr().out
    assert ".github/workflows" in out
    session.execute("/daybreak on")
    out = capsys.readouterr().out
    assert "inscrição aprovada" in out and "/daybreak off desfaz." in out


def test_plain_privacy_without_signals_says_none(capsys):
    terminal._show_privacy({"commit": "c" * 40, "scope": ".", "selected": ["a.py"], "flags": [],
                            "allowed_to_send": True})
    assert "Sinais encontrados:\n  nenhum\n" in capsys.readouterr().out


# Round 7 end-to-end checks


def test_plain_read_uses_an_ascii_bar_without_unicode(tmp_path, monkeypatch, capsys):
    repo = tmp_path / "repo"
    fixture_repository(repo, {"a.py": "x = 1\n"}, "bar")
    monkeypatch.setattr(terminal.theme, "_encodes_glyphs", lambda stream: False)
    terminal.Session(repo=repo, data_dir=tmp_path / "p").execute("/ler a.py")
    out = capsys.readouterr().out
    assert "    1 | x = 1" in out and "│" not in out


def test_case_create_rich_shows_the_summary(case_repo, tmp_path, capsys, rich_tty):
    repo, profile, _ = case_repo
    data = tmp_path / "caso.json"
    data.write_text(json.dumps({"hypothesis": "Hipótese nova", "contract": "Contrato novo"}), encoding="utf-8")
    terminal.Session(repo=repo, scope="src", data_dir=profile).execute_command("/caso-criar", str(data),
                                                                             authorized=True)
    out = capsys.readouterr().out
    created = investigations.list_for_repo(profile, repo)[0]["id"]
    assert f"✓ Caso criado: {created[len('investigation_'):][:8]}" in out
    assert "Hipótese nova" in out and "Contrato novo" in out and "Próximo:" in out
    assert "baselines" not in out and "source_validation" not in out and len(out.splitlines()) < 30


def test_case_create_plain_keeps_the_raw_state(case_repo, tmp_path, capsys):
    repo, profile, _ = case_repo
    data = tmp_path / "caso.json"
    data.write_text(json.dumps({"hypothesis": "H", "contract": "C"}), encoding="utf-8")
    terminal.Session(repo=repo, scope="src", data_dir=profile).execute_command("/caso-criar", str(data),
                                                                             authorized=True)
    assert "baselines" in capsys.readouterr().out


@pytest.mark.parametrize("change", ["scope", "repo"])
def test_changing_scope_or_repo_says_the_case_was_unlinked(case_repo, tmp_path, capsys, change):
    repo, profile, case_id = case_repo
    session = terminal.Session(repo=repo, scope="src", data_dir=profile)
    session.execute(f"/caso {case_id}")
    capsys.readouterr()
    if change == "scope":
        session.execute("/escopo .")
        why, back = "o escopo mudou", f"/escopo src e /caso {case_id}"
    else:
        other = tmp_path / "outro"
        fixture_repository(other, {"b.py": "b = 1\n"}, "outro")
        session.execute(f'/repo "{other}"')
        why, back = "o repositório mudou", f"/caso {case_id}"
    out = capsys.readouterr().out
    short = case_id[len("investigation_"):][:8]
    assert f"O caso {short} foi desvinculado ({why})." in out and back in out
    session.execute("/escopo .")
    assert "desvinculado" not in capsys.readouterr().out  # no case: nothing to say


@pytest.mark.parametrize("files, path, expected", [
    ({"a.py": "x = '\x1b[31m'\n"}, "a.py",
     "Arquivo recusado: contém caracteres de controle que poderiam alterar o terminal."),
    ({"dados.bin.txt": "x\n"}, "dados.bin.txt", "Tipo de arquivo não legível por /ler"),
])
def test_read_refusals_are_told_apart(tmp_path, files, path, expected):
    repo = tmp_path / "repo"
    fixture_repository(repo, files, "ler")
    with pytest.raises(ValueError) as caught:
        terminal.Session(repo=repo, data_dir=tmp_path / "p").execute(f"/ler {path}")
    assert str(caught.value) == "Arquivo indisponível no escopo permitido."  # Preserve the original exception.
    assert expected in terminal._error_blocks(caught.value)[0].text


def test_cli_read_refusal_names_the_cli_command(tmp_path, capsys):
    repo = tmp_path / "repo"
    fixture_repository(repo, {"notas.txt": "x\n"}, "ler")
    assert cli.main(["ler", "notas.txt", "--repo", str(repo), "--ledger-dir", str(tmp_path / "p")]) == 1
    assert "Tipo de arquivo não legível por anaconda ler" in capsys.readouterr().err


def test_config_on_rich_keeps_the_value_on_one_line(capsys, rich_tty):
    terminal.Session().execute("/config on")
    out = capsys.readouterr().out
    assert any("Configurações explícitas" in line and "ativas" in line for line in out.splitlines())


def test_repo_rich_shows_a_single_next_step(case_repo, capsys, rich_tty):
    repo, profile, _ = case_repo
    terminal.Session(data_dir=profile).execute(f'/repo "{repo}"')
    out = capsys.readouterr().out
    assert out.count("Use /analyze") == 1 and out.count("/scope PATH") == 1
