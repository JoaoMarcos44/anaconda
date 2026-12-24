"""Seeded mutations: damaged streams, records and commands end in a handled error, never in a traceback."""
import contextlib
import copy
import io
import json
import random
import sqlite3

import pytest
from review_ledger.models import LedgerError

from anaconda_harness import claude_code, codex, console_ui, investigations, ledger, policy, terminal
from anaconda_harness.commands import COMMANDS, ENGLISH_HELP
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.provenance import Reply, begin
from anaconda_harness.review import ProviderError

HANDLED = (LedgerError, ValueError, OSError, RuntimeError)  # What the console loop turns into a message.
MODEL = "claude-sonnet-4-6"
SESSION = "11111111-1111-4111-8111-111111111111"
CLAUDE = [
    {"type": "system", "subtype": "init", "model": MODEL, "tools": [], "session_id": SESSION, "permissionMode": "default"},
    {"type": "assistant", "session_id": SESSION, "message": {
        "model": MODEL, "content": [{"type": "text", "text": "oi"}], "usage": {"input_tokens": 3}}},
    {"type": "result", "subtype": "success", "is_error": False, "stop_reason": "end_turn", "num_turns": 1,
     "result": "oi", "usage": {"input_tokens": 3}, "modelUsage": {MODEL: {}}, "session_id": SESSION},
]
CODEX = [
    {"type": "thread.started", "thread_id": SESSION}, {"type": "turn.started"},
    {"type": "item.completed", "item": {"type": "agent_message", "text": "oi"}},
    {"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 2}},
]
VALUES = (None, True, 0, -1, 1.5, "", "x", [], [[]], {}, {"a": []}, "refusal", "\ud800", 10 ** 400, 429)


def _paths(value, path=()):
    if path:
        yield path
    items = value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ()
    for key, child in items:
        yield from _paths(child, (*path, key))


def _mutated(events, rng):
    events = copy.deepcopy(events)
    for _ in range(rng.choice((1, 1, 2, 3))):
        choice = rng.random()
        if choice < 0.1 and events:
            events.pop(rng.randrange(len(events)))
        elif choice < 0.2 and events:
            events.insert(rng.randrange(len(events) + 1), copy.deepcopy(rng.choice(events)))
        elif paths := list(_paths(events)):
            *parents, last = rng.choice(paths)
            target = events
            for key in parents:
                target = target[key]
            target[last] = copy.deepcopy(rng.choice(VALUES))
    return b"".join(json.dumps(event).encode() + b"\n" for event in events)


@pytest.mark.parametrize("events, read", [
    (CLAUDE, lambda stream, reply: claude_code._read_events(stream, MODEL, reply)), (CODEX, codex._read_events),
], ids=["claude-code", "codex"])
def test_mutated_provider_events_are_accepted_or_refused(events, read):
    rng = random.Random(20261224)
    accepted = refused = 0
    read(io.BytesIO(b"".join(json.dumps(event).encode() + b"\n" for event in events)), Reply(execution=begin("x", MODEL, {})))
    for _ in range(4000):
        data = _mutated(events, rng)
        try:
            read(io.BytesIO(data), Reply(execution=begin("x", MODEL, {})))
            accepted += 1
        except ProviderError:
            refused += 1
        except Exception as error:
            pytest.fail(f"{type(error).__name__}: {error} em {data[:300]!r}")
    assert accepted > 300 and refused > 1000  # Both outcomes occur, so the mutations reach the later checks.


@pytest.fixture
def session(tmp_path, monkeypatch):
    def offline(*_args, **_kwargs):
        raise ProviderError("network_error", "sem rede no teste")

    repo = tmp_path / "repo"
    fixture_repository(repo, {"src/a.py": "def soma(a):\n    try:\n        return int(a)\n    except:\n        pass\n", "src/b.rs": "fn b() {}\n"}, "base")
    monkeypatch.chdir(repo)
    for client in (codex, claude_code):
        monkeypatch.setattr(client, "complete", offline)
    monkeypatch.setattr(terminal, "client_present", lambda _provider: True)
    monkeypatch.setattr(claude_code, "authentication_status", offline)
    monkeypatch.setattr(codex, "executable", offline)
    monkeypatch.setattr(console_ui, "ask", lambda *_: "")
    state = terminal.Session(data_dir=tmp_path / "perfil", repo=repo)
    state.select_repository(repo, None)
    return state


def _run(state, line):
    try:
        state.execute(line)
    except RecursionError as error:
        pytest.fail(f"{line!r}: {error}")
    except (*HANDLED, EOFError, KeyboardInterrupt):
        pass
    except Exception as error:
        pytest.fail(f"{line!r}: {type(error).__name__}: {error}")


def test_every_command_survives_hostile_arguments(session, capsys):
    rng = random.Random(7)
    names = sorted({*COMMANDS, *ENGLISH_HELP} - {"/atualizar", "/update", "/sair", "/entrar", "/login"})
    arguments = ("", "src/a.py:2", "src/a.py:99999999999999999999", "../x", "'", '"', "defs:", "calls:@", "\x00", "\x1b[31m",
                 "\u202e", "\ud800", "--lote=x", "--linguagem=Nope", "{0} %s", "audit_" + "0" * 32, "deadbeef", "é" * 400)
    for name in names:
        for argument in rng.sample(arguments, 5):
            _run(session, f"{name} {argument}".strip())
    assert "\x1b[31m" not in capsys.readouterr().out


DEEP = "[" * 200_000  # json.loads raises RecursionError, a RuntimeError with no useful message.
ALTERED = ("null", "[]", "[1]", "{", "{}", 0, 1.5, b"\xff\x00", '{"a": {"b": [null]}}', "\x1b[31m")


def test_read_commands_survive_altered_records(session, tmp_path):
    """Change each column of each local table in turn. The commands have to refuse or ignore the altered value."""
    profile, repo = tmp_path / "perfil", session.repo
    session.execute("/analisar .")
    audit_id = session.audit_id
    finding_id = ledger.load(profile, audit_id)["findings"][0]["finding_id"]
    with ledger.conversation_receipt(profile, provider="codex", model="gpt-x", commit="a" * 40, selection_id="b" * 64):
        pass
    case_id = investigations.create(profile, repo, ".", authorized=True, hypothesis="Erro ignorado", contract="Erros são tratados")["id"]
    patch_id = ledger.record_patch(profile, commit_base="a" * 40, request_sha256="b" * 64, files=["src/a.py"])
    policy.set_policy(profile, repo, ["."], [], True)
    for line in (f"/decidir {finding_id} em-revisao teste", f"/classificar {finding_id} CWE-95", "/checkpoint"):
        session.execute(line)
    lines = ("/historico", "/achados", "/politica", "/tentativas", "/casos", "/retomar", f"/caso {case_id}",
             f"/relatorio {audit_id}", f"/status {finding_id}", f"/evidencias {audit_id}", f"/patches {patch_id}")
    for line in lines:
        session.execute(line)  # Every command works before the alteration.

    database = profile / "review-ledger.sqlite3"
    original, rng = database.read_bytes(), random.Random(11)
    with contextlib.closing(sqlite3.connect(database)) as connection:
        tables = [name for (name,) in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'anaconda%'")]
        columns = [(table, row[1]) for table in tables for row in connection.execute(f"PRAGMA table_info({table})")]
    assert {"anaconda_audits", "anaconda_investigations", "anaconda_patches", "anaconda_finding_events",
            "anaconda_provider_receipts", "anaconda_scope_policy", "anaconda_session_state"} <= set(tables)
    for table, column in columns:
        for value in (DEEP, *rng.sample(ALTERED, 4 if column.endswith("_json") else 1)):
            database.write_bytes(original)
            with contextlib.closing(sqlite3.connect(database)) as connection, contextlib.suppress(sqlite3.Error):
                connection.execute("PRAGMA ignore_check_constraints=ON")
                connection.execute(f"UPDATE {table} SET {column}=?", (value,))
                connection.commit()
            for line in lines:
                _run(session, line)


@pytest.mark.parametrize("seed", range(6))
def test_read_commands_survive_a_damaged_file(session, tmp_path, seed):
    session.execute("/analisar .")
    database = tmp_path / "perfil" / "review-ledger.sqlite3"
    raw, rng = bytearray(database.read_bytes()), random.Random(seed)
    for _ in range(200):
        raw[rng.randrange(len(raw))] = rng.randrange(256)
    database.write_bytes(raw[:rng.randrange(1000, len(raw))])
    for line in ("/historico", "/achados", "/relatorio", "/politica", "/patches", "/retomar", "/analisar src"):
        _run(session, line)
