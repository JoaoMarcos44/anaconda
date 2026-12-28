"""Validate offline A/B oracle inputs without exposing their contents."""
import json

import pytest

from tests.test_ab_context import ab


PRIVATE = "SENTINELA-PRIVADA-5820"
PYTHON_ID = f"case-{PRIVATE}"
PYTHON_FILE = f"src/{PRIVATE}.py"
OTHER_FILE = "src/other.py"
EMPTY_FILE = "src/empty.py"
JAVA_ID = "case-java"
JAVA_FILE = "src/Example.java"
UNLISTED_FILE = "src/unlisted.py"
PYTHON_SOURCE = "first\r\n\rthird\u2028still-third\nlast"


def write_rows(root, name, rows):
    (root / name).write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8"
    )


@pytest.fixture
def dataset(tmp_path):
    root = tmp_path / "dataset"
    cases = [
        {"id": PYTHON_ID, "language": "python", "files": [PYTHON_FILE, OTHER_FILE, EMPTY_FILE],
         "query": PRIVATE, "target": {"file": PYTHON_FILE, "symbol": "first"}},
        {"id": JAVA_ID, "language": "java", "files": [JAVA_FILE], "query": "",
         "target": {"file": JAVA_FILE, "symbol": "Example"}},
    ]
    oracles = [
        {"id": PYTHON_ID, "essenciais": {PYTHON_FILE: [1, "02", 2], OTHER_FILE: [1]},
         "relevantes": {PYTHON_FILE: [2, "4", 4], OTHER_FILE: [1]}},
        {"id": JAVA_ID, "essenciais": {JAVA_FILE: [2, "3"]}},
    ]
    sources = {
        (PYTHON_ID, PYTHON_FILE): PYTHON_SOURCE.encode("utf-8"),
        (PYTHON_ID, OTHER_FILE): b"one",
        (PYTHON_ID, EMPTY_FILE): b"",
        (JAVA_ID, JAVA_FILE): b"first\r\n\r\nlast\n",
    }
    for (ident, name), content in sources.items():
        destination = root / "casos" / ident / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(content)
    write_rows(root, "casos.jsonl", cases)
    write_rows(root, "gabarito.jsonl", oracles)
    return root, cases, oracles


def assert_rejected_privately(root):
    with pytest.raises(ValueError) as caught:
        ab.load_cases(root)
    assert PRIVATE not in str(caught.value)
    assert PRIVATE not in repr(caught.value)
    assert PRIVATE not in repr(caught.value.args)


def test_valid_cases_keep_decimal_strings_repeated_references_and_physical_lines(dataset):
    root, _, _ = dataset
    loaded = ab.load_cases(root)
    cases = {case.id: case for case in loaded}

    assert len(loaded) == 2 and set(cases) == {PYTHON_ID, JAVA_ID}
    python, java = cases[PYTHON_ID], cases[JAVA_ID]
    assert (python.language, java.language) == ("python", "java")
    assert python.files[PYTHON_FILE] == PYTHON_SOURCE
    assert python.essential == {(PYTHON_FILE, 1), (PYTHON_FILE, 2), (OTHER_FILE, 1)}
    assert python.relevant == {(PYTHON_FILE, 2), (PYTHON_FILE, 4), (OTHER_FILE, 1)}
    assert java.essential == {(JAVA_FILE, 2), (JAVA_FILE, 3)} and java.relevant == set()
    assert ab.select_all_files(python).lines == {
        (PYTHON_FILE, 1), (PYTHON_FILE, 2), (PYTHON_FILE, 3), (PYTHON_FILE, 4), (OTHER_FILE, 1)
    }
    assert ab.select_all_files(java).lines == {(JAVA_FILE, 1), (JAVA_FILE, 2), (JAVA_FILE, 3)}


@pytest.mark.parametrize("field", ["essenciais", "relevantes"])
@pytest.mark.parametrize("number", [
    True, False, 1.0, 1.5, None, 0, -1, 5,
    "0", "-1", "5", " 1", "1 ", "+1", "1.0", "1e0", "1_0", "1,0", "", PRIVATE,
])
def test_references_reject_nonintegers_and_out_of_range_lines_privately(dataset, field, number):
    root, _, oracles = dataset
    oracles[0][field] = {PYTHON_FILE: [number]}
    write_rows(root, "gabarito.jsonl", oracles)
    assert_rejected_privately(root)


@pytest.mark.parametrize("field", ["essenciais", "relevantes"])
def test_no_line_exists_in_an_empty_file(dataset, field):
    root, _, oracles = dataset
    oracles[0][field] = {EMPTY_FILE: [1]}
    write_rows(root, "gabarito.jsonl", oracles)
    assert_rejected_privately(root)


@pytest.mark.parametrize("field", ["essenciais", "relevantes"])
@pytest.mark.parametrize("value", [None, True, 1, "1", {"line": 1}])
def test_reference_values_must_be_lists(dataset, field, value):
    root, _, oracles = dataset
    oracles[0][field] = {PYTHON_FILE: value}
    write_rows(root, "gabarito.jsonl", oracles)
    assert_rejected_privately(root)


@pytest.mark.parametrize("field", ["essenciais", "relevantes"])
@pytest.mark.parametrize("value", [None, True, 1, PRIVATE, []])
def test_reference_collections_must_be_mappings(dataset, field, value):
    root, _, oracles = dataset
    oracles[0][field] = value
    write_rows(root, "gabarito.jsonl", oracles)
    assert_rejected_privately(root)


@pytest.mark.parametrize("field", ["essenciais", "relevantes"])
@pytest.mark.parametrize("name", [UNLISTED_FILE, JAVA_FILE])
def test_references_cannot_name_files_outside_the_case(dataset, field, name):
    root, _, oracles = dataset
    unlisted = root / "casos" / PYTHON_ID / UNLISTED_FILE
    unlisted.write_bytes(b"present but not listed\n")
    oracles[0][field] = {name: [1]}
    write_rows(root, "gabarito.jsonl", oracles)
    assert_rejected_privately(root)


@pytest.mark.parametrize("value", [None, {}, {PYTHON_FILE: []}, {PYTHON_FILE: [], OTHER_FILE: []}])
def test_essential_references_must_not_be_empty(dataset, value):
    root, _, oracles = dataset
    oracles[0]["essenciais"] = value
    write_rows(root, "gabarito.jsonl", oracles)
    assert_rejected_privately(root)


@pytest.mark.parametrize("missing", ["essenciais", "oracle"])
def test_missing_essential_references_or_oracle_are_rejected(dataset, missing):
    root, _, oracles = dataset
    if missing == "essenciais":
        del oracles[0]["essenciais"]
    else:
        oracles.pop(0)
    write_rows(root, "gabarito.jsonl", oracles)
    assert_rejected_privately(root)


@pytest.mark.parametrize("relevant", [{}, {PYTHON_FILE: []}])
def test_empty_relevant_references_are_allowed(dataset, relevant):
    root, _, oracles = dataset
    oracles[0]["relevantes"] = relevant
    write_rows(root, "gabarito.jsonl", oracles)
    cases = {case.id: case for case in ab.load_cases(root)}
    assert cases[PYTHON_ID].relevant == set()


def test_oracle_for_a_missing_case_is_rejected(dataset):
    root, _, oracles = dataset
    oracles.append({"id": f"orphan-{PRIVATE}", "essenciais": {PYTHON_FILE: [1]}})
    write_rows(root, "gabarito.jsonl", oracles)
    assert_rejected_privately(root)


@pytest.mark.parametrize("document", ["casos.jsonl", "gabarito.jsonl"])
def test_repeated_record_ids_are_rejected(dataset, document):
    root, cases, oracles = dataset
    rows = cases if document == "casos.jsonl" else oracles
    write_rows(root, document, [rows[0], *rows])
    assert_rejected_privately(root)


@pytest.mark.parametrize("document", ["casos.jsonl", "gabarito.jsonl"])
def test_repeated_json_keys_are_rejected(dataset, document):
    root, cases, oracles = dataset
    rows = cases if document == "casos.jsonl" else oracles
    first = json.dumps(rows[0], ensure_ascii=False)
    duplicate = '{"id": ' + json.dumps(f"other-{PRIVATE}") + ", " + first[1:]
    second = json.dumps(rows[1], ensure_ascii=False)
    (root / document).write_text(duplicate + "\n" + second + "\n", encoding="utf-8")
    assert_rejected_privately(root)


@pytest.mark.parametrize("field", ["essenciais", "relevantes"])
def test_repeated_source_keys_in_oracle_are_rejected(dataset, field):
    root, _, oracles = dataset
    key = json.dumps(PYTHON_FILE)
    duplicate = "{" + key + ": [1], " + key + ": [2]}"
    single = json.dumps({PYTHON_FILE: [1]})
    essential = duplicate if field == "essenciais" else single
    relevant = duplicate if field == "relevantes" else single
    first = ('{"id": ' + json.dumps(PYTHON_ID) + ', "essenciais": ' + essential
             + ', "relevantes": ' + relevant + "}")
    second = json.dumps(oracles[1])
    (root / "gabarito.jsonl").write_text(first + "\n" + second + "\n", encoding="utf-8")
    assert_rejected_privately(root)
