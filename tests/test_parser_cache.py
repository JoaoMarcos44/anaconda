"""The console asks a parser once about each source. On Windows the launcher of the job runs our parser itself."""
import shutil
import subprocess
import sys
from contextlib import nullcontext
from pathlib import Path

import pytest

from anaconda_harness import forensics, git_cache, java_context, processes, typescript_context, windows_job
from anaconda_harness.review import ProviderError

GO = "package shop\n\nimport \"fmt\"\n\nfunc total(value int) int {\n\treturn tax(value) + limit\n}\n\nfunc Show(value int) {\n\tfmt.Println(total(value))\n}\n"
TS = "import { tax } from './tax';\nimport { log } from './log';\n\nexport function total(value: number): number {\n  return tax(value) + 1;\n}\n\nexport function show() {\n  log(total(2));\n}\n"
RUST = "use crate::tax::tax_of;\n\npub fn total(value: u32) -> u32 {\n    tax_of(value) + 1\n}\n"
JAVA = "package shop;\n\nimport shop.Tax;\nimport java.util.List;\n\nclass Order {\n    int total(int value) {\n        return Tax.of(value) + extra();\n    }\n\n    int extra() {\n        return 1;\n    }\n}\n"


@pytest.fixture
def started(monkeypatch):
    """The arguments of each program that starts."""
    calls, real = [], processes.capture

    def capture(argv, *args, **options):
        calls.append([str(part) for part in argv])
        return real(argv, *args, **options)
    for module in (processes, java_context, forensics):
        monkeypatch.setattr(module, "capture", capture)
    return calls


def answers(path, source, name, repo, relevant):
    suffix = typescript_context._dependency_suffix(path)
    return (typescript_context._excerpt_variants(source, suffix, name, repo, relevant=relevant),
            typescript_context.target_with_unresolved(path, source, name, repo=repo))


@pytest.mark.parametrize("path, source, relevant", [("shop/a.go", GO, False), ("src/a.ts", TS, True), ("src/a.ts", TS, False), ("src/a.rs", RUST, False), ("src/a.ts", "", True), ("src/a.go", "func {", False)])
def test_the_excerpt_and_the_open_names_come_from_one_process(tmp_path, started, path, source, relevant):
    alone = answers(path, source, "total", tmp_path, relevant)
    assert len(started) == 2 and not any("--with-deps" in argv for argv in started)
    started.clear()
    with git_cache.during(git_cache.GitCache()):
        assert answers(path, source, "total", tmp_path, relevant) == alone and len(started) == 1 and started[0][-1] == "--with-deps"
        assert answers(path, source, "total", tmp_path, relevant) == alone and len(started) == 1
        answers(path, source + "\n", "total", tmp_path, relevant)
        assert len(started) == 2  # another source, another question
        answers(path, source, "other", tmp_path, relevant)
        assert len(started) == 3
    if source in {GO, TS, RUST}:
        assert alone[0][-1] and alone[1][0] and alone[1][1]


def test_a_batch_asks_only_what_is_new_and_keeps_the_order(tmp_path, started):
    first, second, third = ("a.go", GO, "total"), ("b.ts", TS, "show"), ("a.go", GO, "Show")
    alone = typescript_context.resolve_batch([first, second, third], repo=tmp_path)
    with git_cache.during(git_cache.GitCache()):
        assert typescript_context.resolve_batch([second], repo=tmp_path) == alone[1:2]
        assert typescript_context.resolve_batch([first, second, third], repo=tmp_path) == alone and len(started) == 3
        kept = typescript_context.resolve_batch([third, first], repo=tmp_path)
        assert kept == [alone[2], alone[0]] and len(started) == 3
        kept[0][0].clear()  # what a caller does to its copy changes nothing
        assert typescript_context.resolve_batch([third], repo=tmp_path) == alone[2:]


def test_a_failure_of_the_second_answer_costs_neither_the_first_nor_the_next_question(tmp_path, monkeypatch):
    calls, real = [], processes.capture

    def capture(argv, *args, **options):
        calls.append(argv[-1])
        if argv[-1] == "--with-deps":
            raise ProviderError("timeout", "synthetic")
        return real(argv, *args, **options)
    alone = answers("a.go", GO, "total", tmp_path, False)
    monkeypatch.setattr(processes, "capture", capture)
    with git_cache.during(git_cache.GitCache()):
        assert answers("a.go", GO, "total", tmp_path, False) == alone and len(calls) == 3
        monkeypatch.setattr(processes, "capture", lambda *_, **__: pytest.fail("already answered"))
        assert answers("a.go", GO, "total", tmp_path, False) == alone


def test_a_failed_process_is_asked_again(tmp_path, monkeypatch):
    def failed(*_, **__):
        raise ProviderError("timeout", "synthetic")
    alone = answers("a.go", GO, "total", tmp_path, False)
    with git_cache.during(git_cache.GitCache()) as _, monkeypatch.context() as patched:
        patched.setattr(processes, "capture", failed)
        assert answers("a.go", GO, "total", tmp_path, False) == (({}, {}), ({}, ()))
        patched.undo()
        assert answers("a.go", GO, "total", tmp_path, False) == alone


@pytest.mark.parametrize("raw", [b"[]", b"[[[5],[5]]]", b"[[[5],[5]],[1]]", b"[[[5],[5]],{\"rows\":[99],\"unresolved\":[]}]", b"[[[99],[99]],null]", b"{}", b"x"])
def test_an_invalid_pair_is_never_kept(tmp_path, monkeypatch, raw):
    from io import BytesIO
    monkeypatch.setattr(processes, "capture", lambda argv, work, data, read, *_, **__: read(BytesIO(raw)))
    cache = git_cache.GitCache()
    with git_cache.during(cache):
        assert typescript_context._excerpt_variants(GO, ".go", "total", tmp_path) == ({}, {})
    assert not cache.answers


@pytest.mark.skipif(not shutil.which("java"), reason="Java launcher unavailable")
def test_java_methods_and_closure_come_from_one_jvm(tmp_path, started):
    def ask(source=JAVA, name="total"):
        methods = java_context.find_methods({"Order.java": source}, [name], tmp_path)
        kept = methods["Order.java"]
        return dict(kept), kept.compact_imports, kept.compact_proven, java_context.find_closures([(source, name)], tmp_path)

    def machines():
        # A modular runtime may launch javac through java instead of a separate executable.
        return [argv for argv in started if Path(argv[0]).stem != "javac" and "jdk.compiler/com.sun.tools.javac.Main" not in argv]
    alone, absent = ask(), ask(name="absent")
    assert alone[0]["total"] and alone[3][0].rows and alone[3][0].unresolved and len(machines()) == 4
    assert len(started) - len(machines()) <= 1
    started.clear()
    with git_cache.during(git_cache.GitCache()):
        assert ask() == alone and len(machines()) == 1
        changed = java_context.find_methods({"Order.java": JAVA}, ["total"], tmp_path)["Order.java"]
        changed["total"].clear(), changed.compact_imports.clear()
        assert ask() == alone and len(machines()) == 1
        assert ask(name="absent") == absent and len(machines()) == 2
        assert java_context.find_closures([(JAVA, "extra"), (JAVA, "total")], tmp_path)[1:] == alone[3] and len(machines()) == 3
        assert java_context.find_methods({"Order.java": "class {"}, ["total"], tmp_path) == {"Order.java": None}
        assert len(machines()) == 3  # No closing brace is possible, even before javac runs.
        broken = "class Order { int tax = ; }"
        assert java_context.find_methods({"Order.java": broken}, ["total"], tmp_path) == {"Order.java": None}
        assert len(machines()) == 4  # Balanced delimiters still require the parser.


def test_outlines_are_kept_for_the_session(tmp_path, started):
    sources = {"a.go": GO, "b.ts": "\ufeff" + TS, "c.ts": TS}
    alone = forensics.outlines(sources, tmp_path)
    assert {info["mode"] for info in alone.values()} == {"tree_sitter"}
    with git_cache.during(git_cache.GitCache()):
        assert forensics.outlines({"a.go": GO}, tmp_path) == {"a.go": alone["a.go"]}
        kept = forensics.outlines(sources, tmp_path)
        assert kept == alone and len(started) == 3
        kept["a.go"]["spans"].clear()
        assert forensics.outlines(sources, tmp_path) == alone and len(started) == 3


def test_the_kept_answers_have_a_limit_and_no_text():
    cache = git_cache.GitCache()
    for number in range(git_cache._MOST_ANSWERS + 5):
        cache.keep_answer(("k", number), (number,), 10)
    assert len(cache.answers) == git_cache._MOST_ANSWERS and cache.answer(("k", 0)) is None and cache.answer(("k", 5)) == (5,)
    cache.keep_answer(("large",), (), git_cache._MOST_ANSWER_ITEMS)
    assert list(cache.answers) == [("large",)] and cache.answer_items == git_cache._MOST_ANSWER_ITEMS
    cache.keep_answer(("larger",), (), git_cache._MOST_ANSWER_ITEMS + 1)
    assert cache.answer(("larger",)) is None
    cache = git_cache.GitCache()
    with git_cache.during(cache):
        typescript_context._excerpt_variants(GO, ".go", "total", Path("/nowhere"))
        forensics.outlines({"a.go": GO}, Path("/nowhere"))
    assert cache.answers and "return tax" not in repr(cache.answers) and "Println" not in repr(cache.answers)


# ------------------------------------------------------------------------------------------------- the launcher of Windows

@pytest.fixture
def launched(monkeypatch):
    """The protocol of the job on this system: the assignment is the only part that Windows does."""
    calls, real = [], subprocess.Popen

    def popen(argv, **options):
        calls.append([str(part) for part in argv])
        return real(argv, **options)
    if sys.platform != "win32":
        monkeypatch.setattr(windows_job.subprocess, "CREATE_NO_WINDOW", 0, raising=False)
        monkeypatch.setattr(windows_job, "_job_for", lambda *_: nullcontext())
        monkeypatch.setattr(processes, "owned_process", windows_job.job_process)
    monkeypatch.setattr(windows_job.subprocess, "Popen", popen)
    return calls


@pytest.mark.parametrize("path, source, relevant", [("a.go", GO, False), ("a.ts", TS, True), ("a.rs", RUST, False)])
def test_the_launcher_runs_our_parser_itself(tmp_path, request, path, source, relevant):
    def ask():
        return answers(path, source, "total", tmp_path, relevant), forensics.outlines({path: source}, tmp_path)
    expected = ask() if sys.platform != "win32" else None  # straight from the parser, without the launcher
    launched = request.getfixturevalue("launched")
    found = ask()
    assert found[0][1][1] and found[1][path]["mode"] == "tree_sitter" and expected in (None, found) and len(launched) == 3
    assert all(argv[1:3] == ["-I", "-S"] and argv[4] == "--own-worker" for argv in launched)


def test_the_launcher_runs_no_other_program_itself(tmp_path):
    ours = str(windows_job._OWN_WORKER)
    assert windows_job._own_worker([sys.executable, "-I", "-S", "-B", ours, ".go", "total", "/site"])
    for argv in ([sys.executable, "-I", "-S", "-B", str(tmp_path / "typescript_context.py"), ".go"], [sys.executable, "-I", "-B", "-S", ours, ".go"],
                 ["/usr/bin/python", "-I", "-S", "-B", ours, ".go"], [sys.executable, ours, ".go"], [sys.executable, "-I", "-S", "-B", ours], ["codex", "--own-worker"], []):
        assert not windows_job._own_worker(argv), argv


def test_the_parser_never_starts_before_the_job_owns_it(tmp_path):
    command = [sys.executable, "-I", "-S", str(Path(windows_job.__file__)), "--own-worker", "--outline"]
    done = subprocess.run(command, input=b'[[".go","package a\\n"]]', capture_output=True, timeout=60, cwd=tmp_path)
    assert done.returncode == 1 and done.stdout == b""


def test_a_failed_parser_leaves_the_exit_code(tmp_path):
    command = [sys.executable, "-I", "-S", str(Path(windows_job.__file__)), "--own-worker", "--outline"]
    done = subprocess.run(command, input=b"\0invalid", capture_output=True, timeout=60, cwd=tmp_path)
    assert done.returncode == 1 and done.stdout == b""


def test_a_virtual_environment_of_windows_adds_no_program(tmp_path, monkeypatch):
    monkeypatch.setattr(typescript_context, "os", type("nt", (), {"name": "nt"}))
    base = str(tmp_path / "Python base" / "python.exe")
    monkeypatch.setattr(typescript_context.sys, "_base_executable", base)
    assert typescript_context._interpreter() == base
    monkeypatch.setattr(typescript_context.sys, "_base_executable", "python")
    with pytest.raises(OSError):
        typescript_context._interpreter()
