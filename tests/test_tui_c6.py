"""Check rich-mode changes while preserving JSON, Markdown and plain output."""
from __future__ import annotations

import io
import re
import subprocess
import sys

import pytest

from anaconda_harness import cli, lens_ui, motion, terminal, theme
from anaconda_harness.inspection import history, repository_report


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


def commit(repo):
    git(repo, "add", ".")
    git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false",
        "-c", "core.hooksPath=", "commit", "-qm", "fixture")


def _repo(tmp_path, files):
    repo = tmp_path / "repo"
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text, encoding="utf-8")
    git(repo, "init", "-q")
    git(repo, "config", "core.autocrlf", "false")
    commit(repo)
    return repo, tmp_path / "perfil"


_MANY = {
    "app/a1.py": "def f(x):\n" + "    assert x\n" * 20,  # 20 baixos, linhas 2..21
    "app/a2.py": "def g(x=[]):\n    return x\n",  # Medium severity.
    "app/a10.py": "def h(x=[]):\n    return x\n",  # Medium severity, after a2 in natural order.
}


@pytest.fixture
def many(tmp_path):
    return _repo(tmp_path, _MANY)


@pytest.fixture
def clean(tmp_path):
    return _repo(tmp_path, {"app/ok.py": "def f(x):\n    return x\n"})


@pytest.fixture
def no_send(monkeypatch):
    monkeypatch.setattr(cli.Conversation, "ask", lambda *a, **k: pytest.fail("nada deve ir ao modelo"))
    monkeypatch.setattr(terminal.Conversation, "ask", lambda *a, **k: pytest.fail("nada deve ir ao modelo"))


def _console(lines, data_dir, monkeypatch, capsys, **kwargs):
    monkeypatch.setattr(terminal, "interactive_console", lambda commands: None)
    monkeypatch.setattr(sys, "stdin", io.StringIO("\n".join([*lines, "/sair"]) + "\n"))
    assert terminal.session(data_dir=data_dir, **kwargs) == 0
    return capsys.readouterr().out


def _findings(repo, profile):
    audit_id = history(profile, repo)[0]["audit_id"]
    return audit_id, repository_report(profile, repo, audit_id)["findings"]


# ---------------------------------------------------------------- item 1: /achados compacto


def test_findings_rich_is_a_sorted_compact_list(many, monkeypatch, capsys, rich_tty, no_send):
    repo, profile = many
    out = _console([f'/repo "{repo}"', "/analisar", "/achados"], profile, monkeypatch, capsys)
    section = out[out.rindex("▸ Achados"):]
    assert section.startswith("▸ Achados  22 · 2 médios · 20 baixos")
    rows = re.findall(r"^  ([0-9a-f]{8})  (\S+)\s+(ANA\d+)\s+(\S+)  ", section, re.M)
    assert len(rows) == 22  # Review all identifiers without truncation.
    assert [row[3] for row in rows[:3]] == ["app/a2.py:1", "app/a10.py:1", "app/a1.py:2"]
    assert rows[0][1] == "média" and rows[2][1] == "baixa"
    assert "Valor padrão mutável" in section
    assert "e mais" not in section
    assert "hypothesis" not in section and "finding_" not in section


def test_findings_rich_at_60_columns_never_split_an_id(many, monkeypatch, capsys, rich_tty, no_send):
    rich_tty(width=60)
    repo, profile = many
    out = _console([f'/repo "{repo}"', "/analisar", "/achados"], profile, monkeypatch, capsys)
    section = out[out.rindex("▸ Achados"):]
    assert len(re.findall(r"^  [0-9a-f]{8}  ", section, re.M)) == 22
    assert all(len(line) <= 60 for line in section.splitlines())


def test_findings_plain_keeps_fields_but_in_portuguese(many, monkeypatch, capsys, no_send):
    repo, profile = many
    out = _console([f'/repo "{repo}"', "/analisar", "/achados"], profile, monkeypatch, capsys)
    assert "Hipótese:" in out and "hypothesis" not in out and "\x1b" not in out and "\r" not in out


# ---------------------------------------------------------------- items 2 and 3: short IDs and /estado


def test_state_accepts_a_short_id_with_or_without_prefix(many, monkeypatch, capsys, rich_tty, no_send):
    repo, profile = many
    _console([f'/repo "{repo}"', "/analisar"], profile, monkeypatch, capsys)
    _, findings = _findings(repo, profile)
    target = next(f for f in findings if f["path"] == "app/a2.py")
    short = target["finding_id"][len("finding_"):][:8]
    out = _console([f'/repo "{repo}"', f"/estado {short}", f"/estado finding_{short}"], profile, monkeypatch, capsys)
    assert out.count(f"Achado {short}") == 2
    assert "ANA101" in out and "app/a2.py:1" in out and "hipótese" in out
    assert "HYPOTHESIS" not in out.replace(f"/decidir {short} UNDER_REVIEW", "")
    assert f"Próximo: /decidir {short} em-revisao NOTA" in out  # End-to-end check of the Portuguese form.


def test_decide_accepts_a_short_id(many, monkeypatch, capsys, rich_tty, no_send):
    repo, profile = many
    _console([f'/repo "{repo}"', "/analisar"], profile, monkeypatch, capsys)
    _, findings = _findings(repo, profile)
    short = findings[0]["finding_id"][len("finding_"):][:8]
    out = _console([f'/repo "{repo}"', f"/decidir {short} under_review revisar à tarde"], profile, monkeypatch, capsys)
    assert "em revisão" in out and "revisar à tarde" in out and "sustentado" in out


def test_short_id_resolver_rejects_ambiguity_listing_candidates(monkeypatch, tmp_path):
    from anaconda_harness import workflow
    rows = ["finding_abcdef01" + "1" * 56, "finding_abcdef01" + "2" * 56]
    monkeypatch.setattr(workflow, "_finding_candidates", lambda data_dir, prefix, repository: rows)
    with pytest.raises(ValueError, match=r"ambíguo.*abcdef011111.*abcdef012222"):
        workflow.resolve_finding_id(tmp_path, "abcdef01", repository=tmp_path)
    monkeypatch.setattr(workflow, "_finding_candidates", lambda data_dir, prefix, repository: rows[:1])
    assert workflow.resolve_finding_id(tmp_path, "finding_abcdef01", repository=tmp_path) == rows[0]
    assert workflow.resolve_finding_id(tmp_path, "abc", repository=tmp_path) == "abc"  # Preserve inputs too short to expand.


# ---------------------------------------------------------------- items 4 and 5: rich /relatorio


def test_report_rich_is_a_summary_and_compact_findings(many, monkeypatch, capsys, rich_tty, no_send):
    repo, profile = many
    out = _console([f'/repo "{repo}"', "/analisar", "/relatorio"], profile, monkeypatch, capsys)
    report = out[out.rindex("▸ Relatório"):]
    audit_id, _ = _findings(repo, profile)
    assert "### Observação" not in report and "- Fonte:" not in report and "Linha original" not in report
    assert "22 · 2 médios · 20 baixos" in report
    assert "média  ANA101  app/a2.py:1" in report
    assert f"… e mais 12 achados — /exportar {audit_id} para o relatório completo" in " ".join(report.split())


def test_report_plain_is_still_the_markdown(many, monkeypatch, capsys, no_send):
    repo, profile = many
    out = _console([f'/repo "{repo}"', "/analisar", "/relatorio"], profile, monkeypatch, capsys)
    assert "### Observação 1" in out and "- Linha original:" in out


# ---------------------------------------------------------------- items 6, 7 and 13: /analisar


def test_analysis_rich_sorts_and_cuts_the_findings(many, monkeypatch, capsys, rich_tty, no_send):
    repo, profile = many
    out = _console([f'/repo "{repo}"', "/analisar"], profile, monkeypatch, capsys)
    assert out.index("app/a2.py:1") < out.index("app/a10.py:1") < out.index("app/a1.py:2")
    assert "… e mais 7 achados — /achados" in out
    assert "app/a1.py:21" not in out


def test_analysis_rich_with_no_findings_points_to_the_lenses(clean, monkeypatch, capsys, rich_tty, no_send):
    repo, profile = clean
    out = _console([f'/repo "{repo}"', "/analisar"], profile, monkeypatch, capsys)
    assert "0 findings from 4 local rules. Use /lenses auto for a local review." in out and out.count("/lenses auto") == 1


def test_omissions_rich_are_one_block(tmp_path, monkeypatch, capsys, rich_tty, no_send):
    repo, profile = _repo(tmp_path, {"app/a.py": "x = 1\n" * 40, "app/b.py": "y = 2\n" * 40, "app/n.txt": "t\n",
                                    "app/m.md": "# m\n"})
    out = _console([f'/repo "{repo}"', "/analisar 100"], profile, monkeypatch, capsys)
    block = out[out.index("Excluded"):]
    assert re.search(r"Excluded\s+! \d+ files", out)
    assert "• 2 unsupported file types" in block
    assert "/analyze BYTES" in block
    assert "files excluded (" not in out


def test_one_shot_hints_name_the_cli(clean, monkeypatch, capsys, rich_tty, no_send):
    repo, profile = clean
    assert cli.main(["analisar", "--repo", str(repo), "--ledger-dir", str(profile)]) == 0
    out = capsys.readouterr().out
    assert "anaconda lenses auto" in out and "/lenses" not in out
    audit_id = history(profile, repo)[0]["audit_id"]
    assert cli.main(["achados", audit_id, "--repo", str(repo), "--ledger-dir", str(profile)]) == 0
    out = capsys.readouterr().out
    assert "anaconda analisar" in out and "/analisar" not in out
    assert cli.main(["historico", "--repo", str(repo), "--ledger-dir", str(profile)]) == 0
    assert "/analisar" not in capsys.readouterr().out


def test_one_shot_findings_hint_opens_the_full_list(tmp_path, monkeypatch, capsys, rich_tty, no_send):
    repo, _ = _repo(tmp_path, {"app.py": "def f(x):\n" + "    assert x\n" * 16})
    monkeypatch.chdir(repo)
    assert cli.main(["analisar"]) == 0
    output = " ".join(capsys.readouterr().out.split())
    hint = re.search(r"… e mais 1 achado — anaconda (achados audit_[0-9a-f]{32})", output)
    assert hint, output
    assert cli.main(hint[1].split()) == 0
    assert "▸ Achados  16 · 16 baixos" in capsys.readouterr().out


def test_report_rich_uses_singular_for_one_remaining_finding(tmp_path, monkeypatch, capsys, rich_tty, no_send):
    repo, profile = _repo(tmp_path, {"app.py": "def f(x):\n" + "    assert x\n" * 11})
    out = _console([f'/repo "{repo}"', "/analisar", "/relatorio"], profile, monkeypatch, capsys)
    assert "… e mais 1 achado — /exportar" in " ".join(out.split())


# ---------------------------------------------------------------- item 8: /lentes auto


class _LensSession:
    def __init__(self, selection):
        self.lenses, self.repo, self.scope, self.selection = (), "r", ".", selection

    def review_settings(self):
        return {}

    def repository_action(self, action, **values):
        if action == "lenses":  # the signals of the whole scope
            return {"lentes": self.selection["lentes"], "arquivos": {"total": 3, "lidos": 3}, "completo": True,
                    "sem_lente": self.selection["sem_lente"]}
        assert (action, values) == ("plan", {"lenses": (), "auto_lenses": True})
        return {"lens_selection": {"arquivos": 2, **self.selection}}


def test_lenses_auto_rich_groups_signals_by_file(rich_tty, capsys):
    selection = {"lentes": [{"lente": "injecao", "sinais": [
        "app/db.py:4 (sink)", "app/db.py:5 (wrapper)", "app/db.py:13 (sink)", "app/x.py:2 (sink)"]}],
        "sem_lente": {f".b{n}": 12 - n for n in range(12)}, "indice": False}
    lens_ui._auto(_LensSession(selection))
    out = capsys.readouterr().out
    assert "Injeção em comandos" in out and "chamada perigosa" in out and "função envolvente" in out and "(sink)" not in out
    assert "• app/db.py  linhas 4, 5, 13" in out
    assert "\n\nLentes ativas" in out
    assert "… e mais" in out.split("Arquivos sem linguagem suportada")[1]


# ---------------------------------------------------------------- item 9: corvo no trabalho local


def test_local_work_waits_with_the_crow(clean, monkeypatch, capsys, no_send):
    labels = []

    class Fake:
        def __init__(self, label, **kw):
            labels.append(label)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

    monkeypatch.setattr(motion, "Waiting", Fake)
    repo, profile = clean
    out = _console([f'/repo "{repo}"', "/analisar", "/indexar", "/buscar f", "/cobertura"], profile, monkeypatch, capsys)
    assert len(labels) == 4 and all(label.endswith("· Ctrl+C cancels") for label in labels)
    assert labels[0].startswith("Analyzing")
    assert "\r" not in out and "\x1b" not in out


# ---------------------------------------------------------------- item 10: partida


def test_cli_import_and_help_stay_light():
    code = ("import sys, io, contextlib\n"
            "from anaconda_harness import cli\n"
            "assert 'anaconda_harness.lenses' not in sys.modules, 'lenses'\n"
            "with contextlib.redirect_stdout(io.StringIO()):\n"
            "    cli.main(['ajuda'])\n"
            "assert 'prompt_toolkit' not in sys.modules, 'prompt_toolkit'\n"
            "assert 'anaconda_harness.lenses' not in sys.modules, 'lenses depois'\n")
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_opening_has_six_frames_and_a_static_rule():
    m = theme.Mode(rich=True, color=True, width=80)
    frames = motion.intro_frames(80, m)
    assert len(frames) == 7 and frames[-1] == [("class:muted", "─" * 64)]


# ---------------------------------------------------------------- item 11: /buscar


def test_search_rich_has_a_summary_on_top(rich_tty):
    found = {"commit": "a" * 40, "results": [], "coverage": {
        "searchable_files": 16, "eligible_files": 70, "returned_results": 20, "candidate_results": 25,
        "relations": 13, "unresolved_calls": 2}}
    text = "".join(t for _, t in terminal._search_fragments(found, "termo"))
    assert text.lstrip("\n").startswith('▸ Search "termo"  20 of 25 results · 16 of 70 files (limited)')
    assert re.search(r"Calls shown\s+0 of 13", text)
    assert "Omitidas" not in text and "Exibidas" not in text


# Item 12 covers path and line arguments for slicing and reading.


_LONG = "".join(f"x{n} = {n}\n" for n in range(1, 11)) + "def f(a):\n    b = a\n    return b\n"


def test_read_with_a_line_shows_context_and_marks_it(tmp_path, monkeypatch, capsys, rich_tty, no_send):
    repo, profile = _repo(tmp_path, {"app/m.py": _LONG})
    out = _console([f'/repo "{repo}"', "/ler app/m.py:12"], profile, monkeypatch, capsys)
    assert re.search(r"^\s*9 │ x9 = 9$", out, re.M)
    assert re.search(r"^▸\s*12 │ {5}b = a$", out, re.M)


@pytest.mark.parametrize(("filename", "reference"), [
    ("app/m.py", "app/m.py:12"),
    ("app/meu modulo.py", '"app/meu modulo.py":12'),
])
def test_slice_accepts_path_and_line(filename, reference, tmp_path, monkeypatch, capsys, rich_tty, no_send):
    repo, profile = _repo(tmp_path, {filename: _LONG})
    out = _console([f'/repo "{repo}"', f"/fatiar {reference}"], profile, monkeypatch, capsys)
    assert re.search(r"Slice at line 12 · lines 11–12", out)
    assert re.search(r"^▸\s*12 │", out, re.M)


def test_cli_read_with_a_line_starts_there_in_a_terminal(tmp_path, capsys, rich_tty, no_send):
    repo, profile = _repo(tmp_path, {"app/m.py": _LONG})
    assert cli.main(["ler", "app/m.py:12", "--repo", str(repo), "--ledger-dir", str(profile)]) == 0
    out = capsys.readouterr().out
    assert "x9 = 9" not in out
    assert re.search(r"^▸\s*12 │ {5}b = a$", out, re.M)


def test_slice_path_outside_the_repo_is_refused(tmp_path, monkeypatch, capsys, no_send):
    repo, profile = _repo(tmp_path, {"app/m.py": _LONG})
    out = _console([f'/repo "{repo}"', "/fatiar ../fora.py:3"], profile, monkeypatch, capsys)
    assert "ANACONDA:" in out


# ---------------------------------------------------------------- item 14: /historico


def test_history_rich_counts_only_the_rules_used_in_each_analysis(clean, monkeypatch, capsys, rich_tty, no_send):
    repo, profile = clean
    assert cli.main(["--repo", str(repo), "--ledger-dir", str(profile), "--scope", ".",
                     "--authorized", "--analyze", "--rule", "ANA101"]) == 0
    capsys.readouterr()
    assert "rule_ids" not in history(profile, repo)[0]
    out = _console([f'/repo "{repo}"', "/analisar", "/historico"], profile, monkeypatch, capsys)
    section = out[out.rindex("▸ Analysis history"):]
    assert section.count("local (1 rule)") == 1
    assert section.count("local (4 rules)") == 1


def test_history_rich_has_a_title_and_compact_rows(many, monkeypatch, capsys, rich_tty, no_send):
    repo, profile = many
    out = _console([f'/repo "{repo}"', "/analisar", "/historico"], profile, monkeypatch, capsys)
    assert "▸ Analysis history  1 analysis" in out
    assert re.search(r"^  \d\d/\d\d \d\d:\d\d  audit_[0-9a-f]{8}…  local \(4 rules\)  scope: ", out, re.M)
    assert "selection:" not in out


# ---------------------------------------------------------------- item 15: vazios


def test_case_without_cases_is_information(clean, monkeypatch, capsys, rich_tty, no_send):
    repo, profile = clean
    out = _console([f'/repo "{repo}"', "/caso", "/casos"], profile, monkeypatch, capsys)
    assert "✗" not in out and out.count("• Nenhum caso") == 2


def test_one_shot_without_an_id_keeps_its_error(clean, monkeypatch, capsys, no_send):
    repo, profile = clean
    assert cli.main(["analisar", "--repo", str(repo), "--ledger-dir", str(profile)]) == 0
    capsys.readouterr()
    assert cli.main(["achados", "--repo", str(repo), "--ledger-dir", str(profile)]) == 1


def test_findings_in_a_new_session_use_the_last_analysis(many, monkeypatch, capsys, rich_tty, no_send):
    repo, profile = many
    _console([f'/repo "{repo}"', "/analisar"], profile, monkeypatch, capsys)
    audit_id, _ = _findings(repo, profile)
    out = _console([f'/repo "{repo}"', "/achados"], profile, monkeypatch, capsys)
    assert out.count(f"Using the latest analysis ({audit_id[:14]}…)") == 1 and "▸ Achados  22" in out
    out = _console([f'/repo "{repo}"', "/relatorio"], profile, monkeypatch, capsys)
    assert out.count(f"Using the latest analysis ({audit_id[:14]}…)") == 1 and "▸ Relatório" in out


# ---------------------------------------------------------------- item 16: restos


def test_lens_record_labels_are_portuguese(rich_tty, capsys):
    lens_ui._record({"id": "CWE-362", "nome": "Race", "titulo_pt": "Condição de corrida", "fonte": "cwe",
                       "bucket": "estatico", "familia": "concorrencia"})
    out = capsys.readouterr().out
    assert re.search(r"Tipo\s+estático", out) and re.search(r"Família\s+concorrência", out)
    assert re.search(r"Fonte\s+CWE", out) and "Bucket" not in out


def test_analysis_size_is_in_kilobytes(many, monkeypatch, capsys, rich_tty, no_send):
    repo, profile = many
    out = _console([f'/repo "{repo}"', "/analisar"], profile, monkeypatch, capsys)
    assert re.search(r"Analyzed size\s+\d+(\.\d)? (KB|bytes) of 32 KB", out)


def test_index_shows_the_short_commit(clean, monkeypatch, capsys, no_send):
    repo, profile = clean
    out = _console([f'/repo "{repo}"', "/indexar"], profile, monkeypatch, capsys)
    head = git(repo, "rev-parse", "HEAD")
    assert f"Commit: {head[:12]}" in out and head not in out


def test_patch_result_capitalized_cut_and_summarized(rich_tty, capsys):
    from types import SimpleNamespace
    from anaconda_harness import patch_ui
    diff = ("--- a/x.py\n+++ b/x.py\n@@ -1 +1,2 @@\n-a\n+b\n+c\n"
            "--- a/y.py\n+++ b/y.py\n@@ -1 +1 @@\n-d\n+e\n")
    result = SimpleNamespace(patch_id="patch_" + "ab" * 16, state="REJEITADO", diff=diff,
                                response=SimpleNamespace(justificativa="j", riscos=["r"]), reasons=["m"],
                                tests={"estourou_prazo": False, "codigo": 1, "tempo": 1.0, "saida": "z" * 2000})
    patch_ui._show_result(result)
    out = capsys.readouterr().out
    assert re.search(r"Risk\s+! r", out) and re.search(r"Reason\s+✗ m", out)
    assert "2 files · +3 −2" in out
    assert "(last 1500 characters)" in out
    blocks = patch_ui._card({"id": "patch_" + "cd" * 16, "estado": "REJEITADO", "criado_em": "2026-12-12T10:00:00",
                               "arquivos": ["x.py"], "motivo": "w" * 200})
    assert any("…" in getattr(block, "parts", [("", "")])[0][1] for block in blocks)


def test_many_secret_files_use_the_plural():
    from anaconda_harness.conversation import _refuse_secrets
    files = {f"k{n}.py": "-----BEGIN RSA PRIVATE KEY-----\n" for n in range(5)}
    with pytest.raises(ValueError, match="e mais 2 parecem conter"):
        _refuse_secrets(files)


# Round 6 review


def _session(repo, profile):
    session = terminal.Session(data_dir=profile)
    session.select_repository(repo)
    return session


@pytest.mark.parametrize("reference", ["app/n.txt:1", "app/m.py:99999999999999", "app/m.py:999"])
def test_slice_with_a_path_keeps_the_scope_when_it_fails(reference, tmp_path, capsys, no_send):
    repo, profile = _repo(tmp_path, {"app/m.py": _LONG, "app/n.txt": "t\n"})
    session = _session(repo, profile)
    before = (session.scope, session.use_sources, session.slice_line)
    with pytest.raises(ValueError):
        session.execute_command("/fatiar", reference)
    assert (session.scope, session.use_sources, session.slice_line) == before
    assert "Selected scope" not in capsys.readouterr().out


def test_findings_rich_list_every_id(many, monkeypatch, capsys, rich_tty, no_send):
    repo, profile = many
    out = _console([f'/repo "{repo}"', "/analisar", "/achados"], profile, monkeypatch, capsys)
    section = out[out.rindex("▸ Achados"):]
    assert len(re.findall(r"^  [0-9a-f]{8}  ", section, re.M)) == 22
    assert "e mais" not in section
    analysis = out[:out.rindex("▸ Achados")]
    assert "… e mais 7 achados — /achados mostra todos" in analysis


def test_report_rich_cut_uses_the_same_wording(many, monkeypatch, capsys, rich_tty, no_send):
    repo, profile = many
    out = _console([f'/repo "{repo}"', "/analisar", "/relatorio"], profile, monkeypatch, capsys)
    report = " ".join(out[out.rindex("▸ Relatório"):].split())
    assert "… e mais 12 achados — /exportar" in report


def test_state_accepts_uppercase_and_a_full_id_without_prefix(many, monkeypatch, capsys, rich_tty, no_send):
    repo, profile = many
    _console([f'/repo "{repo}"', "/analisar"], profile, monkeypatch, capsys)
    _, findings = _findings(repo, profile)
    full = findings[0]["finding_id"][len("finding_"):]
    out = _console([f'/repo "{repo}"', f"/estado {full[:10].upper()}", f"/estado {full}"], profile, monkeypatch,
                   capsys)
    assert out.count(f"Achado {full[:8]}") == 2


def test_short_id_resolver_with_a_real_ledger_filters_by_repository(many, monkeypatch, capsys, no_send):
    from anaconda_harness import workflow
    from anaconda_harness.ledger import _store
    import json, os
    repo, profile = many
    _console([f'/repo "{repo}"', "/analisar"], profile, monkeypatch, capsys)
    mine = json.dumps([os.path.normcase(str(repo.resolve())), "x"])
    other = json.dumps([os.path.normcase(str((repo.parent / "outro").resolve())), "x"])
    store = _store(profile)
    with store.connect() as conn:
        with store.transaction(conn):
            for suffix, identity in (("1" * 56, mine), ("2" * 56, mine), ("3" * 56, other), ("4" * 56, other)):
                conn.execute("INSERT INTO anaconda_findings VALUES (?, ?)", ("finding_abcdef01" + suffix, identity))
            conn.execute("INSERT INTO anaconda_findings VALUES (?, ?)", ("finding_0123abcd" + "5" * 56, other))
    with pytest.raises(ValueError, match=r"2 achados \(abcdef011111, abcdef012222\)"):
        workflow.resolve_finding_id(profile, "abcdef01", repository=repo)
    assert workflow.resolve_finding_id(profile, "ABCDEF012", repository=repo) == "finding_abcdef01" + "2" * 56
    with pytest.raises(ValueError, match="não encontrado"):
        workflow.resolve_finding_id(profile, "0123abcd", repository=repo)


def test_headline_is_cut_by_cells():
    from anaconda_harness import report_ui
    title = report_ui.headline({"observation": "漢" * 50})
    assert theme.cells(title) <= 60 and title.endswith("…")


def test_search_summary_is_singular_for_one(rich_tty):
    found = {"commit": "a" * 40, "results": [], "coverage": {
        "searchable_files": 1, "eligible_files": 1, "returned_results": 1, "candidate_results": 1,
        "relations": 0, "unresolved_calls": 0}}
    text = "".join(t for _, t in terminal._search_fragments(found, "x"))
    assert "1 of 1 result · 1 of 1 file" in text and "results" not in text


def test_active_lenses_show_the_display_name(rich_tty, capsys):
    session = _LensSession({"lentes": [{"lente": "injecao", "sinais": ["app/db.py:4 (sink)"]}], "sem_lente": {},
                            "indice": False})
    lens_ui._auto(session)
    out = capsys.readouterr().out
    line = next(l for l in out.splitlines() if l.startswith("Lentes ativas"))
    assert "Injeção em comandos" in line and "injecao" not in line


def test_report_repository_fits_one_line_at_60_columns(many, monkeypatch, capsys, rich_tty, no_send):
    rich_tty(width=60)
    repo, profile = many
    out = _console([f'/repo "{repo}"', "/analisar", "/relatorio"], profile, monkeypatch, capsys)
    lines = out[out.rindex("▸ Relatório"):].splitlines()
    index = next(i for i, l in enumerate(lines) if l.strip().startswith("Repositório"))
    assert lines[index].split("Repositório", 1)[1].strip() and lines[index + 1].strip().startswith("Commit")
    assert len(lines[index]) <= 60


def test_help_mentions_the_short_id(capsys):
    terminal._help("estado")
    terminal._help("decidir")
    assert capsys.readouterr().out.count("ID curto") == 2


def test_wcwidth_is_a_declared_dependency():
    from pathlib import Path
    text = (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    assert re.search(r'"wcwidth>=0\.1\.4', text)


def test_the_installer_rejects_prompt_toolkit_without_show_frame():
    from pathlib import Path
    import tomllib

    from packaging.requirements import Requirement

    path = Path(__file__).resolve().parents[1] / "pyproject.toml"
    dependencies = tomllib.loads(path.read_text(encoding="utf-8"))["project"]["dependencies"]
    requirement = next(r for r in map(Requirement, dependencies) if r.name == "prompt-toolkit")
    assert "3.0.51" not in requirement.specifier


# Round 6 end-to-end checks


@pytest.mark.parametrize("typed", ["em-revisao", "Em revisão", "EM_REVISAO", "under_review"])
def test_decide_accepts_portuguese_state_names(typed, many, monkeypatch, capsys, rich_tty, no_send):
    repo, profile = many
    _console([f'/repo "{repo}"', "/analisar"], profile, monkeypatch, capsys)
    _, findings = _findings(repo, profile)
    short = findings[0]["finding_id"][len("finding_"):][:8]
    out = _console([f'/repo "{repo}"', f'/decidir {short} {typed} "nota"'], profile, monkeypatch, capsys)
    assert re.search(r"Estado\s+em revisão", out) and "✗" not in out
    assert f"Próximo: /decidir {short} rejeitado|sustentado NOTA" in out


def test_decide_refuses_a_state_in_portuguese_listing_the_allowed_ones(many, monkeypatch, capsys, rich_tty, no_send):
    repo, profile = many
    _console([f'/repo "{repo}"', "/analisar"], profile, monkeypatch, capsys)
    _, findings = _findings(repo, profile)
    short = findings[0]["finding_id"][len("finding_"):][:8]
    out = _console([f'/repo "{repo}"', f"/decidir {short} corrigido nota", f"/decidir {short} xyz nota",
                    f"/estado {short}"], profile, monkeypatch, capsys)
    assert "invalid target state" not in out and "not allowed" not in out
    assert " ".join(out.split()).count("use: em-revisao (UNDER_REVIEW)") == 2
    assert f"Próximo: /decidir {short} em-revisao NOTA" in out


def test_machine_transition_is_unchanged(many, monkeypatch, capsys, no_send):
    repo, profile = many
    _console([f'/repo "{repo}"', "/analisar"], profile, monkeypatch, capsys)
    _, findings = _findings(repo, profile)
    code = cli.main(["--transition", findings[0]["finding_id"], "--to", "em-revisao", "--note", "n",
                     "--ledger-dir", str(profile)])
    assert code == 1 and "invalid target state" in capsys.readouterr().err


def test_crow_shows_the_cancel_hint_once():
    m = theme.Mode(rich=True, color=False, width=120)
    text = "".join(t for _, t in motion.spinner_frame(0, 2.0, 120, m, "Analyzing app · Ctrl+C cancels"))
    assert text.count("Ctrl+C cancels") == 1


def test_lenses_auto_sorts_lines_and_files_naturally(rich_tty, capsys):
    selection = {"lentes": [{"lente": "injecao", "sinais": [
        "app/m10.py:3 (sink)", "app/m1.py:160 (sink)", "app/m1.py:55 (sink)", "app/m1.py:119 (sink)",
        "app/m2.py:7 (sink)"]}], "sem_lente": {}, "indice": False}
    lens_ui._auto(_LensSession(selection))
    out = capsys.readouterr().out
    assert out.index("app/m1.py") < out.index("app/m2.py") < out.index("app/m10.py")
    assert "linhas 55, 119, 160" in out


def test_search_screen_sorts_paths_naturally(tmp_path, monkeypatch, capsys, rich_tty, no_send):
    repo, profile = _repo(tmp_path, {"app/m10.py": "alvo = 1\n", "app/m2.py": "x = 0\nalvo = 2\n"})
    out = _console([f'/repo "{repo}"', "/buscar alvo"], profile, monkeypatch, capsys)
    assert out.index("app/m2.py:2") < out.index("app/m10.py:1")


@pytest.mark.parametrize("command, message", [
    ("/lentes auto", "Signal search cancelled."), ("/buscar x", "Search cancelled."),
    ("/indexar", "Indexing cancelled."), ("/cobertura", "Coverage check cancelled.")])
def test_local_work_cancel_messages(command, message, monkeypatch, capsys):
    session = terminal.Session()

    def stop(*a, **k):
        raise KeyboardInterrupt
    monkeypatch.setattr(session, "execute_command", stop)
    session.execute(command)
    assert message in capsys.readouterr().out


@pytest.mark.parametrize("name,alias", [("achados", "findings"), ("relatorio", "report")])
def test_one_shot_without_an_id_names_the_cli(name, alias, clean, capsys, no_send):
    repo, profile = clean
    assert cli.main([name, "--repo", str(repo), "--ledger-dir", str(profile)]) == 1
    err = capsys.readouterr().err
    assert f"Use anaconda {alias} AUDIT_ID. See anaconda history" in err and "/history" not in err
