"""Offline architecture inventory and imports from synthetic Git repositories."""
import subprocess

import pytest

from anaconda_harness import architecture, project_graph, snapshot
from anaconda_harness.policy import set_policy


def git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    ).stdout.decode("ascii").strip()


def write(repo, name, text):
    path = repo.joinpath(*name.split("/"))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8") if isinstance(text, str) else text)


def commit(repo):
    git(repo, "add", "--all")
    git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
        "-c", "commit.gpgsign=false", "-c", "core.hooksPath=", "commit", "-qm", "fixture")
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "core.autocrlf", "false")
    return repo


def test_graph_resolves_absolute_relative_and_from_import_without_running_code(repo, tmp_path):
    sentinel = tmp_path / "must-not-execute"
    write(repo, "src/pkg/__init__.py", "# package\n")
    write(repo, "src/pkg/a.py", "from . import b\nimport pkg.c\nfrom pkg.service import Service\n"
          f"open({str(sentinel)!r}, 'w').write('PRIVATE_SOURCE_MARKER')\n")
    write(repo, "src/pkg/b.py", "from .nested import child\n")
    write(repo, "src/pkg/c.py", "pass\n")
    write(repo, "src/pkg/service.py", "class Service: pass\n")
    write(repo, "src/pkg/nested/__init__.py", "# nested\n")
    write(repo, "src/pkg/nested/child.py", "from .. import c\n")
    write(repo, "src/pkg/broken.py", "def BROKEN_SOURCE_MARKER(:\n")
    write(repo, "src/ui/app.js", "// NOT_PYTHON_MARKER\n")
    write(repo, "outside.py", "# OUTSIDE_SCOPE_MARKER\n")
    revision = commit(repo)

    result = project_graph.module_graph(repo, "src", tmp_path / "unused-ledger")

    assert result["mode"] == "offline_architecture"
    assert result["repository"] == str(repo.resolve())
    assert result["commit"] == revision and result["scope"] == "src"
    assert result["coverage"]["eligible_files"] == 9
    assert result["coverage"]["eligible_python"] == 8
    assert result["coverage"]["analyzed_python"] == 7
    assert result["coverage"]["syntax_errors"] == 1
    assert result["coverage"]["non_python"] == 1
    modules = {item["path"]: item for item in result["modules"]}
    assert modules["src/pkg/a.py"]["module"] == "src.pkg.a"
    assert modules["src/pkg/broken.py"]["status"] == "syntax_error"
    edges = {(edge["source"], edge["target"]) for edge in result["edges"]}
    assert {
        ("src/pkg/a.py", "src/pkg/b.py"), ("src/pkg/a.py", "src/pkg/c.py"),
        ("src/pkg/a.py", "src/pkg/service.py"),
        ("src/pkg/b.py", "src/pkg/nested/child.py"),
        ("src/pkg/nested/child.py", "src/pkg/c.py"),
    } <= edges
    assert not any("outside.py" in edge for edge in edges)
    assert not sentinel.exists()
    assert all(marker not in str(result) for marker in (
        "PRIVATE_SOURCE_MARKER", "BROKEN_SOURCE_MARKER", "NOT_PYTHON_MARKER", "OUTSIDE_SCOPE_MARKER"))
    assert not (tmp_path / "unused-ledger").exists()
    assert result == project_graph.module_graph(repo, "src", tmp_path / "unused-ledger")


def test_every_python_file_of_the_scope_is_analyzed_whatever_one_capture_holds(repo, tmp_path, monkeypatch):
    for name in ("a.py", "b.py", "c.py"):
        write(repo, "src/pkg/" + name, "pass\n")
    write(repo, "src/ui/app.js", "source not read\n")
    commit(repo)
    monkeypatch.setattr(snapshot, "MAX_FILES", 2)

    result = project_graph.module_graph(repo, "src", tmp_path / "ledger")

    coverage = result["coverage"]
    assert coverage["eligible_files"] == 4 and coverage["eligible_python"] == 3
    assert coverage["analyzed_python"] == 3 and coverage["not_read_python"] == 0
    assert coverage["non_python"] == 1 and not coverage["skipped"]
    directories = {item["path"]: item for item in result["directories"]}
    assert directories["src"]["subtree_files"] == 4
    assert directories["src"]["subtree_python"] == 3
    assert directories["src/pkg"]["direct_files"] == 3
    assert directories["src/ui"]["direct_files"] == 1
    assert all(item["status"] == "parsed" for item in result["modules"])


@pytest.mark.parametrize("reason", ["time_limit", "total_size"])
def test_files_that_were_not_read_are_counted(repo, tmp_path, monkeypatch, reason):
    for name in "abcd":
        write(repo, f"src/{name}.py", "import src.a\n")
    commit(repo)
    original = snapshot.scan

    def slow(*args):
        for number, item in enumerate(original(*args)):
            if number == 2:
                raise ValueError("Git operation timed out")
            yield item

    if reason == "time_limit":
        monkeypatch.setattr(snapshot, "scan", slow)
    else:
        monkeypatch.setattr(project_graph, "_MOST_BYTES", 14)
    coverage = project_graph.module_graph(repo, "src", tmp_path / "ledger")["coverage"]
    assert coverage["analyzed_python"] == 2 and coverage["not_read_python"] == 2 and coverage["skipped"] == {reason: 2}


def test_a_cycle_of_the_loading_is_told_from_one_inside_functions(repo, tmp_path):
    write(repo, "src/__init__.py", "")
    write(repo, "src/a.py", "import src.b\n")
    write(repo, "src/b.py", "try:\n    import src.c\nexcept ImportError:\n    pass\n")
    write(repo, "src/c.py", "import src.a\nimport src.d\n")
    write(repo, "src/d.py", "import src.c\n")
    write(repo, "src/x.py", "import src.y\n")
    write(repo, "src/y.py", "def f():\n    import src.x\n\n\nclass K:\n    pass\n")
    write(repo, "src/m.py", "import src.n\n")
    write(repo, "src/n.py", "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    import src.m\nelse:\n    import src.x\n")
    commit(repo)
    result = project_graph.module_graph(repo, "src", tmp_path / "ledger")
    assert result["import_cycles"] == {"loading": [{"path": ["src/c.py", "src/d.py"], "files": 4}], "deferred": 2}
    assert {"source": "src/y.py", "target": "src/x.py", "deferred": True} in result["edges"]
    assert {"source": "src/n.py", "target": "src/x.py"} in result["edges"]


def test_the_shortest_cycle_of_random_graphs():
    import random

    from anaconda_harness.dependencies import adjacency, shortest_cycle, topology
    rng = random.Random(23)
    for _ in range(300):
        names = [f"n{i}" for i in range(rng.randrange(2, 9))]
        graph = adjacency(names, [{"source": a, "target": b} for a in names for b in names if rng.random() < .22])
        for group in topology(graph)["cycles"]:
            cycle = shortest_cycle(graph, group)
            assert set(cycle) <= set(group) and len(set(cycle)) == len(cycle)
            assert all(b in graph[a] for a, b in zip(cycle, cycle[1:] + cycle[:1]))
            reach, length = {(a, b) for a in names for b in graph[a]}, 1
            step = set(reach)
            while not any(a == b and a in group for a, b in step):
                step, length = {(a, d) for a, b in step for c, d in reach if b == c}, length + 1
            assert len(cycle) == length


def test_policy_filter_precedes_blob_metadata_and_read(repo, tmp_path, monkeypatch):
    write(repo, "src/public.py", "import src.private.blocked\n")
    write(repo, "src/private/blocked.py", "BLOCKED_CONTENT_MARKER = 1\n")
    commit(repo)
    blocked_oid = git(repo, "rev-parse", "HEAD:src/private/blocked.py").encode("ascii")
    profile = tmp_path / "profile"
    set_policy(profile, repo, ["src"], ["src/private"], False)
    original = snapshot._run
    requests = []

    def record(repo_path, args, env, deadline, data=None):
        if args and args[0] == "cat-file":
            requests.append(data)
        return original(repo_path, args, env, deadline, data)

    monkeypatch.setattr(snapshot, "_run", record)
    result = project_graph.module_graph(repo, "src", profile)

    assert requests and all(blocked_oid not in request for request in requests)
    assert result["coverage"]["skipped"]["policy"] == 1
    assert result["coverage"]["eligible_files"] == 1
    assert "blocked.py" not in str(result) and "BLOCKED_CONTENT_MARKER" not in str(result)
    assert not result["edges"]
    with pytest.raises(ValueError, match="política"):
        project_graph.module_graph(repo, ".", profile)


def test_duplicate_module_names_are_not_resolved_arbitrarily(repo, tmp_path):
    write(repo, "src/pkg.py", "pass\n")
    write(repo, "src/pkg/__init__.py", "pass\n")
    write(repo, "src/consumer.py", "import pkg\n")
    commit(repo)

    result = project_graph.module_graph(repo, "src", tmp_path / "ledger")

    assert not result["edges"]
    assert result["coverage"]["ambiguous_imports"] == 1


def test_binary_and_oversized_files_are_reported_as_omissions(repo, tmp_path):
    write(repo, "src/invalid.py", b"\x00binary")
    write(repo, "src/large.py", "x" * (snapshot.MAX_FILE_BYTES + 1))
    write(repo, "src/huge.py", "x" * (1024 * 1024 + 1))
    write(repo, "src/ok.py", "pass\n")
    commit(repo)

    result = project_graph.module_graph(repo, "src", tmp_path / "ledger")

    # A file too large for a prompt is still read here. One above 1 MiB is not.
    assert result["coverage"]["eligible_python"] == 3
    assert result["coverage"]["analyzed_python"] == 2
    assert result["coverage"]["not_read_python"] == 1
    assert result["coverage"]["skipped"] == {"binary": 1, "file_size": 1}


def test_graph_is_pinned_to_one_commit_if_head_moves(repo, tmp_path, monkeypatch):
    write(repo, "src/a.py", "import src.b\n")
    write(repo, "src/b.py", "pass\n")
    first = commit(repo)
    original = snapshot.scan

    def advance(*args):
        write(repo, "src/a.py", "pass\n")
        commit(repo)
        return original(*args)

    monkeypatch.setattr(snapshot, "scan", advance)
    result = project_graph.module_graph(repo, "src", tmp_path / "ledger")

    assert result["commit"] == first
    assert {"source": "src/a.py", "target": "src/b.py"} in result["edges"]
    assert git(repo, "rev-parse", "HEAD") != first


def test_relative_parent_import_stays_in_package_while_absolute_aliases_remain_ambiguous():
    files = {"loja/sub/a.py": "from ..taxa import valor\nimport loja.taxa\n",
             "loja/taxa.py": "valor = 1\n", "src/loja/taxa.py": "valor = 2\n"}
    graph = architecture.analyze_imports(list(files), files, ".")
    assert [(edge["source"], edge["target"]) for edge in graph["edges"]] == [("loja/sub/a.py", "loja/taxa.py")]
    assert graph["coverage"]["ambiguous_imports"] == 1


def _graph(edges, *, cycles=(), deferred=0):
    names = sorted({name for edge in edges for name in edge})
    return {"scope": "src", "commit": "a" * 40, "directories": [{"path": f"d{n}", "direct_files": 1} for n in range(50)],
            "edges": [{"source": a, "target": b} for a, b in edges], "topology": {"dependency_order": [[name] for name in names]},
            "import_cycles": {"loading": [{"path": list(path), "files": files} for path, files in cycles], "deferred": deferred},
            "coverage": {"eligible_python": len(names), "analyzed_python": len(names)}, "other_languages": project_graph.NO_LINKS}


def _text(blocks):
    from anaconda_harness import theme
    return theme.render_text(blocks, theme.Mode(rich=False, width=200))


def test_the_screen_sums_up_a_large_graph_and_a_pipe_gets_all_of_it(monkeypatch):
    from anaconda_harness import architecture_view
    monkeypatch.setenv("ANACONDA_LANG", "en")
    graph = _graph([(f"m{n:02}.py", "base.py") for n in range(60)] + [("m00.py", "m01.py")],
                   cycles=[(("a.py", "b.py"), 5)] + [(("c.py",), 1)] * 11, deferred=1)
    short, full = _text(architecture_view.blocks(graph)), _text(architecture_view.blocks(graph, full=True))
    assert "61 links between 61 files" in short and "base.py  (imported by 60 files)" in short and "m00.py  (imports 2 files)" in short
    assert "m59.py" not in short and "d49" not in short and "… and 10 more" in short and "61 components." in short
    assert "a.py" in short and "(in a group of 5 files)" in short and "… and 2 more" in short and "1 cycle only exists because" in short
    assert "m59.py" in full and "d49" in full and "links between" not in full and full.count("c.py") == 22


def test_a_small_graph_lists_everything(monkeypatch):
    from anaconda_harness import architecture_view
    monkeypatch.setenv("ANACONDA_LANG", "pt")
    text = _text(architecture_view.blocks(_graph([("a.py", "b.py")])))
    assert "a.py" in text and "nenhuma" in text.split("Dependências circulares")[1] and "ligações" not in text


def test_a_project_in_no_known_language_says_so_and_skips_empty_levels(monkeypatch):
    from anaconda_harness import architecture_view
    monkeypatch.setenv("ANACONDA_LANG", "en")
    graph = architecture.analyze_imports(["a/b/c.sql"], {}, ".") | {
        "scope": ".", "commit": "a" * 40, "directories": project_graph._directories(["a/b/c.sql"]),
        "topology": {"dependency_order": []}, "import_cycles": {"loading": [], "deferred": 0}, "other_languages": project_graph.NO_LINKS}
    text = _text(architecture_view.blocks(graph))
    assert "a/b  (1 direct file)" in text and "(0 " not in text and "This scope has no files in the languages that the map covers" in text and "Circular" not in text
    assert "(0 direct files)" in _text(architecture_view.blocks(graph, full=True))


def test_a_package_that_imports_its_modules_is_no_cycle(repo, tmp_path):
    write(repo, "src/pkg/__init__.py", "from . import a, json\nfrom pkg import typing\n")
    write(repo, "src/pkg/a.py", "from .b import x\n")
    write(repo, "src/pkg/b.py", "from .a import y\nfrom . import json\nimport json as library\n")
    write(repo, "src/pkg/json.py", "import json\nimport logging\n")
    write(repo, "src/pkg/typing.py", "import typing\n")
    commit(repo)
    for scope in ("src", "src/pkg"):
        result = project_graph.module_graph(repo, scope, tmp_path / "ledger")
        edges = {(edge["source"], edge["target"]) for edge in result["edges"]}
        assert ("src/pkg/__init__.py", "src/pkg/json.py") in edges and ("src/pkg/b.py", "src/pkg/json.py") in edges
        assert not any(source == target for source, target in edges)
        # The group has the package too: it loads `a`, and `from . import` in `b` asks the package back.
        assert result["import_cycles"] == {"loading": [{"path": ["src/pkg/a.py", "src/pkg/b.py"], "files": 3}], "deferred": 0}


def test_a_file_that_imports_itself_is_a_cycle(repo, tmp_path):
    write(repo, "src/pkg/__init__.py", "from . import a, total\ntotal = 1\n")  # `total` is no file: the package asks itself
    write(repo, "src/pkg/a.py", "import pkg.a\n")
    write(repo, "src/random.py", "import random\n")  # `src` is a source root: this file hides the one of the library
    commit(repo)
    result = project_graph.module_graph(repo, "src", tmp_path / "ledger")
    assert sorted(item["path"] for item in result["import_cycles"]["loading"]) == [
        ["src/pkg/__init__.py"], ["src/pkg/a.py"], ["src/random.py"]]
