"""A synthetic filesystem boundary for the repository and session tests."""
import pytest


@pytest.fixture
def discovery_root(tmp_path, monkeypatch):
    """Keep checkout discovery in a synthetic home even under Windows' hidden AppData."""
    from pathlib import Path

    from anaconda_harness import repository_discovery as discovery

    original = discovery._plain_directory
    ancestors = set(tmp_path.parents)
    monkeypatch.setattr(discovery, "_plain_directory", lambda path: path in ancestors or original(path))
    monkeypatch.setattr(discovery, "__file__", str(tmp_path / "install" / "package" / "discovery.py"))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    return tmp_path
