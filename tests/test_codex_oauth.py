"""Exercise the browser-login handoff without opening a browser or using an account."""
from hashlib import sha256
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock

import pytest

from anaconda_harness import codex, executables
from anaconda_harness.review import ProviderError


def test_browser_login_shares_the_official_profile_and_rechecks_the_result(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setenv("OPENAI_BASE_URL", "https://example.invalid")
    monkeypatch.setenv("CODEX_ACCESS_TOKEN", "fixture")
    monkeypatch.setattr(codex, "executable", lambda: ["verified-codex"])
    status = Mock(side_effect=[False, True])
    monkeypatch.setattr(codex, "_login_status", status)
    run = Mock(return_value=subprocess.CompletedProcess([], 0))
    monkeypatch.setattr(subprocess, "run", run)

    codex.login_chatgpt()

    run.assert_called_once()
    (argv,), options = run.call_args
    assert argv == ["verified-codex", *codex._CHATGPT_CONFIG, "login"]
    assert 'forced_login_method="chatgpt"' in argv and 'model_provider="openai"' in argv
    assert not Path(options["cwd"]).exists() and options["timeout"] > 0
    assert options["env"]["CODEX_HOME"] == str(tmp_path)
    assert not {"OPENAI_BASE_URL", "CODEX_ACCESS_TOKEN"}.intersection(options["env"])
    assert [call.args[:2] for call in status.call_args_list] == [(["verified-codex"], options["env"])] * 2
    assert os.environ["OPENAI_BASE_URL"] == "https://example.invalid"


def test_active_chatgpt_session_is_reused_without_restarting_login(monkeypatch):
    monkeypatch.setattr(codex, "executable", lambda: ["verified-codex"])
    monkeypatch.setattr(codex, "_login_status", lambda *_: True)
    monkeypatch.setattr(subprocess, "run", Mock(side_effect=AssertionError("unexpected browser login")))
    codex.login_chatgpt()


@pytest.mark.parametrize("result,kind", [(0, "authentication_rejected"), (1, "authentication_rejected"),
                                         (subprocess.TimeoutExpired("login", 1), "timeout")])
def test_browser_exit_alone_never_confirms_login(monkeypatch, result, kind):
    monkeypatch.setattr(codex, "executable", lambda: ["verified-codex"])
    monkeypatch.setattr(codex, "_login_status", lambda *_: False)
    run = Mock(side_effect=result) if isinstance(result, BaseException) else Mock(return_value=subprocess.CompletedProcess([], result))
    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(ProviderError) as caught:
        codex.login_chatgpt()
    assert caught.value.kind == kind


def test_release_pin_matches_only_known_binary_and_explicit_pin_takes_precedence(tmp_path, monkeypatch):
    binary = tmp_path / "codex"
    header = b"MZ00" if os.name == "nt" else b"\xcf\xfa\xed\xfe" if sys.platform == "darwin" else b"\x7fELF"
    binary.write_bytes(header + b"fixture")
    digest = sha256(binary.read_bytes()).hexdigest()
    pin = "ANACONDA_CODEX_SHA256"
    monkeypatch.delenv(pin, raising=False)
    assert executables.verified(str(binary), pin, "codex", release_digests=(digest,)) == ([str(binary)], digest)
    for explicit in ("", "invalid", "a" * 64):
        monkeypatch.setenv(pin, explicit)
        with pytest.raises(ProviderError, match="checksum"):
            executables.verified(str(binary), pin, "codex", release_digests=(digest,))
    monkeypatch.delenv(pin)
    binary.write_bytes(header + b"updated")
    with pytest.raises(ProviderError, match="checksum"):
        executables.verified(str(binary), pin, "codex", release_digests=(digest,))
