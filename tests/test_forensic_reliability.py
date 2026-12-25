"""Bounds for source parsing, conservative navigation and session cache lifetime."""
import io
import json
from pathlib import Path

import pytest

from anaconda_harness import forensics, retrieval, snapshot
from anaconda_harness.commands import HELP_EXAMPLES
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.reader import LookupCache
from anaconda_harness.review import ProviderError
from anaconda_harness.terminal_views import completion_commands


def test_analysis_alias_is_discoverable():
    assert "/forense --linguagem=Rust" in dict(HELP_EXAMPLES)
    choices = completion_commands()
    assert "/forense" in choices
    assert "--linguagem" in choices["/forense"]


def test_isolated_outline_has_resource_limits(tmp_path, monkeypatch):
    monkeypatch.setattr(forensics, "_parser_path", lambda *_: str(tmp_path))
    calls = []

    def capture(argv, cwd, data, read, *, env, resource_limits, **_kwargs):
        calls.append((argv, cwd, env, resource_limits))
        return read(io.BytesIO(b'[[["function", "soma", 1, 1]]]'))

    monkeypatch.setattr(forensics, "capture", lambda argv, cwd, data, read, _deadline, **kw:
                        capture(argv, cwd, data, read, **kw))
    assert forensics.outlines({"sample.rs": "fn soma() {}\n"}, tmp_path)["sample.rs"]["spans"]
    (argv, cwd, env, limits), = calls
    assert "-I" in argv and "-S" in argv and "-B" in argv
    assert "sample.rs" not in argv
    assert set(map(str.upper, env)) <= {"WINDIR", "SYSTEMROOT"}
    assert 0 < limits.memory_bytes <= 512 * 1024 * 1024 and 0 < limits.max_processes <= 2
    assert not Path(cwd).exists()


def _failing_parser(monkeypatch, tmp_path, hostile):
    monkeypatch.setattr(forensics, "_parser_path", lambda *_: str(tmp_path))
    batches = []

    def capture(_argv, _cwd, data, read, _deadline, **_kwargs):
        sources = [source for _, source in json.loads(data)]
        batches.append(len(sources))
        if any(hostile in source for source in sources):
            raise ProviderError("timeout", "O analisador excedeu o prazo.")
        return read(io.BytesIO(json.dumps([[["function", "soma", 1, 1]] for _ in sources]).encode()))

    monkeypatch.setattr(forensics, "capture", capture)
    return batches


def test_a_hostile_file_does_not_discard_the_rest_of_its_batch(tmp_path, monkeypatch):
    batches = _failing_parser(monkeypatch, tmp_path, "HOSTIL")
    files = {"a.rs": "fn soma() {}\n", "hostil.rs": "fn soma() {} // HOSTIL" + "x" * 99, "z.rs": "fn soma() {}\n"}
    result = forensics.outlines(files, tmp_path)
    assert {path: info["mode"] for path, info in result.items()} == {
        "a.rs": "tree_sitter", "hostil.rs": "text", "z.rs": "tree_sitter"}
    assert result["hostil.rs"]["reason"] == "parse_error"
    assert batches == [3, 1, 1, 1]


def test_batch_recovery_stops_at_its_own_deadline(tmp_path, monkeypatch):
    batches = _failing_parser(monkeypatch, tmp_path, "HOSTIL")
    monkeypatch.setattr(forensics, "_RETRY_SECONDS", 0)
    files = {f"a{i}.rs": "fn soma() {} // HOSTIL\n" for i in range(5)}
    assert {info["mode"] for info in forensics.outlines(files, tmp_path).values()} == {"text"}
    assert batches == [5]


def test_many_python_files_cannot_hide_the_only_rust_declaration(tmp_path):
    pytest.importorskip("tree_sitter_rust")
    repo = tmp_path / "repo"
    files = {f"src/a{i}.py": "pass\n" for i in range(snapshot.MAX_FILES + 2)}
    files["src/z.rs"] = "fn soma() {}\n"
    fixture_repository(repo, files, "Language mix")
    report = retrieval.search_index(snapshot.inventory(repo, "src"), "defs:soma")
    assert [item["path"] for item in report["results"]] == ["src/z.rs"]
    assert "file_limit" not in report["coverage"]["skipped"] and report["coverage"]["unread_files"] == 0


def test_reuse_only_matching_cleared_syntax_and_drop_on_privacy_change(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    fixture_repository(repo, {"src/lib.rs": "fn soma() {}\nfn dobro() {}\n"}, "Session")
    index = snapshot.inventory(repo, "src")
    cache = LookupCache()
    calls = []

    def outline(files, root):
        calls.extend(files)
        return {p: {"mode": "tree_sitter", "spans": [
            {"name": name, "kind": "function", "line": i, "end_line": i}
            for i, name in enumerate(("soma", "dobro"), 1)]} for p in files}

    monkeypatch.setattr(forensics, "outlines", outline)
    assert retrieval.search_index(index, "defs:soma", cache=cache)["results"]
    assert retrieval.search_index(index, "defs:dobro", cache=cache)["results"]
    assert calls == ["src/lib.rs"]
    with monkeypatch.context() as context:
        context.setattr(retrieval, "privacy_flags", lambda _: [True])
        assert not retrieval.search_index(index, "defs:soma", cache=cache)["results"]
    assert retrieval.search_index(index, "defs:soma", cache=cache)["results"]
    assert calls == ["src/lib.rs"] * 2
    cache.clear()
    assert retrieval.search_index(index, "defs:dobro", cache=cache)["results"]
    assert calls == ["src/lib.rs"] * 3


def test_a_missing_grammar_is_not_cached_as_a_permanent_failure(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    fixture_repository(repo, {"src/lib.lua": "function soma() end\n"}, "Transient")
    index = snapshot.inventory(repo, "src")
    cache = LookupCache()
    responses = iter([{"mode": "text", "reason": "parser_unavailable", "spans": []},
                      {"mode": "tree_sitter", "spans": [{"name": "soma", "kind": "function", "line": 1, "end_line": 1}]}])
    monkeypatch.setattr(forensics, "outlines", lambda *_: {"src/lib.lua": next(responses)})
    assert not retrieval.search_index(index, "defs:soma", cache=cache)["results"]
    assert retrieval.search_index(index, "defs:soma", cache=cache)["results"]
