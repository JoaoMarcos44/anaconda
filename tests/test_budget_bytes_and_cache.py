"""Byte-budget alias and local/reported cache views, using only synthetic state."""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from anaconda_harness import cli, conversation, inspection, session_state
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.ledger import save
from anaconda_harness.review import DEFAULT_MODELS
from anaconda_harness.terminal import Session


@pytest.fixture(autouse=True)
def local_only(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("unexpected real provider or audit callback")

    monkeypatch.setattr(cli, "review", unexpected)
    monkeypatch.setattr(conversation.codex, "complete", unexpected)
    monkeypatch.setattr(conversation.claude_code, "complete", unexpected)


@pytest.fixture
def project(tmp_path):
    repo = tmp_path / "repo"
    revision = fixture_repository(repo, {
        "src/cost.py": "def cost(value):\n    return value + 1\n",
        "src/price.py": "from .cost import cost\ndef preço(value):\n    return cost(value)\n",
    }, "byte budget")
    return repo, tmp_path / "profile", revision


def invoke(args, capsys):
    try:
        code = cli.main(args)
    except SystemExit as error:
        code = error.code
    captured = capsys.readouterr()
    payload = json.loads(captured.out) if captured.out.startswith("{") else None
    return code, payload


def options(project):
    repo, profile, _ = project
    return ["--repo", str(repo), "--scope", "src", "--authorized", "--plan", "--ledger-dir", str(profile)]


@pytest.mark.parametrize("delta", [-1, 0, 1])
def test_budget_byte_alias_matches_legacy_plan_at_utf8_boundaries(project, capsys, delta):
    args = options(project)
    code, complete = invoke([*args, "--budget-tokens", "32000"], capsys)
    assert code == 0 and len(complete["selected"]) == 2
    full = complete["planning"]["prompt_reserve_bytes"]
    limit = full + delta
    old = invoke([*args, "--budget-tokens", str(limit)], capsys)
    new = invoke([*args, "--budget-bytes", str(limit)], capsys)
    assert old == new and old[0] == 0
    result = new[1]
    assert result["planning"]["budget_tokens"] == limit
    assert result["planning"]["prompt_reserve_bytes"] <= limit
    assert len(result["selected"]) == (1 if delta < 0 else 2)


@pytest.mark.parametrize("value, expected", [("0", 1), ("-1", 1), ("12.5", 2), (str(2**63), 0)])
def test_alias_preserves_plan_domain_and_nonpersistent_large_integer(project, capsys, value, expected):
    args = options(project)
    old = invoke([*args, "--budget-tokens", value], capsys)
    new = invoke([*args, "--budget-bytes", value], capsys)
    assert old == new and new[0] == expected
    if expected == 0:
        assert new[1]["planning"]["budget_tokens"] == 2**63
        with pytest.raises(ValueError):
            session_state.resume(project[1], project[0])


def test_alias_keeps_console_checkpoint_bound_and_repeated_option_semantics(project, capsys):
    for flag in ("--budget-tokens", "--budget-bytes"):
        assert invoke(["ajuda", flag, str(2**63)], capsys)[0] == 1
    args = options(project)
    _, complete = invoke([*args, "--budget-tokens", "32000"], capsys)
    full = complete["planning"]["prompt_reserve_bytes"]
    result = invoke([*args, "--budget-tokens", str(full), "--budget-bytes", str(full - 1)], capsys)
    assert result[0] == 0 and result[1]["planning"]["budget_tokens"] == full - 1
    assert len(result[1]["selected"]) == 1


@pytest.mark.parametrize("limit", [0, 2048])
def test_cache_distinguishes_local_utf8_text_from_provider_tokens(capsys, limit):
    session = Session(budget=limit)
    session.chat.context = SimpleNamespace(text="ação 🌱\n")
    session.chat.history = [("olá", "🌱")]
    session.chat.last_usage = None
    session.execute("/cache")
    output = capsys.readouterr().out
    assert f"Limite local do prompt: {limit} bytes UTF-8" in output
    assert "Contexto Git em memória: 12 bytes UTF-8" in output
    assert "Texto do histórico em memória: 8 bytes UTF-8" in output
    assert "Tokens lidos do cache na última resposta: não informado" in output
    assert "Tokens gravados no cache na última resposta: não informado" in output
    assert session.chat.history == [("olá", "🌱")] and session.chat.last_usage is None


@pytest.mark.parametrize("field", ["cache_creation_input_tokens", "cache_write_input_tokens"])
@pytest.mark.parametrize("value", [None, 0, 37], ids=["absent", "zero", "reported"])
def test_cache_preserves_each_reported_write_spelling(capsys, field, value):
    usage = None if value is None else {field: value, "cached_input_tokens": 0}
    session = Session()
    session.chat.last_usage = usage
    session.execute("/cache")
    expected = "não informado" if value is None else str(value)
    assert f"Tokens gravados no cache na última resposta: {expected}" in capsys.readouterr().out
    assert session.chat.last_usage is usage


@pytest.mark.parametrize("usage, expected", [
    ({"cache_creation_input_tokens": 0, "cache_write_input_tokens": 37}, 0),
    ({"cache_creation_input_tokens": 37, "cache_write_input_tokens": 37}, 37),
    ({"cache_creation_input_tokens": None, "cache_write_input_tokens": 37}, 37),
    ({"cache_creation_input_tokens": True, "cache_write_input_tokens": 37}, 37),
])
def test_cache_does_not_sum_alias_counts_or_discard_reported_zero(capsys, usage, expected):
    session = Session()
    session.chat.last_usage = usage
    session.execute("/cache")
    assert f"Tokens gravados no cache na última resposta: {expected}" in capsys.readouterr().out
    assert session.chat.last_usage is usage


@pytest.mark.parametrize("provider, field", [
    ("codex", "cache_write_input_tokens"), ("claude-code", "cache_creation_input_tokens"),
])
@pytest.mark.parametrize("value", [None, 0, 37], ids=["absent", "zero", "reported"])
def test_failed_reply_keeps_last_reported_usage_and_clear_resets_it(monkeypatch, capsys, provider, field, value):
    usage = None if value is None else {field: value, "cached_input_tokens": 0}
    submit = Mock(side_effect=[("Resposta local.", usage, {}), ValueError("synthetic reply failure")])
    monkeypatch.setattr(conversation.Prompt, "submit", submit)
    session = Session(provider=provider, model=DEFAULT_MODELS[provider])
    monkeypatch.setattr(session, "confirm_sources", lambda _: True)
    session.ask("Primeira pergunta")
    with pytest.raises(ValueError, match="synthetic reply failure"):
        session.ask("Pergunta que falha")
    assert session.chat.last_usage is usage
    capsys.readouterr()
    session.execute("/cache")
    expected = "não informado" if value is None else str(value)
    assert f"Tokens gravados no cache na última resposta: {expected}" in capsys.readouterr().out
    session.execute("/limpar")
    session.execute("/cache")
    output = capsys.readouterr().out
    assert "Tokens gravados no cache na última resposta: não informado" in output
    assert "Contexto Git em memória: 0 bytes UTF-8" in output
    assert "Texto do histórico em memória: 0 bytes UTF-8" in output
    assert not session.chat.history and session.chat.last_usage is None


@pytest.mark.parametrize("field", ["cache_creation_input_tokens", "cache_write_input_tokens"])
@pytest.mark.parametrize("value", [None, 0, 37], ids=["absent", "zero", "reported"])
def test_tokens_view_keeps_reported_cache_fields_in_their_own_keys(project, capsys, field, value):
    repo, profile, revision = project
    usage = None if value is None else {field: value}
    report = {"repository": str(repo), "commit": revision, "scope": "src", "provider": "synthetic-provider",
              "model": "fixture", "started_at": "2026-01-01T00:00:00Z", "finished_at": "2026-01-01T00:01:00Z",
              "summary": "Recibo sintético", "limitations": [], "findings": [], "provider_usage": usage}
    saved = save(profile, report)
    tokens = inspection.inspect_report(profile, repo, saved["audit_id"], "tokens")
    assert tokens["available"] is (value is not None)
    if value is not None:
        assert tokens["provider_usage"][field] == value
    else:
        assert field not in tokens["provider_usage"]
    session = Session(repo=repo, scope="src", data_dir=profile, audit_id=saved["audit_id"])
    session.execute("/tokens")
    if value is not None:
        assert f"{field.replace('_', ' ')}: {value}" in capsys.readouterr().out


def test_tokens_does_not_combine_two_optional_cache_measures(project):
    repo, profile, revision = project
    report = {"repository": str(repo), "commit": revision, "scope": "src", "provider": "synthetic-provider",
              "model": "fixture", "started_at": "2026-01-01T00:00:00Z", "finished_at": "2026-01-01T00:01:00Z",
              "summary": "Recibo sintético", "limitations": [], "findings": [],
              "provider_usage": {"cache_creation_input_tokens": 0, "cache_write_input_tokens": 37}}
    saved = save(profile, report)
    values = inspection.inspect_report(profile, repo, saved["audit_id"], "tokens")["provider_usage"]
    assert values == {"input_tokens": None, "cached_input_tokens": None, "output_tokens": None,
                      "cache_creation_input_tokens": 0, "cache_write_input_tokens": 37}

def test_budget_help_uses_bytes_name_and_unit_for_both_spellings(capsys):
    with pytest.raises(SystemExit) as stopped:
        cli.main(["--help"])
    assert stopped.value.code == 0
    output = capsys.readouterr().out
    usage = output.split("\n\n", 1)[0]
    assert "--budget-bytes BYTES" in " ".join(usage.split())
    detail = next(line for line in output.splitlines() if line.lstrip().startswith("--budget-bytes"))
    assert all(value in detail for value in ("--budget-bytes", "--budget-tokens", "BYTES"))
    help_text = " ".join(output.split())
    assert "BUDGET_TOKENS" not in help_text
    assert "uma unidade por byte UTF-8 (padrão 32000)" in help_text


@pytest.mark.parametrize("budget", [0, 2049])
def test_checkpoint_resume_displays_restored_utf8_byte_limit(project, capsys, budget):
    repo, profile, _ = project
    session = Session(repo=repo, scope="src", data_dir=profile, budget=budget)
    session.execute("/checkpoint")
    saved = session_state.resume(profile, repo)
    assert saved["budget_tokens"] == budget and "budget_bytes" not in saved
    capsys.readouterr()
    session.budget = 999
    session.execute("/retomar")
    output = capsys.readouterr().out
    assert f"or\u00e7amento {budget} bytes UTF-8" in output
    assert session.budget == budget and session.scope == "src"


@pytest.mark.parametrize("budget", [0, 2049])
def test_cli_resume_displays_saved_byte_limit_with_either_option(project, capsys, budget):
    repo, profile, _ = project
    Session(repo=repo, scope="src", data_dir=profile, budget=budget).execute("/checkpoint")
    capsys.readouterr()
    outputs = []
    for flag in ("--budget-bytes", "--budget-tokens"):
        assert cli.main(["retomar", "--repo", str(repo), "--ledger-dir", str(profile), flag, "999"]) == 0
        outputs.append(capsys.readouterr().out)
        assert f"or\u00e7amento {budget} bytes UTF-8" in outputs[-1]
        assert session_state.resume(profile, repo)["budget_tokens"] == budget
    assert outputs[0] == outputs[1]
