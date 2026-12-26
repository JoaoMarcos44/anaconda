"""Java line selection uses committed source and never widens an ambiguous slice."""
import shutil
import subprocess

import pytest

from anaconda_harness import providers
from anaconda_harness import cli, conversation, java_context, slicing, terminal
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.policy import set_policy
from anaconda_harness.snapshot import (
    MAX_EXACT_JAVA_BYTES, MAX_EXCERPT_FILE_BYTES, MAX_FILE_BYTES, _environment, _git_executable, inventory,
)


PATH = "src/Conversor.java"
LINES = [
    "package amostra;", "", "import java.util.Locale;", "", "final class Conversor {",
    "    String converter(String texto) {", '        return "café:" + texto.toUpperCase(Locale.ROOT);',
    "    }", "", "    String converter(int numero) {", '        return "OUTRA" + numero;', "    }", "}",
]
SOURCE = "\r\n".join(LINES) + "\r\n"


@pytest.fixture
def java_project(tmp_path):
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    commit = fixture_repository(repo, {
        PATH: SOURCE,
        "src/Ambigua.java": "class Ambigua {\n    int a() { return 1; } int a(int n) { return n; }\n}\n",
        "src/Compacta.java": "class Compacta { int a() { return 1; } }\n",
        "src/Aninhada.java": ("class Aninhada {\n    void a() {\n        class Local {\n"
                              "            int b() { return 1; }\n        }\n    }\n}\n"),
        "src/Bom.java": "\ufeffpackage demo;\nclass Bom {\n    int a() { return 1; }\n}\n",
        "src/Grande.java": "class Grande {\n    int a() { return 1; }\n}\n" + "// xxxxxxxxxx\n" * 60_000,
        "src/Invalida.java": "class Invalida { void quebrado( }\n",
        "src/python.py": "def dobro(x):\n    valor = x * 2\n    return valor\n",
    }, "Java line slice")
    (repo / PATH).write_text(SOURCE.replace("toUpperCase", "NAO_ENVIAR"), encoding="utf-8")
    return repo, profile, commit


def preview(repo, profile, path, line):
    payload = []
    code = cli.main([f"--repo={repo}", f"--scope={path}", f"--ledger-dir={profile}",
                     "--authorized", f"--slice={line}"], on_json=payload.append)
    return code, payload[-1] if payload else {}


def large_java_source(size):
    start = "\ufeffpackage amostra;\r\nimport java.util.Locale;\r\nfinal class Grande {\r\n    //"
    end = ("\r\n    String converter(String texto) {\r\n"
           '        return "café\u2028:" + texto.toUpperCase(Locale.ROOT);\r\n'
           "    }\r\n}\r\n")
    return start + "x" * (size - len((start + end).encode("utf-8"))) + end


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
@pytest.mark.parametrize("size", [MAX_FILE_BYTES, MAX_FILE_BYTES + 1, 77_327, MAX_EXACT_JAVA_BYTES,
                                  MAX_EXACT_JAVA_BYTES + 1, MAX_EXCERPT_FILE_BYTES])
def test_java_slice_large_exact_file_uses_committed_physical_lines(tmp_path, size):
    path = "src/Grande.java"
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    source = large_java_source(size)
    assert len(source.encode("utf-8")) == size
    commit = fixture_repository(repo, {path: source}, "Large Java line slice")
    (repo / path).write_bytes(source.replace("toUpperCase", "UNCOMMITTED_ONLY").encode("utf-8"))
    revision = conversation.GitScope(repo, path, profile, 6).revision()

    part = slicing.committed_slice(revision, 6)

    expected = slicing.physical_lines(source)
    assert (part["path"], part["commit"], part["criterion"], part["source_bytes"]) == (path, commit, 6, size)
    assert part["lines"] == [{"line": n, "text": expected[n - 1]} for n in (1, 2, 5, 6, 7)]
    assert (path in inventory(repo, "src").entries) == (size <= MAX_FILE_BYTES)


def test_java_slice_above_the_excerpt_limit_rejects_before_parsing(tmp_path, monkeypatch):
    path = "src/Grande.java"
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    fixture_repository(repo, {path: large_java_source(MAX_EXCERPT_FILE_BYTES + 1)}, "Oversized Java slice")
    monkeypatch.setattr(slicing, "find_methods", lambda *_args, **_kwargs: pytest.fail("Parser não deve executar"))
    revision = conversation.GitScope(repo, path, profile, 6).revision()
    with pytest.raises(ValueError, match="passa de 768 KiB"):
        slicing.committed_slice(revision, 6)


def test_python_slice_above_the_excerpt_limit_rejects(tmp_path, monkeypatch):
    path = "src/grande.py"
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    source = "def calcular():\n    return 1\n#" + "x" * MAX_EXCERPT_FILE_BYTES
    fixture_repository(repo, {path: source}, "Oversized Python slice")
    monkeypatch.setattr(slicing, "slice_text", lambda *_args: pytest.fail("Parser não deve executar"))
    revision = conversation.GitScope(repo, path, profile, 2).revision()
    with pytest.raises(ValueError, match="passa de 768 KiB"):
        slicing.committed_slice(revision, 2)


def test_slice_of_a_large_unreadable_file_does_not_blame_its_size(tmp_path):
    path = "src/grande.py"
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    fixture_repository(repo, {path: "def calcular():\n    return 1\n#\0" + "x" * MAX_FILE_BYTES}, "Binary Python slice")
    revision = conversation.GitScope(repo, path, profile, 2).revision()
    with pytest.raises(ValueError, match="não está disponível"):
        slicing.committed_slice(revision, 2)


def test_large_java_slice_rejects_changed_head(tmp_path, monkeypatch):
    path = "src/Grande.java"
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    fixture_repository(repo, {path: large_java_source(77_327)}, "Large Java slice before HEAD change")
    revision = conversation.GitScope(repo, path, profile, 6).revision()
    subprocess.run([_git_executable(), "-C", str(repo), "-c", "user.name=Fixture",
                    "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false",
                    "-c", "core.hooksPath=", "commit", "--allow-empty", "-qm", "Changed HEAD"],
                   env=_environment(), check=True, capture_output=True, timeout=30)
    monkeypatch.setattr(slicing, "find_methods", lambda *_args, **_kwargs: pytest.fail("Parser não deve executar"))
    with pytest.raises(ValueError, match="commit mudou"):
        slicing.committed_slice(revision, 6)


def test_large_java_slice_checks_policy_and_privacy_before_parsing(tmp_path, monkeypatch):
    path = "src/Grande.java"
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    source = large_java_source(77_327)
    fixture_repository(repo, {path: source}, "Large Java slice privacy")
    scope = conversation.GitScope(repo, path, profile, 6)
    monkeypatch.setattr(slicing, "find_methods", lambda *_args, **_kwargs: pytest.fail("Parser não deve executar"))
    set_policy(profile, repo, ["src"], [path], False)
    with pytest.raises(ValueError, match="política"):
        slicing.committed_slice(scope.revision(), 6)
    set_policy(profile, repo, ["src"], [], False)
    checked = []
    monkeypatch.setattr(slicing, "privacy_flags", lambda files: checked.append(files) or [{"rule": "fixture"}])
    with pytest.raises(ValueError, match="privacidade"):
        slicing.committed_slice(scope.revision(), 6)
    assert checked == [{path: source}]


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_java_slice_selects_only_overload_from_commit(java_project):
    repo, profile, commit = java_project
    for criterion, expected in ((7, [1, 3, 6, 7, 8]), (11, [1, 3, 10, 11, 12])):
        code, part = preview(repo, profile, PATH, criterion)
        assert code == 0
        assert (part["path"], part["commit"], part["criterion"]) == (PATH, commit, criterion)
        assert part["lines"] == [{"line": n, "text": LINES[n - 1]} for n in expected]
    code, python = preview(repo, profile, "src/python.py", 3)
    assert code == 0 and [row["line"] for row in python["lines"]] == [1, 2, 3]
    code, bom = preview(repo, profile, "src/Bom.java", 3)
    assert code == 0 and bom["lines"] == [{"line": 1, "text": "\ufeffpackage demo;"},
                                          {"line": 3, "text": "    int a() { return 1; }"}]


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_java_slice_rejects_ambiguous_outside_invalid_and_unavailable_parser(java_project, monkeypatch):
    repo, profile, _ = java_project
    for path, line in ((PATH, 4), (PATH, 100), ("src/Ambigua.java", 2), ("src/Compacta.java", 1),
                       ("src/Aninhada.java", 4), ("src/Invalida.java", 1), ("src/Grande.java", 2)):
        assert preview(repo, profile, path, line)[0] == 1
    monkeypatch.setattr(java_context, "select", lambda *_args, **_kwargs: None)
    assert preview(repo, profile, PATH, 7)[0] == 1


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_java_slice_consent_budget_and_checkpoint(java_project, monkeypatch):
    repo, profile, _ = java_project
    sent, confirmed = [], []
    monkeypatch.setattr(providers.codex, "complete", lambda prompt, *_args, **_kwargs: (sent.append(prompt) or "Feito.", None))
    scope = conversation.GitScope(repo, PATH, profile, 7)
    with pytest.raises(ValueError, match="(?i)cancelado"):
        conversation.Conversation().ask("Explique esta linha.", conversation.ChatSettings(), scope,
                                        confirm=lambda _context: False)
    assert not sent
    session = terminal.Session(repo=repo, scope=PATH, data_dir=profile)
    monkeypatch.setattr(session, "confirm_sources", lambda context: confirmed.append(context) or True)
    session.execute("/fatiar 7")
    assert session.slice_line == 7
    session.execute("/perguntar Explique esta linha.")
    assert len(sent) == len(confirmed) == 1
    assert confirmed[0].lines == (1, 3, 6, 7, 8)
    assert f"@@ {PATH} (fatia)" in sent[0] and "Suggest code in the target file's language." in sent[0]
    assert "café:" in sent[0] and "OUTRA" not in sent[0] and "NAO_ENVIAR" not in sent[0]
    with pytest.raises(ValueError, match="orçamento"):
        conversation._build_context(scope.revision(), 1)
    session.execute("/checkpoint")
    restored = terminal.Session(repo=repo, data_dir=profile)
    restored.execute("/retomar")
    assert restored.scope == PATH and restored.slice_line == 7 and restored.use_sources
    restored.execute("/fatiar off")
    assert restored.slice_line is None


def test_java_slice_preserves_policy_and_privacy_checks(java_project, monkeypatch):
    repo, profile, _ = java_project
    set_policy(profile, repo, ["src/python.py"], [], False)
    scope = conversation.GitScope(repo, PATH, profile, 7)
    with pytest.raises(ValueError, match="política"):
        slicing.committed_slice(scope.revision(), 7)
    set_policy(profile, repo, ["src"], [], False)
    monkeypatch.setattr(slicing, "privacy_flags", lambda _files: [{"rule": "fixture"}])
    with pytest.raises(ValueError, match="privacidade"):
        slicing.committed_slice(scope.revision(), 7)
