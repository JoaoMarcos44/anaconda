"""Git path arguments and stored directory names retain their own spelling."""
from contextlib import nullcontext
from pathlib import Path
import subprocess
from types import SimpleNamespace
from unicodedata import normalize

import pytest

from anaconda_harness import experiment_data, implementation, path_spelling, reader, snapshot, worktree
from tests.git_tree_support import fixture_with_git_path


PLAIN = "ação/mês.py"
DECOMPOSED = normalize("NFD", PLAIN)


def _tree(repo):
    raw = subprocess.check_output(
        [snapshot._git_executable(), "-C", str(repo), "ls-tree", "-r", "-z", "HEAD"],
        timeout=10, env=snapshot._environment(),
    )
    return {row.split(b"\t")[1].decode(): row.split(b"\t")[0].split()[2].decode()
            for row in raw.split(b"\0") if row}


@pytest.mark.parametrize("operation", ["read", "kind", "inventory", "spelling", "patch", "changes"])
def test_git_precomposition_cannot_change_which_blob_is_read(tmp_path, monkeypatch, operation):
    repo = tmp_path / "project"
    fixture_with_git_path(repo, {PLAIN: "amount = 1\n"}, "Forms", DECOMPOSED, "amount = 2\n")
    entries = _tree(repo)
    assert set(entries) == {PLAIN, DECOMPOSED} and entries[PLAIN] != entries[DECOMPOSED]
    original = subprocess.Popen
    queries = []

    def precomposing_git(command, *args, **kwargs):
        # Model Git on a precomposing volume. Only argv is recomposed, never
        # the literal bytes of a filename in an existing tree object.
        if "ls-tree" in command:
            command = list(command)
            raw = command[-1]
            assert raw != "HEAD" and ("--" in command or raw.startswith("HEAD:"))
            if "core.precomposeunicode=false" not in command:
                command[-1] = normalize("NFC", raw)
            queries.append((raw, command[-1]))
        return original(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", precomposing_git)
    if operation == "read":
        assert reader._literal_blob(repo, DECOMPOSED, None)[1] == entries[DECOMPOSED]
        assert reader._literal_blob(repo, PLAIN, None)[1] == entries[PLAIN]
    elif operation == "kind":
        assert snapshot.head_kind(repo, DECOMPOSED) == "blob"
    elif operation == "inventory":
        index = snapshot.inventory(repo, DECOMPOSED)
        assert set(index.entries) == {DECOMPOSED}
        assert index.entries[DECOMPOSED].oid == entries[DECOMPOSED]
    elif operation == "patch":
        assert implementation._existing_in_head(repo, [DECOMPOSED]) == [DECOMPOSED]
    elif operation == "changes":
        assert worktree.uncommitted(repo, "HEAD", [DECOMPOSED]) == [DECOMPOSED]
    else:
        assert path_spelling.spelled(repo, DECOMPOSED.upper()) == DECOMPOSED
    assert any(raw != normalize("NFC", raw) for raw, _ in queries)
    assert all(raw == received for raw, received in queries)


@pytest.mark.parametrize("rules", [{}, {".gitignore": "*.tmp\n"}, {".gitattributes": "*.py -text\n"}])
def test_a_decomposed_fixture_path_reaches_the_tree_without_renaming(tmp_path, monkeypatch, rules):
    repo = tmp_path / "project"
    files = {DECOMPOSED: "amount = 2\n", "loja/preço.py": "rate = 1\n", **rules}
    original = subprocess.check_output

    def precomposing_directory_scan(command, **kwargs):
        if command[-3:] == ["add", "--", "."] and "core.precomposeunicode=false" not in command:
            # Simulate an add that rediscovers a canonically equivalent name.
            src, dst = repo / DECOMPOSED, repo / PLAIN
            if not dst.exists():
                dst.parent.mkdir(parents=True)
                src.rename(dst)
        return original(command, **kwargs)

    monkeypatch.setattr(subprocess, "check_output", precomposing_directory_scan)
    experiment_data.fixture_repository(repo, files, "Distinct spelling")
    assert set(_tree(repo)) == set(files)
    assert all((repo / path).read_bytes() == text.encode() for path, text in files.items())


@pytest.mark.parametrize("typed", ["SRC/módulo", "Src/MÓDULO", "src/Módulo"])
def test_case_insensitive_volume_reports_the_on_disk_directory(tmp_path, monkeypatch, typed):
    root = tmp_path.resolve()
    actual = root / "src" / "Módulo"
    actual.mkdir(parents=True)
    monkeypatch.setattr(path_spelling, "sys", SimpleNamespace(platform="darwin"))
    original = Path.stat

    def same_directory(path, *args, **kwargs):
        for existing in (actual, actual.parent):
            if str(path).casefold() == str(existing).casefold():
                return original(existing, *args, **kwargs)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", same_directory)
    assert path_spelling.directory_scope(root, root / typed) == "src/Módulo"
    assert path_spelling.directory_scope(root, root) == "."
    assert not path_spelling.within_directory("SRC/módulo/a.py", "src/Módulo")
    with pytest.raises(ValueError):
        path_spelling.directory_scope(root, root.parent)


@pytest.mark.parametrize("case", ["eol", "staged", "unstaged", "skip-worktree", "assume-unchanged"])
def test_patch_probes_keep_the_decomposed_path_through_every_git_query(tmp_path, monkeypatch, case):
    repo = tmp_path / "project"
    name = normalize("NFD", "mês.py")
    experiment_data.fixture_repository(repo, {name: "amount = 2\n"}, "Amounts")
    assert set(_tree(repo)) == {name}
    target = repo / name
    target.write_bytes(b"amount = 2\r\n" if case == "eol" else b"amount = 3\n")
    if case in ("staged", "skip-worktree", "assume-unchanged"):
        options = ["--add"] if case == "staged" else ["--" + case]
        subprocess.run([snapshot._git_executable(), "-C", str(repo), "-c", "core.precomposeunicode=false",
                        "update-index", *options, "--", name], env=snapshot._environment(), check=True, timeout=10)
    before = (repo / ".git/index").read_bytes(), target.read_bytes()
    real = subprocess.Popen
    queries = []

    def precomposing_git(command, *args, **kwargs):
        if "--literal-pathspecs" in command and "--" in command:
            command = list(command)
            assert command[-1] == name
            if "core.precomposeunicode=false" not in command:
                command[-1] = normalize("NFC", name)
            queries.append(command[-1])
        return real(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", precomposing_git)
    if case == "eol":
        part, = implementation._parts(repo, [name], [name], "")
        assert "core.autocrlf=true" in part.options and part.existing == [name]
    elif case in ("staged", "unstaged"):
        assert implementation._changes(repo, [name], staged=case == "staged") == [name]
    else:
        with pytest.raises(ValueError, match="ocultam alterações locais"):
            implementation._check_tree(repo, [], [name])
    assert queries and set(queries) == {name}
    assert ((repo / ".git/index").read_bytes(), target.read_bytes()) == before


@pytest.mark.parametrize("tree_form", ["NFC", "NFD"])
def test_mac_directory_uses_git_spelling_for_the_same_decomposed_folder(tmp_path, monkeypatch, tree_form):
    root = tmp_path.resolve() / "project"
    stored, typed = normalize("NFD", "Módulo"), "módulo"
    committed = normalize(tree_form, stored)
    experiment_data.fixture_repository(root, {committed + "/file.py": "x = 1\n"}, "Folder")
    assert set(_tree(root)) == {committed + "/file.py"}
    entry = SimpleNamespace(name=stored, path=str(root / committed), is_dir=lambda **kwargs: True)
    monkeypatch.setattr(path_spelling, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(path_spelling, "os", SimpleNamespace(scandir=lambda _: nullcontext([entry])))
    original = Path.stat

    def same_directory(path, *args, **kwargs):
        if path.parent == root and normalize("NFC", path.name).casefold() == typed:
            path = root / committed
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", same_directory)
    assert path_spelling.directory_scope(root, root / typed) == committed
    assert path_spelling.directory_scope(root, root / stored) == committed


def test_mac_unlistable_ancestor_does_not_discard_the_original_scope(tmp_path, monkeypatch):
    def no_listing(path):
        raise PermissionError("search-only parent")

    (tmp_path / "src").mkdir()
    monkeypatch.setattr(path_spelling, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(path_spelling, "os", SimpleNamespace(scandir=no_listing))
    assert path_spelling.directory_scope(tmp_path, tmp_path / "src") == "src"


def test_untracked_decomposed_directory_cannot_select_a_distinct_composed_sibling(tmp_path, monkeypatch):
    root = tmp_path.resolve() / "project"
    literal = normalize("NFD", "Módulo")
    experiment_data.fixture_repository(root, {"Módulo/only.py": "amount = 8\n"}, "Committed")
    alias = root / literal
    if not alias.exists():
        alias.mkdir()
    monkeypatch.setattr(path_spelling, "sys", SimpleNamespace(platform="darwin"))
    expected = "Módulo" if (root / "Módulo").samefile(alias) else literal
    scope = path_spelling.directory_scope(root, alias)
    assert scope == expected
    if expected == literal:
        assert not path_spelling.within_directory("Módulo/only.py", scope)
        assert snapshot.head_kind(root, scope) is None


def test_disk_case_never_selects_a_different_directory_with_the_same_fold(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    a, b = root / "straße", root / "STRASSE"
    a.mkdir()
    if not b.is_dir():
        b.mkdir()
    monkeypatch.setattr(path_spelling, "sys", SimpleNamespace(platform="darwin"))
    if not b.samefile(a):
        assert path_spelling.directory_scope(root, b) == "STRASSE"
        assert path_spelling.directory_scope(root, a) == "straße"
    else:
        assert path_spelling.directory_scope(root, b) == path_spelling.directory_scope(root, a)
