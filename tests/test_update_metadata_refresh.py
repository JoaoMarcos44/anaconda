"""A real directory listing can change without a new modification timestamp."""
import os

import pytest

from anaconda_harness import updater


def _distribution(site, version, *, abandoned=False):
    prefix = "~naconda" if abandoned else "anaconda"
    path = site / f"{prefix}_research_harness-{version}.dist-info"
    path.mkdir()
    (path / "METADATA").write_text(
        f"Metadata-Version: 2.1\nName: anaconda-research-harness\nVersion: {version}\n",
        encoding="utf-8",
    )
    return path


@pytest.fixture
def places(tmp_path, monkeypatch):
    local, fallback = tmp_path / "site", tmp_path / "other"
    local.mkdir()
    fallback.mkdir()
    monkeypatch.setattr(updater, "_site_paths", lambda: [str(local), str(fallback)])
    return local, fallback


def _same_time(site):
    # Match the coarse clock of a directory that pip updates twice within a tick.
    os.utime(site, ns=(1_680_000_000_000_000_000,) * 2)


def test_interrupted_install_is_visible_after_an_initial_miss(places):
    local, _ = places
    _same_time(local)
    with pytest.raises(updater.UpdateError):
        updater._distribution()
    _distribution(local, "1.3.0", abandoned=True)
    _same_time(local)
    found = updater._distribution()
    assert updater._abandoned(found) and found.version == "1.3.0"


def test_finished_install_supersedes_the_saved_copy_with_the_same_directory_time(places):
    local, _ = places
    _distribution(local, "1.3.0", abandoned=True)
    _same_time(local)
    assert updater._abandoned(updater._distribution())
    _distribution(local, "1.4.0")
    _same_time(local)
    found = updater._distribution()
    assert not updater._abandoned(found) and found.version == "1.4.0"


def test_refresh_preserves_site_order_and_prefers_a_live_install(places):
    local, fallback = places
    _distribution(local, "1.0.0", abandoned=True)
    _distribution(fallback, "2.0.0")
    _same_time(local)
    assert updater._distribution().version == "2.0.0"
    _distribution(local, "1.4.0")
    _same_time(local)
    assert updater._distribution().version == "1.4.0"


def test_replacing_metadata_does_not_reuse_a_missing_directory(places, tmp_path):
    local, _ = places
    old = _distribution(local, "1.0.0")
    _same_time(local)
    assert updater._distribution().version == "1.0.0"
    old.rename(tmp_path / "old")
    _distribution(local, "1.4.0")
    _same_time(local)
    assert updater._distribution().version == "1.4.0"
