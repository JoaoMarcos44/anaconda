"""Read only bounded, authorized committed source from synthetic repositories."""

import json
from pathlib import Path
import re
import socket
import subprocess
import sys

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document

from anaconda_harness import cli, console_ui, investigations, reader, snapshot, terminal
from anaconda_harness.policy import set_policy


def test_package_python_sources_fit_the_regular_reader_limit():
    """The reader checks a committed blob's size before it can paginate the file."""
    oversized = {}
    for root in (Path(reader.__file__).resolve().parent, Path(__file__).resolve().parent):
        for path in root.rglob("*.py"):
            size = path.stat().st_size
            if size > snapshot.MAX_FILE_BYTES:
                oversized[path.relative_to(root.parent).as_posix()] = size
    assert not oversized, f"Python modules above the {snapshot.MAX_FILE_BYTES}-byte source limit: {oversized}"


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    ).stdout.decode("ascii").strip()


def write(repo: Path, path: str, content: str | bytes) -> None:
    destination = repo.joinpath(*path.split("/"))
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(content.encode("utf-8") if isinstance(content, str) else content)


def commit(repo: Path) -> str:
    git(repo, "add", "--all")
    git(repo, "-c", "user.name=Synthetic Test", "-c", "user.email=test@example.invalid",
        "-c", "commit.gpgsign=false", "-c", "core.hooksPath=", "commit", "-qm", "fixture")
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    directory = tmp_path / "repo"
    directory.mkdir()
    git(directory, "init", "-q")
    git(directory, "config", "core.autocrlf", "false")
    return directory


def test_paginated_committed_file_with_windows_separator_and_spaces(repo, tmp_path, monkeypatch):
    source = "".join(f"line {number}\n" for number in range(1, 126))
    write(repo, "src/file name.py", source)
    write(repo, "src/sibling.py", "unrelated")
    revision = commit(repo)
    write(repo, "src/file name.py", "uncommitted change\n")
    scopes = []
    original = snapshot._tree_records

    def record_tree(repo_path, tree, scope, env, deadline):
        scopes.append(scope)
        return original(repo_path, tree, scope, env, deadline)

    monkeypatch.setattr(snapshot, "_tree_records", record_tree)
    first = reader.read_source(repo, "src", r"src\file name.py", tmp_path / "ledger")
    second = reader.read_source(repo, "src", "src/file name.py", tmp_path / "ledger", start=61)
    last = reader.read_source(repo, "src", "src/file name.py", tmp_path / "ledger", start=121)

    assert first == {"path": "src/file name.py", "commit": revision, "start": 1,
                     "total_lines": 125, "lines": [f"line {n}" for n in range(1, 61)],
                     "next_line": 61, "withheld": False}
    assert second["lines"] == [f"line {n}" for n in range(61, 121)]
    assert second["next_line"] == 121
    assert last["lines"] == [f"line {n}" for n in range(121, 126)]
    assert last["next_line"] is None
    assert scopes == ["src/file name.py"] * 3


def test_privacy_check_withholds_whole_file_even_if_flag_is_off_page(repo, tmp_path, capsys, monkeypatch):
    source = "safe line\n" * 70 + "password = 'synthetic-private-value'\n"
    write(repo, "src/example.py", source)
    revision = commit(repo)

    def no_network(*args, **kwargs):
        raise AssertionError("network access is forbidden")

    monkeypatch.setattr(socket, "socket", no_network)
    result = reader.read_source(repo, "src", "src/example.py", tmp_path / "ledger")

    assert result == {"path": "src/example.py", "commit": revision, "start": 1,
                      "total_lines": 71, "lines": [], "next_line": None, "withheld": True,
                      "flags": [{"line": 71, "rule": "sensitive_assignment"}]}
    assert "synthetic-private-value" not in json.dumps(result)
    assert "safe line" not in json.dumps(result)
    assert capsys.readouterr() == ("", "")


def test_escape_terminal_controls_in_returned_lines(repo, tmp_path):
    write(repo, "safe.py", "a\tb\ntext\u009bcontrol\u202eend\n")
    commit(repo)
    result = reader.read_source(repo, ".", "safe.py", tmp_path / "ledger")
    assert result["lines"] == [r"a\u0009b", r"text\u009bcontrol\u202eend"]


@pytest.mark.parametrize("start,limit", [(0, 60), (-1, 60), (True, 60), (1, 0), (1, 101), (1, True)])
def test_rejects_invalid_pagination_before_reading(repo, tmp_path, start, limit, monkeypatch):
    def unexpected_inventory(*args, **kwargs):
        raise AssertionError("invalid pagination must not read Git")

    monkeypatch.setattr(snapshot, "inventory", unexpected_inventory)
    with pytest.raises(ValueError):
        reader.read_source(repo, ".", "safe.py", tmp_path / "ledger", start=start, limit=limit)


@pytest.mark.parametrize("path", ["../outside.py", "src/../../outside.py", "/outside.py", "C:\\outside.py", "."])
def test_rejects_invalid_path_without_echoing_it(repo, tmp_path, path):
    write(repo, "src/safe.py", "safe")
    commit(repo)
    with pytest.raises(ValueError) as exc:
        reader.read_source(repo, "src", path, tmp_path / "ledger")
    if path != ".":
        assert path not in str(exc.value)


def test_policy_and_component_scope_deny_before_file_lookup(repo, tmp_path, monkeypatch):
    write(repo, "src/allowed.py", "allowed")
    write(repo, "src/blocked.py", "blocked")
    write(repo, "src2/outside.py", "outside")
    commit(repo)
    data_dir = tmp_path / "ledger"
    set_policy(data_dir, repo, ["src"], ["src/blocked.py"], False)
    assert reader.read_source(repo, "src", "src/allowed.py", data_dir)["lines"] == ["allowed"]

    def unexpected_inventory(*args, **kwargs):
        raise AssertionError("denied paths must not be inventoried")

    monkeypatch.setattr(snapshot, "inventory", unexpected_inventory)
    for scope, path in (("src", "src/blocked.py"), ("src", "src2/outside.py"),
                        (".", "src/allowed.py")):
        with pytest.raises(ValueError):
            reader.read_source(repo, scope, path, data_dir)


def test_nested_repository_cannot_expand_scope_before_file_lookup(repo, tmp_path, monkeypatch):
    write(repo, "src/allowed.py", "allowed")
    write(repo, "outside.py", "outside")
    commit(repo)
    original_run = snapshot._run
    commands = []

    def record_run(repo_path, args, env, deadline, data=None):
        commands.append(args)
        return original_run(repo_path, args, env, deadline, data)

    monkeypatch.setattr(snapshot, "_run", record_run)
    with pytest.raises(ValueError):
        reader.read_source(repo / "src", ".", "outside.py", tmp_path / "ledger")
    assert all("ls-tree" not in command for command in commands)


def test_directory_missing_oversized_binary_and_ineligible_files_are_rejected(repo, tmp_path, monkeypatch):
    write(repo, "src/folder/nested.py", "nested")
    write(repo, "src/note.txt", "note")
    write(repo, "src/binary.py", b"binary\x00")
    write(repo, "src/large.py", "x" * (reader.MAX_READ_BYTES + 1))
    commit(repo)
    original = snapshot._tree_records
    scopes = []

    def record_tree(repo_path, tree, scope, env, deadline):
        scopes.append(scope)
        return original(repo_path, tree, scope, env, deadline)

    monkeypatch.setattr(snapshot, "_tree_records", record_tree)
    for path in ("src/folder", "src/missing.py", "src/note.txt", "src/binary.py", "src/large.py"):
        with pytest.raises(ValueError) as exc:
            reader.read_source(repo, "src", path, tmp_path / "ledger")
        assert path not in str(exc.value)
    assert "src/folder" not in scopes


def test_file_above_the_capture_limit_is_read_in_pages(repo, tmp_path):
    lines = [f"linha_{n} = {n}" for n in range(1, 9_001)]
    write(repo, "src/large.py", "\n".join(lines) + "\n")
    write(repo, "src/cobranca.py", "chave_api = 'sk-ant-REDACTED'\n" + "\n".join(lines) + "\n")
    write(repo, "src/latin.py", b"# \xe9\n" + b"x = 1\n" * 20_000)
    commit(repo)
    cache = reader.LookupCache()
    for _ in range(2):
        page = reader.read_source(repo, "src", "src/large.py", tmp_path / "ledger", start=8_990, limit=60, cache=cache)
        assert page["lines"] == lines[8_989:] and page["total_lines"] == 9_000 and page["next_line"] is None
    assert not cache.blobs.files  # the session cache keeps files that fit one capture
    withheld = reader.read_source(repo, "src", "src/cobranca.py", tmp_path / "ledger")
    assert withheld["withheld"] and withheld["lines"] == [] and withheld["flags"][0]["line"] == 1
    with pytest.raises(ValueError) as error:
        reader.read_source(repo, "src", "src/latin.py", tmp_path / "ledger")
    assert error.value.read_refusal == "encoding"


def test_changed_head_between_preflight_and_inventory_is_rejected(repo, tmp_path, monkeypatch):
    write(repo, "a.py", "first")
    commit(repo)
    original = snapshot.inventory

    def change_head(*args, **kwargs):
        write(repo, "a.py", "second")
        commit(repo)
        return original(*args, **kwargs)

    monkeypatch.setattr(snapshot, "inventory", change_head)
    with pytest.raises(ValueError, match="HEAD"):
        reader.read_source(repo, ".", "a.py", tmp_path / "ledger")


def test_search_citations_open_at_the_requested_line_in_console_and_cli(repo, tmp_path, capsys):
    path = "src/total mensal.py"
    write(repo, path, "".join(f"parcela{i:03} = {i}\n" for i in range(1, 246)))
    commit(repo)
    write(repo, path, "alteracao_nao_publicada = 0\n")
    profile = tmp_path / "profile"
    case = investigations.create(profile, repo, "src", authorized=True,
                                 hypothesis="O total considera as parcelas", contract="Somar parcelas")
    options = ["--repo", str(repo), "--scope", "src", "--ledger-dir", str(profile)]

    for number in (1, 60, 61, 120, 121, 241):
        reference = f"{path}:{number}"
        for selected in (False, True):
            session = terminal.Session(repo=repo, scope="src", data_dir=profile)
            if selected:
                session.execute(f"/caso {case['id']}")
            capsys.readouterr()
            session.execute(f"/buscar parcela{number:03}")
            assert reference in capsys.readouterr().out
            session.execute(f"/ler {reference}")
            body = capsys.readouterr().out
            first = re.search(r"(?m)^\s*(\d+)\s+│", body)
            assert first and int(first[1]) == number
            assert f"parcela{number:03} = {number}" in body
            assert "alteracao_nao_publicada" not in body
            assert session.investigation_id == (case["id"] if selected else None)
            session.execute("/mais")
            following = capsys.readouterr().out
            if number + 60 <= 245:
                assert f"parcela{number + 60:03} = {number + 60}" in following
            else:
                assert "Nenhuma página seguinte" in following
            assert session.investigation_id == (case["id"] if selected else None)

        assert cli.main(["ler", reference, *options]) == 0
        body = capsys.readouterr().out
        first = re.search(r"(?m)^\s*(\d+)\s+│", body)
        assert first and int(first[1]) == number
        assert f"parcela{number:03} = {number}" in body
        assert "alteracao_nao_publicada" not in body

    assert cli.main(["ler", f"{path}:1", *options, "--case-id", case["id"]]) == 1


def test_line_references_accept_windows_separators_and_quoted_spaces(repo, tmp_path, capsys):
    write(repo, "src/total mensal.py", "".join(f"linha_{i}\n" for i in range(1, 63)))
    commit(repo)
    profile = tmp_path / "profile"
    session = terminal.Session(repo=repo, scope="src", data_dir=profile)
    for command in (r"/ler src\total mensal.py:61", '/ler "src/total mensal.py:61"'):
        session.execute(command)
        assert "61 │ linha_61" in capsys.readouterr().out
    assert cli.main(["ler", r"src\total mensal.py:61", "--repo", str(repo), "--scope", "src",
                     "--ledger-dir", str(profile)]) == 0
    assert "61 │ linha_61" in capsys.readouterr().out


@pytest.mark.parametrize("quote", ['"', "'"])
@pytest.mark.parametrize("entry", ["tui", "cli"])
def test_completed_quoted_path_accepts_line_suffix(repo, tmp_path, capsys, quote, entry):
    path = "src/total mensal.py"
    write(repo, path, "".join(f"parcela{i:03} = {i}\n" for i in range(1, 131)))
    commit(repo)
    write(repo, path, "alteracao_local = 0\n")
    profile = tmp_path / "profile"
    session = terminal.Session(repo=repo, scope="src", data_dir=profile)
    session.execute("/indexar")
    capsys.readouterr()
    completer = console_ui._ConsoleCompleter({"/ler": "ler"})
    completer.paths = session.paths
    prefix = f"/ler {quote}src/total"
    suggestions = completer.get_completions(Document(prefix), CompleteEvent(completion_requested=True))
    completion = next(item for item in suggestions if item.text == f"{quote}{path}{quote}")
    command = prefix[:len(prefix) + completion.start_position] + completion.text + ":61"
    assert command == f"/ler {quote}{path}{quote}:61"

    if entry == "tui":
        session.execute(command)
    else:
        assert cli.main(["ler", command.removeprefix("/ler "), "--repo", str(repo), "--scope", "src",
                         "--ledger-dir", str(profile)]) == 0
    output = capsys.readouterr().out
    assert "61 │ parcela061 = 61" in output and "alteracao_local" not in output


def test_quoted_read_references_keep_existing_forms_and_reject_invalid_lines(repo, tmp_path, capsys):
    path = "src/total mensal.py"
    write(repo, path, "".join(f"parcela{i:03} = {i}\n" for i in range(1, 131)))
    commit(repo)
    profile = tmp_path / "profile"
    session = terminal.Session(repo=repo, scope="src", data_dir=profile)
    options = ["--repo", str(repo), "--scope", "src", "--ledger-dir", str(profile)]

    for reference, line in ((f'"{path}:61"', 61), (f"'{path}:61'", 61),
                            (f"{path}:61", 61), (f'"{path}"', 1)):
        session.execute("/ler " + reference)
        assert f"{line} │ parcela{line:03} = {line}" in capsys.readouterr().out
        assert cli.main(["ler", reference, *options]) == 0
        assert f"{line} │ parcela{line:03} = {line}" in capsys.readouterr().out

    invalid = [('"":61', "Use /read PATH"), ("'':61", "Use /read PATH"),
               (f'"{path}":0', "Paginação inválida"), (f'"{path}":131', "fim do arquivo"),
               (f'"{path}":' + "9" * 100, "linha inválido"),
               (f'"{path}":abc', "Nenhuma função com o nome “abc”"), (f'"{path}:61', "Feche as aspas"),
               (f'"{path}\':61', "Feche as aspas")]
    for reference, error in invalid:
        with pytest.raises(ValueError, match=error):
            session.execute("/ler " + reference)
        assert cli.main(["ler", reference, *options]) == 1
        captured = capsys.readouterr()
        shell_error = error.replace("Use /read ", "Use anaconda read ")
        assert shell_error in captured.err and "parcela061" not in captured.out

    with pytest.raises(ValueError, match="Feche as aspas"):
        session.execute('/escopo "src":61')


def test_one_shot_reader_offers_a_continuation_in_the_shell(repo, tmp_path, capsys):
    path = "src/total mensal.py"
    write(repo, path, "".join(f"parcela{i:03} = {i}\n" for i in range(1, 131)))
    commit(repo)
    options = ["--repo", str(repo), "--scope", "src", "--ledger-dir", str(tmp_path / "profile")]

    assert cli.main(["ler", path, *options]) == 0
    page = capsys.readouterr().out
    assert '/more' not in page
    assert 'anaconda read "src/total mensal.py:61"' in page and "same options" in page
    assert cli.main(["ler", path + ":61", *options]) == 0
    next_page = capsys.readouterr().out
    assert "parcela060" not in next_page and "parcela061" in next_page


@pytest.mark.parametrize("mistyped", ["src/inexistente.py", "src/curto.py:400"])
def test_a_failed_new_read_preserves_pending_navigation(repo, tmp_path, capsys, mistyped):
    write(repo, "src/long.py", "".join(f"linha_{number:03} = {number}\n" for number in range(1, 131)))
    write(repo, "src/curto.py", "valor = 1\n")
    commit(repo)
    session = terminal.Session(repo=repo, scope="src", data_dir=tmp_path / "profile")

    session.execute("/ler src/long.py")
    capsys.readouterr()
    with pytest.raises(ValueError):
        session.execute(f"/ler {mistyped}")

    session.execute("/mais")
    assert "linha_061 = 61" in capsys.readouterr().out


def test_literal_posix_colons_in_git_paths_survive_line_references(repo, tmp_path, capsys):
    write(repo, "src/ordinary.py", "value = 1\n")
    commit(repo)

    def object_git(*args, data):
        return subprocess.run(["git", "-C", str(repo), *args], input=data, check=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout.strip()

    blob = object_git("hash-object", "-w", "--stdin", data=b"valor_posix = 7\n")
    nested = object_git("mktree", "-z", data=b"100644 blob " + blob + b"\titem.py\0")
    entries = object_git("ls-tree", "-z", "HEAD:src", data=b"")
    entries += b"100644 blob " + blob + b"\tnome:2025.py\0"
    entries += b"040000 tree " + nested + b"\tdir:2024\0"
    tree = object_git("mktree", "-z", data=entries)
    root = object_git("mktree", "-z", data=b"040000 tree " + tree + b"\tsrc\0")
    old = git(repo, "rev-parse", "HEAD")
    revision = object_git("-c", "user.name=Synthetic Test", "-c", "user.email=test@example.invalid",
                          "-c", "commit.gpgsign=false", "commit-tree", root.decode(), "-p", old,
                          data=b"fixture POSIX\n").decode()
    git(repo, "update-ref", "HEAD", revision, old)
    session = terminal.Session(repo=repo, scope="src", data_dir=tmp_path / "profile")
    for path in ("src/nome:2025.py", "src/dir:2024/item.py"):
        for reference in (path, path + ":1"):
            session.execute("/ler " + reference)
            assert "1 │ valor_posix = 7" in capsys.readouterr().out


def test_drive_and_non_ascii_digits_are_kept_as_literal_paths(repo, tmp_path, monkeypatch):
    write(repo, "src/ordinary.py", "value = 1\n")
    commit(repo)
    calls = []
    original = terminal.read_source

    def record(*args, **kwargs):
        calls.append((args[2], kwargs["start"]))
        return original(*args, **kwargs)

    monkeypatch.setattr(terminal, "read_source", record)
    session = terminal.Session(repo=repo, scope="src", data_dir=tmp_path / "profile")
    for path in ("C:123", "src/ordinary.py:١"):
        with pytest.raises(ValueError):
            session.execute("/ler " + path)
        assert calls[-1] == (path, 1)


@pytest.mark.parametrize("reference, error", [
    ("src/ordinary.py:0", "Paginação inválida"),
    ("src/ordinary.py:3", "fim do arquivo"),
    ("src/empty.py:1", "arquivo está vazio"),
    (f"src/ordinary.py:{sys.maxsize + 1}", "linha inválido"),
    ("src/ordinary.py:" + "9" * 5000, "linha inválido"),
])
def test_line_reference_bounds_are_reported_by_console_and_cli(repo, tmp_path, capsys, reference, error):
    write(repo, "src/ordinary.py", "first\nsecond\n")
    write(repo, "src/empty.py", "")
    commit(repo)
    profile = tmp_path / "profile"
    session = terminal.Session(repo=repo, scope="src", data_dir=profile)
    with pytest.raises(ValueError, match=error):
        session.execute("/ler " + reference)
    assert cli.main(["ler", reference, "--repo", str(repo), "--scope", "src",
                     "--ledger-dir", str(profile)]) == 1
    assert error in capsys.readouterr().err
    assert reader.read_source(repo, "src", "src/ordinary.py", profile, start=3)["lines"] == []
    session.execute("/ler src/empty.py")
    assert "0 lines" in capsys.readouterr().out


def test_citations_keep_privacy_scope_policy_and_head_checks(repo, tmp_path, capsys):
    write(repo, "src/long.py", "".join(f"linha_{i}\n" for i in range(1, 126)))
    write(repo, "src/hidden.py", "password = 'synthetic-private-value'\n")
    write(repo, "src/blocked.py", "value = 1\n")
    write(repo, "other/outside.py", "value = 2\n")
    commit(repo)
    profile = tmp_path / "profile"
    set_policy(profile, repo, ["src"], ["src/blocked.py"], False)
    session = terminal.Session(repo=repo, scope="src", data_dir=profile)
    options = ["--repo", str(repo), "--scope", "src", "--ledger-dir", str(profile)]

    session.execute("/ler src/hidden.py:999")
    hidden = capsys.readouterr().out
    assert "File withheld by the privacy check" in hidden and "synthetic-private-value" not in hidden
    assert cli.main(["ler", "src/hidden.py:999", *options]) == 0
    assert "File withheld by the privacy check" in capsys.readouterr().out
    for reference in ("src/blocked.py:1", "other/outside.py:1"):
        with pytest.raises(ValueError, match="indisponível"):
            session.execute("/ler " + reference)
        assert cli.main(["ler", reference, *options]) == 1
        assert "indisponível" in capsys.readouterr().err

    session.execute("/ler src/long.py:61")
    assert "61 │ linha_61" in capsys.readouterr().out
    write(repo, "src/long.py", "alteracao_publicada = 1\n")
    commit(repo)
    session.execute("/mais")
    changed = capsys.readouterr().out
    assert "O commit mudou" in changed and "alteracao_publicada" not in changed


@pytest.mark.parametrize("failure", [KeyboardInterrupt, ValueError])
def test_interrupted_next_page_can_be_retried_without_storing_the_source(repo, tmp_path, monkeypatch, capsys, failure):
    path = "src/long.py"
    write(repo, path, "".join(f"registro_{i:03} = {i}\n" for i in range(1, 126)))
    revision = commit(repo)
    session = terminal.Session(repo=repo, scope="src", data_dir=tmp_path / "profile")
    session.execute("/ler " + path)
    capsys.readouterr()

    def interrupted(*args, **kwargs):
        raise failure("Git operation timed out")

    with monkeypatch.context() as pause:
        pause.setattr(terminal, "read_source", interrupted)
        if failure is KeyboardInterrupt:
            session.execute("/mais")
        else:
            with pytest.raises(ValueError, match="timed out"):
                session.execute("/mais")
    assert session.page == {"commit": revision, "path": path, "next_line": 61}
    session.execute("/mais")
    page = capsys.readouterr().out
    assert "registro_061 = 61" in page and "registro_060 = 60" not in page
    assert session.page == {"commit": revision, "path": path, "next_line": 121}
    session.execute("/mais")
    assert session.page is None


def test_next_page_discards_previous_position_after_commit_change(repo, tmp_path, capsys):
    path = "src/long.py"
    write(repo, path, "registro = 1\n" * 125)
    commit(repo)
    session = terminal.Session(repo=repo, scope="src", data_dir=tmp_path / "profile")
    session.execute("/ler " + path)
    capsys.readouterr()
    write(repo, path, "registro = 2\n" * 125)
    commit(repo)
    session.execute("/mais")
    assert "O commit mudou" in capsys.readouterr().out
    assert session.page is None
    session.execute("/mais")
    assert "Nenhuma página seguinte" in capsys.readouterr().out


def _blob_reads(monkeypatch):
    requests = []
    run = snapshot._run

    def watch(path, args, env, deadline, data=None):
        if args == ["cat-file", "--batch"]:
            requests.append(tuple(data.decode("ascii").splitlines()))
        return run(path, args, env, deadline, data)

    monkeypatch.setattr(snapshot, "_run", watch)
    return requests


@pytest.mark.parametrize("first", ["read", "search"])
def test_navigation_reads_each_authorized_blob_once_for_one_revision(repo, tmp_path, monkeypatch, capsys, first):
    write(repo, "src/prices.py", "def total(): return 42\n" + "".join(f"value_{n} = {n}\n" for n in range(1, 126)))
    write(repo, "src/order.py", "from .prices import total\ndef checkout(): return total()\n")
    commit(repo)
    prices = git(repo, "rev-parse", "HEAD:src/prices.py")
    order = git(repo, "rev-parse", "HEAD:src/order.py")
    session = terminal.Session(repo=repo, scope="src", data_dir=tmp_path / "ledger")
    requests = _blob_reads(monkeypatch)
    pages = ["/ler src/prices.py", "/mais", "/mais"]
    searches = ["/buscar callers:total", "/buscar calls:checkout", "/buscar total"]
    for query in (pages + searches if first == "read" else searches + pages):
        session.execute(query)
    output = capsys.readouterr().out
    assert "value_60 = 60" in output and "value_125 = 125" in output
    assert "src/order.py" in output and "src/prices.py" in output
    assert sorted(oid for req in requests for oid in req) == sorted([prices, order])
    assert session.page is None
    assert "value_125 = 125" not in repr(session)


@pytest.mark.parametrize("event", ["clear", "profile", "scope", "policy", "change", "other_session"])
def test_navigation_revalidates_boundaries_before_reuse(repo, tmp_path, monkeypatch, capsys, event):
    write(repo, "src/invoice.py", "base_amount = 23\n")
    commit(repo)
    profile = tmp_path / "ledger"
    session = terminal.Session(repo=repo, scope="src", data_dir=profile)
    requests = _blob_reads(monkeypatch)
    session.execute("/ler src/invoice.py")
    session.execute("/ler src/invoice.py")
    assert len(requests) == 1
    capsys.readouterr()
    if event == "clear":
        session.execute("/limpar")
    elif event == "profile":
        session.data_dir = tmp_path / "second"
    elif event == "scope":
        session.apply_scope(".")
    elif event == "policy":
        set_policy(profile, repo, ["src"], [], False)
    elif event == "change":
        write(repo, "src/invoice.py", "base_amount = 49\n")
        commit(repo)
    else:
        session = terminal.Session(repo=repo, scope="src", data_dir=profile)
    session.execute("/ler src/invoice.py")
    assert len(requests) == 2
    output = capsys.readouterr().out
    if event == "change":
        assert "base_amount = 49" in output and "base_amount = 23" not in output
    else:
        assert "base_amount = 23" in output


def test_new_policy_cannot_reveal_a_previously_visible_page_or_search(repo, tmp_path, monkeypatch, capsys):
    write(repo, "src/invoice.py", "base_amount = 23\n" * 70)
    write(repo, "src/shipping.py", "tax_amount = 15\n")
    commit(repo)
    session = terminal.Session(repo=repo, scope="src", data_dir=tmp_path / "ledger")
    requests = _blob_reads(monkeypatch)
    session.execute("/buscar base_amount")
    session.execute("/ler src/invoice.py")
    assert len(requests) == 1 and session.page["next_line"] == 61
    capsys.readouterr()
    set_policy(session.data_dir, repo, ["src"], ["src/invoice.py"], False)
    with pytest.raises(ValueError):
        session.execute("/mais")
    session.execute("/buscar base_amount")
    assert "base_amount = 23" not in capsys.readouterr().out


def test_cache_refuses_changed_privacy_and_drops_the_rejected_text(repo, tmp_path, monkeypatch, capsys):
    write(repo, "src/invoice.py", "base_amount = 23\n")
    commit(repo)
    session = terminal.Session(repo=repo, scope="src", data_dir=tmp_path / "ledger")
    requests = _blob_reads(monkeypatch)
    session.execute("/ler src/invoice.py")
    capsys.readouterr()
    with monkeypatch.context() as changed:
        changed.setattr(reader, "privacy_flags", lambda files: [{"line": 1, "rule": "fixture"}])
        session.execute("/ler src/invoice.py")
    assert "base_amount = 23" not in capsys.readouterr().out
    assert len(requests) == 1
    session.execute("/ler src/invoice.py")
    assert "base_amount = 23" in capsys.readouterr().out and len(requests) == 2


@pytest.mark.parametrize("ceiling", ["MAX_TOTAL_BYTES", "MAX_FILES"])
def test_cache_hits_still_consume_the_git_capture_budget(repo, tmp_path, monkeypatch, capsys, ceiling):
    write(repo, "src/a.py", "first = 10\n")
    write(repo, "src/b.py", "total = 24\n")
    commit(repo)
    session = terminal.Session(repo=repo, scope="src", data_dir=tmp_path / "ledger")
    requests = _blob_reads(monkeypatch)
    session.execute("/ler src/a.py")
    session.execute("/ler src/b.py")
    capsys.readouterr()
    monkeypatch.setattr(snapshot, ceiling, 12 if ceiling == "MAX_TOTAL_BYTES" else 1)
    # The analysis of calls stays within one capture, and what it reuses counts.
    assert session.repository_action("search", query="calls:total")["coverage"]["read_files"] == 1
    assert len(requests) == 2
    session.execute("/buscar total")
    assert "total = 24" in capsys.readouterr().out  # a text search reads the other files too


def test_navigation_reuses_only_eligible_and_privacy_checked_sources(repo, tmp_path, monkeypatch, capsys):
    from anaconda_harness import retrieval

    write(repo, "src/a.py", "def base_fee(): return 1234\n")
    write(repo, "src/b.py", "def tax_fee(): return 5555\n")
    commit(repo)
    private = git(repo, "rev-parse", "HEAD:src/b.py")
    session = terminal.Session(repo=repo, scope="src", data_dir=tmp_path / "ledger")
    requests = _blob_reads(monkeypatch)
    original = retrieval.privacy_flags
    with monkeypatch.context() as changed:
        changed.setattr(retrieval, "privacy_flags", lambda files: ["private"] if "src/b.py" in files else original(files))
        for _ in range(2):
            session.execute("/buscar fee")
            assert "5555" not in capsys.readouterr().out
    session.execute("/buscar fee")
    assert "5555" in capsys.readouterr().out
    assert requests[1:] == [(private,), (private,)]


def test_navigation_cache_has_a_file_limit_and_recent_reads_win(repo, tmp_path, monkeypatch, capsys):
    for letter in "abc":
        write(repo, f"src/{letter}.py", f"{letter} = 3\n")
    commit(repo)
    monkeypatch.setattr(snapshot, "MAX_FILES", 2)
    requests = _blob_reads(monkeypatch)
    session = terminal.Session(repo=repo, scope="src", data_dir=tmp_path / "ledger")
    for letter in "abacab":
        session.execute(f"/ler src/{letter}.py")
    assert len(requests) == 4
    assert requests[1] == requests[3]


def test_reader_reuse_is_reported_separately_and_cleared(repo, tmp_path, capsys):
    source = "def charge(): return 19  # café\n"
    write(repo, "src/invoice.py", source)
    commit(repo)
    session = terminal.Session(repo=repo, scope="src", data_dir=tmp_path / "ledger")
    session.execute("/ler src/invoice.py")
    session.execute("/buscar charge")
    session.execute("/buscar calls:charge")
    capsys.readouterr()
    session.execute("/cache")
    message = capsys.readouterr().out
    assert "Read and search cache" in message and f"{len(source.encode())} UTF-8 bytes" in message
    assert "2 reads avoided" in message and "1 search cache hit" in message
    assert "def charge()" not in message
    session.execute("/limpar")
    session.execute("/cache")
    assert "Read and search cache" not in capsys.readouterr().out


def test_alternating_reader_and_search_keep_the_file_order_and_binary_coverage(repo, tmp_path, monkeypatch):
    from anaconda_harness.retrieval import search_index

    for name, content in [("a.py", "rate = 5\n"), ("b.py", b"not text\0"), ("c.py", "rate = 4\n")]:
        write(repo, "src/" + name, content)
    commit(repo)
    gold = search_index(snapshot.inventory(repo, "src"), "rate")
    session = terminal.Session(repo=repo, scope="src", data_dir=tmp_path / "ledger")
    requests = _blob_reads(monkeypatch)
    session.execute("/ler src/c.py")
    for _ in range(2):
        result = session.repository_action("search", query="rate")
        assert result == gold
        assert result["coverage"]["skipped"]["binary"] == 1
    assert [len(r) for r in requests] == [1, 2, 1]


def test_session_entries_obey_the_total_byte_limit(repo, tmp_path, monkeypatch):
    for letter in "ab":
        write(repo, f"src/{letter}.py", f"{letter} = 'ação'\n")
    commit(repo)
    monkeypatch.setattr(snapshot, "MAX_TOTAL_BYTES", 24)
    requests = _blob_reads(monkeypatch)
    session = terminal.Session(repo=repo, scope="src", data_dir=tmp_path / "ledger")
    for letter in "aabbab":
        session.execute(f"/ler src/{letter}.py")
    assert len(requests) == 4
    assert requests[0] == requests[2] and requests[1] == requests[3]


def test_checkpoint_retains_the_cursor_but_no_text_cache(repo, tmp_path, monkeypatch, capsys):
    write(repo, "src/amounts.py", "amount_row = 412\n" * 70)
    commit(repo)
    session = terminal.Session(repo=repo, scope="src", data_dir=tmp_path / "ledger")
    requests = _blob_reads(monkeypatch)
    session.execute("/ler src/amounts.py")
    session.execute("/checkpoint")
    session.execute("/retomar")
    capsys.readouterr()
    session.execute("/mais")
    assert "61 │ amount_row = 412" in capsys.readouterr().out
    assert len(requests) == 2


@pytest.mark.parametrize("command", ["/ler src/invoice.py", "/buscar charge"])
def test_policy_denial_drops_the_previous_navigation_cache(repo, tmp_path, command, capsys, monkeypatch):
    write(repo, "src/invoice.py", "def charge(): return 17\n")
    commit(repo)
    session = terminal.Session(repo=repo, scope="src", data_dir=tmp_path / "ledger")
    set_policy(session.data_dir, repo, ["src"], [], False)
    requests = _blob_reads(monkeypatch)
    session.execute("/buscar charge")
    capsys.readouterr()
    set_policy(session.data_dir, repo, ["other"], [], False)
    with pytest.raises(ValueError):
        session.execute(command)
    session.execute("/cache")
    output = capsys.readouterr().out
    assert "Read and search cache" not in output and "return 17" not in output
    set_policy(session.data_dir, repo, ["src"], [], False)
    session.execute("/buscar charge")
    assert "charge" in capsys.readouterr().out and len(requests) == 2


def test_hit_count_uses_the_batch_before_replacing_older_entries(repo, tmp_path, monkeypatch, capsys):
    for name in "abc":
        write(repo, f"src/{name}.py", f"charge_{name} = 5\n")
    commit(repo)
    monkeypatch.setattr(snapshot, "MAX_FILES", 2)
    session = terminal.Session(repo=repo, scope="src", data_dir=tmp_path / "ledger")
    requests = _blob_reads(monkeypatch)
    session.execute("/ler src/b.py")
    session.execute("/ler src/c.py")
    session.execute("/buscar charge")
    assert [len(batch) for batch in requests] == [1, 1, 1, 1]  # the last one is outside the capture
    capsys.readouterr()
    session.execute("/cache")
    assert "1 read avoided" in capsys.readouterr().out


def test_navigation_keeps_the_session_constructor_position_for_the_conversation(tmp_path):
    original = terminal.Session(repo=tmp_path)
    copy = terminal.Session(
        original.repo, original.scope, original.model, original.budget, original.data_dir,
        original.paths, original.page, original.audit_id, original.investigation_id, original.blue,
        original.provider, original.skill, original.lenses, original.use_sources, original.include_config,
        original.slice_line, original.ast_cache, original.chat,
    )
    assert copy.chat is original.chat


def test_copying_session_settings_does_not_copy_cached_source(repo, tmp_path, monkeypatch, capsys):
    from dataclasses import replace

    write(repo, "src/bill.py", "total = 11\n")
    commit(repo)
    original = terminal.Session(repo=repo, scope="src", data_dir=tmp_path / "ledger")
    requests = _blob_reads(monkeypatch)
    original.execute("/ler src/bill.py")
    independent = replace(original, page=None)
    independent.execute("/ler src/bill.py")
    assert capsys.readouterr().out.count("total = 11") == 2
    assert len(requests) == 2


def test_a_range_of_lines_shows_only_them(repo, tmp_path, capsys, monkeypatch):
    path = "src/total mensal.py"
    write(repo, path, "".join(f"parcela{i:03} = {i}\n" for i in range(1, 131)))
    commit(repo)
    session = terminal.Session(repo=repo, scope="src", data_dir=tmp_path / "profile")
    for reference in (f'"{path}":10-12', f"{path}:10-12", f'"{path}:10-12"'):
        session.execute("/ler " + reference)
        shown = capsys.readouterr().out
        assert [line.split("│")[0].strip() for line in shown.splitlines() if "│" in line] == ["10", "11", "12"]
    session.execute("/mais")
    assert "13 │ parcela013 = 13" in capsys.readouterr().out
    session.execute(f"/ler {path}:128-900")
    assert "130 │ parcela130" in capsys.readouterr().out
    for reference, error in ((f"{path}:12-10", "vem antes da primeira"), (f"{path}:0-3", "Paginação inválida"), (f"{path}:140-150", "fim do arquivo"), (f"{path}:1-" + "9" * 100, "linha inválido")):
        with pytest.raises(ValueError, match=error):
            session.execute("/ler " + reference)
    monkeypatch.setattr(terminal, "_rich", lambda: True)
    monkeypatch.setattr(terminal.theme, "mode", lambda stream=None: terminal.theme.Mode(rich=True, unicode=True, width=80))
    session.execute(f"/ler {path}:10-12")
    shown = capsys.readouterr().out
    assert [line.strip().startswith("▸") for line in shown.splitlines() if "parcela" in line].count(True) == 3 and "parcela013" not in shown
