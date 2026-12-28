"""Preserve project warning filters in reviewed pytest runs."""
import sys

import pytest

from anaconda_harness import sandbox_git


@pytest.mark.parametrize("required", [False, True], ids=["generic", "must-pass"])
@pytest.mark.parametrize("config,options,mark,interrupted", [
    pytest.param("", (), "", False, id="default"),
    pytest.param("addopts = -o filterwarnings=error\n", (), "", True, id="addopts-override"),
    pytest.param("addopts = --override-ini=filterwarnings=error::UserWarning\n", (), "", True, id="named-filter"),
    pytest.param("addopts = -o filterwarnings=error\n", ("-W", "ignore::UserWarning"), "", False,
                 id="command-over-addopts"),
    pytest.param("addopts = -o filterwarnings=error\n", (), "ignore::UserWarning", False,
                 id="marker-over-addopts"),
    pytest.param("filterwarnings = error\n", (), "", True, id="ini-filter"),
    pytest.param("", ("-o", "filterwarnings=error"), "", True, id="explicit-override"),
    pytest.param("filterwarnings = error\n", ("-W", "ignore::UserWarning"), "", False, id="warning-option-ignore"),
    pytest.param("filterwarnings = ignore\n", ("-W", "error::UserWarning"), "", True, id="warning-option-error"),
    pytest.param("filterwarnings = error\n", ("-W", "error::UserWarning"), "ignore::UserWarning", False,
                 id="marker-ignore"),
    pytest.param("filterwarnings = ignore\n", ("-W", "ignore::UserWarning"), "error::UserWarning", True,
                 id="marker-error"),
    pytest.param("addopts = -o filterwarnings=ignore -o filterwarnings=error\n", (), "", True,
                 id="last-addopts-error"),
    pytest.param("addopts = -o filterwarnings=error -o filterwarnings=ignore\n", (), "", False,
                 id="last-addopts-ignore"),
    pytest.param("addopts = -o filterwarnings=error\n", ("-o", "filterwarnings=ignore"), "", False,
                 id="explicit-last-ignore"),
    pytest.param("addopts = -o filterwarnings=ignore\n", ("-o", "filterwarnings=error"), "", True,
                 id="explicit-last-error"),
])
def test_reviewed_pytest_applies_warning_filters(tmp_path, required, config, options, mark, interrupted):
    (tmp_path / "pytest.ini").write_text("[pytest]\n" + config, encoding="utf-8")
    decorator = f"@pytest.mark.filterwarnings({mark!r})\n" if mark else ""
    source = (
        "from pathlib import Path\nimport warnings\nimport pytest\n"
        + decorator
        + "def test_warning():\n"
        "    Path('state.txt').write_text('entered', encoding='utf-8')\n"
        "    warnings.warn('synthetic warning', UserWarning)\n"
        "    Path('state.txt').write_text('returned', encoding='utf-8')\n"
    )
    (tmp_path / "test_warning.py").write_text(source, encoding="utf-8")
    selector = "test_warning.py::test_warning"
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *options, selector]
    proof = {"must_pass": (selector,)} if required else {}
    result = sandbox_git.execute_reviewed(command, tmp_path, 60, **proof)
    state = tmp_path / "state.txt"
    assert state.is_file(), result.output
    assert state.read_text(encoding="utf-8") == ("entered" if interrupted else "returned"), result.output
    assert (result.code, result.timed_out) == (1 if interrupted else 0, False), result.output
