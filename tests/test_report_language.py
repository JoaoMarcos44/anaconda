"""Screen labels follow the session. Quotes, provider text and exported reports are data."""
from anaconda_harness import i18n, reporting, terminal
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
