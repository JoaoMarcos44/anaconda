"""`/mais` shows the next results of a search, each one once."""
import pytest

from anaconda_harness import retrieval, snapshot, terminal
from anaconda_harness.experiment_data import fixture_repository


def project(files):
    return {f"src/m{n:02}.go": "// frete\n" * 3 for n in range(files)}


def every_page(index, query):
    page, found = 1, []
    while True:
        report = retrieval.search_index(index, query, page=page)
        found.append([(hit["path"], hit["start_line"]) for hit in report["results"]])
        coverage = report["coverage"]
        assert coverage["returned_results"] == len(found[-1]) and coverage.get("results_before", 0) == 20 * (page - 1)
        if len(found[-1]) < 20 or sum(map(len, found)) >= coverage["candidate_results"]:
            return found, coverage["candidate_results"], report
        page += 1


@pytest.mark.parametrize("files, query", [(5, "frete"), (50, "frete"), (50, "defs:F*"), (9, "nada")])
def test_the_pages_have_every_result_once(tmp_path, files, query):
    sources = project(files) if query == "frete" else {f"src/m{n:02}.go": f"package a\n\nfunc F{n}() {{}}\n" for n in range(files)}
    fixture_repository(tmp_path / "repo", sources, "Páginas")
    found, total, last = every_page(snapshot.inventory(tmp_path / "repo", "."), query)
    together = [place for page in found for place in page]
    assert len(together) == len(set(together)) == total and "more_results" not in last
    assert total == (files * 3 if query == "frete" else files if query.startswith("defs") else 0)


def test_repeated_lines_fill_the_page_without_displacing_other_files_or_hiding_the_next_tier(tmp_path):
    files = {f"src/m{n:02}.go": "var x = 1\n" for n in range(52)}
    files.update({"a.go": "func Total() {}\n" * 26, "b.go": "// Total\n" * 6,
                  "c.go": "// Total\n", "d.go": "// TotalFrete\n" * 9})
    fixture_repository(tmp_path / "repo", files, "Páginas")
    index = snapshot.inventory(tmp_path / "repo", ".")
    first, second, last = (retrieval.search_index(index, "Total", page=n) for n in (1, 2, 3))

    def places(page):
        return [(row["path"], row["start_line"]) for row in page["results"]]

    assert places(first) == [("a.go", n) for n in range(1, 16)] + [("b.go", n) for n in range(1, 5)] + [("c.go", 1)]
    assert first["more_results"]["files"] == {"a.go": 11, "b.go": 2, "d.go": 9}
    assert places(second) == [("a.go", n) for n in range(16, 27)] + [("b.go", 5), ("b.go", 6)] + [
        ("d.go", n) for n in range(1, 8)]
    assert second["more_results"]["files"] == {"d.go": 2}
    assert places(last) == [("d.go", 8), ("d.go", 9)] and "more_results" not in last
    for page in (first, second, last):
        assert page["coverage"]["candidate_results"] == 42
        for row in page["results"]:
            assert row["exact_match"] == (row["path"] != "d.go")
            assert row.get("declares", False) == (row["path"] == "a.go")


def session(tmp_path, capsys, monkeypatch, language="en"):
    monkeypatch.setenv("ANACONDA_LANG", language)
    console = terminal.Session(repo=tmp_path / "repo", scope=".", data_dir=tmp_path / "p")

    def run(command):
        console.execute(command)
        return capsys.readouterr().out

    return run


def test_more_follows_the_last_command(tmp_path, capsys, monkeypatch):
    fixture_repository(tmp_path / "repo", project(50) | {"longo.go": "// linha\n" * 200}, "Páginas")
    run = session(tmp_path, capsys, monkeypatch)
    assert "Showing 1 to 20 of 150 results. Use /more to continue" in run("/search frete")
    second = run("/more")
    assert "Showing 21 to 40 of 150 results." in second
    for _ in range(5):
        run("/more")
    assert "Showing 141 to 150 of 150 results.\n" in run("/more")
    assert "/read" in run("/more")  # nothing else
    run("/search frete")
    run("/read longo.go")
    assert "longo.go" in run("/more") and "frete" not in run("/more")
    run("/search frete")
    assert "Showing 21 to 40" in run("/more")
    run("/scope src")
    assert "Showing" not in run("/more")


def test_a_short_answer_has_no_next_page(tmp_path, capsys, monkeypatch):
    fixture_repository(tmp_path / "repo", project(2), "Páginas")
    run = session(tmp_path, capsys, monkeypatch)
    assert "Showing" not in run("/search frete") and "Showing" not in run("/more")


def test_another_commit_ends_the_pages(tmp_path, capsys, monkeypatch):
    fixture_repository(tmp_path / "repo", project(50), "Páginas")
    run = session(tmp_path, capsys, monkeypatch)
    run("/search frete")
    (tmp_path / "repo" / "novo.go").write_text("// frete\n", encoding="utf-8")
    import subprocess
    subprocess.run(["git", "-C", tmp_path / "repo", "add", "."], check=True)
    subprocess.run(["git", "-C", tmp_path / "repo", "-c", "user.name=a", "-c", "user.email=a@b.c", "commit", "-qm", "outro"], check=True)
    assert "The commit changed. Repeat /search" in run("/more") and "Showing" not in run("/more")


def test_the_filters_go_to_the_next_page(tmp_path, capsys, monkeypatch):
    fixture_repository(tmp_path / "repo", project(20) | {f"py/m{n:02}.py": "# frete\n" * 3 for n in range(20)}, "Páginas")
    run = session(tmp_path, capsys, monkeypatch, "pt")
    assert "Mostrando 1 a 20 de 60 resultados." in run("/buscar --linguagem=Python frete")
    out = run("/mais")
    assert "Mostrando 21 a 40 de 60 resultados." in out and "src/" not in out


def test_tests_of_other_languages_come_last(tmp_path):
    files = project(40) | {"a_test.go": "// frete\n" * 9, "aTest.java": "// frete\n" * 9, "a.spec.ts": "// frete\n" * 9}
    fixture_repository(tmp_path / "repo", files, "Páginas")
    found, _, _ = every_page(snapshot.inventory(tmp_path / "repo", "."), "frete")
    together = [path for page in found for path, _ in page]
    assert all(path.startswith("src/") for path in together[:120]) and not any(path.startswith("src/") for path in together[120:])
