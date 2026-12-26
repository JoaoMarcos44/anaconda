"""The parser fallback also accepts textual checkout paths, without loading local tools."""
import os
from pathlib import Path
import shutil

import pytest

from anaconda_harness import forensics, java_context, typescript_context


@pytest.mark.parametrize("relative", [True, False])
@pytest.mark.parametrize("inside", [True, False])
def test_text_paths_enforce_the_same_package_boundary_as_paths(tmp_path, monkeypatch, relative, inside):
    checkout = tmp_path / "projeto com ação"
    checkout.mkdir()
    site = (checkout if inside else tmp_path) / "site-packages"
    for module in ("tree_sitter", "tree_sitter_typescript"):
        folder = site / module
        folder.mkdir(parents=True)
        (folder / "__init__.py").touch()
    monkeypatch.chdir(checkout)
    monkeypatch.setattr(typescript_context.sysconfig, "get_path", lambda _: str(site))
    expected = None if inside else str(site.resolve())
    location = "." if relative else str(checkout)
    assert typescript_context._parser_path(Path(location)) == expected
    assert typescript_context._parser_path(location) == expected


def test_a_jdk_and_local_packages_inside_the_current_checkout_are_not_used(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    tools = tmp_path / "tools"
    tools.mkdir()
    java = tools / ("java.exe" if os.name == "nt" else "java")
    java.touch()
    java.chmod(0o755)
    for name in ("tree_sitter", "tree_sitter_java"):
        (tools / name).mkdir()
        (tools / name / "__init__.py").touch()
    monkeypatch.setenv("PATH", str(tools))
    assert shutil.which(java.name) == str(java)
    monkeypatch.setattr(java_context, "_java_launcher", lambda *args: pytest.fail("an excluded JDK must not run"))
    monkeypatch.setattr(typescript_context.sysconfig, "get_path", lambda _: str(tools))
    monkeypatch.setattr(forensics, "_parse", lambda *args: pytest.fail("an excluded grammar must not run"))
    sources = {"Counter.java": "class Counter {\n  int next() { return 1; }\n}\n"}
    assert java_context.find_methods(sources, ("next",), ".") is None
    assert java_context.find_methods(sources, ("next",), str(tmp_path)) is None
    assert java_context.find_methods(sources, ("next",), tmp_path) is None
