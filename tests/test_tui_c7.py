"""Ciclo 7 de UX da TUI/CLI: só a exibição muda; exceções, JSON, códigos de saída e o que vai ao modelo não."""
from __future__ import annotations

import hashlib
import io
import json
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
    """Records the snake's labels and when it starts and stops."""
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
def snake(monkeypatch):
    FakeWaiting.events = []
    monkeypatch.setattr(motion, "Waiting", FakeWaiting)
    return FakeWaiting.events


@pytest.fixture
def ambiente(tmp_path):
    repo = tmp_path / "repo"
    fixture_repository(repo, {"calc.py": "def soma(a, b):\n    return a - b\n"}, "base")
    perfil = tmp_path / "perfil"
    commit = git(repo, "rev-parse", "HEAD").strip()
    with ledger.patch_attempt(perfil, commit_base=commit,
                              pedido_sha256=hashlib.sha256(b"pedido").hexdigest()) as patch_id:
        ledger.transicionar_patch(perfil, patch_id, "VALIDADO", diff_sha256=hashlib.sha256(DIFF.encode()).hexdigest(),
                                  arquivos=["calc.py"], desfechos={"diff": DIFF})
    session = SimpleNamespace(data_dir=perfil, repo=repo, revisado=None)
    return session, patch_id


def respostas(monkeypatch, valores):
    fila = iter(valores)
    monkeypatch.setattr("builtins.input", lambda prompt: next(fila))
    monkeypatch.setattr(patch_ui, "_interativo", lambda: True)


@pytest.fixture
def case_repo(tmp_path):
    repo = tmp_path / "repo"
    fixture_repository(repo, {"src/app.py": "value = 1\n"}, "c7")
    profile = tmp_path / "profile"
    case = investigations.create(profile, repo, "src", authorized=True,
                                 hypothesis="A soma ignora taxas", contract="A soma inclui as taxas")
    return repo, profile, case["id"]


# ---------------------------------------------------------------- item 1: \t e \r\n legíveis, controles escapados


def test_answer_expands_tabs_and_crlf_but_escapes_loose_cr_and_esc(capsys):
    display.print_answer("a\tb\r\nc\rd\x1b[31m")
    assert capsys.readouterr().out == "a   b\nc\\u000dd\\u001b[31m\n"


def test_diff_expands_tabs(capsys):
    patch_ui._mostrar_diff("+\tx = 1\n-\x1b[2J\n")
    out = capsys.readouterr().out
    assert "+   x = 1" in out and "\\u0009" not in out and "\\u001b[2J" in out


def test_read_page_expands_tabs(tmp_path, capsys):
    repo = tmp_path / "repo"
    fixture_repository(repo, {"a.py": "\tx = 1\nif x:\n\ty = 2\n"}, "tabs")  # ESC: the inventory withholds it
    terminal.Session(repo=repo, data_dir=tmp_path / "p").execute("/ler a.py")
    out = capsys.readouterr().out
    assert "│     x = 1" in out and "│     y = 2" in out and "\\u0009" not in out


# ---------------------------------------------------------------- itens 2, 3 e 4: /aplicar


def _reprovado(*_args):
    saida = "x" * 2000 + "FIM\x1b[2J"
    return (["testes reprovados (código 1)"],
            {"testes": {"codigo": 1, "saida": saida, "tempo": 1.5, "estourou_prazo": False}})


def test_rejected_apply_shows_situation_output_and_next_step(ambiente, monkeypatch, capsys, snake):
    session, patch_id = ambiente
    respostas(monkeypatch, ["sim", implementation.id_curto(patch_id)])
    monkeypatch.setattr(implementation, "verificar_apos_revisao", _reprovado)
    with pytest.raises(ValueError) as caught:
        patch_ui.handle_patch(session, "/aplicar", patch_id)
    message = str(caught.value)
    assert message.startswith("Patch REJEITADO após os testes revisados: testes reprovados (código 1)")
    assert "Próximo: /implementar de novo, ajustando o pedido ou --testes=CAMINHO." in message
    out = capsys.readouterr().out
    assert "código 1 em 1.5 s" in out and "(últimos 1500 caracteres)" in out
    assert "FIM\\u001b[2J" in out and "\x1b" not in out


def test_apply_runs_the_reviewed_tests_under_the_snake_after_confirming(ambiente, monkeypatch, snake):
    session, patch_id = ambiente
    order = []
    fila = iter(["sim", implementation.id_curto(patch_id)])
    monkeypatch.setattr("builtins.input", lambda prompt: order.append("input") or next(fila))
    monkeypatch.setattr(patch_ui, "_interativo", lambda: True)
    monkeypatch.setattr(implementation, "verificar_apos_revisao",
                        lambda *a: (order.append(("testes", list(snake))), ([], {}))[1])
    monkeypatch.setattr(implementation, "aplicar", lambda *a, **k: order.append("aplicar"))
    patch_ui.handle_patch(session, "/aplicar", patch_id)
    assert order[:2] == ["input", "input"]
    assert order[2][0] == "testes" and order[2][1][-1][1].startswith("Rodando os testes revisados")
    assert order[3] == "aplicar"


def test_implement_asks_the_provider_under_the_snake(monkeypatch, snake, capsys):
    preparo = SimpleNamespace(raiz="repo", commit="c" * 40, bytes=10, tokens_estimados=3, testes=(), alvos=("calc.py",))
    monkeypatch.setattr(implementation, "preparar", lambda *a, **k: preparo)
    calls = []

    def implementar(*a, **k):
        calls.append(list(snake))
        return SimpleNamespace(patch_id="patch_" + "a" * 32, estado="VALIDADO", resposta=None, motivos=(), diff=DIFF,
                               testes=None)
    monkeypatch.setattr(implementation, "implementar", implementar)
    session = SimpleNamespace(repo="repo", scope=".", data_dir="d", include_config=False, provider="codex",
                              model="gpt-x", blue=False)
    patch_ui.handle_patch(session, "/implementar", "corrigir", authorized=True)
    assert calls[0][-1][0] == "start" and calls[0][-1][1].startswith("Pedindo o patch ao Codex CLI")
    curto = implementation.id_curto("patch_" + "a" * 32)
    assert f"Próximo: /aplicar {curto} ou /descartar {curto}" in capsys.readouterr().out  # item 16


def test_applied_patch_lists_files_and_how_to_review_or_undo(ambiente, monkeypatch, capsys):
    session, patch_id = ambiente
    respostas(monkeypatch, ["sim", implementation.id_curto(patch_id)])
    monkeypatch.setattr(implementation, "verificar_apos_revisao", lambda *a: ([], {}))
    patch_ui.handle_patch(session, "/aplicar", patch_id)
    out = capsys.readouterr().out
    assert "Alterados: calc.py" in out and "Revisar: git diff" in out and "Desfazer: git restore calc.py" in out
    assert "a + b" in (session.repo / "calc.py").read_text(encoding="utf-8")


def test_applied_files_split_changed_and_new():
    diff = (DIFF + "diff --git a/test_novo.py b/test_novo.py\nnew file mode 100644\n--- /dev/null\n"
            "+++ b/test_novo.py\n@@ -0,0 +1 @@\n+x = 1\n")
    assert patch_ui._arquivos_aplicados(diff) == (["calc.py"], ["test_novo.py"])
    blocks = patch_ui._desfazer_blocos(["calc.py"], ["test_novo.py"])
    text = "\n".join(str(getattr(b, "text", "")) + str(getattr(b, "value", "")) for b in blocks)
    assert "git restore calc.py ; apague test_novo.py" in text


# ---------------------------------------------------------------- item 5: erros de caso/checkpoint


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


# ---------------------------------------------------------------- itens 6, 7 e 8: casos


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
    assert str(caught.value) == (f'Este caso usa o escopo src; a sessão está em ".". '
                                 f"Use /escopo src e repita /caso {case_id}.")


# ---------------------------------------------------------------- itens 9 e 10: provedor e CLI


def test_timeout_during_conversation(monkeypatch):
    session = terminal.Session()

    def ask(*a, **k):
        raise ProviderError("timeout", "Codex excedeu o limite de execução.")
    monkeypatch.setattr(session.chat, "ask", ask)
    with pytest.raises(ProviderError) as caught:
        session.ask("pergunta")
    assert str(caught.value) == "Codex excedeu o limite de execução."  # a exceção não muda
    text = terminal._error_blocks(caught.value)[0].text
    assert text == (f"ANACONDA: O Codex não respondeu em {TIMEOUT_SECONDS} s. Nada entrou na conversa. "
                    "↑ recupera a pergunta; para enviar menos, use /escopo ou /orcamento.")


def test_rate_limit_and_failure_during_conversation():
    raw = ("O Codex registrou uma falha durante a revisão. O provedor informou um limite de uso. "
           "Confira a cota antes de repetir a auditoria.")
    assert display.human_error(raw, console=True) == (
        "Limite de uso do Codex atingido. Tente mais tarde ou use /provedor claude-code.")
    failure = "O Codex registrou uma falha durante a revisão. O provedor recusou a solicitação."
    shown = display.human_error(failure, console=True, conversation=True)
    assert "conversa" in shown and "revisão" not in shown and "auditoria" not in shown
    assert display.human_error(failure, console=True) == failure


def test_cli_login_and_checksum_messages():
    shown = display.human_error("O Codex não confirmou o login pelo ChatGPT. Use /login entrar no ANACONDA.",
                                console=False)
    assert shown == "O Codex não confirmou o login pelo ChatGPT. Rode anaconda login entrar."
    raw = "O executável de Codex difere do checksum esperado. Confira ANACONDA_CODEX_SHA256 na distribuição oficial."
    assert display.human_error(raw, console=False) == (
        raw + " Comum após atualizar o Codex. Nada foi enviado. Veja anaconda diagnostico.")


# ---------------------------------------------------------------- itens 11, 12 e 13: conversa


def _answer(text="Veja src/a.py:12.\n```\ncodigo()\n```", **extra):
    return {"answer": text, "provider": "codex", "model": "gpt-x", "commit": "abcdef1234567890",
            "selected": ["src/a.py"], "prompt_bytes": 2048,
            "provider_execution": {"evaluation_status": "inconclusive"}, **extra}


def test_rich_answer_has_header_code_indent_footer_and_short_repeat_warning(monkeypatch, capsys, rich_tty, snake):
    session = terminal.Session()
    monkeypatch.setattr(session.chat, "ask", lambda *a, **k: _answer())
    session.ask("primeira")
    first = capsys.readouterr().out
    session.ask("segunda")
    second = capsys.readouterr().out
    assert "── Resposta · Codex CLI · gpt-x" in first
    assert "      codigo()" in first
    assert "Fontes: 1 arquivo · 2 KB · commit abcdef123456" in first and "Próximo:" in first
    assert "Identidade do modelo inconclusiva nesta resposta de conversa." in first
    assert "Identidade do modelo inconclusiva nesta resposta de conversa." not in second
    assert "inconclusiva" in second
    assert snake[0] == ("start", "Consultando Codex CLI · Ctrl+C cancela")  # item 16


def test_rich_answer_marks_citations_in_accent(rich_tty):
    blocks = terminal._answer_blocks(_answer(), "codex", "gpt-x")
    parts = [part for block in blocks for part in getattr(block, "parts", ())]
    assert ("accent", "src/a.py:12") in parts


def test_plain_answer_is_unchanged(monkeypatch, capsys):
    session = terminal.Session()
    monkeypatch.setattr(session.chat, "ask", lambda *a, **k: _answer("texto"))
    session.ask("pergunta")
    assert capsys.readouterr().out == "Identidade do modelo inconclusiva nesta resposta de conversa.\ntexto\n"


@pytest.mark.parametrize("command", ["/config on", "/contexto on", "/modelo gpt-y", "/orcamento 1000",
                                     "/skill threat-modeling"])
def test_restart_notice_only_with_history(command, capsys):
    session = terminal.Session()
    session.chat.history.append(("p", "r"))
    session.execute(command)
    assert "A conversa recomeçou: as perguntas anteriores não serão enviadas." in capsys.readouterr().out
    session.execute(command.replace(" on", " off") if " on" in command else command)
    assert "A conversa recomeçou" not in capsys.readouterr().out


def test_case_switch_announces_restart(case_repo, capsys):
    repo, profile, case_id = case_repo
    session = terminal.Session(repo=repo, scope="src", data_dir=profile)
    session.chat.history.append(("p", "r"))
    session.execute(f"/caso {case_id}")
    assert "A conversa recomeçou" in capsys.readouterr().out


def test_secret_answer_is_announced_as_not_kept(monkeypatch, capsys):
    session = terminal.Session()
    monkeypatch.setattr(session.chat, "ask", lambda *a, **k: {"answer": "SEGREDO"})
    monkeypatch.setattr(terminal, "privacy_flags", lambda files: [{"rule": "x"}] if "SEGREDO" in files["answer"] else [])
    session.ask("pergunta")
    assert "Esta resposta não entra no histórico (possível segredo)." in capsys.readouterr().out


def test_sources_confirmation_rich_shows_size_ranges_and_scope(capsys, rich_tty, monkeypatch):
    session = terminal.Session(budget=32_000)
    context = SimpleNamespace(
        revision=SimpleNamespace(root="repo", commit="c" * 40, scope="src"), paths=("src/a.py",),
        reference_paths=(), lines_by_path=(("src/a.py", (1, 2, 4, 5, 6, 7, 8, 9)),), restorable=(),
        may_reduce=False, size_bytes=4200)
    monkeypatch.setattr(terminal, "_ask", lambda prompt: "sim")
    assert session.confirm_sources(context) is True
    out = capsys.readouterr().out
    assert "4,2 KB de 32 KB" in out and "1–2, 4–9" in out
    assert "Vale para as próximas perguntas desta conversa; /contexto off para parar." in out


def test_later_questions_say_the_approved_sources_are_reused(monkeypatch, capsys, rich_tty, snake):
    session = terminal.Session()
    monkeypatch.setattr(session.chat, "ask", lambda *a, **k: _answer(selected=["a.py", "b.py"]))
    session.ask("pergunta")
    assert "Com as fontes aprovadas (2 arquivos)." in capsys.readouterr().out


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


@pytest.mark.parametrize("logged, verdict", [(True, "Pronto para conversar com o Codex CLI."),
                                             (False, "Falta: /login entrar")])
def test_doctor_console_says_yes_no_and_a_verdict(monkeypatch, capsys, logged, verdict):
    monkeypatch.setattr(terminal, "doctor", lambda: _DOCTOR)
    monkeypatch.setattr(codex, "logged_in", lambda: logged)
    terminal.Session().execute("/diagnostico")
    out = capsys.readouterr().out
    assert "True" not in out and "False" not in out and "sim" in out and "não" in out
    assert out.rstrip().endswith(verdict)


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
