"""Screen labels follow the session. Quotes, provider text and exported reports are data."""
import json

import pytest

from anaconda_harness import i18n, report_ui, reporting, terminal, terminal_reports, theme
from anaconda_harness.claims import claim_graph
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.inspection import audit_markdown
from anaconda_harness.ledger import load


def test_show_current_repository_and_scope_without_a_tty(tmp_path, capsys):
    repo = tmp_path / "my shop"
    commit = fixture_repository(repo, {"src/unit.py": "cost = 2\n"}, "plain")
    session = terminal.Session(repo=repo, scope="src", data_dir=tmp_path / "profile")
    with i18n.using("en"):
        for command in ("/repo", "/scope"):
            session.execute(command)
            text = capsys.readouterr().out
            assert "Repository:" in text and str(repo) in text and "Scope: src" in text and commit[:12] in text
            assert session.scope == "src" and session.repo == repo


def test_switching_the_report_language_preserves_evidence_and_the_markdown_export(tmp_path, capsys):
    repo, data = tmp_path / "shop", tmp_path / "profile"
    fixture_repository(repo, {"Resumo.py": 'def total(x):\n    assert x, "Resumo"\n    return x\n'}, "language")
    session = terminal.Session(repo=repo, data_dir=data)
    session.execute("/analyze")
    saved = load(data, session.audit_id)
    capsys.readouterr()
    with i18n.using("pt"):
        session.execute("/relatorio")
        assert "Relatório de revisão estática" in capsys.readouterr().out
        before = audit_markdown(data, saved)
    with i18n.using("en"):
        session.execute("/report")
        text = capsys.readouterr().out
        assert "Static review report" in text and "1 rule finding in 1 Python file." in text
        assert "Cyclomatic complexity" in text and "Original line: 2" in text
        assert "The interpreter can remove this assertion" in text
        assert 'assert x, "Resumo"' in text and "Resumo.py" in text
        assert not any(word in text for word in ("Relatório", "relatório", "observações", "código", "não informado", "Recomendação", "linhas", "Fonte:"))
        assert before == audit_markdown(data, saved)
    assert load(data, session.audit_id) == saved


def test_english_text_does_not_translate_the_provider_or_operator():
    example = {"audit_id": "abc", "scope": "Resumo", "summary": "Repositório", "provider": "example", "commit": "local",
               "selection_status": "partial", "source_excerpt": {"first_line": 501, "last_line": 511, "total_lines": 705},
               "coverage": {"submitted": ["Resumo.py"], "source_bytes": 50, "skipped": {}},
               "findings": [{"finding_id": "id", "path": "Resumo.py", "line": 510, "quote": "Relatório",
                             "observation": "Recomendação", "recommendation": "Arquivos", "preconditions": ["Repositório"],
                             "references": [{"role": "context", "path": "Resumo.py", "line": 501, "quote": "Hipótese"}]}],
               "limitations": ["Arquivos"]}
    with i18n.using("en"):
        text = reporting.markdown(example, screen=True)
        assert "## Summary\nRepositório" in text and "Literal quote: Relatório" in text
        assert "Hypothesis: Recomendação" in text and "Recommendation: Arquivos" in text
        assert "Literal quote: Hipótese" in text and "Partial review of lines 501–511 of 705." in text
        assert "## Metadados" not in text
        assert "## Metadados" in reporting.markdown(example)


def test_portuguese_multilingual_report_keeps_the_export_and_the_sources(tmp_path, capsys):
    repo, data = tmp_path / "shop", tmp_path / "profile"
    fixture_repository(repo, {"price.py": 'assert price, "Summary"\n', "other.ts": "export const b = 2;\n"}, "mixed")
    session = terminal.Session(repo=repo, data_dir=data)
    session.execute("/analyze")
    capsys.readouterr()
    saved = load(data, session.audit_id)
    exported = audit_markdown(data, saved)
    with i18n.using("pt"):
        session.execute("/relatorio")
        text = capsys.readouterr().out
        assert "Fontes examinadas localmente: 2. Arquivos conferidos pelas regras Python: 1. Achados: 1." in text
        assert "A linguagem vem do nome do arquivo." in text
        assert "Nenhum código foi executado." in text and 'assert price, "Summary"' in text
        assert "Sources inspected locally" not in text and "Rules, complexity" not in text
        assert "Sources inspected locally" in exported and exported == audit_markdown(data, saved)
        report = {"provider": "model", "summary": saved["summary"], "limitations": saved["limitations"]}
        assert reporting.markdown(report, screen=True) == reporting.markdown(report)
    assert load(data, session.audit_id) == saved


@pytest.mark.parametrize("rich", [False, True])
def test_links_translate_only_local_rule_messages(tmp_path, capsys, monkeypatch, rich):
    repo, data = tmp_path / "shop", tmp_path / "profile"
    commit = fixture_repository(repo, {"src.py": 'assert amount, "Repositório"\n'}, "evidence")
    session = terminal.Session(repo=repo, data_dir=data)
    session.execute("/analyze")
    report = load(data, session.audit_id)
    review = {"id": "review", "kind": "independent_review", "relation": "supports",
              "finding_id": report["findings"][0]["finding_id"], "source": "peer", "text": "Recomendação"}
    source = tmp_path / "peer.json"
    source.write_text(json.dumps({"audit_id": session.audit_id, "commit": commit, "records": [review]}))
    before = claim_graph(data, session.audit_id, source)
    capsys.readouterr()
    monkeypatch.setattr(theme, "mode", lambda *args: theme.Mode(rich=rich, width=120))
    with i18n.using("en"):
        session.execute("/links")
        text = capsys.readouterr().out
        assert "The interpreter can remove this assertion" in text
        assert "O interpretador pode remover" not in text
        assert "Recomendação" in text and 'assert amount, "Repositório"' in text
    assert before == claim_graph(data, session.audit_id)


def test_rich_report_does_not_translate_paths_or_external_findings(rich_tty):
    finding = {"finding_id": "finding_" + "e" * 64, "path": "Resumo/a.py", "line": 5, "quote": "Relatório",
               "observation": "Recomendação", "recommendation": "Repositório", "severity": "LOW"}
    report = {"audit_id": "audit_" + "b" * 32, "scope": "Resumo", "repository": "Arquivos", "provider": "example",
              "model": "model", "commit": "1" * 40, "findings": [finding]}
    mode = rich_tty(width=120)
    with i18n.using("en"):
        blocks = terminal_reports._report_blocks(report)
        text = "".join(value for _, value in theme.render(blocks, mode))
        assert "Summary" not in text and "Resumo/a.py:5" in text
        assert "Recomendação" in text and "Repositório" in text and "Relatório" in text
        detail = "".join(value for _, value in theme.render(report_ui.reasons(finding), mode))
        assert "Recommendation" in detail and "Repositório" in detail


@pytest.mark.parametrize(("lang", "folder"), [("en", "Resumo"), ("pt", "Repository"), ("pt", "root")])
def test_scope_is_a_literal_path_even_when_it_matches_a_message(tmp_path, capsys, lang, folder):
    repo = tmp_path / "shop"
    fixture_repository(repo, {f"{folder}/price.py": "x = 3\n"}, "folder")
    session = terminal.Session(repo=repo, data_dir=tmp_path / "profile", scope=folder)
    with i18n.using(lang):
        for cmd in ("/repo", "/scope", "/index", "/plan", "/privacy"):
            session.execute(cmd)
            text = capsys.readouterr().out
            label = "Scope" if lang == "en" else "Escopo"
            assert f"{label}: {folder}\n" in text, (cmd, text)
