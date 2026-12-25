"""`C:\\loja\\src\\a.py`, dragged to the terminal or copied from an editor, is the same file as `src/a.py`."""
import re
import time
from pathlib import PurePosixPath, PureWindowsPath
from types import SimpleNamespace

import pytest

from anaconda_harness import cli, patch_ui, path_spelling, terminal
from anaconda_harness.experiment_data import fixture_repository


def turned(root, text):
    return path_spelling._written_root(root, True).sub(lambda match: "" if match[0][-1] in "\\/" else ".", text)


@pytest.mark.parametrize("text, wanted", [
    (r"explique C:\Users\ana\loja\src\a.py", r"explique src\a.py"), ("explique C:/Users/ana/loja/src/a.py", "explique src/a.py"), ("explique c:/users/ANA/loja/src/a.py:12", "explique src/a.py:12"),
    ("explique /c/Users/ana/loja/src/a.py", "explique src/a.py"), ("explique /mnt/c/Users/ana/loja/src/a.py", "explique src/a.py"), ("file:///C:/Users/ana/loja/src/a.py", "src/a.py"),
    (r"\\?\C:\Users\ana\loja\src\a.py", r"src\a.py"), (r'explique "C:\Users\ana\loja\minha pasta\a.py"', r'explique "minha pasta\a.py"'), (r"C:\\Users\\ana\\loja\\src\\a.py", r"src\\a.py"),
    (r"C:\Users\ana\loja", "."), ("C:\\Users\\ana\\loja\\", ".\\"), (r"C:\Users\ana\loja2\src\a.py", r"C:\Users\ana\loja2\src\a.py"), (r"D:\Users\ana\loja\src\a.py", r"D:\Users\ana\loja\src\a.py"),
    (r"xC:\Users\ana\loja\src\a.py", r"xC:\Users\ana\loja\src\a.py"), ("(C:/Users/ana/loja/src/a.py)", "(src/a.py)"),
])
def test_each_way_to_write_a_windows_path(text, wanted):
    assert turned(PureWindowsPath(r"C:\Users\ana\loja"), text) == wanted


@pytest.mark.parametrize("text, wanted", [(r"explique \\servidor\equipe\loja\src\a.py", r"explique src\a.py"), ("explique //servidor/equipe/loja/src/a.py", "explique src/a.py"),
                                          (r"explique \\servidor\outra\loja\src\a.py", r"explique \\servidor\outra\loja\src\a.py")])
def test_a_network_folder(text, wanted):
    assert turned(PureWindowsPath(r"\\servidor\equipe\loja"), text) == wanted


def test_a_repository_in_the_root_of_a_disk_matches_nothing():
    assert path_spelling._written_root(PureWindowsPath("C:\\"), True) is None and path_spelling._written_root(PurePosixPath("/"), False) is None


@pytest.fixture
def project(tmp_path):
    source = "def total(x):\n    return x + 41\n" + "# filler\n" * 900
    fixture_repository(tmp_path / "repo", {"src/a.py": source, "minha pasta/b.py": "def outro(x):\n    return x + 77\n"} | {f"m{n}.py": f"def f{n}():\n    return {n}\n" + "# filler\n" * 900 for n in range(20)}, "Caminhos")
    return tmp_path


def test_a_question_leaves_the_folder_of_the_person_out(project):
    root = project / "repo"
    assert path_spelling.from_root(f"explique {root}/src/a.py", root) == "explique src/a.py"
    assert path_spelling.from_root(f"explique {root}/src/a.py", root / "src") == "explique src/a.py"  # from a folder of the project too
    assert path_spelling.from_root(f"o que é {root}?", root, question=True) == f"o que é {root}?"
    assert path_spelling.from_root(str(root), root, question=True) == str(root) and path_spelling.from_root(str(root), root) == "."
    for text in ("explique src/a.py", "/etc/passwd", f"{root}2/src/a.py", "http://x/y", "a / b", ""):
        assert path_spelling.from_root(text, root) == text


def test_a_folder_without_git_changes_nothing(tmp_path):
    assert path_spelling.from_root(f"{tmp_path}/a.py", tmp_path) == f"{tmp_path}/a.py"


def test_the_commands_accept_it(project, capsys):
    session, root = terminal.Session(repo=project / "repo", data_dir=project / "p"), project / "repo"
    for line, shown in ((f"/ler {root}/src/a.py", "return x + 41"), (f'/ler "{root}/minha pasta/b.py"', "return x + 77"), (f"/ler {root}/src/a.py:1-2", "return x + 41"), (f"/escopo {root}/src", "src")):
        session.execute(line)
        out = capsys.readouterr().out
        assert shown in out, line


def test_the_options_accept_it(project):
    root = project / "repo"
    args = SimpleNamespace(repo=root, scope=f"{root}/src", target=[f"{root}/src/a.py", "SRC\\A.PY"], config_path=None, allow_path=[f"{root}/minha pasta/"], deny_path=[])
    cli._commit_paths(args)
    assert (args.scope, args.target, args.config_path, args.deny_path) == ("src", ["src/a.py", "src/a.py"], None, []) and args.allow_path[0].rstrip("/") == "minha pasta"


def test_options_without_paths_stay(tmp_path):
    args = SimpleNamespace(repo=None, scope=None)
    cli._commit_paths(args)
    assert args.scope is None


def test_long_text_stays_fast():
    pattern, started = path_spelling._written_root(PureWindowsPath(r"C:\Users\ana\loja"), True), time.monotonic()
    for text in ("\\" * 100_000, "C:" + "\\" * 100_000, "C:\\Users" * 10_000, "/" * 100_000, "file:" * 20_000, "C:\\Users\\ana\\loja" + "\\" * 50_000 + " x"):
        pattern.sub("", text)
    assert time.monotonic() - started < 5


# --------------------------------------------------------------------------------------------------------- the map of a patch request

def test_a_long_map_becomes_a_count_of_each_folder():
    few = [f"src/a{n}.py" for n in range(5)]
    assert [item.text for item in patch_ui._map_items(few)] == few
    many = [f"d{n % 30:02}/a{n}.py" for n in range(400)] + ["raiz.py"]
    items = [item.text for item in patch_ui._map_items(many)]
    assert len(items) <= patch_ui._MOST_FOLDERS + 1 and re.fullmatch(r"d\d\d/  \(14 arquivos\)", items[0]) and items[-1].startswith("… e mais ")
    counted = sum(int(re.search(r"(\d+) arquivos?", text)[1]) for text in items)
    assert counted == len(many)
