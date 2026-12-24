"""A reproducible local source-reading benchmark for every supported path pattern."""
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

import pytest

from anaconda_harness import cli, forensics
from anaconda_harness._syntax.outline import _GRAMMARS
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.integrity import verify_seal
from anaconda_harness.languages import LANGUAGES, SOURCE_EXTENSIONS, _FILENAME_LANGUAGES


CORPUS = Path(__file__).resolve().parents[1] / "benchmarks" / "fontes.jsonl"


def _samples():
    rows = [json.loads(line) for line in CORPUS.read_text(encoding="utf-8").splitlines()]
    for row in rows:
        for pattern in row["patterns"]:
            yield pattern, row


def test_each_registered_name_or_extension_has_one_explicit_fixture():
    expected = SOURCE_EXTENSIONS | set(_FILENAME_LANGUAGES)
    assert Counter(pattern.casefold() for pattern, _ in _samples()) == Counter(expected)
    for _, case in _samples():
        if case["symbol"] is not None:
            assert case["symbol"] in case["source"].splitlines()[case["line"] - 1]


@pytest.mark.parametrize("native", [False, True], ids=["base", "forensics"])
def test_authorized_sources_end_to_end(tmp_path, monkeypatch, native):
    if native:
        for module, _ in set(_GRAMMARS.values()):
            pytest.importorskip(module)
    else:
        monkeypatch.setattr(forensics, "_parser_path", lambda *_: None)
        monkeypatch.setattr(forensics, "find_methods", lambda *_a, **_k: None)
    repo, ledger = tmp_path / "repo", tmp_path / "ledger"
    cases = {}
    for number, (pattern, row) in enumerate(_samples()):
        name = "Example" + pattern if pattern.startswith(".") else pattern
        cases[f"group{number // 25:02}/{name}"] = row
    files = {key: item["source"] for key, item in cases.items()}
    commit = fixture_repository(repo, files, "Static language coverage")

    def run(scope, *action):
        output = []
        code = cli.main(["--repo", str(repo), "--ledger-dir", str(ledger), "--scope", scope,
                         "--authorized", *action], on_json=output.append)
        assert code == 0 and output[0]["commit"] == commit
        return output[0]

    index = run(".", "--index")
    assert index["eligible_count"] == len(cases)
    assert set(index["languages"]) == LANGUAGES
    examined = set()
    first = run(".", "--index", "--lote=1")["source_batch"]
    assert first["eligible_files"] == len(cases) and first["count"] > 1
    for number in range(1, first["count"] + 1):
        report = run(".", "--forense", f"--lote={number}")
        assert report["coverage"]["source_batch"]["number"] == number
        assert verify_seal(report)["status"] == "verified"
        assert not report["coverage"]["submitted"] and report["resource_usage"]["provider_calls"] == 0
        for record in report["forensics"]["files"]:
            key = record["path"]
            example = cases[key]
            assert key not in examined
            examined.add(key)
            assert record["sha256"] == sha256(example["source"].encode()).hexdigest(), key
            structured = native or key.endswith((".py", ".pyi", ".pyw"))
            if structured and example["symbol"]:
                assert any(span.get("name") == example["symbol"] and span["line"] <= example["line"] <= span["end_line"]
                           for span in record["spans"]), key
            else:
                assert record["mode"] == "text" and not record["spans"], key
    assert examined == set(cases)
