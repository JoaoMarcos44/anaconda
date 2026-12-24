import importlib.machinery
import os
import subprocess
from pathlib import Path

import pytest

from anaconda_harness.typescript_context import _parser_path


NATIVE_SUFFIX = importlib.machinery.EXTENSION_SUFFIXES[-1]
PACK = "tree_sitter_language_pack"


@pytest.fixture
def installed_packages(tmp_path, monkeypatch):
    site = tmp_path / "site-packages"
    site.mkdir()
    repo = tmp_path / "repository"
    repo.mkdir()
    monkeypatch.setattr("anaconda_harness.typescript_context.sysconfig.get_path", lambda _: str(site))
    package(site, "tree_sitter")
    return site, repo


def package(site, name):
    directory = site / name
    directory.mkdir()
    (directory / "__init__.py").write_text("", encoding="utf-8")
    return directory


def language_pack(site):
    directory = package(site, PACK)
    bindings = directory / "bindings"
    bindings.mkdir()
    (bindings / "__init__.py").write_text("", encoding="utf-8")
    (bindings / f"typescript{NATIVE_SUFFIX}").write_bytes(b"native fixture")
    return bindings


def symlink_or_skip(link, target, *, directory=False):
    try:
        link.symlink_to(target, target_is_directory=directory)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"symbolic links unavailable: {exc}")


@pytest.mark.parametrize("grammar", ["tree_sitter_typescript", "tree_sitter_go", "tree_sitter_rust"])
def test_simple_grammar_packages_remain_available(installed_packages, grammar):
    site, repo = installed_packages
    package(site, grammar)
    assert _parser_path(repo, grammar) == str(site.resolve())


def test_simple_grammar_without_initializer_is_unavailable(installed_packages):
    site, repo = installed_packages
    (site / "tree_sitter_typescript").mkdir()
    assert _parser_path(repo, "tree_sitter_typescript") is None


def test_language_pack_with_local_platform_binding_is_available(installed_packages):
    site, repo = installed_packages
    language_pack(site)
    assert _parser_path(repo, PACK) == str(site.resolve())


def test_language_pack_without_bindings_is_unavailable(installed_packages):
    site, repo = installed_packages
    package(site, PACK)
    assert _parser_path(repo, PACK) is None


def test_language_pack_with_empty_bindings_is_unavailable(installed_packages):
    site, repo = installed_packages
    bindings = package(site, PACK) / "bindings"
    bindings.mkdir()
    assert _parser_path(repo, PACK) is None


def test_language_pack_without_binding_initializer_is_unavailable(installed_packages):
    site, repo = installed_packages
    bindings = language_pack(site)
    (bindings / "__init__.py").unlink()
    assert _parser_path(repo, PACK) is None


def test_language_pack_without_compatible_native_binding_is_unavailable(installed_packages):
    site, repo = installed_packages
    bindings = language_pack(site)
    (bindings / f"typescript{NATIVE_SUFFIX}").unlink()
    incompatible_suffix = ".so" if os.name == "nt" else ".pyd"
    (bindings / f"typescript{incompatible_suffix}").write_bytes(b"foreign fixture")
    assert _parser_path(repo, PACK) is None


def test_language_pack_rejects_foreign_abi_with_platform_suffix(installed_packages):
    site, repo = installed_packages
    bindings = language_pack(site)
    (bindings / f"typescript{NATIVE_SUFFIX}").unlink()
    (bindings / f"typescript.cpython-foreign{NATIVE_SUFFIX}").write_bytes(b"foreign fixture")
    assert _parser_path(repo, PACK) is None


@pytest.mark.parametrize("impostor", ["source", "bytecode", "package"])
def test_language_pack_rejects_python_grammar_substitutes(installed_packages, impostor):
    site, repo = installed_packages
    bindings = language_pack(site)
    if impostor == "package":
        directory = bindings / "javascript"
        directory.mkdir()
        (directory / "__init__.py").write_text("", encoding="utf-8")
    else:
        suffix = ".py" if impostor == "source" else ".pyc"
        (bindings / f"javascript{suffix}").write_bytes(b"python fixture")
    assert _parser_path(repo, PACK) is None


def test_language_pack_allows_plain_python_cache(installed_packages):
    site, repo = installed_packages
    bindings = language_pack(site)
    cache = bindings / "__pycache__"
    cache.mkdir()
    (cache / "__init__.cpython-313.pyc").write_bytes(b"cache fixture")
    assert _parser_path(repo, PACK) == str(site.resolve())


def test_language_pack_rejects_link_in_python_cache(installed_packages):
    site, repo = installed_packages
    bindings = language_pack(site)
    cache = bindings / "__pycache__"
    cache.mkdir()
    target = repo / "cache.pyc"
    target.write_bytes(b"repository fixture")
    symlink_or_skip(cache / "__init__.cpython-313.pyc", target)
    assert _parser_path(repo, PACK) is None


def test_language_pack_rejects_directory_named_like_native_binding(installed_packages):
    site, repo = installed_packages
    bindings = language_pack(site)
    (bindings / f"javascript{NATIVE_SUFFIX}").mkdir()
    assert _parser_path(repo, PACK) is None


@pytest.mark.parametrize("entry", ["initializer", "library", "other"])
def test_language_pack_rejects_links_inside_bindings(installed_packages, entry):
    site, repo = installed_packages
    bindings = language_pack(site)
    names = {
        "initializer": "__init__.py",
        "library": f"typescript{NATIVE_SUFFIX}",
        "other": "helper.py",
    }
    link = bindings / names[entry]
    if link.exists():
        link.unlink()
    target = repo / names[entry]
    target.write_bytes(b"repository fixture")
    symlink_or_skip(link, target)
    assert _parser_path(repo, PACK) is None


def test_language_pack_rejects_dangling_binding_link(installed_packages):
    site, repo = installed_packages
    bindings = language_pack(site)
    symlink_or_skip(bindings / f"other{NATIVE_SUFFIX}", repo / "missing")
    assert _parser_path(repo, PACK) is None


def test_language_pack_rejects_linked_bindings_directory(installed_packages):
    site, repo = installed_packages
    directory = package(site, PACK)
    target = repo / "bindings"
    target.mkdir()
    (target / "__init__.py").write_text("", encoding="utf-8")
    (target / f"typescript{NATIVE_SUFFIX}").write_bytes(b"repository fixture")
    symlink_or_skip(directory / "bindings", target, directory=True)
    assert _parser_path(repo, PACK) is None


def test_language_pack_does_not_resolve_linked_bindings_directory(installed_packages, monkeypatch):
    site, repo = installed_packages
    directory = package(site, PACK)
    target = repo / "bindings"
    target.mkdir()
    link = directory / "bindings"
    symlink_or_skip(link, target, directory=True)
    original_resolve = Path.resolve

    def resolve_without_following_link(path, *args, **kwargs):
        assert path != link, "attempted to resolve the linked bindings directory"
        return original_resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve_without_following_link)
    assert _parser_path(repo, PACK) is None


@pytest.mark.skipif(os.name != "nt", reason="Windows junctions")
def test_language_pack_rejects_junction_inside_bindings(installed_packages):
    site, repo = installed_packages
    bindings = language_pack(site)
    target = repo / "junction-target"
    target.mkdir()
    junction = bindings / f"other{NATIVE_SUFFIX}"
    subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(junction), str(target)],
        check=True,
        capture_output=True,
    )
    assert _parser_path(repo, PACK) is None


def test_validation_does_not_execute_package_code(installed_packages):
    site, repo = installed_packages
    bindings = language_pack(site)
    marker = repo / "executed"
    payload = f"open({str(marker)!r}, 'w').write('executed')\n"
    (bindings.parent / "__init__.py").write_text(payload, encoding="utf-8")
    (bindings / "__init__.py").write_text(payload, encoding="utf-8")
    assert _parser_path(repo, PACK) == str(site.resolve())
    assert not marker.exists()
