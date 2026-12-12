"""Daybreak needs an approved OpenAI enrollment the harness cannot check: it stays off, fail closed."""
from __future__ import annotations

import hashlib
import io
import os
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

from anaconda_harness import cli, codex, executables, session_state, terminal
from anaconda_harness.commands import shown_description
from anaconda_harness.review import ProviderError, validate_settings

DISABLED = ("O Daybreak está desativado no ANACONDA: exige inscrição aprovada no programa da OpenAI "
            "(Daybreak Blue, com chave FIDO2). Escolher o programa ou o modelo não concede acesso.")
STATUS = "Daybreak: desativado no ANACONDA (exige inscrição aprovada)"


@pytest.mark.parametrize("provider", ["codex", "claude-code"])
def test_validate_settings_refuses_daybreak_with_any_provider(provider):
    with pytest.raises(ValueError) as caught:
        validate_settings(provider, "fixture-model", True, None)
    assert str(caught.value) == DISABLED


@pytest.mark.parametrize("model", ["gpt-daybreak-blue-latest", "GPT-Daybreak", "gpt-daybreak"])
def test_validate_settings_refuses_daybreak_models(model):
    with pytest.raises(ValueError) as caught:
        validate_settings("codex", model, False, None)
    assert str(caught.value) == DISABLED


def test_codex_never_builds_the_access_program_option(monkeypatch):
    monkeypatch.setattr(codex, "verified_binary", lambda: pytest.fail("nenhum cliente pode iniciar"))
    with pytest.raises(ValueError, match="desativado no ANACONDA"):
        codex.native("pergunta sintética", "fixture-model", True)
    source = Path(codex.__file__).read_text(encoding="utf-8")
    assert "cyber-access-program" not in source and "daybreak_blue" not in source


def test_console_daybreak_on_is_refused_and_status_says_disabled(capsys):
    session = terminal.Session()
    with pytest.raises(ValueError) as caught:
        session.execute("/daybreak on")
    assert str(caught.value) == DISABLED and session.blue is False
    for command in ("/daybreak", "/daybreak status", "/daybreak off"):
        session.execute(command)
        assert STATUS in capsys.readouterr().out
        assert session.blue is False


def test_shown_description_of_daybreak_says_disabled():
    assert "desativado" in shown_description("/daybreak")


def test_cli_blue_exits_with_usage_error_before_any_send(monkeypatch):
    monkeypatch.setattr(cli, "review", lambda *a, **k: pytest.fail("nada pode ser enviado"))
    stdout, stderr = io.StringIO(), io.StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        code = cli.main(["--repo", ".", "--scope", ".", "--authorized", "--blue"])
    assert code == 2
    assert DISABLED in stderr.getvalue()


def test_saved_blue_checkpoint_loads_as_off_and_warns_once(monkeypatch, capsys):
    saved = {"commit": "a" * 40, "scope": "src", "model": "fixture-model", "budget_tokens": 100,
             "audit_id": None, "updated_at": "x", "blue": False, "daybreak_ignored": True, "provider": "codex",
             "skill": None, "use_sources": True, "current_commit": "a" * 40, "stale": False}
    monkeypatch.setattr(terminal, "resume", lambda *_: dict(saved))
    session = terminal.Session()
    session.execute("/retomar")
    out = capsys.readouterr().out
    assert session.blue is False and out.count(STATUS) == 1


def test_resume_treats_stored_blue_as_off(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)

    def run(location, args, env, deadline, data=None):
        if args == ["rev-parse", "--show-toplevel"]:
            return (str(repo) + "\n").encode("utf-8")
        if args == ["rev-parse", "--verify", "HEAD^{commit}"]:
            return ("a" * 40 + "\n").encode("ascii")
        if args[:2] == ["cat-file", "-e"]:
            return b""
        raise AssertionError(args)

    from anaconda_harness import snapshot
    from anaconda_harness.ledger import _store
    monkeypatch.setattr(snapshot, "_run", run)
    profile = tmp_path / "profile"
    session_state.checkpoint(profile, repo, "src", "fixture-model", 100)
    with _store(profile).connect() as conn:
        conn.execute("UPDATE anaconda_session_state SET blue = 1")
    restored = session_state.resume(profile, repo)
    assert restored["blue"] is False and restored["daybreak_ignored"] is True


def _binary(tmp_path: Path) -> tuple[Path, str]:
    binary = tmp_path / "codex"
    header = b"MZ00" if os.name == "nt" else b"\xcf\xfa\xed\xfe" if sys.platform == "darwin" else b"\x7fELF"
    binary.write_bytes(header + b"fixture")
    return binary, hashlib.sha256(binary.read_bytes()).hexdigest()


def test_official_digests_ignore_the_pin_variable(tmp_path, monkeypatch):
    binary, digest = _binary(tmp_path)
    pin = "ANACONDA_CODEX_SHA256"
    monkeypatch.setenv(pin, digest)
    with pytest.raises(ProviderError) as caught:
        executables.verified(str(binary), pin, "codex", release_digests=("0" * 64,))
    assert caught.value.kind == "binary_integrity"
    assert "oficiais publicados" in str(caught.value) and "atualizar o ANACONDA" in str(caught.value)
    for value in ("", "invalid", "a" * 64):
        monkeypatch.setenv(pin, value)
        assert executables.verified(str(binary), pin, "codex", release_digests=(digest,)) == ([str(binary)], digest)


def test_without_official_digests_the_pin_variable_is_still_required(tmp_path, monkeypatch):
    binary, digest = _binary(tmp_path)
    pin = "ANACONDA_CODEX_SHA256"
    monkeypatch.delenv(pin, raising=False)
    with pytest.raises(ProviderError, match=pin):
        executables.verified(str(binary), pin, "codex")
    monkeypatch.setenv(pin, digest.upper())
    assert executables.verified(str(binary), pin, "codex") == ([str(binary)], digest)
