"""Bounded repository discovery against synthetic directory trees only."""

from pathlib import Path
import os
import socket
import subprocess
import sys
from types import SimpleNamespace

import pytest

from anaconda_harness import repository_discovery as discovery
from .discovery_support import discovery_root as discovery_root


@pytest.fixture
def home(discovery_root):
    return discovery_root


def repository(path, *, app=False, git_file=False):
    path.mkdir(parents=True, exist_ok=True)
    marker = path / ".git"
    if git_file:
        marker.touch()
    else:
        marker.mkdir()
    if app:
        package = path / "anaconda_harness"
        package.mkdir()
        (package / "cli.py").touch()
        (package / "model_ui.py").touch()
    return path


def ordered(*paths):
    return tuple(sorted(paths, key=lambda path: (str(path).casefold(), str(path))))


def alias_directory_metadata(monkeypatch, alias, target):
    original = Path.lstat

    def lstat(path):
        try:
            path = target / path.relative_to(alias)
        except ValueError:
            pass
        return original(path)

    monkeypatch.setattr(Path, "lstat", lstat)


def test_home_uses_only_development_roots_and_one_level(home, monkeypatch):
    direct = repository(home / "Projects" / "alpha")
    second = repository(home / "source" / "repos" / "beta", git_file=True)
    repository(home / "Projects" / "nested" / "deeper")
    repository(home / "Projects" / ".hidden")
    repository(home / "Projects" / "vendor" / "nested")
    repository(home / "Documents" / "personal")
    repository(direct / ".git" / "internal")
    visited = []
    original = Path.iterdir

    def track(path):
        visited.append(path)
        return original(path)

    monkeypatch.setattr(Path, "iterdir", track)
    assert discovery.discover_repositories(home) == ordered(direct, second)
    assert home not in visited
    assert home / "Documents" not in visited
    assert direct / ".git" not in visited
    assert home / "Projects" / "nested" not in visited
    assert visited.count(home / "Projects") == 1
    assert visited.count(home / "source" / "repos") == 1


@pytest.mark.parametrize("name", [None, "anaconda"])
def test_same_physical_roots_are_enumerated_once(home, monkeypatch, name):
    primary = home / "Projects"
    alias = home / "Repos"
    checkout = repository(primary / "anaconda-cli", app=True)
    alias_checkout = repository(alias / "anaconda-cli", app=True)
    monkeypatch.setattr(
        discovery, "__file__", str(alias_checkout / "anaconda_harness" / "repository_discovery.py"),
    )
    monkeypatch.setattr(discovery, "_CONVENTIONAL_DIRS", (("Projects",), ("Repos",)))
    alias_directory_metadata(monkeypatch, alias, primary)
    original_iterdir = Path.iterdir
    visited = []

    def track(path):
        if path in (primary, alias):
            visited.append(path)
        return original_iterdir(path)

    monkeypatch.setattr(Path, "iterdir", track)

    found = discovery.discover_repositories(home, name)

    assert len(visited) == 1, visited
    assert len(found) == 1
    assert found[0] in (checkout, alias_checkout)


def test_case_insensitive_posix_roots_are_enumerated_once(home, monkeypatch):
    roots = (home / "projects", home / "Source" / "Repos")
    aliases = (home / "Projects", home / "source" / "repos")
    checkouts = tuple(repository(root / "example") for root in roots)
    if os.name != "posix" or any(
        not alias.exists() or not os.path.samefile(root, alias)
        for root, alias in zip(roots, aliases)
    ):
        pytest.skip("requires a case-insensitive POSIX filesystem")
    original = Path.iterdir
    visited = []

    def track(path):
        for root in roots:
            if os.path.samefile(path, root):
                visited.append(root)
        return original(path)

    monkeypatch.setattr(Path, "iterdir", track)
    found = discovery.discover_repositories(home)

    assert all(visited.count(root) == 1 for root in roots)
    if sys.platform == "darwin":
        assert found == ordered(*checkouts)
    else:
        assert len(found) == len(checkouts)
        assert all(any(os.path.samefile(path, checkout) for path in found) for checkout in checkouts)


@pytest.mark.parametrize("nested", [False, True])
def test_home_alias_is_not_enumerated(home, monkeypatch, nested):
    actual_home = repository(home / "ActualHome")
    alias = repository(home / "HomeAlias")
    checkout = repository(actual_home / "Projects" / "example")
    alias_checkout = repository(alias / "Projects" / "example")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: actual_home))
    monkeypatch.setattr(discovery, "_CONVENTIONAL_DIRS", (("Projects",),))
    alias_directory_metadata(monkeypatch, alias, actual_home)
    original = Path.iterdir

    def track(path):
        assert path not in (alias, actual_home, home), "discovery must stop at the home boundary"
        return original(path)

    monkeypatch.setattr(Path, "iterdir", track)
    found = discovery.discover_repositories(alias / "Projects" if nested else alias)

    assert len(found) == 1
    assert found[0] in (checkout, alias_checkout)


def test_distinct_case_sensitive_roots_are_both_enumerated(home, monkeypatch):
    upper = home / "Projects"
    lower = home / "projects"
    first = repository(upper / "first")
    if os.name != "posix" or lower.exists():
        pytest.skip("requires a case-sensitive POSIX filesystem")
    second = repository(lower / "second")
    original = Path.iterdir
    visited = []

    def track(path):
        visited.append(path)
        return original(path)

    monkeypatch.setattr(Path, "iterdir", track)
    assert discovery.discover_repositories(home) == ordered(first, second)
    assert visited.count(upper) == 1
    assert visited.count(lower) == 1


def test_session_directory_ancestor_siblings_and_conventional_roots(home):
    projects = home / "Projects"
    current = repository(projects / "current")
    session = current / "component" / "src"
    session.mkdir(parents=True)
    sibling = repository(projects / "sibling")
    conventional_sibling = repository(projects / "repos" / "other")
    local_development = repository(session / "dev" / "local")
    immediate = repository(session / "child")
    repository(projects / "unrelated" / "too-deep")

    assert discovery.discover_repositories(session) == ordered(
        current, sibling, conventional_sibling, local_development, immediate,
    )


def test_plain_session_finds_immediate_and_conventional_children(home):
    session = home / "sessions" / "work"
    session.mkdir(parents=True)
    direct = repository(session / "project")
    nested = repository(session / "workspace" / "another")
    repository(session / "misc" / "not-reachable")
    assert discovery.discover_repositories(session) == ordered(direct, nested)


def test_name_matching_is_exact_case_insensitive_and_separator_aware(home):
    first = repository(home / "Projects" / "sample-repo")
    second = repository(home / "Projects" / "SAMPLE_repo")
    repository(home / "Projects" / "sample-repo-backup")
    assert discovery.discover_repositories(home, "Sample Repo") == ordered(first, second)
    assert discovery.discover_repositories(home, "sample") == ()


@pytest.mark.parametrize("name", ["", ".", "..", "../repo", r"..\repo", "C:repo", "/repo", "foo/bar"])
def test_invalid_names_cannot_change_the_search_scope(home, name, monkeypatch):
    def no_scan(path):
        raise AssertionError(f"unexpected scan: {path}")

    monkeypatch.setattr(Path, "iterdir", no_scan)
    assert discovery.discover_repositories(home, name) == ()


@pytest.mark.parametrize("name", ["anaconda", "ANACONDA-CLI", "anaconda_cli"])
def test_anaconda_requires_both_app_markers_and_preserves_ambiguity(home, name):
    repository(home / "Projects" / "ANACONDA")
    first = repository(home / "Projects" / "anaconda-cli", app=True)
    second = repository(home / "repos" / "custom-checkout", app=True)
    incomplete = repository(home / "code" / "anaconda")
    (incomplete / "anaconda_harness").mkdir()
    (incomplete / "anaconda_harness" / "cli.py").touch()
    assert discovery.discover_repositories(home, name) == ordered(first, second)


def test_app_checkout_is_considered_even_when_outside_discovery_roots(home, tmp_path, monkeypatch):
    checkout = repository(tmp_path / "installation", app=True)
    monkeypatch.setattr(
        discovery, "__file__", str(checkout / "anaconda_harness" / "repository_discovery.py"),
    )
    assert discovery.discover_repositories(home, "anaconda") == (checkout,)
    assert discovery.discover_repositories(home) == ()


def test_marker_must_be_a_regular_file_or_directory(home):
    valid_dir = repository(home / "Projects" / "dir")
    valid_file = repository(home / "Projects" / "worktree", git_file=True)
    missing = home / "Projects" / "missing"
    missing.mkdir()
    assert discovery.discover_repositories(home) == ordered(valid_dir, valid_file)


def test_hidden_and_reparse_directories_are_never_followed(home, monkeypatch):
    good = repository(home / "Projects" / "good")
    hidden = repository(home / "Projects" / "attribute-hidden")
    reparse = repository(home / "Projects" / "junction")
    original = Path.lstat

    def attributed(path):
        result = original(path)
        if path == hidden:
            return SimpleNamespace(st_mode=result.st_mode, st_file_attributes=2)
        if path == reparse:
            return SimpleNamespace(st_mode=result.st_mode, st_file_attributes=1024)
        return result

    monkeypatch.setattr(Path, "lstat", attributed)
    assert discovery.discover_repositories(home) == (good,)


def test_reparse_git_and_app_markers_are_rejected(home, monkeypatch):
    good = repository(home / "Projects" / "valid", app=True)
    bad_git = repository(home / "Projects" / "bad-git", app=True)
    bad_app = repository(home / "Projects" / "bad-app", app=True)
    invalid = {bad_git / ".git", bad_app / "anaconda_harness" / "cli.py"}
    original = Path.lstat

    def attributed(path):
        result = original(path)
        if path in invalid:
            return SimpleNamespace(st_mode=result.st_mode, st_file_attributes=1024)
        return result

    monkeypatch.setattr(Path, "lstat", attributed)
    assert discovery.discover_repositories(home, "anaconda") == (good,)


@pytest.mark.skipif(os.name != "nt", reason="Windows network path conventions")
def test_unc_paths_are_rejected_before_any_filesystem_access(monkeypatch):
    def forbidden(path):
        raise AssertionError(f"unexpected filesystem access: {path}")

    monkeypatch.setattr(Path, "lstat", forbidden)
    assert discovery.discover_repositories(Path(r"\\server\share\project")) == ()


@pytest.mark.skipif(os.name != "nt", reason="Windows mapped-drive conventions")
def test_network_drives_are_rejected_before_any_filesystem_access(monkeypatch):
    import ctypes

    def forbidden(path):
        raise AssertionError(f"unexpected filesystem access: {path}")

    monkeypatch.setattr(ctypes.windll.kernel32, "GetDriveTypeW", lambda anchor: 4)
    monkeypatch.setattr(Path, "lstat", forbidden)
    assert discovery.discover_repositories(Path(r"Z:\project")) == ()


def test_symlinked_directories_and_git_markers_are_not_followed(home):
    target = repository(home / "Projects" / "target")
    alias = home / "Projects" / "alias"
    false_repo = home / "Projects" / "false-repo"
    false_repo.mkdir()
    try:
        alias.symlink_to(target, target_is_directory=True)
        (false_repo / ".git").symlink_to(target / ".git", target_is_directory=True)
    except OSError:
        pytest.skip("creating symbolic links is unavailable")
    assert discovery.discover_repositories(home) == (target,)
    assert discovery.discover_repositories(alias) == ()


def test_excluded_directory_names_and_disk_root_are_not_enumerated(home, monkeypatch):
    repository(home / "Projects" / "node_modules" / "package")
    repository(home / "Projects" / "vendor" / "package")
    repository(home / "Projects" / ".cache" / "package")
    root = Path(home.anchor)
    original = Path.iterdir

    def guarded(path):
        assert path != root
        assert path.name.casefold() not in {"node_modules", "vendor", ".cache"}
        return original(path)

    monkeypatch.setattr(Path, "iterdir", guarded)
    assert discovery.discover_repositories(home) == ()
    assert discovery.discover_repositories(root) == ()


def test_unreadable_root_does_not_hide_other_candidates(home, monkeypatch):
    blocked = home / "Projects"
    blocked.mkdir()
    good = repository(home / "repos" / "available")
    original = Path.iterdir

    def guarded(path):
        if path == blocked:
            raise PermissionError("synthetic refusal")
        return original(path)

    monkeypatch.setattr(Path, "iterdir", guarded)
    assert discovery.discover_repositories(home) == (good,)


def test_discovery_uses_metadata_without_opening_files_or_external_processes(home, monkeypatch):
    good = repository(home / "Projects" / "example", git_file=True)

    def forbidden(*args, **kwargs):
        raise AssertionError("file contents, subprocesses, and network must not be used")

    monkeypatch.setattr(Path, "open", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)
    assert discovery.discover_repositories(home, "example") == (good,)


def test_non_directory_and_missing_start_return_no_results(home):
    file = home / "file"
    file.touch()
    assert discovery.discover_repositories(file) == ()
    assert discovery.discover_repositories(home / "missing") == ()


def test_excessive_directory_listing_stops_without_silently_discarding_candidates(home, monkeypatch):
    repo = repository(home / "Projects" / "one")
    original = Path.iterdir
    visits = []

    def children(path):
        if path == repo.parent:
            for i in range(5000):
                visits.append(i)
                yield repo
        else:
            yield from original(path)

    monkeypatch.setattr(Path, "iterdir", children)
    with pytest.raises(ValueError, match="/repo PATH"):
        discovery.discover_repositories(home)
    assert len(visits) < 5000


def test_an_empty_folder_falls_back_to_the_projects_of_the_home(home, monkeypatch):
    session = home / "sessions" / "empty"
    session.mkdir(parents=True)
    first = repository(home / "Projects" / "alpha")
    second = repository(home / "code" / "beta")
    repository(home / "Documents" / "personal")
    original, visited = Path.iterdir, []
    monkeypatch.setattr(Path, "iterdir", lambda path: (visited.append(path), original(path))[1])

    assert discovery.discover_repositories(session) == ordered(first, second)
    assert discovery.discover_repositories(session, "beta") == (second,)
    assert home not in visited and home / "Documents" not in visited
    near = repository(session / "near")
    assert discovery.discover_repositories(session) == (near,)  # what is close is enough
