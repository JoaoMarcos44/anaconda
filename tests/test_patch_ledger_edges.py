"""Exercise the public patch writers with real SQLite transactions and no external clients."""
from contextlib import contextmanager
from hashlib import sha256
import sqlite3
from uuid import uuid4

import pytest

from anaconda_harness import ledger_patches as patches, ledger_store, patch_kind, patch_prompt, prompt_privacy


SOURCE = "src/item.py"
TEST = "tests/test_item.py"
SELECTOR = "tests/test_existing.py::test_ok"
REQUEST = "b" * 64
COMMIT = "a" * 40
INCOMPATIBLE = "Resultado de verificação incompatível com um patch aprovado nos testes."
MISSING = object()


def _diff(*paths):
    return "".join(
        f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n-old\n+new\n"
        for path in paths
    )


def _propose(profile, *paths):
    return patches.record_patch(profile, commit_base=COMMIT, request_sha256=REQUEST, files=list(paths))


def _validated(profile, *, request=MISSING, tests=(), added=MISSING, paths=(SOURCE, TEST)):
    pid = _propose(profile, *paths)
    outcomes = {"testes_solicitados": tests, "diff": _diff(*paths)}
    if request is not MISSING:
        outcomes["pedido"] = request
    if added is not MISSING:
        outcomes["arquivos_novos"] = added
    return patches.transition_patch(profile, pid, "VALIDADO", outcomes=outcomes)


def _save(profile, record, base, candidate=0):
    patches.record_verification(profile, record["id"], record["selo"]["root"], base=base, candidate=candidate)


def _unchanged(profile, before):
    assert patches.patch_record(profile, before["id"]) == before
    assert patches.patches(profile) == [before]
    assert patches.latest_patch(profile, before["estado"]) == before
    assert patches.verify_patch(before)["status"] == "verified"


def _verified(profile, record, base):
    _save(profile, record, base)
    current = patches.patch_record(profile, record["id"])
    assert patches.verify_patch(current)["status"] == "verified"
    assert current["selo"] != record["selo"]
    assert current["estado"] == "VALIDADO"
    assert current["transicoes"] == record["transicoes"]
    receipt = current["desfechos"]["ultima_verificacao"]
    assert isinstance(receipt["em"], str) and receipt["em"]
    assert type(receipt["base"]) is type(base) and type(receipt["candidato"]) is int
    assert receipt == {"em": receipt["em"], "base": base, "candidato": 0}
    assert current["desfechos"] == {**record["desfechos"], "ultima_verificacao": receipt}
    return current


@pytest.mark.parametrize("case, allowed", [
    pytest.param({"request": patch_kind.SAME, "added": [TEST]}, [0], id="refactor"),
    pytest.param({"added": [TEST]}, [1, 2], id="change"),
    pytest.param({"request": patch_kind.CHANGE, "added": ["src/item_test.py"]}, [1, 2], id="change-suffix"),
    pytest.param({"request": patch_kind.TESTS, "added": [TEST]}, [1, 2], id="tests-with-code"),
    pytest.param({"request": patch_kind.TESTS, "added": [TEST], "paths": (TEST,)}, [None], id="tests-only"),
    pytest.param({"request": patch_kind.SAME, "tests": [SELECTOR], "added": []}, [None], id="existing-tests"),
    pytest.param({"tests": [SELECTOR], "added": [SOURCE]}, [None], id="new-module-with-existing-test"),
    pytest.param({"tests": [SOURCE], "added": [SOURCE]}, [], id="new-module-without-test"),
    pytest.param({"request": patch_kind.DOCUMENTS, "added": [], "paths": ("README.md",)}, [], id="documents"),
    pytest.param({"request": patch_kind.DOCUMENTS, "tests": [SELECTOR], "added": [], "paths": ("README.md",)},
                 [None], id="documents-and-explicit-test"),
    # Historical callers omit arquivos_novos. The request still determines which *reported* code is admissible.
    pytest.param({}, [None, 1, 2], id="legacy-change"),
    pytest.param({"request": patch_kind.SAME}, [None, 0], id="legacy-refactor"),
    pytest.param({"request": patch_kind.TESTS}, [None, 1, 2], id="legacy-tests"),
    pytest.param({"request": "corrigir soma"}, [None, 1, 2], id="legacy-unclassified-request"),
])
@pytest.mark.parametrize("base", [None, 0, 1, 2])
def test_successful_verification_matches_the_requested_work(tmp_path, case, allowed, base):
    before = _validated(tmp_path, **case)
    if base in allowed:
        current = _verified(tmp_path, before, base)
        with pytest.raises(ValueError, match="O registro do patch mudou"):
            _save(tmp_path, before, base)
        _unchanged(tmp_path, current)
    else:
        with pytest.raises(ValueError) as error:
            _save(tmp_path, before, base)
        assert str(error.value) == INCOMPATIBLE
        _unchanged(tmp_path, before)


@pytest.mark.parametrize("base, candidate", [
    (True, 0), (False, 0), (1.0, 0), (3, 0), (-1, 0), ("1", 0),
    (1, False), (1, 0.0), (1, "0"), (1, None), (1, 1), (1, 2),
])
def test_exit_codes_are_exact_integers(tmp_path, base, candidate):
    before = _validated(tmp_path, added=[TEST])
    with pytest.raises(ValueError) as error:
        _save(tmp_path, before, base, candidate)
    assert str(error.value) == INCOMPATIBLE
    _unchanged(tmp_path, before)


@pytest.mark.parametrize("case", [
    {"tests": "test.py"}, {"tests": [False]}, {"tests": None}, {"added": "test.py"},
    {"added": None}, {"added": [42]}, {"request": [patch_kind.SAME]},
])
def test_malformed_test_metadata_cannot_issue_a_receipt(tmp_path, case):
    before = _validated(tmp_path, **case)
    with pytest.raises(ValueError) as error:
        _save(tmp_path, before, 1)
    assert str(error.value) == "Falha de integridade: metadados de testes inválidos."
    _unchanged(tmp_path, before)


def test_an_ordinary_transition_cannot_create_a_test_receipt(tmp_path):
    pid = _propose(tmp_path, SOURCE, TEST)
    before = patches.patch_record(tmp_path, pid)
    fake = {"em": "2025-01-01", "base": 1, "candidato": 0}
    with pytest.raises(ValueError) as error:
        patches.transition_patch(tmp_path, pid, "VALIDADO", outcomes={"ultima_verificacao": fake})
    assert str(error.value) == INCOMPATIBLE
    _unchanged(tmp_path, before)


@pytest.mark.parametrize("override", [{"base": True}, {"base": 2}, {"candidato": False}, {"candidato": 1}, {"em": "later"}])
def test_a_transition_cannot_replace_a_test_receipt(tmp_path, override):
    current = _verified(tmp_path, _validated(tmp_path, added=[TEST]), 1)
    outcomes = current["desfechos"]
    changed = {**outcomes["ultima_verificacao"], **override}
    with pytest.raises(ValueError) as error:
        patches.transition_patch(tmp_path, current["id"], "APLICADO",
                                 outcomes={**outcomes, "ultima_verificacao": changed})
    assert str(error.value) == INCOMPATIBLE
    _unchanged(tmp_path, current)


@pytest.mark.parametrize("state", ["APLICADO", "REJEITADO", "DESCARTADO"])
def test_an_existing_test_receipt_survives_a_decision(tmp_path, state):
    current = _verified(tmp_path, _validated(tmp_path, added=[TEST]), 2)
    outcomes = {**current["desfechos"], "motivos": []}
    decision = patches.transition_patch(tmp_path, current["id"], state, outcomes=outcomes)
    assert decision["estado"] == state
    assert decision["desfechos"] == outcomes
    _unchanged(tmp_path, decision)


@pytest.fixture
def patch_writes(monkeypatch):
    """Observe attempted writes at the SQLite boundary, including statements that might roll back."""
    operations = []
    connect = ledger_store._Store.connect

    def authorize(action, table, column, database, source):
        if table == "anaconda_patches" and action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE):
            operations.append(action)
        return sqlite3.SQLITE_OK

    @contextmanager
    def observed(store):
        with connect(store) as conn:
            conn.set_authorizer(authorize)
            yield conn

    monkeypatch.setattr(ledger_store._Store, "connect", observed)
    return operations


def _absent(profile, marker):
    for entry in profile.rglob("*"):
        assert marker not in entry.name
        if entry.is_file():
            data = entry.read_bytes()
            assert all(marker.encode(codec) not in data for codec in ("utf-8", "utf-16-le", "utf-16-be"))


def test_initial_sensitive_path_is_refused_before_creating_the_profile(tmp_path):
    marker = uuid4().hex
    profile = tmp_path / "profile"
    with pytest.raises(prompt_privacy.SensitivePrompt) as error:
        _propose(profile, "src/password=" + marker + ".py")
    assert str(error.value) == prompt_privacy.BLOCKED
    assert not profile.exists()


@pytest.mark.parametrize("field", [
    "reason", "files", "provider_api_key", "provider_string", "requested_test", "nested_string",
    "nested_credential", "argument_list", "credentials_in_output", "reason_list", "request_value",
])
@pytest.mark.parametrize("state", ["VALIDADO", "REJEITADO"])
def test_direct_metadata_cannot_store_a_prompt_secret(tmp_path, field, state, patch_writes):
    marker = uuid4().hex
    pid = _propose(tmp_path, SOURCE)
    before = patches.patch_record(tmp_path, pid)
    fields = {
        "reason": {"reason": "Senha atual: " + marker},
        "files": {"files": ["src/password=" + marker + ".py"]},
        "provider_api_key": {"provider_receipt": {"api_key": marker}},
        "provider_string": {"provider_receipt": {"log": "JSESSIONID=" + marker}},
        "requested_test": {"outcomes": {"testes_solicitados": ["test.py::senha=" + marker]}},
        "nested_string": {"outcomes": {"resposta": {"justificativa": "Minha senha é " + marker}}},
        "nested_credential": {"outcomes": {"extra": [{"password": marker}]}},
        "argument_list": {"outcomes": {"testes": {"comando": ["cli", "--password", marker]}}},
        "credentials_in_output": {"outcomes": {"testes": {"saida": "Authorization: Bearer " + marker}}},
        "reason_list": {"outcomes": {"motivos": ["falha", "Chave de assinatura: " + marker]}},
        "request_value": {"outcomes": {"pedido": "token=" + marker}},
    }[field]
    with pytest.raises(prompt_privacy.SensitivePrompt) as error:
        patches.transition_patch(tmp_path, pid, state, **fields)
    assert str(error.value) == prompt_privacy.BLOCKED
    assert marker not in repr(error.value)
    assert patch_writes == [sqlite3.SQLITE_INSERT]
    _unchanged(tmp_path, before)
    _absent(tmp_path, marker)


@pytest.mark.parametrize("side", ["+", "-"])
@pytest.mark.parametrize("state", ["VALIDADO", "REJEITADO"])
def test_the_public_writer_cannot_persist_sensitive_diffs(tmp_path, side, state, patch_writes):
    marker = uuid4().hex
    lines = [prefix + ('senha = "' + marker + '"' if prefix == side else 'senha = os.getenv("PIN")') for prefix in "-+"]
    diff = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n" + "\n".join(lines) + "\n"
    pid = _propose(tmp_path, "a.py")
    before = patches.patch_record(tmp_path, pid)
    with pytest.raises(patch_prompt.SensitivePatch) as error:
        patches.transition_patch(tmp_path, pid, state, outcomes={"diff": diff}, diff_sha256=sha256(diff.encode()).hexdigest())
    assert marker not in repr(error.value)
    assert patch_writes == [sqlite3.SQLITE_INSERT]
    _unchanged(tmp_path, before)
    _absent(tmp_path, marker)


def test_code_references_and_safe_metadata_are_saved_without_changes(tmp_path, patch_writes):
    pid = _propose(tmp_path, "senha.py")
    diff = ('diff --git a/senha.py b/senha.py\n--- a/senha.py\n+++ b/senha.py\n@@ -1 +1 @@\n'
            '-senha = os.getenv("PIN")\n+senha = os.getenv("PASSWORD")\n')
    outcomes = {"diff": diff, "resposta": {"justificativa": "Como trocar minha senha atual?"},
                "testes": {"comando": ["python", "-m", "pytest", "tests/test_token.py"], "codigo": 0},
                "uso": {"input_tokens": 100, "output_tokens": 10}}
    receipt = {"provider": "sintetico", "provider_calls": 1}
    approved = patches.transition_patch(tmp_path, pid, "VALIDADO", outcomes=outcomes,
                                       provider_receipt=receipt, reason="Senha: <redacted>")
    assert set(patch_writes) == {sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE}
    assert approved["desfechos"] == outcomes
    assert approved["recibo_provedor"] == receipt
    assert approved["motivo"] == "Senha: <redacted>"
    _unchanged(tmp_path, approved)


@pytest.mark.parametrize("field, replacement", [
    ("diff", _diff("src/other.py")), ("pedido", patch_kind.SAME),
    ("testes_solicitados", ["tests/other.py"]), ("arquivos_novos", []),
    ("files", ["other.py"]), ("diff_sha256", "c" * 64),
])
def test_a_receipt_cannot_be_reused_for_other_inputs(tmp_path, field, replacement):
    current = _verified(tmp_path, _validated(tmp_path, added=[TEST]), 1)
    fields = {field: replacement} if field in {"files", "diff_sha256"} else {
        "outcomes": {**current["desfechos"], field: replacement},
    }
    with pytest.raises(ValueError) as error:
        patches.transition_patch(tmp_path, current["id"], "APLICADO", **fields)
    assert str(error.value) == INCOMPATIBLE
    _unchanged(tmp_path, current)


@pytest.mark.parametrize("diff", [None, [], "diff --git a/a.py b/renamed.py\n"])
def test_malformed_diff_metadata_never_authorizes_a_tests_only_receipt(tmp_path, diff):
    pid = _propose(tmp_path, SOURCE, TEST)
    outcomes = {"diff": diff, "testes_solicitados": [], "arquivos_novos": [TEST], "pedido": patch_kind.TESTS}
    current = patches.transition_patch(tmp_path, pid, "VALIDADO", outcomes=outcomes)
    with pytest.raises(ValueError) as error:
        _save(tmp_path, current, None)
    assert str(error.value) == "Falha de integridade: metadados de testes inválidos."
    _unchanged(tmp_path, current)


@pytest.mark.parametrize("files", [(SOURCE, TEST), (TEST,)])
def test_without_diff_headers_the_stored_paths_distinguish_source_and_tests(tmp_path, files):
    pid = _propose(tmp_path, *files)
    outcomes = {"testes_solicitados": [], "arquivos_novos": [TEST], "pedido": patch_kind.TESTS}
    current = patches.transition_patch(tmp_path, pid, "VALIDADO", outcomes=outcomes)
    with pytest.raises(ValueError) as error:
        _save(tmp_path, current, None if SOURCE in files else 1)
    assert str(error.value) == INCOMPATIBLE
    _unchanged(tmp_path, current)
    _verified(tmp_path, current, 1 if SOURCE in files else None)


@pytest.mark.parametrize("case", ["unstructured-diff", "numeric-password", "nested-argument-list"])
def test_a_credential_cannot_move_into_alternate_metadata_shapes(tmp_path, case):
    marker = "8376" + "1426"
    outcomes = {
        "unstructured-diff": {"diff": "Código de login: " + marker},
        "numeric-password": {"argv": ["tool", "--password", int(marker)]},
        "nested-argument-list": {"attempts": [["tool", "--password", marker]]},
    }[case]
    pid = _propose(tmp_path, SOURCE)
    current = patches.patch_record(tmp_path, pid)
    expected = patch_prompt.SensitivePatch if case == "unstructured-diff" else prompt_privacy.SensitivePrompt
    with pytest.raises(expected) as error:
        patches.transition_patch(tmp_path, pid, "REJEITADO", outcomes=outcomes)
    assert marker not in repr(error.value)
    _unchanged(tmp_path, current)
    _absent(tmp_path, marker)


@pytest.mark.parametrize("operation", ["test", "apply", "replace-and-apply"])
def test_an_old_sensitive_diff_stays_readable_but_cannot_be_reused(tmp_path, operation):
    marker = uuid4().hex
    diff = _diff(SOURCE).replace("+new", '+password = "' + marker + '"')
    pid = patches.record_patch(tmp_path, commit_base=COMMIT, request_sha256=REQUEST, files=[SOURCE],
                               diff_sha256=sha256(diff.encode()).hexdigest())
    row = patches.transition_patch(tmp_path, pid, "VALIDADO")
    # Simulate a prior installation without asking a public writer to accept a secret.
    legacy = {"diff": diff, "testes_solicitados": [SELECTOR], "arquivos_novos": []}
    store = patches._store(tmp_path)
    with store.connect() as conn, store.transaction(conn):
        patches._save_patch(conn, {**row, "desfechos": legacy}, new=False)
    before = patches.patch_record(tmp_path, pid)
    assert before["desfechos"] == legacy and marker in before["desfechos"]["diff"]
    assert patches.verify_patch(before)["status"] == "verified"
    with pytest.raises(patch_prompt.SensitivePatch) as error:
        if operation == "test":
            _save(tmp_path, before, None)
        else:
            fields = {"outcomes": {"diff": _diff(SOURCE)}} if operation == "replace-and-apply" else {}
            patches.transition_patch(tmp_path, pid, "APLICADO", **fields)
    assert marker not in repr(error.value)
    _unchanged(tmp_path, before)
    discarded = patches.transition_patch(tmp_path, pid, "DESCARTADO")
    assert discarded["estado"] == "DESCARTADO"
    assert discarded["desfechos"] == legacy
    _unchanged(tmp_path, discarded)


def test_a_callback_error_with_a_sensitive_name_keeps_its_original_identity(tmp_path):
    marker = uuid4().hex
    error_type = type("Senha atual: " + marker, (RuntimeError,), {})
    cause = error_type("private diagnostic " + marker)
    with pytest.raises(error_type) as error:
        with patches.patch_attempt(tmp_path, commit_base=COMMIT, request_sha256=REQUEST) as pid:
            raise cause
    assert error.value is cause
    rejected = patches.patch_record(tmp_path, pid)
    assert rejected["estado"] == "REJEITADO"
    assert rejected["motivo"] == "erro: Exception"
    _absent(tmp_path, marker)
