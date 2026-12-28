"""Long pytest selections must survive the reviewed-process boundary."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace

import pytest

from anaconda_harness import sandbox_git


def _windows_command_length(command):
    line = subprocess.list2cmdline(command)
    return len(line.encode("utf-16-le", "surrogatepass")) // 2 + 1


def _project_entries(root):
    return {
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if "__pycache__" not in path.relative_to(root).parts
    }


def _long_selection(root):
    tests = root / "tests"
    tests.mkdir()
    (root / "pytest.ini").write_text(
        "[pytest]\ndisable_test_id_escaping_and_forfeit_all_rights_to_community_support = True\n",
        encoding="utf-8",
    )
    (root / "conftest.py").write_text(
        "import json\n"
        "from pathlib import Path\n"
        "def pytest_addoption(parser):\n"
        "    parser.addoption('--rsi-label', action='append', dest='rsi_label')\n"
        "def pytest_collection_modifyitems(config, items):\n"
        "    observed = {'args': config.args, 'labels': config.getoption('rsi_label'),\n"
        "                'items': [item.nodeid for item in items]}\n"
        "    Path('observed.json').write_text(json.dumps(observed), encoding='utf-8')\n",
        encoding="utf-8",
    )
    (root / "phase.txt").write_text("red", encoding="utf-8")
    files = ("tests/test_ação.py", "tests/test_bêta.py")
    identifiers = []
    for label, file in zip(("primeiro", "segundo"), files):
        ids = [f"{label} caso {number:03d} café com espaço " + "x" * 85 for number in range(180)]
        identifiers.append(ids)
        (root / file).write_text(
            "from pathlib import Path\n"
            "import pytest\n"
            f"@pytest.mark.parametrize('case', range(180), ids={json.dumps(ids)})\n"
            "def test_item(case):\n"
            "    assert case != 0 or Path('phase.txt').read_text(encoding='utf-8') == 'green'\n",
            encoding="utf-8",
        )
    selectors = [
        f"{files[index]}::test_item[{identifiers[index][number]}]"
        for number in reversed(range(180))
        for index in (1, 0)
    ]
    labels = [" espaço no começo e no fim ", 'café "duplo" \\ caminho']
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
               "--rsi-label", labels[0], "--rsi-label", labels[1], *selectors]
    assert _windows_command_length(command) > 32767
    return command, files, labels, selectors


def test_long_selectors_preserve_pytest_arguments_and_separate_red_green_receipts(tmp_path, monkeypatch):
    command, files, labels, selectors = _long_selection(tmp_path)
    host_temp = tmp_path / "host-temp"
    host_temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(host_temp))
    before = _project_entries(tmp_path)

    launches = []
    popen = subprocess.Popen

    def record_launch(arguments, *args, **kwargs):
        launches.append(_windows_command_length(arguments))
        return popen(arguments, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", record_launch)
    targets = tuple(reversed(files))
    red = sandbox_git.execute_reviewed(command, tmp_path, 60, must_pass=targets, case_files=targets,
                                       require_red=True, require_each_red=True)
    assert (red.code, red.timed_out) == (1, False), red.output
    observed = json.loads((tmp_path / "observed.json").read_text(encoding="utf-8"))
    assert observed == {"args": selectors, "labels": labels, "items": selectors}
    assert _project_entries(tmp_path) == before | {"observed.json"}
    assert not list(host_temp.iterdir())

    (tmp_path / "phase.txt").write_text("green", encoding="utf-8")
    green = sandbox_git.execute_reviewed(command, tmp_path, 60, must_pass=targets, case_files=targets)
    assert (green.code, green.timed_out) == (0, False), green.output
    observed = json.loads((tmp_path / "observed.json").read_text(encoding="utf-8"))
    assert observed == {"args": selectors, "labels": labels, "items": selectors}
    assert len(red.cases) == len(green.cases) == 2
    assert all(type(receipt) is bytes and len(receipt) == 32 for receipt in red.cases)
    assert red.cases == green.cases and red.cases[0] != red.cases[1]
    assert launches and all(length <= 32767 for length in launches)
    assert _project_entries(tmp_path) == before | {"observed.json"}
    assert not list(host_temp.iterdir())


@pytest.mark.parametrize("failure", [OSError("launch failed"), KeyboardInterrupt()], ids=["error", "cancel"])
def test_long_selector_temporary_files_are_removed_when_launch_is_interrupted(tmp_path, monkeypatch, failure):
    command, files, _, _ = _long_selection(tmp_path)
    host_temp = tmp_path / "host-temp"
    host_temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(host_temp))
    before = _project_entries(tmp_path)

    def fail_launch(*args, **kwargs):
        raise failure

    monkeypatch.setattr(subprocess, "Popen", fail_launch)
    with pytest.raises(type(failure)) as caught:
        sandbox_git.execute_reviewed(command, tmp_path, 60, must_pass=files, case_files=files,
                                     require_red=True, require_each_red=True)
    assert caught.value is failure
    assert _project_entries(tmp_path) == before
    assert not list(host_temp.iterdir())


@pytest.mark.parametrize("platform", ["linux", "darwin", "win32"])
def test_runner_and_large_arguments_stay_out_of_the_host_command_on_timeout(tmp_path, monkeypatch, platform):
    checkout, scratch = tmp_path / "repo", tmp_path / "scratch"
    checkout.mkdir()
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    command, files, _, _ = _long_selection(checkout)
    marker = "cotação longa " * 20_000
    assert len(marker.encode("utf-8")) > 256 * 1024
    command[3:3] = ["--rsi-label", marker]
    before = _project_entries(checkout)
    # Select a launch path without changing os.name or sys.platform for pytest and pathlib.
    monkeypatch.setattr(sandbox_git, "os", SimpleNamespace(name="nt" if platform == "win32" else "posix", pathsep=":"))
    prefix = str(tmp_path / "runtime")
    monkeypatch.setattr(sandbox_git, "sys", SimpleNamespace(platform=platform, executable=sys.executable,
                                                          prefix=prefix, base_prefix=prefix))
    launched = []

    def timeout(launch, cwd, timeout_s, *, tail):
        launched.append(True)
        assert tail and _windows_command_length(launch) <= 32767
        assert marker not in launch and command[-1] not in launch
        if platform == "linux":
            guest = launch[launch.index("--") + 1:]
            read_only = {launch[i + 2]: Path(launch[i + 1])
                         for i, option in enumerate(launch) if option == "--ro-bind"}
            assert all(name.startswith("/") and name in read_only for name in guest[2:])
            driver, arguments = (read_only[name] for name in guest[2:])
            assert launch[launch.index("--bind") + 1:launch.index("--bind") + 3] == [str(checkout.resolve()), "/work"]
        else:
            guest = launch
            driver, arguments = map(Path, guest[2:])
        assert guest[:2] == [command[0], "-P"]
        assert driver != arguments and driver.is_file() and arguments.is_file()
        assert all(p.resolve().is_relative_to(scratch.resolve()) for p in (driver, arguments))
        argv = json.loads(arguments.read_text(encoding="ascii"))
        assert argv[0] == "-c" and argv[2:] == command[3:]
        options = json.loads(argv[1])
        assert options[1:3] == [list(files), list(files)]
        assert (checkout / options[3]).is_file()
        return sandbox_git.Outcome(-1, "", 60.0, True)

    monkeypatch.setattr(sandbox_git, "execute", timeout)
    outcome = sandbox_git.execute_reviewed(command, checkout, 60, must_pass=files, case_files=files,
                                           require_red=True, require_each_red=True)
    assert launched == [True] and outcome.timed_out and outcome.cases == ()
    assert _project_entries(checkout) == before and not list(scratch.iterdir())
