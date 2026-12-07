import subprocess

from anaconda_harness import cli
from anaconda_harness.integrity import verify_seal
from anaconda_harness.triage import AstCache


def repository(tmp_path, files):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
    for name, source in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(source.encode("utf-8"))
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=Fixture",
                    "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false",
                    "-c", "core.hooksPath=", "commit", "-qm", "fixture"], check=True, capture_output=True)
    return repo


def analyze(repo, profile, capsys, *extra, cache=None):
    result = []
    args = ["--repo", str(repo), "--scope", "src", "--authorized", "--ledger-dir", str(profile),
            "--analyze", *extra]
    code = cli.main(args, ast_cache=cache, on_json=result.append)
    output = capsys.readouterr()
    assert code == 0, output.err
    return result[0]


def test_python_decision_convention_counts_independent_constructs(tmp_path, capsys):
    source = '''raise RuntimeError("This file must never be executed")
def straight():
    return 0

def branches(a, b, c, xs):
    if a and b or c:
        pass
    elif b:
        pass
    while c:
        break
    for x in xs:
        pass
    try:
        pass
    except ValueError:
        pass
    except TypeError:
        pass
    assert a
    v = 1 if a else 2
    return [x for x in xs if a for y in xs if b and c]

def cases(value, enabled):
    match value:
        case 0:
            pass
        case x if x and enabled:
            pass
        case _:
            pass

def capture_only(value):
    match value:
        case captured:
            pass

async def asynchronous(items):
    async for item in items:
        pass
    async with items:
        pass
    try:
        pass
    except* ValueError:
        pass
    except* TypeError:
        pass
'''
    repo = repository(tmp_path, {"src/decisions.py": source})
    report = analyze(repo, tmp_path / "profile", capsys)
    metrics = report["cyclomatic_complexity"]
    assert metrics["convention"] == "python-ast-v1"
    assert metrics["total"] == 5 and metrics["omitted"] == 0 and metrics["limit"] == 128
    assert {item["name"]: item["complexity"] for item in metrics["functions"]} == {
        "straight": 1, "branches": 16, "cases": 4, "capture_only": 1, "asynchronous": 4,
    }
    assert [f["rule_id"] for f in report["findings"]] == ["ANA104"]
    assert report["resource_usage"]["provider_calls"] == 0
    assert verify_seal(report)["status"] == "verified"


def test_scopes_and_physical_lines_exclude_decorators_defaults_and_nested_bodies(tmp_path, capsys):
    source = '''class Service:
    @decorator(1 if guard else 0)
    async def serve(self, a):
        note = "before after"
        if a:
            pass
        def nested(v=(1 if a else 0)):
            if v:
                pass
            return (lambda x: 1 if x else 0)(v)
        class Local:
            if a:
                pass
            def operation(self):
                return [i for i in range(3) if i]
        return note
'''.replace("\n", "\r\n")
    repo = repository(tmp_path, {"src/scopes.py": source})
    report = analyze(repo, tmp_path / "profile", capsys)
    rows = {item["name"]: item for item in report["cyclomatic_complexity"]["functions"]}
    assert {name: row["complexity"] for name, row in rows.items()} == {
        "Service.serve": 2, "Service.serve.nested": 2, "Service.serve.Local.operation": 3,
    }
    lines = source.replace("\r\n", "\n").split("\n")
    for name, definition, final in (
        ("Service.serve", "    async def serve(self, a):", "        return note"),
        ("Service.serve.nested", "        def nested(v=(1 if a else 0)):",
         "            return (lambda x: 1 if x else 0)(v)"),
        ("Service.serve.Local.operation", "            def operation(self):",
         "                return [i for i in range(3) if i]"),
    ):
        row = rows[name]
        assert row["path"] == "src/scopes.py"
        assert row["line"] == lines.index(definition) + 1
        assert row["end_line"] == lines.index(final) + 1
        assert row["physical_lines"] == row["end_line"] - row["line"] + 1
        assert row["name_truncated"] is False


def test_only_selected_authorized_committed_files_and_cached_asts_are_used(tmp_path, capsys):
    repo = repository(tmp_path, {
        "src/allowed.py": "def committed():\n    if True: pass\n",
        "src/denied.py": "def denied():\n    if True: pass\n",
        "src/private.py": 'password = "fixture-sensitive-value"\ndef private(): pass\n',
        "src/bad.py": "def incomplete(:\n",
        "outside.py": "def outside(): pass\n",
    })
    profile = tmp_path / "profile"
    result = []
    code = cli.main(["--repo", str(repo), "--authorized", "--set-policy", "--allow-path", "src", "--deny-path",
                     "src/denied.py", "--send-mode", "deny", "--ledger-dir", str(profile)], on_json=result.append)
    assert code == 0, capsys.readouterr().err
    (repo / "src/allowed.py").write_text("def working_tree_only(): pass\n", encoding="utf-8")
    cache = AstCache()
    first = analyze(repo, profile, capsys, cache=cache)
    second = analyze(repo, profile, capsys, cache=cache)
    empty = analyze(repo, profile, capsys, "--review-bytes", "0", cache=cache)
    assert first["cyclomatic_complexity"] == second["cyclomatic_complexity"]
    assert second["resource_usage"]["ast_cache_hits"] >= 1
    assert first["coverage"]["scanned"] == ["src/allowed.py"]
    assert [(row["path"], row["name"], row["complexity"]) for row in
            first["cyclomatic_complexity"]["functions"]] == [("src/allowed.py", "committed", 2)]
    assert first["coverage"]["skipped"]["syntax_error"] == 1
    assert first["coverage"]["skipped"]["privacy"] == 1
    assert empty["coverage"]["scanned"] == []
    assert empty["cyclomatic_complexity"]["functions"] == []
    assert empty["cyclomatic_complexity"]["total"] == empty["cyclomatic_complexity"]["omitted"] == 0


def test_identical_cached_blobs_keep_separate_paths_and_respect_partial_budget(tmp_path, capsys):
    source = "def shared(value):\n    if value: return 1\n    return 0\n"
    repo = repository(tmp_path, {"src/a.py": source, "src/b.py": source})
    profile = tmp_path / "profile"
    report = analyze(repo, profile, capsys)
    assert report["resource_usage"]["ast_cache_hits"] == 1
    assert [(row["path"], row["name"], row["complexity"]) for row in
            report["cyclomatic_complexity"]["functions"]] == [
        ("src/a.py", "shared", 2), ("src/b.py", "shared", 2),
    ]
    limited = analyze(repo, profile, capsys, "--review-bytes", str(len(source.encode("utf-8"))))
    assert limited["read_count"] == 2 and len(limited["coverage"]["scanned"]) == 1
    assert [row["path"] for row in limited["cyclomatic_complexity"]["functions"]] == limited["coverage"]["scanned"]
    assert limited["cyclomatic_complexity"]["total"] == 1


def test_output_is_bounded_and_highest_complexities_are_retained(tmp_path, capsys):
    source = "".join(f"def case_{i:03}(): pass\n" for i in range(134))
    source += "def case_134():\n    if True:\n        if True:\n            pass\n"
    long_name = "z" * 300
    source += f"def {long_name}():\n    if True: pass\n"
    repo = repository(tmp_path, {"src/many.py": source})
    report = analyze(repo, tmp_path / "profile", capsys)
    metrics = report["cyclomatic_complexity"]
    assert metrics["total"] == 136 and metrics["omitted"] == 8
    assert len(metrics["functions"]) == metrics["limit"] == 128
    assert [(row["name"], row["complexity"]) for row in metrics["functions"][:1]] == [("case_134", 3)]
    long_row = metrics["functions"][1]
    assert long_row["complexity"] == 2 and long_row["name_truncated"] is True
    assert len(long_row["name"]) <= 240
    assert [row["name"] for row in metrics["functions"][2:]] == [f"case_{i:03}" for i in range(126)]
