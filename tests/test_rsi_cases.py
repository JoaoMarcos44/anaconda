"""The local A/B precheck reports counts and fixed diagnostics only."""
import importlib
import json
import os
from pathlib import Path
import subprocess
import tracemalloc

import pytest


def api():
    return importlib.import_module("anaconda_harness.rsi_cases")


def write_rows(path, rows, ending=b"\n"):
    path.write_bytes(ending.join(json.dumps(row, ensure_ascii=False).encode() for row in rows) + ending)


@pytest.fixture
def draft(tmp_path):
    root = tmp_path / "draft"
    root.mkdir()
    cases = [
        {"id": "private-one", "language": "python", "files": ["src/a.py", "src/b.py"],
         "query": "private query", "target": {"file": "src/a.py", "symbol": "private_symbol"},
         "other_meter": {"extra": True}},
        {"id": "private-two", "language": "go", "files": ["main.go"], "query": "",
         "target": {"file": "main.go", "symbol": ""}},
    ]
    oracles = [
        {"id": "private-one", "essenciais": {"src/a.py": [1, "2", 2], "src/b.py": ["1"]},
         "relevantes": {"src/a.py": [2, "3"], "src/b.py": [1]}, "extra": "private"},
        {"id": "private-two", "essenciais": {"main.go": [2]}},
    ]
    sources = {
        "private-one/src/a.py": b"one\r\ntwo\rthree\nfour",
        "private-one/src/b.py": b"only line",
        "private-two/main.go": b"\nlast\n",
    }
    for relative, content in sources.items():
        path = root / "casos" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    write_rows(root / "casos.jsonl", cases)
    write_rows(root / "gabarito.jsonl", oracles)
    return root, cases, oracles


def assert_error(root, code, source, line):
    module = api()
    with pytest.raises(module.CaseError) as caught:
        module.check_cases(root)
    error = caught.value
    assert isinstance(error, ValueError)
    assert (error.code, error.source, error.line) == (code, source, line)
    assert str(error) == code and error.args == (code,)
    assert "private" not in repr(error)


@pytest.mark.parametrize("ending", [b"\n", b"\r\n", b"\r"])
def test_counts_match_frozen_evaluator_and_never_write(draft, ending):
    root, cases, oracles = draft
    write_rows(root / "casos.jsonl", cases, ending)
    write_rows(root / "gabarito.jsonl", oracles, ending)
    before = {p.relative_to(root): (p.stat().st_size, p.stat().st_mtime_ns)
              for p in root.rglob("*") if p.is_file()}
    from tests.test_ab_context import ab
    loaded = ab.load_cases(root)
    expected = {
        "cases": len(loaded), "files": sum(len(case.files) for case in loaded),
        "languages": len({case.language for case in loaded}),
        "essential_lines": sum(len(case.essential) for case in loaded),
        "relevant_lines": sum(len(case.essential | case.relevant) for case in loaded),
    }
    assert expected == {"cases": 2, "files": 3, "languages": 2, "essential_lines": 4, "relevant_lines": 5}
    report = api().check_cases(root)
    assert report == expected and "private" not in str(report)
    assert {p.relative_to(root): (p.stat().st_size, p.stat().st_mtime_ns)
            for p in root.rglob("*") if p.is_file()} == before


def test_blank_physical_lines_in_both_documents_are_ignored(draft):
    root, cases, oracles = draft
    for name, rows in (("casos.jsonl", cases), ("gabarito.jsonl", oracles)):
        first, second = (json.dumps(row).encode() for row in rows)
        (root / name).write_bytes(b"\n" + first + b"\r\n \r" + second + b"\r")
    assert api().check_cases(root) == {
        "cases": 2, "files": 3, "languages": 2, "essential_lines": 4, "relevant_lines": 5,
    }


@pytest.mark.parametrize("document", ["casos.jsonl", "gabarito.jsonl"])
def test_missing_and_non_utf8_documents_are_fixed_errors(draft, document):
    root, _, _ = draft
    metadata = root / document
    metadata.unlink()
    assert_error(root, "document_unreadable", document, None)
    metadata.write_bytes(b"\xff")
    assert_error(root, "document_unreadable", document, None)


@pytest.mark.parametrize("document", ["casos.jsonl", "gabarito.jsonl"])
def test_bad_json_reports_physical_line_after_blank_lines(draft, document):
    root, _, _ = draft
    (root / document).write_bytes(b"\n \r\n{bad json}\r")
    assert_error(root, "invalid_record", document, 3)


@pytest.mark.parametrize("document", ["casos.jsonl", "gabarito.jsonl"])
def test_duplicate_json_keys_are_invalid(draft, document):
    root, _, _ = draft
    (root / document).write_bytes(b'{"id":"private","id":"other"}\n')
    assert_error(root, "invalid_record", document, 1)


@pytest.mark.parametrize("document", ["casos.jsonl", "gabarito.jsonl"])
def test_repeated_ids_report_second_record(draft, document):
    root, cases, oracles = draft
    row = cases[0] if document == "casos.jsonl" else oracles[0]
    write_rows(root / document, [row, row])
    assert_error(root, "duplicate_id", document, 2)


def test_empty_cases_are_rejected(draft):
    root, _, _ = draft
    (root / "casos.jsonl").write_bytes(b" \r\n\n")
    assert_error(root, "empty_cases", "casos.jsonl", None)


def test_missing_and_orphan_oracles_report_their_document_and_line(draft):
    root, _, oracles = draft
    write_rows(root / "gabarito.jsonl", oracles[:1])
    assert_error(root, "missing_oracle", "casos.jsonl", 2)
    write_rows(root / "gabarito.jsonl", [*oracles, {"id": "other", "essenciais": {"x": [1]}}])
    assert_error(root, "orphan_oracle", "gabarito.jsonl", 3)


@pytest.mark.parametrize("change", [
    {"files": None}, {"files": []}, {"language": None}, {"query": None},
    {"target": {}}, {"target": {"file": "src/a.py", "symbol": None}},
])
def test_incomplete_case_records_are_rejected(draft, change):
    root, cases, _ = draft
    cases[0].update(change)
    write_rows(root / "casos.jsonl", cases)
    assert_error(root, "invalid_record", "casos.jsonl", 1)


@pytest.mark.parametrize("language", ["", "  ", "py\nthon", "py\u200bthon"])
def test_languages_must_be_nonempty_and_printable(draft, language):
    root, cases, _ = draft
    cases[0]["language"] = language
    write_rows(root / "casos.jsonl", cases)
    assert_error(root, "invalid_record", "casos.jsonl", 1)


def test_language_uses_the_metric_privacy_filter(draft, monkeypatch):
    from anaconda_harness import prompt_privacy
    root, cases, _ = draft
    cases[0]["language"] = "private-language"
    write_rows(root / "casos.jsonl", cases)
    monkeypatch.setattr(prompt_privacy, "sensitive", lambda value: value == "private-language")
    assert_error(root, "invalid_record", "casos.jsonl", 1)


@pytest.mark.parametrize("ident", ["../outside", "/outside", "x/y", "x\\y", "CON", "C:outside", ".GiT"])
def test_case_identifier_must_be_a_portable_component(draft, ident):
    root, cases, _ = draft
    cases[0]["id"] = ident
    write_rows(root / "casos.jsonl", cases)
    assert_error(root, "invalid_path", "casos.jsonl", 1)


@pytest.mark.parametrize("name", ["../private", "/private", "C:/private", "a\\b", "a//b", "./a", "NUL.txt",
                                   "nested/.GiT/config"])
def test_source_names_must_be_safe_portable_relative_paths(draft, name):
    root, cases, _ = draft
    cases[0]["files"] = [name]
    cases[0]["target"]["file"] = name
    write_rows(root / "casos.jsonl", cases)
    assert_error(root, "invalid_path", "casos.jsonl", 1)


def test_target_must_be_listed_and_missing_source_is_not_disclosed(draft):
    root, cases, _ = draft
    cases[0]["target"]["file"] = "src/unlisted.py"
    write_rows(root / "casos.jsonl", cases)
    assert_error(root, "unlisted_target", "casos.jsonl", 1)
    cases[0]["target"]["file"] = "src/a.py"
    write_rows(root / "casos.jsonl", cases)
    (root / "casos" / "private-one" / "src" / "a.py").unlink()
    assert_error(root, "file_unreadable", "casos.jsonl", 1)


def test_unreadable_source_and_external_hard_link_are_refused(draft, tmp_path):
    root, _, _ = draft
    source = root / "casos" / "private-one" / "src" / "a.py"
    source.write_bytes(b"\xff")
    assert_error(root, "file_unreadable", "casos.jsonl", 1)
    source.unlink()
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"outside\n")
    source.hardlink_to(outside)
    assert_error(root, "file_unreadable", "casos.jsonl", 1)
    assert outside.read_bytes() == b"outside\n"


def test_external_hard_link_to_metadata_is_not_read(draft, tmp_path):
    root, _, _ = draft
    metadata = root / "casos.jsonl"
    outside = tmp_path / "outside.jsonl"
    outside.write_bytes(metadata.read_bytes())
    metadata.unlink()
    metadata.hardlink_to(outside)
    assert_error(root, "document_unreadable", "casos.jsonl", None)


@pytest.mark.parametrize("value", [None, {}, {"src/a.py": []}])
def test_missing_or_empty_essentials_are_rejected(draft, value):
    root, _, oracles = draft
    oracles[0]["essenciais"] = value
    write_rows(root / "gabarito.jsonl", oracles)
    assert_error(root, "empty_essentials", "gabarito.jsonl", 1)


def test_oracle_must_only_reference_listed_sources(draft):
    root, _, oracles = draft
    oracles[0]["essenciais"] = {"src/unlisted.py": [1]}
    write_rows(root / "gabarito.jsonl", oracles)
    assert_error(root, "unlisted_source", "gabarito.jsonl", 1)


@pytest.mark.parametrize("number", [0, -1, 5, "0", "-1", "5", 1.0, True, " 1", "1.0", None])
@pytest.mark.parametrize("field", ["essenciais", "relevantes"])
def test_coordinates_must_be_valid_physical_lines(draft, number, field):
    root, _, oracles = draft
    oracles[0][field] = {"src/a.py": [number]}
    write_rows(root / "gabarito.jsonl", oracles)
    assert_error(root, "invalid_line", "gabarito.jsonl", 1)


def test_invalid_root_is_reported_without_its_name(tmp_path):
    assert_error(tmp_path / "private-missing", "invalid_root", None, None)


@pytest.mark.skipif(os.name != "nt", reason="Windows junctions")
def test_root_junction_is_rejected(draft, tmp_path):
    root, _, _ = draft
    junction = tmp_path / "link"
    subprocess.run(["cmd", "/c", "mklink", "/J", str(junction), str(root)],
                   capture_output=True, check=True, timeout=10)
    assert_error(junction, "invalid_root", None, None)


@pytest.mark.skipif(os.name != "nt", reason="Windows junctions")
def test_junction_cannot_redirect_a_source_outside_the_case(draft, tmp_path):
    root, cases, oracles = draft
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "file.txt").write_text("external\n", encoding="utf-8")
    junction = root / "casos" / "private-one" / "linked"
    subprocess.run(["cmd", "/c", "mklink", "/J", str(junction), str(outside)],
                   capture_output=True, check=True, timeout=10)
    cases[0]["files"] = ["linked/file.txt"]
    cases[0]["target"]["file"] = "linked/file.txt"
    oracles[0]["essenciais"] = {"linked/file.txt": [1]}
    oracles[0]["relevantes"] = {}
    write_rows(root / "casos.jsonl", cases)
    write_rows(root / "gabarito.jsonl", oracles)
    assert_error(root, "file_unreadable", "casos.jsonl", 1)


def test_source_contents_are_not_loaded_whole(draft):
    root, _, _ = draft
    source = root / "casos" / "private-one" / "src" / "a.py"
    with source.open("wb") as stream:
        for _ in range(8192):
            stream.write(b"x" * 1023 + b"\n")
    module = api()
    tracemalloc.start()
    try:
        assert module.check_cases(root)["cases"] == 2
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 4 * 1024 * 1024
