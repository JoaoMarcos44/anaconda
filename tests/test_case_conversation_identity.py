"""Case identity changes revalidate Git sources; invalid commands preserve chat state."""
import json
from unittest.mock import Mock

import pytest

from anaconda_harness import conversation, investigations
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.terminal import Session


FIRST = "Primeira pergunta sobre taxas."
SECOND = "Segunda pergunta sobre o contrato."


@pytest.fixture
def case_chat(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    fixture_repository(repo, {"src/app.py": "amount = 1\n", "other/app.py": "outside = 2\n"}, "case identity")
    profile = tmp_path / "profile"
    first = investigations.create(profile, repo, "src", authorized=True, hypothesis="Primeira hipótese", contract="Contrato")
    second = investigations.create(profile, repo, "src", authorized=True, hypothesis="Outra hipótese", contract="Contrato")
    investigations.update(profile, repo, second["id"], {
        "type": "pause", "stop_reason": "Aguardar", "next_action": "Conferir contrato",
    }, request_id="pause")
    submitted = []

    def submit(prompt, settings, *, authorized=False, data_dir=None):
        submitted.append((prompt.text, prompt.messages, prompt.sources, authorized))
        return "Resposta local.", {"cached_input_tokens": 0}, {}

    monkeypatch.setattr(conversation.Prompt, "submit", submit)
    reader = Mock(wraps=conversation.read_inventory)
    monkeypatch.setattr("anaconda_harness.snapshot.read_inventory", reader)
    session = Session(repo=repo, scope="src", data_dir=profile, use_sources=True)
    confirm = Mock(return_value=True)
    monkeypatch.setattr(session, "confirm_sources", confirm)
    return session, first["id"], second["id"], submitted, confirm, reader


def prime(session, case_id):
    if case_id is not None:
        session.execute(f"/caso {case_id}")
    session.ask(FIRST)


@pytest.mark.parametrize("change, reset", [
    ("same", False), ("other", True), ("unlink", True), ("already-off", False),
    ("already-active", False), ("resume-other", True), ("create", True),
])
def test_case_identity_controls_history_context_and_consent(case_chat, tmp_path, change, reset):
    session, first_id, second_id, submitted, confirm, reader = case_chat
    prime(session, None if change == "already-off" else first_id)
    first_before = investigations.get(session.data_dir, first_id)
    second_before = investigations.get(session.data_dir, second_id)
    if change == "same":
        session.execute(f"/caso {first_id}")
    elif change == "other":
        session.execute(f"/caso {second_id}")
    elif change in {"unlink", "already-off"}:
        session.execute("/caso off")
    elif change == "already-active":
        session.execute("/caso-retomar")
    elif change == "resume-other":
        session.execute(f"/caso-retomar {second_id}")
    else:
        creation = tmp_path / "create.json"
        creation.write_text(json.dumps({"hypothesis": "Nova hipótese", "contract": "Contrato"}), encoding="utf-8")
        session.execute_command("/caso-criar", str(creation), authorized=True)
    if reset:
        assert not session.chat.history and session.chat.context is None and not session.chat.approved
        assert session.chat.last_usage is None
    else:
        assert session.chat.history == [(FIRST, "Resposta local.")]
        assert session.chat.context is submitted[0][2] and session.chat.approved
        assert session.chat.last_usage == {"cached_input_tokens": 0}
    session.ask(SECOND)
    assert confirm.call_count == reader.call_count == session.chat.builds == (2 if reset else 1)
    assert session.chat.hits == (0 if reset else 1)
    assert len(submitted[-1][1]) == (1 if reset else 3)
    assert any(row["content"] == FIRST for row in submitted[-1][1]) is not reset
    assert submitted[-1][2].paths == ("src/app.py",)
    assert all(row[3] for row in submitted)
    assert investigations.get(session.data_dir, first_id) == first_before
    second_after = investigations.get(session.data_dir, second_id)
    if change == "resume-other":
        assert second_after["status"] == "active"
        assert len(second_after["revisions"]) == len(second_before["revisions"]) + 1
    else:
        assert second_after == second_before


@pytest.mark.parametrize("failure", ["unknown-case", "unknown-resume", "scope", "denied-create", "capacity"])
def test_failed_case_command_preserves_existing_conversation(case_chat, tmp_path, monkeypatch, failure):
    session, first_id, second_id, submitted, confirm, reader = case_chat
    prime(session, first_id)
    if failure == "scope":
        outside = investigations.create(session.data_dir, session.repo, "other", authorized=True,
                                        hypothesis="Outro escopo", contract="Contrato")
        command, expected = f"/caso {outside['id']}", "escopo"
    elif failure == "denied-create":
        creation = tmp_path / "denied.json"
        creation.write_text(json.dumps({"hypothesis": "Outra hipótese", "contract": "Contrato"}), encoding="utf-8")
        monkeypatch.setattr("builtins.input", lambda _: "não")
        command, expected = f"/caso-criar {creation}", "Cancelado"
    elif failure == "capacity":
        monkeypatch.setattr(investigations, "MAX_REVISIONS",
                            len(investigations.get(session.data_dir, second_id)["revisions"]))
        command, expected = f"/caso-retomar {second_id}", "revision limit"
    else:
        command = ("/caso-retomar" if failure == "unknown-resume" else "/caso") + " investigation_missing"
        expected = "unknown investigation ID"
    context, binding, history, usage = session.chat.context, session.chat.binding, session.chat.history.copy(), session.chat.last_usage
    before = {iid: investigations.get(session.data_dir, iid) for iid in (first_id, second_id)}
    with pytest.raises(ValueError, match=expected):
        session.execute(command)
    assert session.investigation_id == first_id
    assert session.chat.context is context and session.chat.binding == binding and session.chat.approved
    assert session.chat.history == history and session.chat.last_usage is usage
    for iid in before:
        assert investigations.get(session.data_dir, iid) == before[iid]
    session.ask(SECOND)
    assert confirm.call_count == reader.call_count == session.chat.builds == 1
    assert any(row["content"] == FIRST for row in submitted[-1][1])
