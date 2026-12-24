"""Session reports in rich mode: styled, wrapped to the terminal and safe; plain mode keeps the legacy text."""
from __future__ import annotations

import re
from types import SimpleNamespace

import pytest
from prompt_toolkit.utils import get_cwidth

from anaconda_harness import investigation_ui, lens_ui, patch_ui, terminal, theme

ATTACK = "x\x1b[2J\u202eoculto\ud800"
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def _plan(**extra):
    result = {
        "repository": "C:/repo/" + ATTACK, "commit": "a" * 40, "scope": "src", "model": "gpt" + ATTACK,
        "provider": "codex-exec", "serving_model_metadata": "unavailable", "skill": None,
        "access_program_requested": "default", "selected": ["src/app.py", "src/" + ATTACK],
        "eligible_count": 2, "read_count": 2,
        "planning": {"prompt_reserve_bytes": 2104, "budget_tokens": 32000},
        "selection_status": "partial", "context_selection": {"omissions": [{"path": "src/big.py", "reason": "orçamento"}]},
        "exhausted_budgets": [], "capacity_blockers": [], "skipped": {},
    }
    return {**result, **extra}


def _privacy(allowed=True, flags=()):
    return {"commit": "b" * 40, "scope": "src", "selected": ["src/app.py"], "flags": list(flags),
            "allowed_to_send": allowed, "selection_status": "selected_scope"}


@pytest.fixture
def rich(rich_tty, monkeypatch):
    """Rich mode through a fake TTY (D1); capture the fragments ``(style, text)`` of every emit at a width."""
    captured: list[tuple[str, str]] = []

    def install(width=100, unicode=True):
        m = rich_tty(width=width, unicode=unicode)
        captured.clear()

        def fake_emit(*blocks, stream=None, flush=False):
            captured.extend(theme.render(blocks, m))
        for module in (terminal, lens_ui, patch_ui, investigation_ui):
            monkeypatch.setattr(module, "emit", fake_emit)
        monkeypatch.setattr(theme, "emit_fragments", lambda fragments, stream=None, flush=False:
                            captured.extend(fragments))
        return captured
    return install


def _text(fragments):
    return "".join(text for _, text in fragments)


def _styled(fragments, style):
    return "".join(text for s, text in fragments if s == f"class:{style}")


def _assert_fits(text, width):
    for line in text.splitlines():
        assert get_cwidth(line) <= width, line


def _assert_safe(fragments):
    for style, text in fragments:
        assert "\x1b" not in text and "\u202e" not in text and "\ud800" not in text
        assert style == "" or style.startswith("class:")


# ---------------------------------------------------------------- /ajuda


@pytest.mark.parametrize("width", [100, 50])
def test_help_is_grouped_styled_and_fits(rich, width):
    out = rich(width)
    terminal._help()
    text = _text(out)
    _assert_fits(text, width)
    assert "▸ Comandos da sessão" in text
    assert "Começar e conversar" in _styled(out, "title")
    assert "/ajuda" in _styled(out, "accent")
    assert "[COMANDO|GRUPO]" in _styled(out, "muted")
    assert "relativos à raiz Git" in _styled(out, "muted")


def test_help_long_usage_moves_description_to_next_line(rich):
    out = rich(100)
    terminal._help()
    lines = _text(out).splitlines()
    index = lines.index("  /login [entrar|dispositivo|codex [entrar|dispositivo]|claude-code]")
    same_group = next(line for line in lines if line.startswith("  /modelo "))
    assert lines[index + 1].strip().startswith("consultar a sessão")
    assert lines[index + 1].index("consultar") == same_group.index("selecionar")  # group's description column


def test_help_topic_uses_command_columns_in_rich(rich):
    out = rich(100)
    terminal._help("investigação")
    text = _text(out)
    assert " — " not in text
    assert "/caso-criar" in _styled(out, "accent")
    columns = {line.index(desc) for line, desc in zip(text.splitlines(), ("listar", "consultar"))}
    assert len(columns) == 1


def test_help_plain_keeps_legacy_text_and_unglues_long_usages(capsys):
    terminal._help()
    out = capsys.readouterr().out
    assert "\n  /ajuda [COMANDO|GRUPO]        mostrar os comandos disponíveis" in out
    assert "\n  /analisar [CAMINHO ou BYTES]  analisar o código Python" in out
    pad = " " * 32
    assert ("\n  /login [entrar|dispositivo|codex [entrar|dispositivo]|claude-code]\n"
            + pad + "consultar a sessão" in out)
    assert "\n  /decidir ID_DO_ACHADO ESTADO NOTA\n" + pad + "registrar uma decisão humana" in out
    assert "\x1b" not in out
    terminal._help("investigação")
    assert capsys.readouterr().out.startswith("/casos — listar investigações locais do repositório\n")


# ---------------------------------------------------------------- reports


@pytest.mark.parametrize("width", [100, 50])
def test_plan_uses_fields_meter_and_warnings(rich, width):
    out = rich(width)
    terminal._show_plan(_plan())
    text = _text(out)
    _assert_fits(text, width)
    _assert_safe(out)
    assert "▸ Plano offline" in text
    assert re.search(r"^Repositório +C:/repo/", text, re.M)
    assert r"C:/repo/x\u001b[2J\u202eoculto\ud800" in "".join(text.split())  # wrapped, never truncated
    assert "Repositório:" not in text
    assert "▕█" in text and "7%" in text  # 2104 of 32000
    assert "Seleção parcial" in text and "Com o Codex, só a conversa" in text
    assert _styled(out, "warn").count("!") >= 2
    assert "nenhuma registrada" in _styled(out, "muted")


def test_plan_plain_is_the_legacy_text(capsys):
    terminal._show_plan(_plan(selection_status=None, context_selection=None, serving_model_metadata=None,
                              repository="C:/repo", model="gpt", selected=["src/app.py"]))
    assert capsys.readouterr().out == (
        "\nPlano offline\nRepositório: C:/repo\nCommit: " + "a" * 40 + "\nEscopo: src\nModelo: gpt\n"
        "Serviço do modelo: Codex CLI\nPrograma solicitado: padrão\nArquivos elegíveis: 2 · Arquivos lidos: 2\n"
        "Arquivos selecionados: 1\n  - src/app.py\nReserva do prompt: 2104 de 32000 bytes UTF-8\n"
        "Omissões: nenhuma registrada\n")


def test_privacy_marks_permission_with_state_glyph(rich):
    out = rich(100)
    terminal._show_privacy(_privacy(True))
    text = _text(out)
    assert "✓ Permitido enviar: sim" in text and "✓ " in _styled(out, "ok")
    assert "nenhum" in _styled(out, "muted")  # no flags found
    out = rich(50)
    terminal._show_privacy(_privacy(False, [{"path": ATTACK, "line": 3, "rule": "segredo"}]))
    _assert_safe(out)
    _assert_fits(_text(out), 50)
    assert "✗ " in _styled(out, "error") and "Envio bloqueado: possível segredo." in _text(out)


def test_privacy_plain_is_the_legacy_text(capsys):
    terminal._show_privacy(_privacy(True, [{"path": "a.py", "line": 3, "rule": "segredo"}]))
    assert capsys.readouterr().out == (
        "\nPrivacidade local\nCommit: " + "b" * 40 + "\nEscopo: src\nArquivos selecionados:\n  - src/app.py\n"
        "Sinais encontrados:\n  - a.py:3 — segredo\nPermitido enviar: sim (política, privacidade e limites)\n")


def test_generic_fields_nest_align_and_mark_states(rich):
    out = rich(80)
    terminal._fields({"python": "3.14", "codex_cli": None, "git_ok": True, "extras": [], "detalhes": {"a": 1}})
    text = _text(out)
    assert "indisponível" in _styled(out, "muted") and "—" in _styled(out, "muted")
    assert "✓ " in _styled(out, "ok") and "sim" in text and "True" not in text
    assert "detalhes" in _styled(out, "title")
    lines = text.splitlines()
    assert lines[0].index("3.14") == lines[1].index("indisponível")


def test_generic_fields_plain_translates_known_keys_and_keeps_the_rest(capsys):
    terminal._fields({"python": "3.14", "codex_cli": None, "git_ok": True, "extras": [], "lista": ["x"]})
    assert capsys.readouterr().out == "Python: 3.14\ncodex cli: indisponível\ngit ok: True\nextras: —\nlista\n  • x\n"


# ---------------------------------------------------------------- lenses and patches


@pytest.mark.parametrize("width", [100, 50])
def test_lens_list_highlights_ids_and_wraps(rich, width):
    out = rich(width)
    lens_ui._list(SimpleNamespace(lenses=()))
    text = _text(out)
    _assert_fits(text, width)
    assert "injecao" in _styled(out, "accent")
    assert "CWE-78" in _styled(out, "muted")
    assert re.search(r"^Lentes ativas +nenhuma$", text, re.M)


def test_lens_list_plain_is_the_legacy_text(capsys):
    lens_ui._list(SimpleNamespace(lenses=("injecao",)))
    out = capsys.readouterr().out
    assert out.startswith("  injecao · Injeção em comandos, consultas e expressões · CWE-77, CWE-78")
    assert "\n      dado externo compondo SQL" in out
    assert out.endswith("\nLentes ativas: injecao\n")


DIFF = "--- a/app.py\n+++ b/app.py\n@@ -1,2 +1,2 @@\n contexto\ud800\n-velho\u202e\n+novo\x1b[2J\n"


@pytest.mark.parametrize("width", [100, 50])
def test_patch_diff_is_coloured_by_line_kind(rich, width):
    out = rich(width)
    patch_ui._show_diff(DIFF)
    _assert_safe(out)
    _assert_fits(_text(out), width)
    assert "+novo\\u001b[2J" in _styled(out, "diff.add")
    assert "-velho\\u202e" in _styled(out, "diff.del")
    assert "@@ -1,2 +1,2 @@" in _styled(out, "diff.hunk")
    assert "--- a/app.py" in _styled(out, "muted") and "+++ b/app.py" in _styled(out, "muted")
    assert "+++" not in _styled(out, "diff.add")


def test_patch_diff_plain_is_the_legacy_text(capsys):
    patch_ui._show_diff(DIFF)
    assert capsys.readouterr().out == (
        "  --- a/app.py\n  +++ b/app.py\n  @@ -1,2 +1,2 @@\n   contexto\\ud800\n  -velho\\u202e\n  +novo\\u001b[2J\n")


def test_patch_test_result_is_a_state_note(rich):
    out = rich(100)
    result = SimpleNamespace(patch_id="patch_" + "c" * 32, state="VALIDADO", response=None, reasons=[],
                                diff="", tests={"estourou_prazo": False, "codigo": 1, "tempo": 1.25, "saida": "F"})
    patch_ui._show_result(result)
    text = _text(out)
    assert "✗ Tests: exit code 1 in 1.2 s" in text or "✗ Tests: exit code 1 in 1.3 s" in text
    assert "✗ " in _styled(out, "error")
    assert "! " in _styled(out, "warn") and "Nothing was applied" in text


# ---------------------------------------------------------------- session loop and real output


def test_session_errors_and_exit_in_rich(rich, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    out = rich(100)
    monkeypatch.setattr(terminal, "interactive_console", lambda commands: None)
    lines = iter(["/escopo ../\x1b[2J"])

    def fake_input(prompt=""):
        try:
            return next(lines)
        except StopIteration:
            raise EOFError from None
    monkeypatch.setattr("builtins.input", fake_input)
    monkeypatch.setattr(terminal.Session, "execute", lambda self, line: (_ for _ in ()).throw(ValueError(line)))
    assert terminal.session(data_dir=tmp_path / "dados") == 0
    _assert_safe(out)
    assert "✗ " in _styled(out, "error")
    assert "/escopo ../\\u001b[2J" in _text(out) and "ANACONDA:" not in _text(out)  # Rich output without a prefix.
    assert "Session closed." in _styled(out, "muted")


def test_colour_tty_reaches_stdout_with_ansi_and_no_raw_escapes(rich_tty, capsys):
    rich_tty(color=True, width=60)
    terminal._show_privacy(_privacy(True, [{"path": ATTACK, "line": None, "rule": "r"}]))
    raw = capsys.readouterr().out
    assert "\x1b[" in raw and "\x1b[2J" not in raw and "\u202e" not in raw
    text = ANSI.sub("", raw).replace("\r", "")
    assert "✓ Permitido enviar: sim" in text
    _assert_fits(text, 60)


def test_force_color_without_tty_stays_plain(monkeypatch, capsys):
    monkeypatch.setenv("FORCE_COLOR", "1")
    terminal._show_privacy(_privacy(True))
    out = capsys.readouterr().out
    assert "\x1b" not in out and out.startswith("\nPrivacidade local\nCommit: ")


# ---------------------------------------------------------------- F2: layout of the session reports


def _lines(text):
    return text.splitlines()


def test_help_uses_one_column_for_every_group(rich):
    out = rich(100)
    terminal._help()
    lines = _lines(_text(out))
    columns = {line.index(desc) for line, desc in (
        (next(l for l in lines if l.startswith("  /sair ")), "encerrar"),
        (next(l for l in lines if l.startswith("  /repo ")), "escolher"),
        (next(l for l in lines if l.startswith("  /casos ")), "listar"))}
    assert columns == {2 + 29 + 2}
    assert "mostrar os comandos disponíveis" not in _styled(out, "muted")  # descriptions in the default colour


def test_plan_lists_context_omissions_under_their_own_subtitle(rich):
    out = rich(100)
    terminal._show_plan(_plan())
    lines = _lines(_text(out))
    selected = lines.index("Arquivos selecionados  2")
    omitted = lines.index("Omitidos do contexto  1")
    assert selected < omitted
    assert not any("src/big.py" in line for line in lines[selected:omitted])
    assert "src/big.py" in lines[omitted + 1] and " · orçamento" in _styled(out, "muted")
    assert re.search(r"^Arquivos elegíveis +2$", "\n".join(lines), re.M)
    assert re.search(r"^Arquivos lidos +2$", "\n".join(lines), re.M)


def test_plan_without_omissions_has_no_omitted_subtitle(rich):
    out = rich(100)
    terminal._show_plan(_plan(context_selection=None))
    assert "Omitidos do contexto" not in _text(out)


LONG_DIFF = "@@ -1 +1 @@\n+" + "x = 1  # " + "comentário longo " * 6 + "\n-y\n"


@pytest.mark.parametrize("unicode,marker", [(True, "┆"), (False, ":")])
def test_patch_diff_breaks_long_lines_keeping_style_and_marking_continuations(rich, unicode, marker):
    out = rich(50, unicode=unicode)
    patch_ui._show_diff(LONG_DIFF)
    text = _text(out)
    _assert_fits(text, 50)
    lines = _lines(text)
    added = [index for index, line in enumerate(lines) if line.startswith("  +x = 1")][0]
    assert lines[added + 1].startswith("  " + marker)
    assert marker in _styled(out, "muted")
    assert "".join(lines[added:added + 4]).count("comentário") >= 2  # nothing dropped
    assert "comentário longo" in _styled(out, "diff.add").replace("\n", "")
    assert all(line == line.rstrip() or "comentário" in line for line in lines)


def test_patch_test_output_keeps_line_breaks_in_plain(capsys):
    result = SimpleNamespace(patch_id="patch_" + "c" * 32, state="REJEITADO", response=None, reasons=[],
                                diff="", tests={"estourou_prazo": False, "codigo": 1, "tempo": 1.0,
                                                 "saida": "F.\n1 failed\x1b[2J"})
    patch_ui._show_result(result)
    out = capsys.readouterr().out
    assert "F.\n1 failed\\u001b[2J\n" in out and "\\u000a" not in out


def test_patch_result_title_has_short_id_state_tone_and_full_id(rich):
    out = rich(100)
    result = SimpleNamespace(patch_id="patch_" + "c" * 32, state="VALIDADO", response=None, reasons=[],
                                diff="+a\n", tests=None)
    patch_ui._show_result(result)
    lines = _lines(_text(out))
    assert "▸ Patch cccccccc  VALIDATED" in lines
    assert "VALIDATED" in _styled(out, "info")
    assert re.search(r"^ID +patch_c{32}$", _text(out), re.M)
    assert "Proposed diff  0 files · +1 −0" in lines and "Proposed diff:" not in lines  # Round 6 puts the summary in the title.


def test_patch_list_is_a_two_line_card(rich, monkeypatch):
    out = rich(100)
    monkeypatch.setattr(patch_ui, "patches", lambda data_dir: [
        {"id": "patch_" + "a" * 32, "estado": "APLICADO", "criado_em": "2026-12-11T10:22:33.1", "arquivos": ["x.py"],
         "motivo": ""}])
    patch_ui._list(SimpleNamespace(data_dir="x"))
    lines = _lines(_text(out))
    # The same local time format as /historico.
    assert re.fullmatch(r"aaaaaaaa  APPLIED     11/12(/2026)? 10:22  x\.py", lines[1])
    assert lines[2] == "  patch_" + "a" * 32 and ("  patch_" + "a" * 32) in _styled(out, "muted")


def test_lens_list_cards_align_ids_and_separate_items(rich):
    out = rich(100)
    lens_ui._list(SimpleNamespace(lenses=()))
    lines = _lines(_text(out))
    assert lines[1].startswith("▸ Lentes")
    first = lines.index(next(line for line in lines if line.startswith("  injecao ")))
    title_x = lines[first].index("Injeção")
    assert lines[first + 1].index("CWE-77") == title_x
    second = lines.index(next(line for line in lines if line.startswith("  caminho ")))
    assert lines[second - 1] == "" and lines[second].index("Caminhos") == title_x


def test_lens_coverage_aligns_counts_and_marks_families_with_lens(rich):
    out = rich(100)
    lens_ui._coverage()
    lines = _lines(_text(out))
    counts = {re.search(r"\d+/\d+", line).end() for line in lines[1:]}  # right-aligned counts
    assert len(counts) == 1
    assert "✓" in _styled(out, "ok") and "sem lente" in _styled(out, "muted")


@pytest.mark.parametrize("width", [24, 50, 100])
def test_session_skill_list_uses_bold_commands_and_english_descriptions(rich, width):
    out = rich(width)
    terminal.Session().configure_review("/skill", None)
    text = _text(out)
    assert "▸ Skill tutorial" in text
    assert "bold" in theme.TOKENS["brand"]
    for command in ("/skill", "/code-review", "/compact", "/context-window", "/help keys", "/ask TEXT"):
        assert command in _styled(out, "brand")
    assert "---" in text
    _assert_fits(text, width)


def test_policy_empty_lists_say_none_in_muted(rich):
    out = rich(100)
    terminal._show_policy({"repository": "C:/r", "policy": {"configured": True, "allow_send": True,
                                                            "allow": ["src"], "deny": []}})
    lines = _lines(_text(out))
    assert lines[lines.index("Negar") + 1] == "  nenhum" and "nenhum" in _styled(out, "muted")


FOUND = {"commit": "c" * 40, "coverage": {"searchable_files": 1, "eligible_files": 2, "returned_results": 1,
                                          "candidate_results": 1, "relations": 1, "unresolved_calls": 0},
         "results": [{"path": "a.py", "start_line": 3, "snippet": "        return " + ATTACK,
                      "relations": [{"source_path": "b.py", "source_line": 9, "target_path": "a.py", "target_line": 3}]}]}


def test_search_puts_location_above_dedented_code_and_uses_glyph_relations(rich, monkeypatch):
    out = rich(100)
    session = terminal.Session()
    monkeypatch.setattr(session, "repository_action", lambda action, **values: FOUND)
    session.execute_command("/buscar", "consulta")
    _assert_safe(out)
    lines = _lines(_text(out))
    location = lines.index("a.py:3")
    assert "a.py:3" in _styled(out, "accent")
    assert lines[location + 1].startswith("    return x\\u001b[2J")
    assert lines[location + 2] == "    call b.py:9 › a.py:3"
    assert "->" not in _text(out) and lines[1].startswith("▸ Search")


def _analysis():
    return {"audit_id": "audit_" + "d" * 32, "summary": "1 observações de regras em 1 arquivos Python.",
            "findings": [{"rule_id": "R1", "path": "a.py", "line": 2, "observation": "obs"}],
            "coverage": {"scanned": ["a.py"]}, "resource_usage": {"ast_parses": 1, "ast_cache_hits": 0},
            "planning": {"spent_bytes": 900, "budget_bytes": 1000}, "selection_status": "selected_scope",
            "omitted_findings": 0, "cyclomatic_complexity": {"total": 0, "functions": []},
            "evidence_seal": {"root": "e" * 64}}


def test_analysis_summary_becomes_fields_and_a_meter(rich, monkeypatch, tmp_path):
    out = rich(100)
    monkeypatch.setattr(terminal.repository_actions, "run", lambda request, **caches: _analysis())
    monkeypatch.setattr(terminal, "activity", lambda message: None)
    session = terminal.Session(repo=tmp_path, scope="src")
    session.local_analysis("/analisar", "1000")
    text = _text(out)
    for label, value in (("Findings", "1"), ("Python files", "1"), ("Analysis ID", "audit_" + "d" * 32),
                         (r"Analyzed size", r"900 bytes of 1 KB")):
        assert re.search(rf"^{label} +{value}$", text, re.M), label
    assert "Raiz Merkle" not in text  # the seal stays in /relatorio
    assert "90%" in _styled(out, "warn")  # meter warns from 80%
    assert text.splitlines()[1] == "▸ Local analysis"


def test_read_gutter_has_continuation_marker_and_no_trailing_space(rich, monkeypatch):
    rich(40)
    monkeypatch.setattr(terminal, "_rich", lambda: True)
    fragments = terminal._numbered_fragments([(1, ""), (2, "y" * 50)])
    text = _text(fragments)
    assert text.splitlines() == ["    1 │", "    2 │ " + "y" * 32, "      ┆ " + "y" * 18]
