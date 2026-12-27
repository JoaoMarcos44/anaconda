"""A name such as icon@2x.png has a scale after the at sign, not a domain. It used to be hidden as an e-mail address."""
from __future__ import annotations

import pytest

from anaconda_harness import privacy, prompt_privacy
from anaconda_harness.experiment_data import fixture_repository
from tests.test_implementation import console


@pytest.mark.parametrize("path", [
    "icon@2x.png", "assets/logo@3x.png", "ios/App/Splash@1x.jpg", "img/photo@2x.webp", "Package@swift-6.2.swift", "Package@swift-5.swift",
    "vendor/lib@1.4.0.tgz", "vendor/lib@1.4.0.tar.gz", "vendor/chart@3.9.1.js",
])
def test_a_scale_or_a_version_is_shown(path):
    assert privacy.display_path(path) == path
    assert not prompt_privacy.sensitive("explique " + path)
    assert privacy.privacy_flags({path: "let x = 1\n"}) == []


@pytest.mark.parametrize("path", [
    "ana@gmail.com.txt", "ana@empresa.com.br/notas.md", "ana.souza@empresa.py", "backup-ana@uol.com.br.zip", "ana@2x.com", "ana@1.2.example.org", "ana@v2.io", "ana@v2.py", "ana@1.2.js", "ana@swift-6.com", "ana@swift.org.png",
])
def test_an_address_is_still_hidden(path):
    assert privacy.display_path(path) == "[caminho oculto]"
    assert prompt_privacy.sensitive("explique " + path)


def test_the_index_shows_the_name(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    repo = tmp_path / "repo"
    fixture_repository(repo, {"Package@swift-6.2.swift": "let package = Package(name: \"Shop\")\n"}, "app")
    _, out, err, _ = console(repo, tmp_path / "profile", ["/indexar", "/sair"])
    assert "Package@swift-6.2.swift" in out and "[caminho oculto]" not in out + err
