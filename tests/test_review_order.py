"""A review of a large scope starts with the code that matters, not with the smallest files."""
import json
from dataclasses import replace

import pytest

from anaconda_harness import repository_actions, review_order, snapshot, terminal
from anaconda_harness.experiment_data import fixture_repository

PLAIN = "def soma_{n}(itens):\n    total = 0\n    for item in itens:\n        total += item\n    if total < 0:\n        return 0\n    return total\n"
SHELL = "import subprocess\n\n\ndef ping(host):\n    return subprocess.run('ping ' + host, shell=True)\n"
SECRET = 'chave = "ghp_' + "a1B2" * 9 + '"\n'


def project(count=60, **more):
    return ({f"app/m{n:02}.py": PLAIN.format(n=n) + "# nota\n" * 60 for n in range(count)}
            | {f"app/p{n}/__init__.py": "" for n in range(20)} | {f"tests/test_m{n:02}.py": SHELL for n in range(10)} | more)


def run(tmp_path, action="plan", files=None, **values):
    if files is not None:
        fixture_repository(tmp_path / "repo", files, "Ordem")
    return repository_actions.run(repository_actions.RepositoryRequest(
        action=action, repo=tmp_path / "repo", profile=tmp_path / "p", scope=".", authorized=True, **values))


def order(tmp_path, files, history=None):
    fixture_repository(tmp_path / "repo", files, "Ordem")
    index = snapshot.inventory(tmp_path / "repo", ".")
    return review_order.ordered(index, list(index.entries), history or {}, {})


def test_code_with_sensitive_operations_goes_first_and_empty_files_last(tmp_path):
    plan = run(tmp_path, files=project() | {"app/z_rede.py": SHELL, "exemplos.md": "# a\n", "examples/uso.py": SHELL * 3})
    assert plan["selected"][0] == "app/z_rede.py" and plan["review_order"] == "sensitive_code_first"
    assert all(path.startswith("app/m") for path in plan["selected"][1:]) and len(plan["selected"]) > 10


@pytest.mark.parametrize("source", [
    "function f(a) {\n  child_process.exec('ls ' + a)\n}\n", "<?php\nmysqli_query($c, \"SELECT * FROM t WHERE id=$id\");\n", "char b[9];\nvoid f(char *s) { strcpy(b, s); }\n",
    "class A { Object f(InputStream i) { return new ObjectInputStream(i).readObject(); } }\n", "def f\n  User.where(\"id = #{params[:id]}\")\nend\n",
    "func f(w http.ResponseWriter, r *http.Request) {\n\tos.ReadFile(\"/srv/\" + r.FormValue(\"f\"))\n}\n", "el.innerHTML = nome\n", "senha = input()\nif password == senha: login(user)\n",
])
def test_marks_of_many_languages(tmp_path, source):
    files = {f"src/m{n:02}.ts": "export function f(a: number) {\n" + "  a += 1\n" * 9 + "  return a\n}\n" for n in range(40)}
    assert order(tmp_path, files | {"src/zz.ts": source})[0] == "src/zz.ts"


def test_groups():
    group = review_order._group
    assert [group(path) for path in ("src/a.py", "contest/latest.py", "lib/protest.rb", "attestation/inspect.go")] == [0, 0, 0, 0]
    assert {group(path) for path in ("examples/a.py", "vendor/x/a.go", "node_modules/a/b.js", "src/SortBenchmark.java")} == {1}
    assert {group(path) for path in ("a.html", "x.css", "conf.yaml", "build.gradle", "ci/run.sh", "Makefile", "src/build.gradle.kts")} == {2}
    assert {group(path) for path in ("tests/a.py", "a_test.go", "src/AbcTest.java", "a.test.ts", "x.spec.js", "spec/a_spec.rb", "Tests/A.swift", "src/test/java/A.java",
                                     "Dapper.Tests/A.cs", "test_a.py", "a/__tests__/b.js")} == {3}


def test_a_project_inside_a_folder_called_samples_is_the_project(tmp_path):
    files = {f"src/samples/loja/M{n:02}.java": "class M {\n" + "  int a;\n" * 9 + "}\n" for n in range(40)}
    found = order(tmp_path, files | {"src/samples/loja/Z.java": "class Z { void f(String a) { Runtime.getRuntime().exec(\"ls \" + a); } }\n" + "// n\n" * 9,
                                     "build.gradle": "exec { commandLine 'ls ' + a }\n" * 9, "tests/T.java": "class T { int a; }\n"})
    assert found[0] == "src/samples/loja/Z.java" and found[-2:] == ["build.gradle", "tests/T.java"]


def test_what_was_already_reviewed_waits(tmp_path):
    files = project() | {"app/z_rede.py": SHELL, "app/z_outra.py": SHELL + "\n\nx = 1\n"}
    fixture_repository(tmp_path / "repo", files, "Ordem")
    index = snapshot.inventory(tmp_path / "repo", ".")
    history = {"app/z_rede.py": index.entries["app/z_rede.py"].oid, "app/z_outra.py": "0" * 40}
    found = review_order.ordered(index, list(index.entries), history, {})
    assert found[0] == "app/z_outra.py" and found[-1] == "app/z_rede.py"


def test_the_order_is_stable_and_read_once(tmp_path, monkeypatch):
    fixture_repository(tmp_path / "repo", project() | {"app/z_rede.py": SHELL}, "Ordem")
    reads, original = [], snapshot.scan

    def scan(index, entries, deadline):
        reads.append(len(entries))
        return original(index, entries, deadline)

    monkeypatch.setattr(snapshot, "scan", scan)
    first, second = run(tmp_path, auto_lenses=True), run(tmp_path, auto_lenses=True)
    assert first["selected"] == second["selected"] and first["lenses"] == ["injecao"] and len(reads) == 2
    previews = [run(tmp_path, "privacy")["selection_id"] for _ in range(2)]
    assert previews[0] == previews[1]


def test_past_the_byte_limit_the_rest_follows_by_its_place(tmp_path, monkeypatch):
    monkeypatch.setattr(review_order, "_MOST_BYTES", 2_000)
    found = order(tmp_path, project(40) | {"app/a_rede.py": SHELL, "app/z_rede.py": SHELL})
    assert found[0] == "app/a_rede.py" and {path.split("/")[0] for path in found[-10:]} == {"tests"}


def test_a_failed_read_keeps_the_previous_order(tmp_path, monkeypatch):
    def broken(*args):
        raise ValueError("Git operation timed out")
        yield

    fixture_repository(tmp_path / "repo", project(), "Ordem")
    monkeypatch.setattr(snapshot, "scan", broken)
    plan = run(tmp_path)
    assert plan["selected"] and "review_order" not in plan


def test_a_secret_stays_out_of_an_automatic_batch_and_is_counted(tmp_path):
    plan = run(tmp_path, "privacy", project() | {"app/a_chave.py": SECRET + SHELL, "app/z_rede.py": SHELL})
    assert plan["allowed_to_send"] and not plan["flags"] and plan["skipped"]["privacy"] == 1
    assert "app/a_chave.py" not in plan["selected"] and plan["selected"][0] == "app/z_rede.py" and "ghp_" not in json.dumps(plan)


def test_only_secrets_send_nothing(tmp_path):
    plan = run(tmp_path, "privacy", {f"a/s{n:03}.py": SECRET + PLAIN.format(n=n) for n in range(60)})
    assert not plan["allowed_to_send"] and not plan["selected"] and plan["skipped"]["privacy"] == 60


def test_a_small_scope_with_a_secret_is_still_blocked(tmp_path):
    plan = run(tmp_path, "privacy", {"a.py": SECRET, "b.py": SHELL})
    assert plan["flags"] and not plan["allowed_to_send"]


def test_everything_goes_when_it_fits(tmp_path):
    plan = run(tmp_path, files={"b.py": SHELL, "a.py": "", "tests/test_a.py": PLAIN.format(n=1)})
    assert len(plan["selected"]) == 3 and "review_order" not in plan


def test_the_plan_says_how_the_files_were_chosen(tmp_path, capsys, monkeypatch):
    fixture_repository(tmp_path / "repo", project(), "Ordem")
    for language, words in (("en", "Order: new or changed files, then code with sensitive operations."), ("pt", "Ordem: arquivos novos ou alterados")):
        monkeypatch.setenv("ANACONDA_LANG", language)
        terminal.Session(repo=tmp_path / "repo", scope=".", data_dir=tmp_path / "p").execute("/plano")
        assert words in " ".join(capsys.readouterr().out.split())


@pytest.mark.parametrize("piece", [b"open(", b"select ", b"exec 'a' ", b"\n", b" ", b"{", b"a = b\n", b"where(\"", b"//", b"\t\n", b"sprintf(\"%s", b"/*", b"/* a */", b"*/", b"# a\n"])
def test_hostile_text_is_scored_fast(piece):
    import time
    started = time.monotonic()
    review_order._score("a.c", piece * (snapshot.MAX_FILE_BYTES // len(piece)))
    assert time.monotonic() - started < 1.5


def test_the_capture_never_returns_a_flagged_file(tmp_path, monkeypatch):
    fixture_repository(tmp_path / "repo", {"a.py": SECRET, "b.py": SECRET, "c.py": SHELL}, "Ordem")
    index = snapshot.inventory(tmp_path / "repo", ".")
    monkeypatch.setattr(review_order, "_ROUNDS", 1)
    captured, withheld = review_order.without_secrets(index, list(index.entries), snapshot.read_inventory)
    assert list(captured.files) == ["c.py"] and withheld == 2
    assert replace(captured, files={}).files == {}


def test_a_license_is_not_code(tmp_path):
    license = "/*\n" + " * password token exec(a + b) SELECT x FROM y WHERE z\n" * 20 + " */\n// exec('ls ' + a)\n"
    files = {f"src/m{n:02}.ts": "export function f(a: number) {\n" + "  a += 1\n" * 9 + "  return a\n}\n" for n in range(40)}
    found = order(tmp_path, files | {"src/licenca.ts": license + files["src/m00.ts"], "src/zz.ts": "export const f = (a: string) => eval(a)\n"})
    assert found[0] == "src/zz.ts" and found.index("src/licenca.ts") > 20


def test_a_word_is_not_a_part_of_another():
    assert review_order._score("a.java", b"opens com.google.gson;\nrunning = 'a' + b;\nwhereas = 1;\n" * 9)[1] < 1


def test_the_report_says_that_a_part_was_read(monkeypatch):
    from anaconda_harness import terminal_reports, theme
    monkeypatch.setenv("ANACONDA_LANG", "pt")
    report = {"audit_id": "audit_1", "findings": [], "repository": "/r", "commit": "a" * 40, "scope": ".", "coverage": {"submitted": ["a.py", "b.py"]}}
    text = lambda **more: theme.render_text(terminal_reports._report_blocks(report | more), theme.Mode(rich=False, width=200))
    partial = text(eligible_count=9)
    assert "2 enviados de 9 do escopo" in partial and "Repita a auditoria para ler o próximo lote" in partial
    assert "enviados" not in text(eligible_count=2) and "próximo lote" not in text() and "próximo lote" not in text(eligible_count=9, coverage={"scanned": ["a.py"]})


def test_the_next_review_reads_the_next_files(tmp_path):
    fixture_repository(tmp_path / "repo", project() | {"app/z_rede.py": SHELL}, "Ordem")
    index = snapshot.inventory(tmp_path / "repo", ".")
    first = run(tmp_path)["selected"]
    second = review_order.ordered(index, list(index.entries), {path: index.entries[path].oid for path in first}, {})
    assert not set(second[:20]) & set(first) and set(second[-len(first):]) == set(first)
