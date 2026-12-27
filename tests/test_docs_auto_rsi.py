from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_rsi_runbook_covers_commands_states_and_limits():
    text = (ROOT / "docs" / "auto-rsi.md").read_text(encoding="utf-8")
    for term in ("anaconda rsi ciclo", "anaconda rsi status", "MANIFESTO.sha256", "--authorized",
                  "--yes-i-reviewed", "PROPOSTO", "VALIDADO", "REJEITADO", "APLICADO", "DESCARTADO",
                  "rede", "orçamento"):
        assert term in text, term


def test_readme_links_to_runbook():
    assert "docs/auto-rsi.md" in (ROOT / "README.md").read_text(encoding="utf-8")


def test_guide_explains_dataset_and_journal_verification():
    text = (ROOT / "docs" / "auto-rsi.md").read_text(encoding="utf-8")
    for term in ("anaconda rsi selar", "anaconda rsi verificar", "--substituir", "--manifest-sha256",
                 "--format json", "reservation", "projection", "--run latest", "--execucao ultima",
                 "--limit", "--checkpoint", "last_sha256", "checkpoint_mismatch", "recorded_cycles",
                 "--runs", "--before", "next_before", "--changes", "--compare", "reference_mismatch",
                 "--attempts", "--tentativas", "run.attempts", "without_cycle", "unmatched_cycles", "cycle_seq",
                 "anaconda rsi exemplo", "anaconda rsi validar-casos", "casos.jsonl", "gabarito.jsonl",
                 "anaconda rsi base", "MEDIR", "local_baseline", "reference_sha256",
                 "anaconda rsi avaliar-diff", "evaluate-diff", "--arquivo-diff", "--diff-file",
                 "--diff-sha256", "--expected-commit", "local_diff", "red_unproven", "green_unproven",
                 "case_changes", "preserve_complete", "new_failures", "recovered",
                 "no_new_failures", "--no-new-failures", "--sem-novas-falhas",
                 "--require-red-green", "--exigir-red-green", "require_red_green", "RED/GREEN"):
        assert term in text, term


def _options_of_cycle():
    import argparse
    from unittest.mock import patch

    from anaconda_harness import rsi

    captured = {}

    def capture(parser, args=None, namespace=None):
        captured["parser"] = parser
        raise SystemExit(0)

    with patch.object(argparse.ArgumentParser, "parse_args", capture):
        try:
            rsi.main_cli(["ciclo"])
        except SystemExit:
            pass
    sub = next(a for a in captured["parser"]._actions if isinstance(a, argparse._SubParsersAction))
    return [option for action in sub.choices["ciclo"]._actions if not action.required
            for option in action.option_strings if option not in ("-h", "--help")]


def test_guide_lists_all_cycle_options():
    text = (ROOT / "docs" / "auto-rsi.md").read_text(encoding="utf-8")
    options = _options_of_cycle()
    assert "--max-saida" in options
    missing = [option for option in options if f"`{option}" not in text]
    assert not missing, missing


def test_guide_explains_reserve_stop_reasons_and_baseline():
    text = (ROOT / "docs" / "auto-rsi.md").read_text(encoding="utf-8")
    for term in ("max_tokens_previsto", "max_custo_previsto", "entrada `base`", "prazo", "max_ciclos",
                  "max_tokens", "max_custo_usd", "IntegridadeViolada", "REGUA_ALTERADA", "physical_lines"):
        assert term in text, term
