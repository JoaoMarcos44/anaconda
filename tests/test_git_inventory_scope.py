"""Names, definitions and Git entry types agree with the inventory of the selected directory."""

from dataclasses import replace
import subprocess

import pytest

from anaconda_harness import (
    cli, development_flow, finding_request, git_cache, nearby, patch_follow_up, path_completion,
    path_spelling, repository_actions, snapshot, terminal,
)
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.repository_actions import RepositoryRequest


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    repo = tmp_path_factory.mktemp("inventory") / "Loja local"
    first = fixture_repository(repo, {
        "src/Publico.py": "def total():\n    return 21\n\n\ndef Valor():\n    return 12\n",
        "src/Interno/historico.py": "def total():\n    return 35\n\n\ndef Reserva():\n    return 53\n",
        "src/Interno2/cliente.py": "def cliente():\n    return 7\n",
        "src2/Publico.py": "def total():\n    return 42\n",
        "src/vendor.py": "def pacote():\n    return 14\n",
    }, "Loja")

    def git(*args, data=b""):
        return subprocess.run([snapshot._git_executable(repo), "-C", str(repo), *args], env=snapshot._environment(),
                              input=data, check=True, capture_output=True, timeout=30).stdout.rstrip(b"\n")

    # Build even the entries that Windows cannot check out. The submodule commit is absent from this project.
    tree = git("mktree", "-z")
    link = git("hash-object", "-w", "--stdin", data=b"src/Publico.py")
    folder = git("hash-object", "-w", "--stdin", data=b"src")
    broken = git("hash-object", "-w", "--stdin", data=b"inexistente")
    listing = (git("ls-tree", "-z", first)
               + b"040000 tree " + tree + b"\tvazia\0"
               + b"120000 blob " + link + b"\tatalho.py\0"
               + b"120000 blob " + folder + b"\tpasta\0"
               + b"120000 blob " + broken + b"\tquebrado.py\0"
               + b"160000 commit " + b"a" * 40 + b"\tvendor.py\0"
               + b"100644 blob " + link + b"\tlegado\tfantasma.py\0")
    new = git("mktree", "-z", data=listing)
    revision = git("-c", "user.name=Synthetic Test", "-c", "user.email=test@example.invalid",
                   "-c", "commit.gpgsign=false", "commit-tree", new.decode(), "-p", first, "-m", "Git names")
    git("update-ref", "HEAD", revision.decode(), first)
    (repo / "vazia").mkdir()
    for directory in ("vazia", "src", "src/Interno", "src2"):
        (repo / directory / "rascunho.py").write_text("rascunho = 1\n", encoding="utf-8")
    return repo


@pytest.fixture
def session(project, tmp_path):
    selected = terminal.Session(data_dir=tmp_path / "perfil")
    repository_actions.run(RepositoryRequest(
        action="set_policy", repo=project, profile=selected.data_dir, authorized=True,
        allow_paths=("src",), deny_paths=("src/interno",), send_mode="deny"))
    selected.select_repository(project / "src")
    assert selected.scope == "src"
    return selected


@pytest.fixture
def reads(monkeypatch):
    seen = []
    original = snapshot._read_blobs

    def record(repo, rows, env, deadline):
        seen.extend(path for path, _, _ in rows)
        yield from original(repo, rows, env, deadline)

    monkeypatch.setattr(snapshot, "_read_blobs", record)
    return seen


PERMITTED = ("src/Interno2/cliente.py", "src/Publico.py", "src/vendor.py")


def test_explicit_authorization_and_literal_sibling_boundaries(session, reads):
    request = RepositoryRequest(action="index", repo=session.repo, profile=session.data_dir, scope="src")
    with pytest.raises(ValueError, match="--authorized"):
        repository_actions.run(request)
    index = repository_actions.run(replace(request, authorized=True))
    assert tuple(row["path"] for row in index["files"]) == PERMITTED
    assert index["skipped"] == {"policy": 1}
    for scope in ("src2", "src/Interno", "src/interno", "."):
        with pytest.raises(ValueError):
            repository_actions.run(replace(request, authorized=True, scope=scope))
    with pytest.raises(ValueError, match="raiz Git"):
        repository_actions.run(replace(request, action="set_policy", authorized=True,
                                       allow_paths=(".",), send_mode="allow"))
    assert session.repository_action("policy")["policy"]["allow_send"] is False
    assert reads == []


def test_tab_uses_the_same_root_policy_as_index(session, reads):
    assert path_completion.load(session) == PERMITTED
    assert reads == []


@pytest.mark.parametrize("verb, language", [("ler", "pt"), ("read", "en")])
def test_directory_alias_in_the_shell_uses_the_authorized_inventory(session, reads, verb, language, monkeypatch, capsys):
    monkeypatch.setenv("ANACONDA_LANG", language)
    location = session.repo / "Interno2" / ".."
    options = ["--repo", str(location), "--ledger-dir", str(session.data_dir)]
    reports = []
    assert cli.main([*options, "--scope", ".", "--index"], on_json=reports.append) != 0
    assert not reports and "--authorized" in capsys.readouterr().err
    assert cli.main([*options, "--scope", ".", "--index", "--authorized"], on_json=reports.append) == 0
    assert tuple(row["path"] for row in reports[0]["files"]) == PERMITTED
    assert reads == []
    assert cli.main([verb, "total", *options]) == 0
    assert "return 21" in capsys.readouterr().out
    assert "src/Publico.py" in reads and set(reads) <= set(PERMITTED)


def test_worktree_hint_is_limited_to_uncommitted_files_allowed_by_the_root(session, reads):
    for path in ("src/Interno/rascunho.py", "src2/rascunho.py"):
        with pytest.raises(ValueError) as error:
            session.execute(f"/ler {path}")
        assert "está na pasta" not in str(error.value)
    with pytest.raises(ValueError, match="src/rascunho.py está na pasta"):
        session.execute("/ler src/rascunho.py")
    assert reads == []


def test_definition_completion_requires_the_root_policy_even_without_a_menu(session, reads):
    assert path_completion.function_names(session, "src/Publico.py") == ("total", "Valor")
    assert path_completion.function_names(session, "src/Interno/historico.py") == ()
    assert path_completion.function_names(session, "src2/Publico.py") == ()
    assert reads == ["src/Publico.py"]


@pytest.mark.parametrize("verb", ["ler", "read"])
def test_a_denied_definition_does_not_make_a_public_read_ambiguous(session, reads, verb, capsys):
    session.execute(f"/{verb} total")
    output = capsys.readouterr().out
    assert "src/Publico.py" in output and "return 21" in output
    assert "src/Publico.py" in reads and set(reads) <= set(PERMITTED)


@pytest.mark.parametrize("verb", ["scope", "escopo"])
def test_widening_a_scope_only_suggests_permitted_paths(session, reads, verb):
    session.execute(f"/{verb} interno2")
    assert session.scope == "src/Interno2"
    with pytest.raises(ValueError) as error:
        session.execute(f"/{verb} src/historicos.py")
    assert "historico.py" not in str(error.value)
    with pytest.raises(ValueError) as error:
        session.execute(f"/{verb} src/Publicoo.py")
    assert "src/Publico.py" in str(error.value)
    assert session.scope == "src/Interno2" and reads == []


def test_follow_up_name_detection_only_uses_permitted_declarations(session, reads):
    # This declaration is unique to this lookup, even if the other two are already cached.
    assert patch_follow_up.with_marked_names(session, "refatore cliente") == "refatore `cliente`"
    assert patch_follow_up.with_marked_names(session, "refatore Valor") == "refatore `Valor`"
    assert patch_follow_up.with_marked_names(session, "refatore Reserva") == "refatore Reserva"
    assert "src/Publico.py" in reads and set(reads) <= set(PERMITTED)


def test_saved_findings_use_the_current_policy_for_line_lookup(session, reads, monkeypatch):
    detail = {"path": "src/Interno/historico.py", "finding_id": "f" * 64, "line": 2, "quote": "return 35"}
    monkeypatch.setattr(finding_request, "cited", lambda *_: [detail])
    finding_request.question(session, "explique o achado")
    assert reads == []


def test_an_excluded_finding_cannot_become_a_follow_up_target(session, reads, monkeypatch):
    detail = {"path": "src/Interno/historico.py", "finding_id": "f" * 64, "line": 2, "quote": "return 35"}
    monkeypatch.setattr(finding_request, "cited", lambda *_: [detail])
    monkeypatch.setattr(development_flow, "_offer", lambda *args, **kwargs: pytest.fail("unexpected patch offer"))
    assert not development_flow.continue_request(session, "corrija o primeiro achado")
    assert reads == []


def test_a_limited_directory_can_still_use_its_own_files_without_a_policy(project, tmp_path, reads):
    session = terminal.Session(data_dir=tmp_path / "other")
    session.select_repository(project / "src")
    assert set(path_completion.load(session)) == {*PERMITTED, "src/Interno/historico.py"}
    assert nearby.definition(session, r"INTERNO\HISTORICO.PY:Reserva") == ("src/Interno/historico.py", 5)
    assert reads == ["src/Interno/historico.py"]


@pytest.mark.parametrize("warm", [False, True])
def test_an_empty_tree_and_a_link_remain_distinct_from_absence(project, warm, reads):
    with git_cache.during(git_cache.GitCache()):
        if warm:
            snapshot.inventory(project, ".")
        assert snapshot.head_kind(project, "vazia") == "tree"
        assert snapshot.head_kind(project, "atalho.py") == "blob"
        assert snapshot.capture(project, "vazia").files == {}
        assert snapshot.capture(project / "vazia", "vazia").skipped == {}
        for link in ("atalho.py", "pasta", "quebrado.py"):
            assert snapshot.capture(project, link).skipped == {"symlink": 1}
        assert snapshot.capture(project, "pasta/Publico.py", missing_ok=True).skipped == {"scope_absent": 1}
        assert snapshot.capture(project, "vazia/rascunho.py", missing_ok=True).skipped == {"scope_absent": 1}
        with pytest.raises(ValueError, match="--repo"):
            snapshot.inventory(project / "vazia", "src", missing_ok=True)
        assert reads == []


@pytest.mark.parametrize("warm", [False, True])
def test_a_tab_inside_a_git_name_does_not_create_a_second_entry(project, warm):
    with git_cache.during(git_cache.GitCache()):
        if warm:
            snapshot.inventory(project, ".")
        assert snapshot.head_kind(project, "legado\tfantasma.py") == "blob"
        assert snapshot.head_kind(project, "fantasma.py") is None
        assert snapshot.inventory(project, "fantasma.py", missing_ok=True).skipped == {"scope_absent": 1}


@pytest.mark.parametrize("warm", [False, True])
def test_an_unpopulated_submodule_is_not_shorthand_for_a_different_file(project, warm, reads):
    with git_cache.during(git_cache.GitCache()):
        if warm:
            snapshot.inventory(project, ".")
        assert snapshot.inventory(project, "vendor.py").skipped == {"submodule": 1}
        assert path_spelling.typed_scope(project / "src", "vendor.py") == "vendor.py"
        assert snapshot.head_kind(project, "vendor.py") == "commit"
        assert reads == []


@pytest.mark.parametrize("filtered", [False, True])
def test_menu_drops_old_paths_after_a_policy_change(project, session, reads, filtered):
    if filtered:
        session.execute("/index --language=Python")
    else:
        assert path_completion.load(session) == PERMITTED
    assert path_completion.kept(session) == PERMITTED
    repository_actions.run(RepositoryRequest(
        action="set_policy", repo=project, profile=session.data_dir, authorized=True,
        allow_paths=("src",), deny_paths=("src/Publico.py",), send_mode="deny"))
    if filtered:
        assert path_completion.kept(session) == ("src/Interno2/cliente.py", "src/vendor.py")
    else:
        with pytest.raises(ValueError) as error:
            session.execute("/scope src/Publicoo.py")
        assert "src/Publico.py" not in str(error.value)
    assert "src/Publico.py" not in path_completion.kept(session)
    assert set(path_completion.load(session)) == {
        "src/Interno/historico.py", "src/Interno2/cliente.py", "src/vendor.py",
    }
    assert path_completion.function_names(session, "src/Publico.py") == ()
    assert reads == []
    session.execute("/read total")
    assert "src/Interno/historico.py" in reads and "src/Publico.py" not in reads


def test_same_number_of_permitted_files_does_not_mean_the_same_declarations(project, session):
    assert patch_follow_up.with_marked_names(session, "refatore Valor") == "refatore `Valor`"
    assert patch_follow_up.with_marked_names(session, "refatore Reserva") == "refatore Reserva"
    repository_actions.run(RepositoryRequest(
        action="set_policy", repo=project, profile=session.data_dir, authorized=True,
        allow_paths=("src",), deny_paths=("src/Publico.py",), send_mode="deny"))
    assert patch_follow_up.with_marked_names(session, "refatore Valor") == "refatore Valor"
    assert patch_follow_up.with_marked_names(session, "refatore Reserva") == "refatore `Reserva`"


@pytest.mark.parametrize("verb", ["read", "ler"])
def test_a_gitlink_is_never_opened_as_a_scoped_file(session, reads, verb, capsys):
    with pytest.raises(ValueError):
        session.execute(f"/{verb} vendor.py:1")
    assert reads == []
    session.execute(f"/{verb} src/vendor.py:1")
    assert "def pacote" in capsys.readouterr().out and reads == ["src/vendor.py"]
