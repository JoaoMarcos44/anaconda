"""A plain `/buscar palavra` counts and ranks the matches of the whole scope."""
import random
import re

import pytest

from anaconda_harness import retrieval, snapshot, terminal_reports, text_search
from anaconda_harness.experiment_data import fixture_repository


def searched(tmp_path, files, query, scope="."):
    if not (tmp_path / "repo").exists():
        fixture_repository(tmp_path / "repo", files, "Busca")
    return retrieval.search_index(snapshot.inventory(tmp_path / "repo", scope), query)


def many(count=60, text="valor = 1\n"):
    return {f"a/m{n:02}.py": text for n in range(count)}


def test_the_total_covers_every_file(tmp_path):
    files = many(60, "x = 1  # frete\ny = 2\n") | {"z/ultimo.go": "package z\n\n// Frete do dia\nvar calculaFrete = 1\n"}
    coverage = (report := searched(tmp_path, files, "frete"))["coverage"]
    assert coverage["candidate_results"] == 62 and coverage["omitted_results"] == 42
    assert coverage["eligible_files"] == coverage["read_files"] == coverage["searchable_files"] == 61 and coverage["unread_files"] == 0
    assert not coverage["skipped"] and len(report["results"]) == 20
    assert report["more_results"]["other_files"] + len(report["more_results"]["files"]) == 42


def test_the_last_file_is_found(tmp_path):
    report = searched(tmp_path, many(200) | {"z/fim.rs": "fn main() {}\n\n// só aqui: Pêndulo\n"}, "pêndulo")
    assert [(hit["path"], hit["start_line"], hit["snippet"]) for hit in report["results"]] == [("z/fim.rs", 3, "// só aqui: Pêndulo")]
    assert "more_results" not in report


def test_one_file_does_not_fill_the_page(tmp_path):
    files = many() | {"b/muito.go": "// frete\n" * 300} | {f"c/pouco{n}.go": "// frete\n" for n in range(6)}
    report = searched(tmp_path, files, "frete")
    paths = [hit["path"] for hit in report["results"]]
    assert set(paths) == {"b/muito.go", *(f"c/pouco{n}.go" for n in range(6))} and len(paths) == 20
    assert report["more_results"] == {"files": {"b/muito.go": 286}, "other_files": 0} and report["coverage"]["candidate_results"] == 306


def test_whole_words_and_code_come_first(tmp_path):
    files = many() | {"tests/test_frete.py": "frete = 1\n" * 30, "src/a.go": "var frete = 1\n", "src/b.go": "var freteTotal, sem_frete = 1, 2\n"}
    found = searched(tmp_path, files, "frete")["results"]
    assert found[0]["path"] == "src/a.go" and found[-1]["path"] == "tests/test_frete.py"
    assert not any(hit["path"] == "src/b.go" for hit in found)  # whole words fill the page first


def test_a_path_alone_matches(tmp_path):
    report = searched(tmp_path, many() | {"z/frete_dia.go": "package z\n"}, "frete")
    assert [(hit["path"], hit["start_line"], hit["snippet"]) for hit in report["results"]] == [("z/frete_dia.go", 1, "package z")]


def test_a_file_with_a_secret_is_counted_and_not_shown(tmp_path):
    secret = "// frete\nvar k = \"ghp_" + "a1B2" * 9 + "\"\n"
    report = searched(tmp_path, many() | {"z/seguro.go": "// frete\n", "z/vaza.go": secret}, "frete")
    assert [hit["path"] for hit in report["results"]] == ["z/seguro.go"] and "ghp_" not in str(report)
    coverage = report["coverage"]
    assert coverage["withheld_files"] == 1 and coverage["searchable_files"] == 61 and coverage["eligible_files"] == 62
    assert "privacy checks withheld 1 file" in terminal_reports._search_scope_hint(coverage, False).text


def test_files_above_the_capture_limit_and_files_that_are_not_text(tmp_path):
    files = many() | {f"g/grande{n}.go": "// linha\n" * 7_000 + "// frete\n" for n in range(7)}
    root = tmp_path / "repo"
    fixture_repository(root, files, "Busca")
    (root / "z.py").write_bytes(b"\0frete")
    import subprocess
    subprocess.run(["git", "-C", root, "add", "."], check=True)
    subprocess.run(["git", "-C", root, "-c", "user.name=a", "-c", "user.email=a@b.c", "commit", "-qm", "binario"], check=True)
    report = searched(tmp_path, {}, "frete")
    assert {hit["path"] for hit in report["results"]} == {f"g/grande{n}.go" for n in range(7)}
    assert report["coverage"]["skipped"] == {"binary": 1} and report["coverage"]["candidate_results"] == 7


def test_out_of_time_says_that_it_is_partial(tmp_path, monkeypatch):
    fixture_repository(tmp_path / "repo", many(300, "# frete\n"), "Busca")
    original = snapshot.scan

    def slow(index, entries, deadline):
        for number, item in enumerate(original(index, entries, deadline)):
            if number == 50 and len(entries) < 300:
                raise ValueError("Git operation timed out")
            yield item

    monkeypatch.setattr(snapshot, "scan", slow)
    coverage = searched(tmp_path, {}, "frete")["coverage"]
    assert coverage["eligible_files"] == 300 and 50 <= coverage["read_files"] < 300 == coverage["read_files"] + coverage["unread_files"]
    assert coverage["candidate_results"] == coverage["searchable_files"] == coverage["read_files"]
    assert "read limit reached" in terminal_reports._search_scope_hint(coverage, False).text


def test_a_small_scope_keeps_its_answer_and_reads_nothing_else(tmp_path, monkeypatch):
    monkeypatch.setattr(snapshot, "scan", lambda *args: pytest.fail("everything fits in one capture"))
    report = searched(tmp_path, {"a.py": "frete = 1\n" * 30, "b.py": "frete = 2\n"}, "frete")
    assert [hit["path"] for hit in report["results"]] == ["a.py"] * 20
    assert report["more_results"] == {"files": {"a.py": 10, "b.py": 1}, "other_files": 0}


def test_calls_are_checked_in_the_capture_and_the_console_says_so(tmp_path):
    files = many(80, "from b import frete\n\n\ndef usa():\n    return frete()\n") | {"b.py": "def frete():\n    return usa_outra()\n"}
    report = searched(tmp_path, files, "frete")
    assert 0 < report["coverage"]["relation_files"] < 81
    line = terminal_reports._search_function_hint(report, "frete", False)
    assert "Calls were checked in" in line.text and "/search callers:NAME" in line.text


def test_random_projects_match_a_plain_count(tmp_path):
    rng = random.Random(22)
    words = ["frete", "Frete", "calculaFrete", "frete_total", "FRETE", "fretes", "x", "ß", "ação", "#", "\t", "İ", "ſ"]
    files = {f"d{n % 7}/{rng.choice(['frete', 'm'])}{n:03}.go": "".join(
        " ".join(rng.choices(words, k=rng.randrange(5))) + rng.choice(["\n", "\r\n", "\n\n"]) for _ in range(rng.randrange(20))) for n in range(150)}
    fixture_repository(tmp_path / "repo", files, "Busca")
    for query in ("frete", "calculaFrete", "frete total", "ação", "ss", "s x"):
        terms, expected = retrieval._tokens(query), 0
        for path, text in files.items():
            lines = re.split(r"\r\n|\n|\r", text)
            hits = sum(bool(terms & retrieval._tokens(line)) for line in lines)
            expected += hits or bool(terms & retrieval._tokens(path)) and bool(text)
        assert searched(tmp_path, {}, query)["coverage"]["candidate_results"] == expected, query


@pytest.mark.parametrize("line", ["a " * 60_000, "a\n" * 60_000, "a_" * 60_000, "A" * 120_000])
def test_hostile_text_ends_within_the_time_limit(tmp_path, line):
    import time
    fixture_repository(tmp_path / "repo", many() | {f"z{n}.go": line for n in range(20)}, "Busca")
    started = time.monotonic()
    searched(tmp_path, {}, "a")
    assert time.monotonic() - started < text_search._SECONDS + 6


@pytest.mark.parametrize("name", ["test_get_version", "TestGetVersion"])
def test_a_whole_name_in_a_longer_query_comes_before_its_parts(tmp_path, name):
    """`fix test_get_version` showed 20 lines of code with `get` or `version` and never the function with that name."""
    files = many() | {f"src/v{n:02}.go": "var get_version = version.get(version)\n" * 3 for n in range(30)}
    files |= {"tests/cli_test.go": f"package tests\n\nfunc {name}() {{}}\n"}
    for query in (f"fix {name}", f"{name} version", f"where is {name}?"):
        found = searched(tmp_path, files, query)["results"]
        assert (found[0]["path"], found[0]["start_line"]) == ("tests/cli_test.go", 3), query
        assert len(found) == 20 and {hit["path"].split("/")[0] for hit in found[1:]} == {"src"}
    separate = searched(tmp_path, files, "test get version")["results"]
    assert separate[0]["path"].startswith("src/")  # words apart name nothing: the code still comes first
