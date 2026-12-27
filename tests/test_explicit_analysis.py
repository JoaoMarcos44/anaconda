"""Reading one named source locally must neither open other files nor relax capture or review limits."""

import hashlib
import json
import subprocess

import pytest

from anaconda_harness import i18n, repository_actions, snapshot, terminal
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.ledger import load
from anaconda_harness.policy import set_policy


PATH = "src/cálculo.py"
CODE = "def dobro(n):\n    return 2 * n\n"


def padded(size, code=CODE):
    """A valid program with a short function on the last lines and precise UTF-8 length."""
    left = size - len(code.encode())
    lines, extra = divmod(left - 2, 8)
    return "# nota!\n" * lines + "#" + " " * extra + "\n" + code


def project(tmp_path, source, name=PATH):
    repo, profile = tmp_path / "repo", tmp_path / "history"
    fixture_repository(repo, {name: source, "another.py": "x = 1\n"}, "fixture")

    def run(action="analyze", scope=name, **settings):
        request = repository_actions.RepositoryRequest(repo=repo, profile=profile, action=action, scope=scope,
                                                        authorized=True, **settings)
        return repository_actions.run(request)

    return repo, profile, run


@pytest.mark.parametrize("size", [32_001, snapshot.MAX_FILE_BYTES, snapshot.MAX_FILE_BYTES + 1, 102_400, snapshot.MAX_EXCERPT_FILE_BYTES])
def test_one_source_uses_the_committed_bytes_and_compares_the_whole_file(tmp_path, size):
    source = padded(size)
    repo, profile, run = project(tmp_path, source)
    (repo / PATH).write_text("uncommitted change", encoding="utf-8")
    report = run()
    assert report["selection_status"] == "selected_scope"
    assert report["eligible_count"] == report["read_count"] == 1
    assert report["coverage"]["scanned"] == [PATH] and not report["coverage"]["skipped"]
    assert report["coverage"]["analyzed_bytes"] == size and not report["coverage"]["submitted"]
    assert report["resource_usage"]["provider_calls"] == 0
    stored = load(profile, report["audit_id"])
    entry, = stored["forensics"]["files"]
    assert entry["sha256"] == hashlib.sha256(source.encode()).hexdigest()
    assert entry["spans"][-1]["name"] == "dobro" and "return 2 * n" not in json.dumps(stored)
    compared = run("compare", audit_id=report["audit_id"])
    assert compared["source_comparison"]["unchanged"] == 1
    if size > snapshot.MAX_FILE_BYTES:
        assert not snapshot.capture(repo, PATH).files and not run("index")["files"]
        assert run(scope=".")["coverage"]["scanned"] == ["another.py"]
        assert run(batch=1)["coverage"]["scanned"] == []


def test_compare_when_only_the_last_line_changes(tmp_path):
    text = padded(100_000)
    repo, _, run = project(tmp_path, text)
    first = run()
    (repo / PATH).write_text(text.replace("2 * n", "n + n"), encoding="utf-8")
    subprocess.run(["git", "-C", repo, "-c", "user.name=Fixture", "-c", "user.email=test@example.com",
                    "commit", "-am", "change"], check=True, capture_output=True)
    assert run("compare", audit_id=first["audit_id"])["source_comparison"]["changed"] == 1


@pytest.mark.parametrize("text, reason", [
    (padded(snapshot.MAX_EXCERPT_FILE_BYTES + 1), "file_size"),
    (padded(80_000) + 'password = "synthetic-example-value"\n', "privacy"),
    (padded(80_000) + "def broken(\n", "syntax_error"),
    (padded(80_000) + "\0", "binary"),
], ids=["file-size", "privacy", "syntax-error", "binary"])
def test_limits_and_checks_cover_the_end_of_the_source(tmp_path, text, reason):
    repo, profile, run = project(tmp_path, text)
    report = run()
    assert report["coverage"]["skipped"] == {reason: 1} and not report["coverage"]["scanned"]
    assert report["selection_status"] == "partial" and "synthetic-example-value" not in json.dumps(report)


def test_explicit_budget_filters_and_policy_precede_large_file_read(tmp_path, monkeypatch):
    repo, profile, run = project(tmp_path, padded(80_000))
    assert run(review_bytes=80_000)["coverage"]["scanned"] == [PATH]
    monkeypatch.setattr(snapshot, "scan", lambda *_args: pytest.fail("unexpected read"))
    assert run(review_bytes=79_999)["coverage"]["skipped"] == {"review_budget": 1}
    assert not run(languages=("Ruby",))["coverage"]["scanned"]
    set_policy(profile, repo, [], [PATH], False)
    with pytest.raises(ValueError, match="política"):
        run()


def test_analyze_and_compare_in_the_console(tmp_path, capsys):
    repo, profile, run = project(tmp_path, "// á\n" * 16_500 + "export function total() { return 1; }\n", "src/store.ts")
    session = terminal.Session(repo=repo, data_dir=profile)
    with i18n.using("en"):
        session.execute("/analyze src/store.ts")
        assert session.scope == "." and load(profile, session.audit_id)["coverage"]["scanned"] == ["src/store.ts"]
        session.execute("/compare " + session.audit_id)
        out = capsys.readouterr().out
        assert "TypeScript" in out and "No source files analyzed" not in out


def test_no_clean_bill_of_health_for_an_empty_selection(tmp_path, capsys):
    repo, profile, _ = project(tmp_path, padded(80_000) + 'password = "synthetic-example-value"\n')
    session = terminal.Session(repo=repo, data_dir=profile)
    with i18n.using("en"):
        session.execute("/analyze " + PATH)
        out = capsys.readouterr().out
        assert "possible sensitive data" in out and "0 local rule findings" not in out and "synthetic-example-value" not in out
    with i18n.using("pt"):
        session.execute("/analisar")
        assert "/analisar CAMINHO" in capsys.readouterr().out
