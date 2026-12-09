"""Exercise the bundled Java launcher without running an external process."""
import hashlib
from io import BytesIO
import json
from pathlib import Path
from zipfile import ZipFile

import pytest

from anaconda_harness import java_context


@pytest.mark.parametrize(("bundle_state", "strict", "launcher"), [
    ("valid", True, "jar"),
    ("absent", False, "source"),
    ("corrupt", False, "source"),
    ("stale", False, "source"),
    ("foreign_entry", False, "source"),
    ("absent", True, None),
    ("corrupt", True, None),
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
        with ZipFile(jar, "w") as archive:
            archive.writestr("META-INF/anaconda-java.json", json.dumps({
                "schema": 1, "release": 17, "source_sha256": "0" * 64 if bundle_state == "stale" else digest,
            }))
            archive.writestr("JavaScope.class", b"\xca\xfe\xba\xbe\x00\x00\x00\x3d")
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
        assert argv[:4] == ["trusted-java", "-Xms16m", "-Xmx160m", "-XX:ActiveProcessorCount=2"]
        assert argv[7:] == ["+", "c2FtcGxl"]
        assert payload == b"Y2xhc3MgUHJvYmUge30=\n"
        assert options["label"] == "Java"
        assert "JAVA_TOOL_OPTIONS" not in options["env"]
        if launcher == "jar":
            snapshot = Path(argv[5])
            assert argv[4:7] == ["-cp", str(snapshot), "JavaScope"]
            assert snapshot.parent == Path(work) and snapshot != jar
            assert snapshot.read_bytes() == jar.read_bytes()
        else:
            assert argv[4:7] == ["--source", "17", str(parser)]
        return read(BytesIO(b"0\tsample\t1\t1\n"))

    monkeypatch.setattr(java_context, "capture", capture)
    results = java_context.find_methods({"Probe.java": "class Probe {}"}, {"sample"}, repo, require_bundle=strict)
    assert results == ({"Probe.java": {"sample": [(1, 1)]}} if launcher else None)
    assert len(calls) == bool(launcher)
