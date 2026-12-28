"""System launcher pairs can delegate to a JDK whose lib directory lives elsewhere."""
import os
from pathlib import Path
import shutil
from zipfile import ZipFile

import pytest

from anaconda_harness import java_context
from tests.test_java_bundle import SOURCE, START, fresh, needs_jdk


@needs_jdk
def test_java_and_javac_launchers_without_adjacent_jdk_files_compile_only_once(tmp_path, monkeypatch, fresh):
    java, javac = shutil.which("java"), shutil.which("javac")
    launchers = tmp_path / "launchers" / "bin"
    launchers.mkdir(parents=True)
    launcher = launchers / Path(java).name
    compiler = launchers / Path(javac).name
    launcher.touch()
    compiler.touch()
    assert not (launchers.parent / "lib").exists()
    calls = []
    actual = java_context.capture

    def capture(argv, work, payload, *args, **kwargs):
        program = Path(argv[0])
        calls.append((program, Path(work)))
        if program == compiler:
            assert argv[START:START + 2] == ["--release", "17"]
            assert "-proc:none" in argv and "-implicit:none" in argv
            assert not payload and Path(argv[-1]).read_bytes() == java_context._PARSER.read_bytes()
            return actual([javac, *argv[1:]], work, payload, *args, **kwargs)
        assert program == launcher and argv[START] == "-cp"
        with ZipFile(argv[START + 1]) as bundle:
            assert bundle.read("JavaScope.class").startswith(b"\xca\xfe\xba\xbe\x00\x00\x00\x3d")
        return actual([java, *argv[1:]], work, payload, *args, **kwargs)

    monkeypatch.setattr(java_context, "select", lambda *args, **kwargs: os.fspath(launcher))
    monkeypatch.setattr(java_context, "capture", capture)
    for _ in range(2):
        assert java_context.find_methods({"Exemplo.java": SOURCE}, ("a",), tmp_path)["Exemplo.java"]["a"] == [(3, 3)]
        assert set(java_context.find_closures([(SOURCE, "a")], tmp_path)[0].rows) >= {3, 4}
    assert [name for name, _ in calls] == [compiler, launcher, launcher, launcher, launcher]
    assert not any(work.exists() for _, work in calls)
    assert java_context.find_methods({"Exemplo.java": SOURCE}, ("a",), tmp_path, require_bundle=True) is None
    assert len(calls) == 5


def test_no_compiler_or_module_does_not_start_a_compiler(tmp_path, monkeypatch, fresh):
    launcher = tmp_path / "bin" / "java"
    launcher.parent.mkdir()
    launcher.touch()
    monkeypatch.setattr(java_context, "capture", lambda *args, **kwargs: pytest.fail("no compiler available"))
    assert java_context._compiled_bundle(str(launcher)) is None
