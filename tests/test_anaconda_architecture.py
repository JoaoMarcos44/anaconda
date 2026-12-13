"""Offline architecture inventory and imports from synthetic Git repositories."""
import os
import subprocess

import pytest

from anaconda_harness import architecture, snapshot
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
def repo(tmp_path, monkeypatch):
    for key in tuple(os.environ):
        if key.upper().startswith("GIT_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_TERMINAL_PROMPT", "0")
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

    result = architecture.module_graph(repo, "src", tmp_path / "unused-ledger")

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
    assert result == architecture.module_graph(repo, "src", tmp_path / "unused-ledger")


def test_complete_eligible_directory_map_and_bounded_python_batch(repo, tmp_path, monkeypatch):
    for name in ("a.py", "b.py", "c.py"):
        write(repo, "src/pkg/" + name, "pass\n")
    write(repo, "src/ui/app.js", "source not read\n")
    commit(repo)
    monkeypatch.setattr(snapshot, "MAX_FILES", 2)

    result = architecture.module_graph(repo, "src", tmp_path / "ledger")

    coverage = result["coverage"]
    assert coverage["eligible_files"] == 4 and coverage["eligible_python"] == 3
    assert coverage["analyzed_python"] == 2 and coverage["not_read_python"] == 1
    assert coverage["non_python"] == 1 and coverage["skipped"]["file_limit"] == 1
    directories = {item["path"]: item for item in result["directories"]}
    assert directories["src"]["subtree_files"] == 4
    assert directories["src"]["subtree_python"] == 3
    assert directories["src/pkg"]["direct_files"] == 3
    assert directories["src/ui"]["direct_files"] == 1
    assert sum(item["status"] == "not_read" for item in result["modules"]) == 1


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
    result = architecture.module_graph(repo, "src", profile)

    assert requests and all(blocked_oid not in request for request in requests)
    assert result["coverage"]["skipped"]["policy"] == 1
    assert result["coverage"]["eligible_files"] == 1
    assert "blocked.py" not in str(result) and "BLOCKED_CONTENT_MARKER" not in str(result)
    assert not result["edges"]
    with pytest.raises(ValueError, match="política"):
        architecture.module_graph(repo, ".", profile)


def test_duplicate_module_names_are_not_resolved_arbitrarily(repo, tmp_path):
    write(repo, "src/pkg.py", "pass\n")
    write(repo, "src/pkg/__init__.py", "pass\n")
    write(repo, "src/consumer.py", "import pkg\n")
    commit(repo)

    result = architecture.module_graph(repo, "src", tmp_path / "ledger")

    assert not result["edges"]
    assert result["coverage"]["ambiguous_imports"] == 1


def test_binary_and_oversized_files_are_reported_as_omissions(repo, tmp_path):
    write(repo, "src/invalid.py", b"\x00binary")
    write(repo, "src/large.py", "x" * (snapshot.MAX_FILE_BYTES + 1))
    write(repo, "src/ok.py", "pass\n")
    commit(repo)

    result = architecture.module_graph(repo, "src", tmp_path / "ledger")

    assert result["coverage"]["eligible_python"] == 2
    assert result["coverage"]["analyzed_python"] == 1
    assert result["coverage"]["not_read_python"] == 1
    assert result["coverage"]["skipped"]["binary"] == 1
    assert result["coverage"]["skipped"]["file_size"] == 1


def test_graph_is_pinned_to_one_commit_if_head_moves(repo, tmp_path, monkeypatch):
    write(repo, "src/a.py", "import src.b\n")
    write(repo, "src/b.py", "pass\n")
    first = commit(repo)
    original = snapshot.read_inventory

    def advance(index, paths):
        write(repo, "src/a.py", "pass\n")
        commit(repo)
        return original(index, paths)

    monkeypatch.setattr(snapshot, "read_inventory", advance)
    result = architecture.module_graph(repo, "src", tmp_path / "ledger")

    assert result["commit"] == first
    assert {"source": "src/a.py", "target": "src/b.py"} in result["edges"]
    assert git(repo, "rev-parse", "HEAD") != first


def test_relative_parent_import_stays_in_package_while_absolute_aliases_remain_ambiguous():
    files = {"loja/sub/a.py": "from ..taxa import valor\nimport loja.taxa\n",
             "loja/taxa.py": "valor = 1\n", "src/loja/taxa.py": "valor = 2\n"}
    graph = architecture.analyze_imports(list(files), files, ".")
    assert [(edge["source"], edge["target"]) for edge in graph["edges"]] == [("loja/sub/a.py", "loja/taxa.py")]
    assert graph["coverage"]["ambiguous_imports"] == 1
