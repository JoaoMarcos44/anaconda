"""The local history on a full, read-only or busy disk."""
import json
import sqlite3
from types import SimpleNamespace

import pytest
from review_ledger.models import LedgerError

from anaconda_harness import chat_prompt, display, i18n, ledger, ledger_attempts, ledger_store, policy
from anaconda_harness.provenance import Reply
from anaconda_harness.review import ProviderError

FULL, LOCKED, READ_ONLY = "database or disk is full", "database is locked", "attempt to write a readonly database"
WHO = {"provider": "codex", "model": "gpt-x", "commit": "a" * 40, "selection_id": "b" * 64}


@pytest.fixture(autouse=True)
def short_waits(monkeypatch):
    monkeypatch.setattr(ledger_store.Store.__init__, "__kwdefaults__", {"busy_timeout_ms": 1})


@pytest.mark.parametrize("text, code, words", [
    (FULL, "storage_error", ("O disco está cheio", "Libere espaço")), (LOCKED, "storage_busy", ("Outro programa", "Espere alguns segundos")),
    (READ_ONLY, "storage_error", ("não pode ser gravado", "Confira as permissões")), ("unable to open database file", "storage_error", ("não pode ser gravado",)),
    ("disk I/O error", "storage_error", ("não respondeu", "confira o disco"))])
def test_each_failure_of_the_disk_says_what_to_do(tmp_path, monkeypatch, text, code, words):
    store = ledger_store._store(tmp_path / "perfil")
    with pytest.raises(LedgerError) as error, store.connect():
        raise sqlite3.OperationalError(text)
    assert error.value.code == code and str(store.path) in str(error.value) and all(word in str(error.value) for word in words)
    monkeypatch.setattr(sqlite3, "connect", lambda *_, **__: (_ for _ in ()).throw(sqlite3.OperationalError(text)))
    for action in (lambda: ledger.recent_attempts(tmp_path / "perfil"), lambda: policy.policy_for(tmp_path / "perfil", tmp_path)):
        store.path.touch()
        with pytest.raises((LedgerError, ValueError)) as error:
            action()
        assert not isinstance(error.value, sqlite3.Error)
    monkeypatch.setenv("ANACONDA_LANG", "en")
    assert not set("ãçéíõ") & set(i18n.tr(str(ledger_store.storage_failure(sqlite3.OperationalError(text), "C:/perfil/a.sqlite3"))))


def _failing_end(monkeypatch, text, times=99):
    """The disk accepts the start of the attempt and refuses its end."""
    real, calls = ledger_store._Store.connect, []

    def connect(self):
        calls.append(1)
        if 1 < len(calls) <= 1 + times:
            raise ledger_store.storage_failure(sqlite3.OperationalError(text), self.path)
        return real(self)
    monkeypatch.setattr(ledger_store._Store, "connect", connect)
    return calls


@pytest.mark.parametrize("text, reason", [(FULL, "o disco está cheio"), (LOCKED, "outro programa está usando o histórico local"), (READ_ONLY, "a pasta do histórico não aceita gravação")])
def test_an_answer_survives_a_receipt_that_cannot_be_saved(tmp_path, monkeypatch, text, reason):
    calls = _failing_end(monkeypatch, text)
    provider = SimpleNamespace(client="codex", needs_consent=False, label="Codex", destination="Codex CLI",
                               complete=lambda *_, **__: Reply("a resposta", execution={"identity_status": "not_reported"}))
    monkeypatch.setattr(chat_prompt.providers, "get", lambda name: provider)
    question = "Verifique o recibo simulado."
    prompt = chat_prompt.Prompt("Responda.", None, [{"role": "user", "content": question}])
    settings = SimpleNamespace(provider="codex", model="gpt-x", effort=None, blue=False)
    answer, _, metadata = prompt.submit(settings, data_dir=tmp_path / "perfil")
    assert answer == "a resposta" and metadata["provider_execution"]["receipt_error"] == reason
    assert len(calls) == (2 + ledger_store._PATIENCE if text == LOCKED else 2)
    monkeypatch.undo()
    row, = ledger.recent_attempts(tmp_path / "perfil")
    assert row["state"] == "started" and "receipt_error" not in json.dumps(row)  # the history does not claim an end that it did not see
    assert question not in json.dumps(row) and answer not in json.dumps(row)


def test_a_busy_history_that_frees_itself_keeps_the_receipt(tmp_path, monkeypatch):
    _failing_end(monkeypatch, LOCKED, times=3)
    with ledger.conversation_receipt(tmp_path / "perfil", **WHO) as (_, execution):
        pass
    monkeypatch.undo()
    assert "receipt_error" not in execution and ledger.recent_attempts(tmp_path / "perfil")[0]["state"] == "completed"


@pytest.mark.parametrize("failure", [ProviderError("network_error", "A conexão caiu."), KeyboardInterrupt()])
def test_the_failure_of_the_provider_is_not_replaced_by_the_one_of_the_disk(tmp_path, monkeypatch, failure):
    for number, attempt in enumerate((lambda folder: ledger.conversation_receipt(folder, **WHO),
                                      lambda folder: ledger.audit_attempt(folder, **WHO, started_at="2026-12-25T00:00:00+00:00", execution={}),
                                      lambda folder: ledger.patch_attempt(folder, commit_base="a" * 40, request_sha256="c" * 64))):
        with monkeypatch.context() as patched:
            _failing_end(patched, FULL)
            with pytest.raises(type(failure)) as error, attempt(tmp_path / str(number)):
                raise failure
        assert error.value is failure


def test_a_review_that_cannot_be_saved_names_the_disk(tmp_path, monkeypatch):
    _failing_end(monkeypatch, FULL)
    with pytest.raises(LedgerError, match="O disco está cheio"):
        with ledger.audit_attempt(tmp_path / "perfil", **WHO, started_at="2026-12-25T00:00:00+00:00", execution={}):
            raise ledger_store.storage_failure(sqlite3.OperationalError(FULL), "a.sqlite3")


@pytest.mark.parametrize("text, message", [
    ("[Errno 28] No space left on device: '/p/.anaconda.lock'", "O disco está cheio: /p/.anaconda.lock"),
    ("[Errno 30] Read-only file system: '/p/.anaconda.lock'", "O disco está só para leitura: /p/.anaconda.lock"),
    (r"[WinError 32] O arquivo já está sendo usado por outro processo: 'C:\p\.anaconda.lock'", r"Outro programa está usando este arquivo: C:\p\.anaconda.lock"),
    (r"[WinError 5] Acesso negado: 'C:\p'", r"Sem permissão para acessar: C:\p"), (r"[WinError 112] Espaço insuficiente no disco: 'C:\p'", r"O disco está cheio: C:\p"),
    ("[Errno 28] No space left on device", "O disco está cheio."), ("[WinError 5] Acesso negado", "Sem permissão para acessar."), ("[Errno 5] Input/output error", "[Errno 5] Input/output error"),
    ("[Errno 5] Input/output error: '/p'", "[Errno 5] Input/output error: '/p'")])
def test_the_errors_of_files_are_in_plain_words(monkeypatch, text, message):
    monkeypatch.setenv("ANACONDA_LANG", "pt")
    assert display.human_error(text, console=True) == message


def test_only_a_busy_history_is_tried_again():
    calls = []

    def action():
        calls.append(1)
        raise LedgerError("storage_error", "x")
    with pytest.raises(LedgerError):
        ledger_store.patiently(action)
    assert len(calls) == 1 and ledger_attempts.patiently is ledger_store.patiently
