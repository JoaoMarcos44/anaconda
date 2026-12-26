"""Byte-budget alias and local/reported cache views, using only synthetic state."""
from dataclasses import asdict, replace
from hashlib import sha256
import json
from unittest.mock import Mock

import pytest

from anaconda_harness import providers
from anaconda_harness import cli, conversation, envelope, inspection, ledger, session_state
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.ledger import save
from anaconda_harness.provenance import Reply
from anaconda_harness.review import DEFAULT_MODELS
from anaconda_harness.terminal import Session


@pytest.fixture(autouse=True)
def local_only(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("unexpected real provider or audit callback")

    monkeypatch.setattr(providers.codex, "review", unexpected)
    monkeypatch.setattr(providers.codex, "complete", unexpected)
    monkeypatch.setattr(providers.claude_code, "complete", unexpected)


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
    session.chat.context = conversation.SourceContext(None, ("src/alvo.py",), "ação 🌱\n")
    session.chat.history = [("olá", "🌱")]
    session.chat.last_usage = None
    session.execute("/cache")
    output = capsys.readouterr().out
    assert f"Local prompt limit: {limit} UTF-8 bytes" in output
    assert "Git context in memory: 12 UTF-8 bytes" in output
    assert "Stored chat text: 8 UTF-8 bytes" in output
    assert "Tokens read from cache: unavailable" in output
    assert "Tokens written to cache: unavailable" in output
    assert session.chat.history == [("olá", "🌱")] and session.chat.last_usage is None


def test_cache_reports_separate_utf8_bytes_for_stored_base_slice(capsys):
    session = Session()
    base = conversation.SourceContext(None, ("src/alvo.py",), "ação")
    session.chat.context = conversation.SourceContext(None, base.paths, "área 🌱", base_context=base)
    session.chat.last_prompt_bytes = 2400

    session.execute("/cache")
    output = capsys.readouterr().out
    assert "Git context in memory: 10 UTF-8 bytes\n" in output
    assert "Base Git slice in memory: 6 UTF-8 bytes" in output
    assert "Last prompt: 2400 UTF-8 bytes\n" in output

    session.chat.context = base
    session.execute("/cache")
    assert "Base Git slice in memory" not in capsys.readouterr().out


def test_source_context_reuses_utf8_metadata_without_serializing_or_storing_bytes():
    class CountedText(str):
        encodes = 0

        def encode(self, encoding):
            self.encodes += 1
            return super().encode(encoding)

    text = CountedText("área 🌱\n")
    context = conversation.SourceContext(None, ("src/alvo.py",), text)
    raw = str(text).encode("utf-8")
    original = asdict(context)
    for _ in range(2):
        assert context.size_bytes == len(raw)
        assert context.selection_id == sha256(raw).hexdigest()
    assert text.encodes == 2
    assert asdict(context) == original
    assert all(not isinstance(value, bytes) for value in vars(context).values())

    changed = replace(context, text="ação")
    assert changed.size_bytes == 6
    assert changed.selection_id == sha256("ação".encode("utf-8")).hexdigest()
    assert context.selection_id == sha256(raw).hexdigest() and text.encodes == 2


def test_conversation_sends_compact_slice_with_original_line_numbers(project, monkeypatch):
    repo, profile, _ = project
    scope = conversation.GitScope(repo, "src/price.py", profile, line=3)
    sent = []

    def submit(prompt, settings, **kwargs):
        sent.append(prompt)
        return "Resposta local.", None, {}

    monkeypatch.setattr(conversation.Prompt, "submit", submit)
    result = conversation.Conversation().ask("Qual é o cálculo?", conversation.ChatSettings(), scope,
                                               confirm=lambda context: True)
    prompt, = sent
    legend, header, *rows = prompt.sources.text.split("\n")
    assert legend.startswith(envelope.LEGEND_HEAD) and header == "@@ src/price.py (fatia)"
    assert rows[-3:] == ["1|from .cost import cost", "2|def preço(value):", "3|    return cost(value)"]
    assert all(row.startswith((envelope.SLICE_UNRESOLVED, envelope.APPROXIMATIONS)) for row in rows[:-3])
    assert prompt.sources.lines == (1, 2, 3)
    assert result["prompt_bytes"] == len(prompt.text.encode("utf-8"))


def test_dense_source_preview_numbers_every_line_without_breaking_citations(project, monkeypatch):
    repo, profile, _ = project
    scope = conversation.GitScope(repo, "src/price.py", profile, line=140)
    snippets = ["", "    ação = '🌱'", "    nota = 'e\u0301'", '    texto = "aspas"', "    valor += 2"]
    original = {n: snippets[n % len(snippets)] for n in [*range(105, 140), *range(160, 175)]}
    excerpt = {"lines": [{"line": number, "text": text} for number, text in original.items()],
               "graph": {"unresolved_names": ["valor"], "approximations": ["controle"]}}
    monkeypatch.setattr(conversation, "committed_slice", lambda *_: excerpt)

    source = conversation._build_context(scope.revision(), 10_000)
    block = envelope.blocks(source.text, source.paths)["src/price.py"]
    assert block.rows == original and source.lines == tuple(original)
    assert block.meta == ("nomes sem resolução: valor", "aproximações: controle")
    assert "139|    valor += 2\n…\n160|" in source.text and source.text.count("\n…\n") == 1

    old_data = {"path": "src/price.py", "lines": list(original.items()), "unresolved_names": ["valor"],
                "approximations": ["controle"]}
    old_wire = "Fatia do commit em JSON [número,texto] da linha original\n" + json.dumps(
        old_data, ensure_ascii=False, separators=(",", ":"))
    size = len(source.text.encode("utf-8"))
    assert size < len(old_wire.encode("utf-8"))
    assert conversation._build_context(scope.revision(), size).text == source.text
    with pytest.raises(ValueError, match="orçamento"):
        conversation._build_context(scope.revision(), size - 1)


@pytest.mark.parametrize("provider", ["codex", "claude-code"])
@pytest.mark.parametrize("usage, incoming, outgoing", [
    ({"input_tokens": 91, "output_tokens": 14, "cached_input_tokens": 53}, "91", "14"),
    ({"input_tokens": 0, "output_tokens": 0}, "0", "0"),
    ({"input_tokens": 17}, "17", "unavailable"),
    (None, "unavailable", "unavailable"),
    ({"input_tokens": False, "output_tokens": -2}, "unavailable", "unavailable"),
])
def test_cache_reports_last_prompt_bytes_and_response_usage(monkeypatch, capsys, provider, usage, incoming, outgoing):
    sent = []

    def submit(prompt, settings, **kwargs):
        sent.append(prompt.text)
        return "Resposta local.", usage, {}

    monkeypatch.setattr(conversation.Prompt, "submit", submit)
    session = Session(provider=provider, model=DEFAULT_MODELS[provider])
    session.execute("/cache")
    before = capsys.readouterr().out
    input_label = "Uncached input tokens" if provider == "claude-code" else "Input tokens"
    assert "Last prompt: unavailable" in before
    assert f"{input_label}: unavailable" in before
    assert "Output tokens: unavailable" in before

    session.ask("Quanto é a soma? 🌱", authorized=True)
    assert "Resposta local." in capsys.readouterr().out
    session.execute("/cache")
    output = capsys.readouterr().out
    assert f"Last prompt: {len(sent[0].encode('utf-8'))} UTF-8 bytes" in output
    assert f"{input_label}: {incoming}" in output
    assert f"Output tokens: {outgoing}" in output
    if usage and "cached_input_tokens" in usage:
        assert f"Tokens read from cache: {usage['cached_input_tokens']}" in output
    assert session.chat.last_usage is usage


@pytest.mark.parametrize("execution,expected", [
    ({"elapsed_ms": 0}, "0"),
    ({"elapsed_ms": 37}, "37"),
    ({}, "unavailable"),
    ({"elapsed_ms": None}, "unavailable"),
    ({"elapsed_ms": -1}, "unavailable"),
    ({"elapsed_ms": True}, "unavailable"),
    ({"elapsed_ms": False}, "unavailable"),
    ({"elapsed_ms": 1.5}, "unavailable"),
    ({"elapsed_ms": "37"}, "unavailable"),
], ids=["zero", "positive", "missing", "none", "negative", "true", "false", "float", "string"])
def test_cache_reports_measured_local_duration(monkeypatch, capsys, execution, expected):
    submit = Mock(return_value=("Resposta local.", None, {"provider_execution": execution}))
    monkeypatch.setattr(conversation.Prompt, "submit", submit)
    session = Session()
    session.execute("/cache")
    before = capsys.readouterr().out
    session.ask("Quanto é a soma?", authorized=True)
    capsys.readouterr()
    session.execute("/cache")
    assert f"Local duration (ms): {expected}" in capsys.readouterr().out
    assert "Local duration (ms): unavailable" in before


@pytest.mark.parametrize("provider", ["codex", "claude-code"])
def test_cache_duration_matches_simulated_receipt(tmp_path, monkeypatch, capsys, provider):
    def codex(prompt, model, blue, *, execution):
        execution.update(elapsed_ms=37, provider_calls=0, simulated=True)
        return "Resposta local.", None

    def claude(prompt, model, *, authorized, retries=0):
        assert authorized
        return Reply("Resposta local.", None, {"elapsed_ms": 37, "provider_calls": 0, "simulated": True})

    transport = Mock(side_effect=codex if provider == "codex" else claude)
    monkeypatch.setattr(providers.codex if provider == "codex" else providers.claude_code, "complete", transport)
    profile = tmp_path / "profile"
    session = Session(provider=provider, model=DEFAULT_MODELS[provider], data_dir=profile)
    session.ask("Qual prazo?", authorized=True)
    receipt, = ledger.recent_attempts(profile)
    assert receipt["provider_execution"]["elapsed_ms"] == 37
    capsys.readouterr()
    session.execute("/cache")
    assert "Local duration (ms): 37" in capsys.readouterr().out
    session.execute("/limpar")
    session.execute("/cache")
    assert "Local duration (ms): unavailable" in capsys.readouterr().out
    assert transport.call_count == 1


def test_cache_duration_is_unknown_when_a_new_response_has_no_measurement(monkeypatch, capsys):
    submit = Mock(side_effect=[("Primeira resposta.", None, {"provider_execution": {"elapsed_ms": 37}}),
                               ("Outra resposta.", None, {})])
    monkeypatch.setattr(conversation.Prompt, "submit", submit)
    session = Session()
    session.ask("Primeira pergunta.", authorized=True)
    capsys.readouterr()
    session.execute("/cache")
    assert "Local duration (ms): 37" in capsys.readouterr().out
    session.ask("Segunda pergunta.", authorized=True)
    capsys.readouterr()
    session.execute("/cache")
    assert "Local duration (ms): unavailable" in capsys.readouterr().out


def test_cache_reports_final_utf8_prompt_after_budget_eviction_without_reserializing(monkeypatch, capsys):
    question = 'Rever "ação" 🌱?'
    message = {"role": "user", "content": question}
    wire = conversation.ChatSettings().instructions + "\n" + json.dumps(message, ensure_ascii=False, separators=(",", ":"))
    budget = len(wire.encode("utf-8"))
    session = Session(budget=budget)
    session.chat.binding = (session.chat_settings(), None)
    session.chat.history = [("Pergunta λ " * 24, "Resposta ágil " * 24), ("Outra 🌱 " * 24, "Cálculo ñ " * 24)]
    sent, serialized = [], []
    original = conversation._json

    def submit(prompt, settings, **kwargs):
        sent.append((prompt.text, prompt.messages))
        return "Resposta local.", {"input_tokens": 6, "output_tokens": 2}, {}

    def count(value):
        serialized.append(value)
        return original(value)

    monkeypatch.setattr(conversation.Prompt, "submit", submit)
    monkeypatch.setattr("anaconda_harness.chat_context._json", count)
    session.ask(question, authorized=True)
    capsys.readouterr()
    session.execute("/cache")
    assert f"Last prompt: {budget} UTF-8 bytes" in capsys.readouterr().out
    assert sent == [(wire, [message])]
    assert len(serialized) == 5


def test_cache_retains_accepted_measurement_after_failures_and_clears_with_context(monkeypatch, capsys):
    usage = {"input_tokens": 31, "output_tokens": 7, "cached_input_tokens": 11}
    submit = Mock(side_effect=[("Resposta local.", usage, {"provider_execution": {"elapsed_ms": 41}}),
                               ValueError("falha sintética"),
                               ("", {"input_tokens": 99}, {}), ValueError("falha em novo contexto"),
                               ("Nova resposta.", None, {})])
    monkeypatch.setattr(conversation.Prompt, "submit", submit)
    session = Session()
    session.ask("Pergunta 🌱", authorized=True)
    capsys.readouterr()
    session.execute("/cache")
    accepted = capsys.readouterr().out
    assert "Last prompt: " in accepted and "UTF-8 bytes" in accepted
    assert "Input tokens: 31" in accepted
    assert "Output tokens: 7" in accepted
    assert "Local duration (ms): 41" in accepted

    for message in ("falha sintética", "resposta vazia"):
        with pytest.raises(ValueError, match=message):
            session.ask("Falha controlada.", authorized=True)
        session.execute("/cache")
        assert capsys.readouterr().out == accepted
    assert session.chat.last_usage is usage

    session.model = "outro-modelo"
    with pytest.raises(ValueError, match="falha em novo contexto"):
        session.ask("Novo contexto.", authorized=True)
    session.execute("/cache")
    output = capsys.readouterr().out
    assert "Last prompt: unavailable" in output
    assert "Input tokens: unavailable" in output
    assert "Local duration (ms): unavailable" in output

    session.ask("Pergunta retomada.", authorized=True)
    session.execute("/limpar")
    session.execute("/cache")
    output = capsys.readouterr().out
    assert "Last prompt: unavailable" in output
    assert "Input tokens: unavailable" in output
    assert "Output tokens: unavailable" in output
    assert "Local duration (ms): unavailable" in output


@pytest.mark.parametrize("first_provider,next_provider,outcome", [
    ("claude-code", "codex", "decline"),
    ("codex", "claude-code", "transport"),
    ("claude-code", "claude-code", "missing"),
])
def test_cache_retains_last_response_when_rebinding_fails(project, monkeypatch, capsys,
                                                          first_provider, next_provider, outcome):
    repo, profile, _ = project
    usage = {"input_tokens": 11, "output_tokens": 3, "cached_input_tokens": 7,
             "cache_creation_input_tokens": 13}
    source = "result" if first_provider == "claude-code" else None
    submit = Mock(side_effect=[("Resposta local.", usage, {"provider_execution": {"usage_source": source, "elapsed_ms": 45}}),
                               ValueError("falha de transporte")])
    consent = Mock(side_effect=[True, outcome != "decline"])
    monkeypatch.setattr(conversation.Prompt, "submit", submit)
    session = Session(repo=repo, scope="src", data_dir=profile, use_sources=True,
                      provider=first_provider, model=DEFAULT_MODELS[first_provider])
    monkeypatch.setattr(session, "confirm_sources", consent)

    def reported_cache():
        capsys.readouterr()
        session.execute("/cache")
        fields = ("Last prompt:", "Local duration (ms)", "Input tokens", "Uncached input tokens",
                  "Output tokens", "Tokens read", "Tokens written", "Total input tokens", "Codex input", "Partial usage")
        return [line for line in capsys.readouterr().out.splitlines() if line.startswith(fields)]

    session.ask("Explique src/cost.py.")
    before = reported_cache()
    assert "Local duration (ms): 45" in before
    previous_context = session.chat.context
    if first_provider != next_provider:
        session.execute("/provedor " + next_provider)
        assert not session.chat.approved
    question = "Explique src/ausente.py." if outcome == "missing" else "Explique src/price.py."
    message = {"decline": "(?i)cancelado", "transport": "falha de transporte", "missing": "Arquivo citado"}[outcome]
    with pytest.raises(ValueError, match=message):
        session.ask(question)

    assert reported_cache() == before
    assert session.chat.last_usage is usage and session.chat.last_usage_source == source
    assert not session.chat.approved and not session.chat.history
    assert session.chat.context is not previous_context
    assert consent.call_count == (1 if outcome == "missing" else 2)
    assert submit.call_count == (2 if outcome == "transport" else 1)


@pytest.mark.parametrize("first_provider", ["codex", "claude-code"])
def test_cache_switches_attribution_after_a_new_success(project, monkeypatch, capsys, first_provider):
    repo, profile, _ = project
    next_provider = "claude-code" if first_provider == "codex" else "codex"
    usage = {"codex": {"input_tokens": 211, "output_tokens": 29, "cached_input_tokens": 73},
             "claude-code": {"input_tokens": 11, "output_tokens": 3, "cached_input_tokens": 7,
                             "cache_creation_input_tokens": 13}}
    submit = Mock(side_effect=[("Primeira resposta.", usage[first_provider], {"provider_execution": {"elapsed_ms": 17}}),
                               ("Nova resposta.", usage[next_provider],
                                {"provider_execution": {"usage_source": "result", "elapsed_ms": 29}})])
    consent = Mock(return_value=True)
    monkeypatch.setattr(conversation.Prompt, "submit", submit)
    session = Session(repo=repo, scope="src", data_dir=profile, use_sources=True,
                      provider=first_provider, model=DEFAULT_MODELS[first_provider])
    monkeypatch.setattr(session, "confirm_sources", consent)
    session.ask("Explique src/cost.py.")
    session.execute("/provedor " + next_provider)
    session.ask("Reveja src/cost.py.")
    capsys.readouterr()
    session.execute("/cache")
    output = capsys.readouterr().out
    assert "Local duration (ms): 29" in output
    if next_provider == "claude-code":
        assert "Uncached input tokens: 11" in output
        assert "Total input tokens: 31" in output
        assert "Codex input" not in output
    else:
        assert "Input tokens: 211" in output
        assert "Codex input already includes tokens read from the cache." in output
        assert "Uncached input tokens" not in output
    assert session.chat.last_usage is usage[next_provider]
    assert consent.call_count == 2 and submit.call_count == 2
    assert session.chat.history == [("Reveja src/cost.py.", "Nova resposta.")]


def test_cache_clears_last_response_after_explicit_context_change(project, monkeypatch, capsys):
    repo, profile, _ = project
    monkeypatch.setattr(conversation.Prompt, "submit", Mock(return_value=(
        "Resposta local.", {"input_tokens": 11}, {"provider_execution": {"elapsed_ms": 23}})))
    session = Session(repo=repo, scope="src", data_dir=profile, use_sources=True)
    session.ask("Explique src/cost.py.", authorized=True)
    session.execute("/contexto off")
    capsys.readouterr()
    session.execute("/cache")
    output = capsys.readouterr().out
    assert "Last prompt: unavailable" in output
    assert "Input tokens: unavailable" in output
    assert "Local duration (ms): unavailable" in output
    assert not session.chat.history and not session.chat.approved and session.chat.context is None


@pytest.mark.parametrize("field", ["cache_creation_input_tokens", "cache_write_input_tokens"])
@pytest.mark.parametrize("value", [None, 0, 37], ids=["absent", "zero", "reported"])
def test_cache_preserves_each_reported_write_spelling(capsys, field, value):
    usage = None if value is None else {field: value, "cached_input_tokens": 0}
    session = Session()
    session.chat.last_usage = usage
    session.execute("/cache")
    expected = "unavailable" if value is None else str(value)
    assert f"Tokens written to cache: {expected}" in capsys.readouterr().out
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
    assert f"Tokens written to cache: {expected}" in capsys.readouterr().out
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
    expected = "unavailable" if value is None else str(value)
    assert f"Tokens written to cache: {expected}" in capsys.readouterr().out
    session.execute("/limpar")
    session.execute("/cache")
    output = capsys.readouterr().out
    assert "Tokens written to cache: unavailable" in output
    assert "Git context in memory: 0 UTF-8 bytes" in output
    assert "Stored chat text: 0 UTF-8 bytes" in output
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
    # The short usage no longer lists options; the option row documents both spellings and the unit.
    assert "\nReview and provider:\n" in output
    detail = next(line for line in output.splitlines() if line.lstrip().startswith("--budget-bytes"))
    assert all(value in detail for value in ("--budget-bytes", "--budget-tokens", "BYTES"))
    help_text = " ".join(output.split())
    assert "BUDGET_TOKENS" not in help_text
    assert "one unit per UTF-8 byte (default: 32000)" in help_text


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
    assert f"limite de tamanho {budget} bytes UTF-8" in output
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
        assert f"limite de tamanho {budget} bytes UTF-8" in outputs[-1]
        assert session_state.resume(profile, repo)["budget_tokens"] == budget
    assert outputs[0] == outputs[1]


@pytest.mark.parametrize("value", [
    "12345678901", "20000000001234", "4100012345678901", str(2**63), "+4100012345678901", "-4100012345678901",
])
@pytest.mark.parametrize("option, dest", [
    ("--budget-bytes", "budget_tokens"), ("--budget-tokens", "budget_tokens"),
    ("--batch", "batch"), ("--lote", "batch"), ("--slice", "slice"),
    ("--review-bytes", "review_bytes"), ("--from-line", "from_line"), ("--da-linha", "from_line"),
])
@pytest.mark.parametrize("inline", [False, True])
def test_numeric_limits_do_not_exempt_the_same_digits_in_operator_text(value, option, dest, inline):
    parser = cli._build_parser()
    limit = [option + "=" + value] if inline else [option, value]
    for extra in ([], ["--prompt", value, "--prompt", "qual arquivo?"]):
        args, blocked = parser.parse_checked([*limit, *extra], hide_arguments=True, check_option=cli._sensitive_option)
        assert getattr(args, dest) == int(value)
        assert blocked is bool(extra)
    args, blocked = parser.parse_checked(limit, hide_arguments=True, check_option=cli._sensitive_option)
    assert not blocked


@pytest.mark.parametrize("value", [
    "12345678901", "20000000001234", "4100012345678901", str(2**63), "+4100012345678901",
])
@pytest.mark.parametrize("language, message", [
    ("pt", "ANACONDA: Possíveis dados sensíveis em uma mensagem. Edite a pergunta."),
    ("en", "ANACONDA: Possible sensitive data in a message. Edit the question."),
])
def test_offline_limits_round_trip_while_the_same_digits_in_a_question_are_blocked(
        project, capsys, value, language, message, monkeypatch):
    monkeypatch.setenv("ANACONDA_LANG", language)
    send = Mock(side_effect=AssertionError("private digits reached the client"))
    monkeypatch.setattr(providers.codex, "complete", send)
    for option in ("--budget-tokens", "--budget-bytes"):
        code, result = invoke([*options(project), option + "=" + value], capsys)
        assert code == 0
        assert result["planning"]["budget_tokens"] == int(value)
    assert cli.main(["--budget-bytes", "32000", "--prompt=" + value, "--prompt", "qual arquivo?"]) == 1
    captured = capsys.readouterr()
    assert not captured.out and value not in captured.err
    assert captured.err.strip() == message
    send.assert_not_called()
