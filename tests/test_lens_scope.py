"""`/lentes auto` looks into the whole scope, and a review gets the lenses of the files it sends."""
import pytest

from anaconda_harness import lens_scope, lens_ui, lenses, repository_actions, snapshot, terminal
from anaconda_harness.experiment_data import fixture_repository

SINK = "import os\n\n\ndef roda(nome):\n    os.system('ls ' + nome)\n"
PLAIN = "def soma(a, b):\n    return a + b\n"


def run(tmp_path, action="plan", files=None, **values):
    if files is not None:
        fixture_repository(tmp_path / "repo", files, "Lentes")
    return repository_actions.run(repository_actions.RepositoryRequest(
        action=action, repo=tmp_path / "repo", profile=tmp_path / "p", scope=values.pop("scope", "."), authorized=True, **values))


def large(tmp_path, **more):
    """More files than a capture holds. The review starts with the code, and the sink is in a test."""
    return {f"m/f{n:02}.py": PLAIN * 4 for n in range(50)} | {"a/tests/grande.py": SINK + "# nota\n" * 500} | more


def test_the_review_gets_the_lenses_of_its_own_files(tmp_path):
    plan = run(tmp_path, files=large(tmp_path), auto_lenses=True)
    assert "a/tests/grande.py" not in plan["selected"] and plan["lens_selection"]["lentes"] == [] and "lenses" not in plan
    assert plan["lens_selection"]["arquivos"] == len(plan["selected"]) == 32
    (tmp_path / "b").mkdir()  # code with a sensitive call goes first, whatever its place in the alphabet
    fixture_repository(tmp_path / "b" / "repo", large(tmp_path) | {"z/ultimo.py": SINK}, "Lentes")
    plan = run(tmp_path / "b", auto_lenses=True)
    assert "z/ultimo.py" in plan["selected"] and plan["lenses"] == ["injecao"]
    assert all(signal.startswith("z/ultimo.py:") for signal in plan["lens_selection"]["lentes"][0]["sinais"])


def test_the_scope_scan_reads_every_file(tmp_path):
    found = run(tmp_path, "lenses", large(tmp_path) | {"docs/a.xyz": "a\n", "docs/b.xyz": "b\n"})
    assert found["arquivos"] == {"total": 51, "lidos": 51} and found["completo"] and found["mode"] == "offline_lenses"
    assert [item["lente"] for item in found["lentes"]] == ["injecao"]
    assert "a/tests/grande.py:5 (sink)" in found["lentes"][0]["sinais"]


def test_code_comes_before_its_tests_and_time_runs_out_honestly(tmp_path, monkeypatch):
    files = {f"src/f{n:02}.py": SINK for n in range(40)} | {f"a_tests/test_f{n:02}.py": SINK for n in range(40)}
    fixture_repository(tmp_path / "repo", files, "Lentes")
    calls = []
    original = lenses.select

    def select(texts, **options):
        calls.append(sorted(texts))
        found = original(texts, **options)
        if len(calls) == 2:
            monkeypatch.setattr(lens_scope.time, "monotonic", lambda: float("inf"))
        return found

    monkeypatch.setattr(lenses, "select", select)
    found = run(tmp_path, "lenses")
    assert calls[0] == [f"src/f{n:02}.py" for n in range(32)] and len(calls) == 2
    assert found["arquivos"] == {"total": 80, "lidos": 64} and not found["completo"]


def test_a_failed_read_is_partial(tmp_path, monkeypatch):
    fixture_repository(tmp_path / "repo", {"a.py": SINK}, "Lentes")

    def broken(*args):
        raise ValueError("Git operation timed out")
        yield

    monkeypatch.setattr(snapshot, "scan", broken)
    found = run(tmp_path, "lenses")
    assert found["lentes"] == [] and found["arquivos"] == {"total": 1, "lidos": 0} and not found["completo"]


def test_an_exhausted_batch_names_only_real_signals(tmp_path, monkeypatch):
    monkeypatch.setattr(lenses, "WORK_BUDGET", 1)
    found = run(tmp_path, "lenses", {"a.py": SINK, "b.py": PLAIN})
    assert not found["completo"] and found["arquivos"] == {"total": 2, "lidos": 0} and all(item["sinais"] for item in found["lentes"])


def test_large_and_binary_files(tmp_path):
    root = tmp_path / "repo"
    fixture_repository(root, {"a.py": SINK, "enorme.py": "x = 1\n" * 140_000}, "Lentes")
    found = run(tmp_path, "lenses")
    assert found["arquivos"] == {"total": 2, "lidos": 1} and not found["completo"] and found["lentes"]


def console(tmp_path, capsys, monkeypatch, language, *commands):
    monkeypatch.setenv("ANACONDA_LANG", language)
    session = terminal.Session(repo=tmp_path / "repo", scope=".", data_dir=tmp_path / "p")
    for command in commands:
        session.execute(command)
    return session, capsys.readouterr().out


@pytest.mark.parametrize("language, words", [
    ("source", ("Sinais procurados em 51 arquivos.", "A próxima revisão lê 32 arquivos, sem sinal de: injecao.", "use /escopo CAMINHO")),
    ("en", ("Signals were searched in 51 files.", "The next review reads 32 files, without a signal of: injecao.", "use /scope PATH")),
])
def test_the_console_separates_the_scope_from_the_next_review(tmp_path, capsys, monkeypatch, language, words):
    fixture_repository(tmp_path / "repo", large(tmp_path), "Lentes")
    session, out = console(tmp_path, capsys, monkeypatch, language, "/lentes auto")
    assert session.lenses == () and "a/tests/grande.py:5" in out and all(text in out for text in words)
    session, out = console(tmp_path, capsys, monkeypatch, language, "/escopo a", "/lentes auto")
    assert session.lenses == ("injecao",) and words[1][:12] not in out


def test_nothing_found_says_where_it_looked(tmp_path, capsys, monkeypatch):
    fixture_repository(tmp_path / "repo", {"a.py": PLAIN, "b.c": "int x;\n"}, "Lentes")
    _, out = console(tmp_path, capsys, monkeypatch, "source", "/lentes auto")
    assert "Nenhum sinal das lentes em 1 arquivo." in out and "Arquivos sem linguagem suportada: .c (1)" in out


@pytest.mark.parametrize("one_shot, words", [(True, "Repita com --scope PASTA"), (False, "Use /escopo PASTA e repita /lentes auto")])
def test_a_partial_search_says_how_to_see_the_rest(one_shot, words):
    found = {"lentes": [], "arquivos": {"total": 90, "lidos": 40}, "completo": False, "sem_lente": {}}
    note, = lens_ui._coverage_notes(found, one_shot)
    assert "40 de 90 arquivos lidos" in note.text and words in note.text and note.kind == "warn"


@pytest.mark.parametrize("text", ["`${" * 3_000 + "\n", "`${" * 3_000 + "}`" * 3_000 + "\neval(x)\n", ("`${" * 300 + "\n") * 80])
def test_nested_templates_do_not_exhaust_the_scan(tmp_path, text):
    import time
    started = time.monotonic()
    found = run(tmp_path, "lenses", {"a.js": text, "b.py": SINK})
    assert found["arquivos"]["lidos"] == 2 and any("b.py:5 (sink)" in item["sinais"] for item in found["lentes"])
    assert time.monotonic() - started < 15


@pytest.mark.parametrize("seconds", [0.0, lens_scope._BATCH_SECONDS])
def test_a_batch_cannot_complete_exactly_at_its_deadline(monkeypatch, seconds):
    from types import SimpleNamespace

    from anaconda_harness._lenses import index

    # A coarse monotonic clock can give the same reading for a whole small batch.
    monkeypatch.setattr(lenses, "time", SimpleNamespace(monotonic=lambda: 100.0))
    monkeypatch.setattr(index, "time", SimpleNamespace(monotonic=lambda: 100.0 + seconds))
    files = {"a.py": PLAIN, "b.py": PLAIN}
    expired = lenses.select(files, seconds=seconds)
    assert expired.exhausted and not expired.index
    assert not any(expired.signals_by_lens.values())
    later = lenses.select(files, seconds=seconds + 1)
    assert not later.exhausted and later.index


def test_one_slow_batch_leaves_time_for_the_others(tmp_path, monkeypatch):
    fixture_repository(tmp_path / "repo", {f"a/f{n:02}.py": PLAIN for n in range(32)} | {"b/z.py": SINK}, "Lentes")
    budgets, original = [], lenses.select

    def select(texts, *, seconds):
        budgets.append(seconds)
        return original(texts, seconds=0.0 if len(budgets) == 1 else seconds)

    monkeypatch.setattr(lenses, "select", select)
    found = run(tmp_path, "lenses")
    assert len(budgets) == 2 and all(0 < seconds <= lens_scope._BATCH_SECONDS for seconds in budgets)
    assert found["arquivos"] == {"total": 33, "lidos": 1} and not found["completo"] and found["lentes"][0]["sinais"] == ["b/z.py:5 (sink)"]


@pytest.mark.parametrize("path, text", [
    ("a.ts", ("import os\nfetch(url)\n/*\nimport d1.m2\n/*\n" + "`${" * 300 + "\n") * 250),  # blanked, it is a long run of spaces
    ("a.js", ("child_process.exec('ls '+a)\n/*\nfetch(url)\n" + "{" * 5_000 + "\n") * 49),
    ("A.java", "class A {\n  void f(String a) {\n" + "    Runtime.getRuntime().exec(a);\n" * 40 + "/*" + " \n" * 100_000 + "*/ }\n}\n"),
    ("a.py", ("import os\nos.system(b)\nx = " + "a." * 4_000 + "b\n") * 31),
])
def test_long_blanks_and_long_lines_stay_fast(path, text):
    import time
    started = time.monotonic()
    lenses.select({path: text}, seconds=6.0)
    assert time.monotonic() - started < 12


@pytest.mark.parametrize("head", ["", "import pickle\n", "from jinja2 import Template\npassword = x\n"])
@pytest.mark.parametrize("path", ["a.py", "a.ts", "A.java", "a.go", "a.rs"])
def test_thousands_of_blank_lines_are_read_once(path, head):
    import time
    started = time.monotonic()
    lenses.select({path: head + "x = 1\n" + "\n" * 60_000 + "eval(b)\n" + " \n" * 60_000}, seconds=6.0)
    assert time.monotonic() - started < 8


def test_an_indented_import_after_blank_lines_still_counts():
    texts = {"a.py": "try:\n\n\n    from jinja2 import Template\nexcept ImportError:\n    pass\n\n\ndef f(x):\n    return Template(x).render()\n"}
    assert any(signal.role == "sink" and signal.line == 10 for found in lenses.select(texts).signals_by_lens.values() for signal in found)
