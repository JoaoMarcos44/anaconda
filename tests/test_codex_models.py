"""Exercise catalog discovery with synthetic CLI output and no account access."""
import io
import json
from pathlib import Path
import time
from unittest.mock import Mock

import pytest

from anaconda_harness import codex, codex_models
from anaconda_harness.review import ProviderError


def model(slug, priority, *, visibility="list", efforts=("low", "high"), default="high", **extra):
    return {
        "slug": slug,
        "priority": priority,
        "visibility": visibility,
        "default_reasoning_level": default,
        "supported_reasoning_levels": [{"effort": effort, "description": "private description"} for effort in efforts],
        "instructions": "private instructions",
        **extra,
    }


@pytest.fixture
def discovery(monkeypatch, tmp_path):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "profile"))
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-secret")
    executable = Mock(return_value=["verified-codex"])
    login = Mock(return_value=True)
    monkeypatch.setattr(codex, "executable", executable)
    monkeypatch.setattr(codex, "_login_status", login)
    calls = []

    def install(data):
        raw = data if isinstance(data, bytes) else json.dumps(data).encode("utf-8")

        def capture(argv, cwd, stdin, reader, deadline, **options):
            calls.append((argv, Path(cwd), stdin, deadline, options))
            assert Path(cwd).is_dir()
            return reader(io.BytesIO(raw))

        monkeypatch.setattr(codex_models, "capture", capture)

    return install, calls, executable, login


def test_catalog_filters_orders_and_returns_only_safe_metadata(discovery):
    install, calls, executable, login = discovery
    install({"models": [
        model("gpt-6-z", 2),
        model("gpt-6-b", 1, efforts=("low", "high", "low", "bad value"), default="unknown"),
        model("gpt-6-a", 1),
        model("gpt-6-a", 1),
        model("gpt-6-ambiguous", 1),
        model("gpt-6-ambiguous", 2),
        model("gpt-6-conflicting-visibility", 0),
        model("gpt-6-conflicting-visibility", 0, visibility="hide"),
        model("gpt-6-conflicting-priority", 0),
        model("gpt-6-conflicting-priority", None),
        model("gpt-6-hidden", 0, visibility="hide"),
        model("gpt-6-daybreak", 0),
        model("gpt-6-cyber", 0),
        model("codex-auto-review", 0),
        model("gpt-6-audio", 0),
        model("gpt-oss-20b", 0),
        model("bad id", 0),
        model("gpt-6-no-priority", "first"),
        None,
    ], "other": "private extra"})
    before = time.monotonic()
    result = codex_models.catalog()
    assert result == {
        "provider": "codex", "source": "codex_cli", "login": "chatgpt", "access_verified": False,
        "models": [
            {"id": "gpt-6-a", "reasoning_efforts": ["low", "high"], "default_reasoning_effort": "high"},
            {"id": "gpt-6-b", "reasoning_efforts": ["low", "high"], "default_reasoning_effort": None},
            {"id": "gpt-6-z", "reasoning_efforts": ["low", "high"], "default_reasoning_effort": "high"},
        ],
    }
    assert len(calls) == 1
    argv, cwd, stdin, deadline, options = calls[0]
    assert argv == ["verified-codex", *codex._CHATGPT_CONFIG, "debug", "models"]
    assert stdin == b"" and before < deadline <= before + 20
    assert options["env"]["CODEX_HOME"].endswith("profile")
    assert "OPENAI_API_KEY" not in options["env"]
    assert not cwd.exists()
    executable.assert_called_once_with()
    assert login.call_args.args[:2] == (["verified-codex"], options["env"])


@pytest.mark.parametrize("raw", [
    b"{not json private diagnostic}",
    b"\xff",
    b'{"models":[],"models":[]}',
    b'{"models":{}}',
    b'{"models":[],"extra":NaN}',
    b'[]',
])
def test_invalid_catalog_is_a_sanitized_error(discovery, raw):
    install, *_ = discovery
    install(raw)
    with pytest.raises(ProviderError) as caught:
        codex_models.catalog()
    assert caught.value.kind == "invalid_response"
    assert "invalid model catalog" in str(caught.value)
    assert "private diagnostic" not in str(caught.value)


def test_catalog_has_a_bounded_response(discovery):
    install, *_ = discovery
    install(b"x" * (4 * 1024 * 1024 + 1))
    with pytest.raises(ProviderError) as caught:
        codex_models.catalog()
    assert caught.value.kind == "output_limit"


def test_missing_binary_and_logged_out_do_not_query_catalog(discovery):
    install, calls, executable, login = discovery
    install({"models": []})
    executable.side_effect = ProviderError("client_unavailable", "Cliente indisponível.")
    with pytest.raises(ProviderError) as caught:
        codex_models.catalog()
    assert caught.value.kind == "client_unavailable"
    login.assert_not_called()
    executable.side_effect = None
    login.return_value = False
    with pytest.raises(ProviderError) as caught:
        codex_models.catalog()
    assert caught.value.kind == "authentication_rejected"
    assert "/login sign-in" in str(caught.value) and "anaconda codex login" in str(caught.value)
    assert not calls


def test_local_process_errors_do_not_expose_diagnostics(discovery, monkeypatch):
    install, *_ = discovery
    install({"models": []})
    monkeypatch.setattr(codex_models, "capture", Mock(side_effect=OSError("private diagnostic")))
    with pytest.raises(ProviderError) as caught:
        codex_models.catalog()
    assert caught.value.kind == "transport_error"
    assert "private diagnostic" not in str(caught.value)


def test_case_variant_duplicates_are_ambiguous(discovery):
    install, *_ = discovery
    install({"models": [model("gpt-6-a", 0), model("GPT-6-A", 0), model("gpt-6-b", 1)]})
    assert [item["id"] for item in codex_models.catalog()["models"]] == ["gpt-6-b"]


def test_invalid_reasoning_metadata_does_not_expose_raw_values(discovery):
    install, *_ = discovery
    entry = model("gpt-6-a", 0, default="private instruction")
    entry["supported_reasoning_levels"] = [None, {"effort": "not valid"}, {"effort": 3}, {"description": "private"}]
    install({"models": [entry]})
    assert codex_models.catalog()["models"] == [
        {"id": "gpt-6-a", "reasoning_efforts": [], "default_reasoning_effort": None}
    ]


@pytest.mark.parametrize(("advertised", "expected"), [
    ({}, {}),
    ({"context_window": 128_000}, {"context_window": 128_000}),
    ({"max_context_window": 400_000}, {"max_context_window": 400_000}),
    ({"context_window": 128_000, "max_context_window": 400_000},
     {"context_window": 128_000, "max_context_window": 400_000}),
    ({"context_window": 1, "max_context_window": 1}, {"context_window": 1, "max_context_window": 1}),
    ({"context_window": 2**63 - 1, "max_context_window": 2**63 - 1},
     {"context_window": 2**63 - 1, "max_context_window": 2**63 - 1}),
    ({"context_window": 128_000, "max_context_window": 64_000}, {"context_window": 128_000}),
])
def test_catalog_exposes_only_advertised_valid_context_limits(discovery, advertised, expected):
    install, *_ = discovery
    install({"models": [model("gpt-6-a", 0, **advertised)]})
    assert codex_models.catalog()["models"] == [{
        "id": "gpt-6-a", "reasoning_efforts": ["low", "high"], "default_reasoning_effort": "high", **expected,
    }]


@pytest.mark.parametrize("invalid", [None, False, True, 0, -1, 2**63, 1.5, "128000", [], {}])
def test_invalid_context_limits_are_omitted_independently(discovery, invalid):
    install, *_ = discovery
    install({"models": [
        model("gpt-6-a", 0, context_window=invalid, max_context_window=invalid),
        model("gpt-6-b", 1, context_window=invalid, max_context_window=400_000),
        model("gpt-6-c", 2, context_window=128_000, max_context_window=invalid),
    ]})
    assert codex_models.catalog()["models"] == [
        {"id": "gpt-6-a", "reasoning_efforts": ["low", "high"], "default_reasoning_effort": "high"},
        {"id": "gpt-6-b", "reasoning_efforts": ["low", "high"], "default_reasoning_effort": "high",
         "max_context_window": 400_000},
        {"id": "gpt-6-c", "reasoning_efforts": ["low", "high"], "default_reasoning_effort": "high",
         "context_window": 128_000},
    ]


@pytest.mark.parametrize(("first", "second"), [
    ({"context_window": 8_192}, {"context_window": 16_384}),
    ({"context_window": 8_192, "max_context_window": 32_768},
     {"context_window": 8_192, "max_context_window": 65_536}),
    ({"context_window": 8_192}, {}),
    ({"max_context_window": 8_192}, {"context_window": 8_192}),
])
def test_conflicting_duplicate_context_limits_do_not_invent_capacity(discovery, first, second):
    install, *_ = discovery
    install({"models": [model("gpt-6-a", 0, **first), model("gpt-6-a", 0, **second)]})
    assert codex_models.catalog()["models"] == []


def test_identical_duplicate_context_limits_are_reported_once(discovery):
    install, *_ = discovery
    entry = model("gpt-6-a", 0, context_window=128_000, max_context_window=400_000)
    install({"models": [entry, entry]})
    assert codex_models.catalog()["models"] == [{
        "id": "gpt-6-a", "reasoning_efforts": ["low", "high"], "default_reasoning_effort": "high",
        "context_window": 128_000, "max_context_window": 400_000,
    }]
