"""Prove launcher cache isolation even without a JDK on the test host."""
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pytest

from anaconda_harness import java_context
from tests.test_java_bundle import SOURCE, START, fresh


def _pair(root):
    folder = root / "bin"
    folder.mkdir(parents=True)
    java = folder / "java.exe"
    java.touch()
    (folder / "javac.exe").touch()
    return str(java)


@pytest.mark.parametrize("failure", [None, "compiler-error", "invalid-bytecode"])
def test_launcher_cache_is_scoped_to_java_and_parser(tmp_path, monkeypatch, fresh, failure):
    first, second = _pair(tmp_path / "first"), _pair(tmp_path / "second")
    parser = tmp_path / "JavaScope.java"
    monkeypatch.setattr(java_context, "_PARSER", parser)
    monkeypatch.setattr(java_context.git_cache, "current", lambda: None)
    compiled, launched, folders = [], [], []
    header = b"\xca\xfe\xba\xbe\x00\x00\x00\x3d"

    def capture(argv, work, payload, read, _deadline, **_options):
        folders.append(Path(work))
        program = Path(argv[0])
        if program.name == "javac.exe":
            assert program == Path(java).with_name("javac.exe")
            assert argv[START:START + 2] == ["--release", "17"]
            assert "-proc:none" in argv and "-implicit:none" in argv
            assert not payload and Path(argv[-1]).read_bytes() == source
            compiled.append((java, source))
            if failure == "compiler-error":
                raise java_context.ProviderError("provider_error", "synthetic compiler error")
            classes = Path(argv[argv.index("-d") + 1])
            assert classes == Path(argv[argv.index("-classpath") + 1])
            assert classes.parent == Path(work) and not list(classes.iterdir())
            (classes / "JavaScope.class").write_bytes(b"invalid" if failure else header + marker)
            return None
        assert argv[:START] == [java, *java_context._JVM]
        if failure:
            assert argv[START:START + 3] == ["--source", "17", str(parser)]
        else:
            assert argv[START] == "-cp" and argv[START + 2] == "JavaScope"
            with ZipFile(argv[START + 1]) as archive:
                assert archive.read("JavaScope.class") == header + marker
        launched.append((java, source))
        return read(BytesIO(b"0\t@\t3\t4\n" if "--closure-deps" in argv else b"0\ta\t3\t3\n"))

    monkeypatch.setattr(java_context, "capture", capture)
    original = b"class JavaScope {}\n"
    changed = original + b"// revised\n"
    keys = [(first, original), (first, changed), (second, changed)]
    for java, source in [*keys, *reversed(keys)]:
        marker = bytes([keys.index((java, source))])
        parser.write_bytes(source)
        monkeypatch.setattr(java_context, "select", lambda *_args, selected=java, **_kwargs: selected)
        assert java_context.find_methods({"Exemplo.java": SOURCE}, ("a",), tmp_path) == {
            "Exemplo.java": {"a": [(3, 3)]}
        }
        result, = java_context.find_closures([(SOURCE, "a")], tmp_path)
        assert set(result.rows) == {3, 4}

    assert compiled == keys
    assert launched == [key for key in [*keys, *reversed(keys)] for _ in range(2)]
    assert not any(work.exists() for work in folders)
    assert len(java_context._COMPILED) == len(keys)
    assert all((entry is None) == bool(failure) for entry in java_context._COMPILED.values())


@pytest.mark.parametrize("cached", [False, True], ids=["empty-cache", "populated-cache"])
def test_require_bundle_never_compiles_or_uses_memory_cache(tmp_path, monkeypatch, fresh, cached):
    java = _pair(tmp_path)
    monkeypatch.setattr(java_context, "select", lambda *_args, **_kwargs: java)
    if cached:
        monkeypatch.setattr(java_context, "_compile", lambda *args: b"in-memory classes")
        assert java_context._compiled_bundle(java)
    before = dict(java_context._COMPILED)

    def forbidden(*_args, **_kwargs):
        pytest.fail("require_bundle must not compile or use a cached parser")

    monkeypatch.setattr(java_context, "_compiled_bundle", forbidden)
    monkeypatch.setattr(java_context, "_compile", forbidden)
    monkeypatch.setattr(java_context, "capture", forbidden)
    assert java_context.find_methods({"Exemplo.java": SOURCE}, ("a",), tmp_path, require_bundle=True) is None
    assert java_context.find_closures([(SOURCE, "a")], tmp_path, require_bundle=True) == [java_context.ClosureResult()]
    assert java_context._COMPILED == before
