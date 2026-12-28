"""Exercise the bundled Java launcher without running an external process."""
import hashlib
from io import BytesIO
import json
from pathlib import Path
import shutil
import subprocess
from zipfile import ZipFile

import pytest

from anaconda_harness import java_context

START = 1 + len(java_context._JVM)  # where the options of the machine end


@pytest.mark.parametrize("source", [
    "class Probe { int sample() { return 1; }\n",
    "class Probe { void sample( }",
    'class Probe { int[ size; String s = "[text"; }',
    'class Probe { class Child {\n' * 1000 + '"',
])
def test_truncated_java_does_not_start_a_compiler_or_a_vm(tmp_path, monkeypatch, source):
    monkeypatch.setattr(java_context, "select", lambda *a, **k: "java")
    monkeypatch.setattr(java_context, "capture", lambda *a, **k: pytest.fail("unnecessary JVM"))
    assert java_context.find_methods({"Probe.java": source}, ["sample"], tmp_path) == {"Probe.java": None}


@pytest.mark.parametrize("source", [
    r"class Probe { int sample() { return 4; } \u007d",
    "class Probe { /* { */ int sample() { return 4; } }",
    "class Probe { // [\n int sample() { return 4; } }",
    "class Probe { char sample() { return '('; } }",
    'class Probe { String sample() { return "{"; } }',
    'class Probe { String sample() { return """\n[{\n"""; } }',
])
def test_comments_literals_and_escapes_still_go_to_the_java_parser(tmp_path, monkeypatch, source):
    monkeypatch.setattr(java_context, "select", lambda *a, **k: "java")
    monkeypatch.setattr(java_context, "_verified_bundle", lambda: b"bundle")
    monkeypatch.setattr(java_context, "capture", lambda argv, work, payload, read, *a, **k: read(BytesIO(b"0\tsample\t1\t1\n")))
    assert java_context.find_methods({"Probe.java": source}, ["sample"], tmp_path) == {"Probe.java": {"sample": [(1, 1)]}}


@pytest.mark.parametrize(("bundle_state", "strict", "launcher"), [
    ("valid", True, "jar"),
    ("absent", False, "source"),
    ("corrupt", False, "source"),
    ("stale", False, "source"),
    ("foreign_entry", False, "source"),
    ("legacy_incomplete", False, "source"),
    ("missing_class", False, "source"),
    ("replaced_class", False, "source"),
    ("absent", True, None),
    ("corrupt", True, None),
    ("missing_class", True, None),
])
def test_java_bundle_launch_policy(tmp_path, monkeypatch, bundle_state, strict, launcher):
    package = tmp_path / "installed"
    package.mkdir()
    parser = package / "JavaScope.java"
    parser.write_bytes(b"class JavaScope {}\n")
    jar = parser.with_suffix(".jar")
    if bundle_state == "corrupt":
        jar.write_bytes(b"broken ZIP")
    elif bundle_state != "absent":
        digest = hashlib.sha256(parser.read_bytes()).hexdigest()
        header = b"\xca\xfe\xba\xbe\x00\x00\x00\x3d"
        main_name, inner_name = "JavaScope.class", "JavaScope$Span.class"
        classes = {main_name: header + b"main", inner_name: header + b"inner"}
        manifest = {
            "schema": 1 if bundle_state == "legacy_incomplete" else 2,
            "release": 17,
            "source_sha256": "0" * 64 if bundle_state == "stale" else digest,
        }
        if bundle_state != "legacy_incomplete":
            manifest["classes"] = {name: hashlib.sha256(data).hexdigest() for name, data in classes.items()}
        with ZipFile(jar, "w") as archive:
            archive.writestr("META-INF/anaconda-java.json", json.dumps(manifest))
            archive.writestr(main_name, classes[main_name])
            if bundle_state not in {"legacy_incomplete", "missing_class"}:
                archive.writestr(inner_name, header + b"other" if bundle_state == "replaced_class" else classes[inner_name])
            if bundle_state == "foreign_entry":
                archive.writestr("META-INF/MANIFEST.MF", "Class-Path: external.jar\n")

    repo = tmp_path / "reviewed"
    repo.mkdir()
    (repo / jar.name).write_bytes(b"untrusted jar")
    monkeypatch.setattr(java_context, "_PARSER", parser)
    monkeypatch.setattr(java_context, "select", lambda *_args, **_kwargs: "trusted-java")
    monkeypatch.setenv("JAVA_TOOL_OPTIONS", "ignore-this-test-value")
    calls = []

    def capture(argv, work, payload, read, _deadline, **options):
        calls.append(argv)
        assert argv[:START] == ["trusted-java", *java_context._JVM]
        assert argv[START + 3:] == ["+", "c2FtcGxl"]
        assert payload == b"Y2xhc3MgUHJvYmUge30=\n"
        assert options["label"] == "Java"
        assert "JAVA_TOOL_OPTIONS" not in options["env"]
        if launcher == "jar":
            snapshot = Path(argv[START + 1])
            assert argv[START:START + 3] == ["-cp", str(snapshot), "JavaScope"]
            assert snapshot.parent == Path(work) and snapshot != jar
            assert snapshot.read_bytes() == jar.read_bytes()
        else:
            assert argv[START:START + 3] == ["--source", "17", str(parser)]
        return read(BytesIO(b"0\tsample\t1\t1\n"))

    monkeypatch.setattr(java_context, "capture", capture)
    results = java_context.find_methods({"Probe.java": "class Probe {}"}, {"sample"}, repo, require_bundle=strict)
    assert results == ({"Probe.java": {"sample": [(1, 1)]}} if launcher else None)
    assert len(calls) == bool(launcher)


@pytest.mark.skipif(not shutil.which("javac") or not shutil.which("java"), reason="JDK indisponível")
def test_compiled_java_bundle_selects_all_methods_without_wildcard_expansion(tmp_path, monkeypatch):
    package = tmp_path / "package"
    package.mkdir()
    parser = package / "JavaScope.java"
    parser.write_bytes(java_context._PARSER.read_bytes())
    subprocess.run([shutil.which("javac"), "-J-Xmx160m", "-J-XX:ActiveProcessorCount=2", "--release", "17",
                    "-encoding", "UTF-8", "-proc:none", "-d", str(package), str(parser)],
                   cwd=tmp_path, check=True, timeout=30)
    classes = {path.name: path.read_bytes() for path in sorted(package.glob("JavaScope*.class"))}
    with ZipFile(parser.with_suffix(".jar"), "w") as archive:
        archive.writestr("META-INF/anaconda-java.json", json.dumps({
            "schema": 2, "release": 17, "source_sha256": hashlib.sha256(parser.read_bytes()).hexdigest(),
            "classes": {name: hashlib.sha256(data).hexdigest() for name, data in classes.items()},
        }))
        for name, data in classes.items():
            archive.writestr(name, data)
    monkeypatch.setattr(java_context, "_PARSER", parser)
    repo = tmp_path / "reviewed"
    repo.mkdir()
    source = "package demo;\nclass Exemplo {\n    int a() { return 1; }\n    int a(int n) { return n; }\n}\n"
    result = java_context.find_methods({"Exemplo.java": source}, (), repo, require_bundle=True, all_methods=True)
    assert result == {"Exemplo.java": {"*": [(3, 3), (4, 4)], "-": [(1, 1)]}}


def test_java_runtime_without_historical_symbols_falls_back_to_the_packaged_parser(tmp_path, monkeypatch):
    """A modular runtime may provide javac APIs but omit the JDK release archive."""
    runtime = tmp_path / "runtime"
    java = runtime / "bin" / "java"
    java.parent.mkdir(parents=True)
    java.touch()
    library = runtime / "lib"
    library.mkdir()
    (library / "modules").touch()
    monkeypatch.setattr(java_context, "select", lambda *_args, **_kwargs: str(java))
    monkeypatch.setattr(java_context, "_verified_bundle", lambda: None)
    calls = []

    def capture(argv, work, payload, read, _deadline, **options):
        assert argv[:START] == [str(java), *java_context._JVM]
        if not calls:
            classes = str(Path(work) / "classes")
            parser = Path(work) / "JavaScope.java"
            assert parser.read_bytes() == java_context._PARSER.read_bytes() and payload == b""
            assert argv[START:] == [
                "--module", "jdk.compiler/com.sun.tools.javac.Main", "-source", "17", "-target", "17",
                "-Xlint:-options", "-encoding", "UTF-8", "-proc:none", "-implicit:none",
                "-classpath", classes, "-d", classes, str(parser),
            ]
        calls.append(argv[START:])
        return read(BytesIO(b""))

    monkeypatch.setattr(java_context, "capture", capture)
    sources = {"Sample.java": "class Sample { int sum() { return 1; } }"}
    repo = tmp_path / "repo"
    assert java_context.find_methods(sources, {"sum"}, repo, require_bundle=True) is None
    closures = java_context.find_closures([(sources["Sample.java"], "sum")], repo, require_bundle=True)
    assert closures == [java_context.ClosureResult()]
    assert calls == []

    java_context.find_methods(sources, {"sum"}, repo)
    java_context.find_closures([(sources["Sample.java"], "sum")], repo)
    assert len(calls) == 3
    method = [str(java_context._PARSER), "+", "c3Vt"]
    assert calls[1:] == [method, [str(java_context._PARSER), "--closure-deps"]]
    (library / "ct.sym").touch()
    java_context.find_methods(sources, {"sum"}, repo)
    assert calls[3:] == [["--source", "17", *method]]


SOURCE = "package demo;\nclass Exemplo {\n    int a() { return b(); }\n    int b() { return 1; }\n}\n"
needs_jdk = pytest.mark.skipif(not shutil.which("javac") or not shutil.which("java"), reason="JDK indisponível")


@pytest.fixture
def fresh(monkeypatch):
    """An installation from the source: no packaged bundle and nothing compiled yet in this process."""
    monkeypatch.setattr(java_context, "_verified_bundle", lambda: None)
    monkeypatch.setattr(java_context, "_COMPILED", {})


@pytest.mark.parametrize("archive", [True, False])
def test_runtime_with_compiler_module_reuses_the_classes_without_javac(tmp_path, monkeypatch, fresh, archive):
    java = tmp_path / "bin" / "java"
    java.parent.mkdir()
    java.touch()
    library = tmp_path / "lib"
    library.mkdir()
    (library / "modules").touch()
    if archive:
        (library / "ct.sym").touch()
    monkeypatch.setattr(java_context, "select", lambda *_args, **_kwargs: str(java))
    calls = []

    def capture(argv, work, payload, read, _deadline, **options):
        assert argv[0] == str(java)
        calls.append(argv[START])
        if argv[START] == "--module":
            assert argv[START + 1] == "jdk.compiler/com.sun.tools.javac.Main"
            if archive:
                assert argv[START + 2:START + 4] == ["--release", "17"]
            else:
                assert argv[START + 2:START + 6] == ["-source", "17", "-target", "17"]
            assert "-proc:none" in argv and "-implicit:none" in argv
            assert payload == b"" and Path(argv[-1]).read_bytes() == java_context._PARSER.read_bytes()
            classes = Path(argv[argv.index("-d") + 1])
            assert classes == Path(argv[argv.index("-classpath") + 1])
            assert not list(classes.iterdir())
            (classes / "JavaScope.class").write_bytes(b"\xca\xfe\xba\xbe\x00\x00\x00\x3d")
            return None
        assert argv[START] == "-cp"
        with ZipFile(argv[START + 1]) as jar:
            assert jar.namelist() == ["JavaScope.class"]
        return read(BytesIO(b""))

    monkeypatch.setattr(java_context, "capture", capture)
    java_context.find_methods({"Exemplo.java": SOURCE}, ("a",), tmp_path)
    java_context.find_closures([(SOURCE, "a")], tmp_path)
    # A compiled cache entry is never a substitute for a verified distribution.
    assert java_context.find_methods({"Exemplo.java": SOURCE}, ("a",), tmp_path, require_bundle=True) is None
    assert calls == ["--module", "-cp", "-cp"]


@needs_jdk
def test_the_parser_is_compiled_once_per_process(tmp_path, monkeypatch, fresh):
    calls, original = [], java_context.capture

    def capture(argv, work, *args, **options):
        calls.append((Path(argv[0]).stem, argv[START:START + 1], Path(work)))
        return original(argv, work, *args, **options)

    monkeypatch.setattr(java_context, "capture", capture)
    for _ in range(2):
        assert java_context.find_methods({"Exemplo.java": SOURCE}, ("a",), tmp_path)["Exemplo.java"]["a"] == [(3, 3)]
        assert set(java_context.find_closures([(SOURCE, "a")], tmp_path)[0].rows) >= {3, 4}
    assert [(name, options) for name, options, _ in calls] == [("javac", ["--release"])] + [("java", ["-cp"])] * 4
    assert len(java_context._COMPILED) == 1 and all(java_context._COMPILED.values())
    assert not any(work.exists() for *_, work in calls)  # the classes only stay in memory


@needs_jdk
def test_the_compiled_parser_answers_like_the_source(tmp_path, monkeypatch, fresh):
    def answers():
        return (java_context.find_methods({"Exemplo.java": SOURCE}, (), tmp_path, all_methods=True),
                java_context.find_closures([(SOURCE, "a"), (SOURCE, "falta")], tmp_path))

    compiled = answers()
    monkeypatch.setattr(java_context, "_compiled_bundle", lambda _: None)
    assert compiled == answers()


@needs_jdk
def test_a_reviewed_repository_cannot_provide_the_classes(tmp_path, monkeypatch, fresh):
    repo = tmp_path / "reviewed"
    repo.mkdir()
    (repo / "JavaScope.java").write_text("class JavaScope { broken", encoding="utf-8")
    monkeypatch.chdir(repo)
    monkeypatch.setenv("CLASSPATH", str(repo))
    monkeypatch.setenv("JDK_JAVAC_OPTIONS", "-d /nonexistent")
    assert java_context.find_methods({"Exemplo.java": SOURCE}, ("b",), repo)["Exemplo.java"]["b"] == [(4, 4)]
    assert len(java_context._COMPILED) == 1 and all(java_context._COMPILED.values())


@pytest.mark.parametrize("missing", ["javac", "ct.sym", "failure", "foreign class", "invalid bytecode", "no entry point"])
def test_without_a_compiler_the_source_still_runs(tmp_path, monkeypatch, fresh, missing):
    runtime = tmp_path / "jdk"
    for path in ("bin/java", "bin/javac", "lib/ct.sym", "lib/modules"):
        if not path.endswith("/" + missing):
            (runtime / path).parent.mkdir(parents=True, exist_ok=True)
            (runtime / path).touch()
    monkeypatch.setattr(java_context, "select", lambda *_args, **_kwargs: str(runtime / "bin" / "java"))
    calls = []

    def capture(argv, work, payload, read, _deadline, **options):
        calls.append(Path(argv[0]).name)
        if argv[0].endswith("javac") or "--module" in argv:
            if missing in {"failure", "javac", "ct.sym"}:
                raise java_context.ProviderError("provider_error", "x")
            classes = Path(argv[argv.index("-d") + 1])
            if missing == "no entry point":
                (classes / "JavaScope$Inner.class").write_bytes(b"\xca\xfe\xba\xbe\x00\x00\x00\x3d")
            else:
                (classes / "JavaScope.class").write_bytes(b"x" if missing == "invalid bytecode" else b"\xca\xfe\xba\xbe\x00\x00\x00\x3d")
                if missing == "foreign class":
                    (classes / "Outra.class").write_bytes(b"x")
            return None
        assert argv[-3 if "+" in argv else -2] == str(java_context._PARSER)
        return read(BytesIO(b""))

    monkeypatch.setattr(java_context, "capture", capture)
    for _ in range(2):
        java_context.find_methods({"Exemplo.java": SOURCE}, ("a",), tmp_path)
    compiler = "java" if missing in {"javac", "ct.sym"} else "javac"
    assert calls == [compiler, "java", "java"]  # one attempt per process
