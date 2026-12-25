"""Exercise the browser-login handoff without opening a browser or using an account."""
from hashlib import sha256
from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock

import pytest

from anaconda_harness import cli, codex, executables
from anaconda_harness.review import ProviderError


def test_receipt_changes_with_requested_codex_options(monkeypatch):
    def stop_before_launch():
        raise ProviderError("client_unavailable", "synthetic preflight")

    monkeypatch.setattr(codex, "verified_binary", stop_before_launch)
    def receipt():
        with pytest.raises(ProviderError) as caught:
            codex.native("synthetic fixture", cli.DEFAULT_MODEL, False)
        assert caught.value.execution["provider_calls"] == 0
        return caught.value.execution["configuration_sha256"]

    original = receipt()
    monkeypatch.setattr(codex, "_CHATGPT_CONFIG", (*codex._CHATGPT_CONFIG, "-c", "color=false"))
    assert receipt() != original


def test_browser_login_shares_the_official_profile_and_rechecks_the_result(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setenv("OPENAI_BASE_URL", "https://example.invalid")
    monkeypatch.setenv("CODEX_ACCESS_TOKEN", "fixture")
    monkeypatch.setattr(codex, "executable", lambda: ["verified-codex"])
    status = Mock(side_effect=[False, True])
    monkeypatch.setattr(codex, "_login_status", status)
    calls = []
    @contextmanager
    def run(argv, **options):
        calls.append((argv, options))
        yield Mock(wait=Mock(return_value=0))
    monkeypatch.setattr(codex, "interactive_process", run)

    codex.login_chatgpt()

    assert "Finish signing in" in capsys.readouterr().out
    assert len(calls) == 1
    argv, options = calls[0]
    assert argv == ["verified-codex", *codex._CHATGPT_CONFIG, "login"]
    assert 'forced_login_method="chatgpt"' in argv and 'model_provider="openai"' in argv
    assert not Path(options["cwd"]).exists()
    assert options["env"]["CODEX_HOME"] == str(tmp_path)
    assert not {"OPENAI_BASE_URL", "CODEX_ACCESS_TOKEN"}.intersection(options["env"])
    assert [call.args[:2] for call in status.call_args_list] == [(["verified-codex"], options["env"])] * 2
    assert os.environ["OPENAI_BASE_URL"] == "https://example.invalid"


def test_active_chatgpt_session_is_reused_without_restarting_login(monkeypatch):
    monkeypatch.setattr(codex, "executable", lambda: ["verified-codex"])
    monkeypatch.setattr(codex, "_login_status", lambda *_: True)
    monkeypatch.setattr(codex, "interactive_process", Mock(side_effect=AssertionError("unexpected browser login")))
    codex.login_chatgpt()


@pytest.mark.parametrize(("stdout_tty", "stderr_tty"), [(False, False), (True, False), (False, True)])
def test_device_login_delegates_only_with_visible_terminal(monkeypatch, capsys, stdout_tty, stderr_tty):
    monkeypatch.setattr(codex, "executable", lambda: ["verified-codex"])
    status = Mock(side_effect=[False, True])
    monkeypatch.setattr(codex, "_login_status", status)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: stdout_tty)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: stderr_tty)

    @contextmanager
    def run(*args, **kwargs):
        yield Mock(wait=Mock(return_value=0))

    process = Mock(side_effect=run)
    monkeypatch.setattr(codex, "interactive_process", process)
    if not (stdout_tty or stderr_tty):
        with pytest.raises(ProviderError, match="visible terminal"):
            codex.login_chatgpt(device=True)
        process.assert_not_called()
        assert status.call_count == 1
        return

    codex.login_chatgpt(device=True)
    assert process.call_args.args[0] == ["verified-codex", *codex._CHATGPT_CONFIG, "login", "--device-auth"]
    expected_stdout = None if stdout_tty else sys.stderr
    assert process.call_args.kwargs["stdout"] is expected_stdout
    assert status.call_count == 2
    output = capsys.readouterr()
    assert "enter the code" in (output.out if stdout_tty else output.err)
    if not stdout_tty:
        assert not output.out


def test_unknown_status_does_not_restart_native_login(tmp_path, monkeypatch):
    marker = tmp_path / "browser_started"
    program = ("import sys\nfrom pathlib import Path\n"
               "if sys.argv[-1] == 'status':\n"
               "    print('Error checking login status: private diagnostic', file=sys.stderr)\n"
               "    sys.exit(1)\n"
               f"Path({str(marker)!r}).touch()")
    monkeypatch.setattr(codex, "executable", lambda: [sys.executable, "-I", "-c", program])
    with pytest.raises(ProviderError) as caught:
        codex.login_chatgpt()
    assert caught.value.kind == "provider_error" and "private diagnostic" not in str(caught.value)
    assert not marker.exists()


def test_first_login_then_conversation_share_the_native_profile(tmp_path, monkeypatch, capsys):
    profile = tmp_path / "native-profile"
    profile.mkdir()
    ledger = tmp_path / "ledger"
    # A local protocol fixture records phases only. It never contacts an OAuth or model server.
    program = tmp_path / "protocol_fixture.py"
    program.write_text(
        "import json, os, sys\nfrom pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "assert 'OPENAI_BASE_URL' not in os.environ and 'OPENAI_API_KEY' not in os.environ\n"
        "assert 'forced_login_method=\"chatgpt\"' in args and 'model_provider=\"openai\"' in args\n"
        "record = Path(os.environ['CODEX_HOME']) / 'phases'\n"
        "phases = record.read_text().splitlines() if record.exists() else []\n"
        "phase = 'exec' if 'exec' in args else args[-1]\n"
        "with record.open('a') as output: print(phase, file=output)\n"
        "if phase == 'status':\n"
        "    active = 'login' in phases\n"
        "    print('Logged in using ChatGPT' if active else 'Not logged in', file=sys.stderr)\n"
        "    sys.exit(0 if active else 1)\n"
        "if phase == 'exec':\n"
        "    assert 'login' in phases and sys.stdin.buffer.read()\n"
        "    Path(args[args.index('-o') + 1]).write_text('fixture reply', encoding='utf-8')\n"
        "    print(json.dumps({'type': 'turn.completed'}))\n", encoding="utf-8")
    monkeypatch.setenv("CODEX_HOME", str(profile))
    monkeypatch.setenv("OPENAI_BASE_URL", "https://example.invalid")
    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    monkeypatch.setattr(codex, "verified_binary", lambda: ([sys.executable, "-I", str(program)], "a" * 64))
    assert cli.main(["codex", "login", "--ledger-dir", str(ledger)]) == 0
    assert not ledger.exists()
    assert cli.main(["--prompt", "teste", "--ledger-dir", str(ledger)]) == 0
    assert "fixture reply" in capsys.readouterr().out
    assert (profile / "phases").read_text().splitlines() == ["status", "login", "status", "status", "exec"]


@pytest.mark.parametrize("result,kind", [(0, "authentication_rejected"), (1, "authentication_rejected"),
                                         (subprocess.TimeoutExpired("login", 1), "timeout")])
def test_browser_exit_alone_never_confirms_login(monkeypatch, result, kind):
    monkeypatch.setattr(codex, "executable", lambda: ["verified-codex"])
    monkeypatch.setattr(codex, "_login_status", lambda *_: False)
    @contextmanager
    def run(*args, **kwargs):
        wait = Mock(side_effect=result) if isinstance(result, BaseException) else Mock(return_value=result)
        yield Mock(wait=wait)
    monkeypatch.setattr(codex, "interactive_process", run)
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
        with pytest.raises(ProviderError, match="SHA-256|checksum"):
            executables.verified(str(binary), pin, "codex", release_digests=(digest,))
    monkeypatch.delenv(pin)
    binary.write_bytes(header + b"updated")
    with pytest.raises(ProviderError, match="SHA-256|checksum"):
        executables.verified(str(binary), pin, "codex", release_digests=(digest,))
