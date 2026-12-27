"""Local diff previews validate their inputs without executing or disclosing them."""
from hashlib import sha256
import json
from unittest.mock import Mock

import pytest

from anaconda_harness import cli, i18n, policy, rsi, snapshot
from tests.test_rsi import CASE_SECRET, environment, git


MARKER = "local_preview_payload_7f419d"
PRIVATE_VALUE = "person@example.invalid"
NEW_TEST = "tests/test_local_candidate.py"
PRODUCTION_DIFF = (
    "diff --git a/calc.py b/calc.py\n"
    "--- a/calc.py\n"
    "+++ b/calc.py\n"
    "@@ -1,2 +1,2 @@\n"
    " def soma(a, b):\n"
    "-    return a + b\n"
    f"+    return a + b + 1  # {MARKER}\n"
)
NEW_TEST_DIFF = (
    f"diff --git a/{NEW_TEST} b/{NEW_TEST}\n"
    "new file mode 100644\n"
    "--- /dev/null\n"
    f"+++ b/{NEW_TEST}\n"
    "@@ -0,0 +1,3 @@\n"
    "+from calc import soma\n"
    "+def test_soma():\n"
    f"+    assert soma(1, 2) == 4  # {MARKER}\n"
)
EXISTING_TEST_DIFF = (
    "diff --git a/tests/test_base.py b/tests/test_base.py\n"
    "--- a/tests/test_base.py\n"
    "+++ b/tests/test_base.py\n"
    "@@ -1,2 +1,2 @@\n"
    " def test_ok():\n"
    "-    assert True\n"
    f"+    assert False  # {MARKER}\n"
)
OTHER_PRODUCTION_DIFF = (
    "diff --git a/util.py b/util.py\n"
    "--- a/util.py\n"
    "+++ b/util.py\n"
    "@@ -1 +1 @@\n"
    "-import os as sistema\n"
    f"+import os as sistema  # {MARKER}\n"
)


def _files(root, *, exclude_git=False):
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file() and (not exclude_git or ".git" not in path.relative_to(root).parts)
    }


@pytest.fixture
def preview(environment, monkeypatch, capsys):
    repo, dev, profile = environment
    blocked = []
    for obj, name in (
        (rsi, "implementation_generator"),
        (rsi.implementation, "send"),
        (rsi, "evaluate_with_ab"),
        (rsi, "execute_cycle"),
        (rsi, "execute"),
        (rsi, "with_worktree"),
        (rsi, "_approve_patch_cli"),
        (rsi.prompt_privacy, "read_line"),
    ):
        mock = Mock(side_effect=AssertionError(f"unexpected {name}"))
        monkeypatch.setattr(obj, name, mock)
        blocked.append(mock)
    input_mock = Mock(side_effect=AssertionError("unexpected input"))
    monkeypatch.setattr("builtins.input", input_mock)
    blocked.append(input_mock)

    def run(payload, *, action="evaluate-diff", scope=".", targets=("calc.py",), extra=()):
        diff_file = repo.parent / "candidate.diff"
        diff_file.write_bytes(payload)
        before_repo = _files(repo, exclude_git=True)
        before_dev = _files(dev)
        before_head = git(repo, "rev-parse", "HEAD").strip()
        before_status = git(repo, "status", "--porcelain")
        before_worktrees = git(repo, "worktree", "list", "--porcelain")
        args = ["rsi", action, "--repo", str(repo), "--scope", scope,
                "--diff-file", str(diff_file), "--dev-set", str(dev),
                "--ledger-dir", str(profile), "--preview", "--format", "json"]
        for target in targets:
            args.extend(("--target", target))
        code = cli.main([*args, *extra])
        captured = capsys.readouterr()
        assert all(mock.call_count == 0 for mock in blocked)
        assert git(repo, "rev-parse", "HEAD").strip() == before_head
        assert git(repo, "status", "--porcelain") == before_status
        assert git(repo, "worktree", "list", "--porcelain") == before_worktrees
        assert _files(repo, exclude_git=True) == before_repo
        assert _files(dev) == before_dev
        assert diff_file.read_bytes() == payload
        assert not profile.exists()
        output = captured.out + captured.err
        for content in (MARKER, PRIVATE_VALUE, CASE_SECRET, "return a + b", "from calc import soma",
                        "assert soma(1, 2) == 4", "import os as sistema", "assert False"):
            assert content not in output
        return code, captured, before_head

    return run


@pytest.mark.parametrize("action,flags,include_test", [
    ("evaluate-diff", (), False),
    ("evaluate-diff", (), True),
    ("evaluate-diff", ("--preserve-complete",), True),
    ("evaluate-diff", ("--require-red-green",), True),
    ("avaliar-diff", ("--preserve-complete", "--require-red-green"), True),
])
def test_local_preview_reports_exact_inputs_without_side_effects(environment, preview, action, flags, include_test):
    _, dev, _ = environment
    diff = PRODUCTION_DIFF + (NEW_TEST_DIFF if include_test else "")
    payload = diff.encode("utf-8")
    code, captured, commit = preview(payload, action=action, extra=flags)
    assert code == 0 and not captured.err
    data = json.loads(captured.out)
    assert data["status"] == "preview"
    assert data["source"] == "local_diff"
    assert data["diff_sha256"] == sha256(payload).hexdigest()
    assert data["commit"] == commit
    assert data["manifest_sha256"] == sha256((dev / rsi.MANIFEST).read_bytes()).hexdigest()
    assert data["targets"] == ["calc.py"]
    assert data["new_tests"] == ([NEW_TEST] if include_test else [])
    assert data["provider_calls"] == 0 and data["tokens"] == 0 and data["cost_usd"] == 0
    if "--preserve-complete" in flags:
        assert data["preserve_complete"] is True
    if "--require-red-green" in flags:
        assert data["require_red_green"] is True


@pytest.mark.parametrize("payload", [
    pytest.param(PRODUCTION_DIFF.replace(MARKER, MARKER + "x" * (256 * 1024)).encode("utf-8"),
                 id="over-256-kib"),
    pytest.param(PRODUCTION_DIFF.encode("utf-8").replace(MARKER.encode(), MARKER.encode() + b"\xff"),
                 id="invalid-utf8"),
    pytest.param(b"", id="empty"),
    pytest.param(("not a unified diff: " + MARKER + "\n").encode("utf-8"), id="malformed"),
    pytest.param(PRODUCTION_DIFF.replace("return a + b + 1", f"return '{PRIVATE_VALUE}'").encode("utf-8"),
                 id="synthetic-private-data"),
])
def test_invalid_diff_file_is_rejected_without_disclosing_content(preview, payload):
    code, _, _ = preview(payload)
    assert code != 0


@pytest.mark.parametrize("payload,scope,targets,extra", [
    pytest.param(PRODUCTION_DIFF, "tests", ("calc.py",), (), id="target-outside-scope"),
    pytest.param(PRODUCTION_DIFF, ".", ("calc.py", "calc.py"), (), id="duplicate-target"),
    pytest.param(PRODUCTION_DIFF + PRODUCTION_DIFF, ".", ("calc.py",), (), id="duplicate-diff-file"),
    pytest.param(OTHER_PRODUCTION_DIFF, ".", ("calc.py",), (), id="different-production-target"),
    pytest.param(PRODUCTION_DIFF + EXISTING_TEST_DIFF, ".", ("calc.py",), (), id="existing-test"),
    pytest.param(NEW_TEST_DIFF, ".", ("calc.py",), (), id="new-test-without-production-change"),
    pytest.param(PRODUCTION_DIFF, ".", ("calc.py",), ("--require-red-green",), id="red-without-new-test"),
])
def test_invalid_selection_or_patch_is_rejected_before_execution(preview, payload, scope, targets, extra):
    code, _, _ = preview(payload.encode("utf-8"), scope=scope, targets=targets, extra=extra)
    assert code != 0


def test_preview_rejects_a_mismatched_manifest_pin(preview):
    code, _, _ = preview(PRODUCTION_DIFF.encode("utf-8"), extra=("--manifest-sha256", "0" * 64))
    assert code != 0


def test_preview_uses_full_expected_commit(environment, preview):
    commit = git(environment[0], "rev-parse", "HEAD").strip()
    for pin, expected in [(commit.upper(), 0), ("0" * 40, 1), ("1" * 64, 1)]:
        code, captured, _ = preview(PRODUCTION_DIFF.encode(), extra=("--expected-commit", pin))
        assert code == expected
        assert json.loads(captured.out)["status"] == ("preview" if not expected else "invalid")


def test_new_tests_outside_the_selected_directory_require_the_git_root(environment, capsys):
    repo, dev, profile = environment
    pkg = repo / "pkg"
    pkg.mkdir()
    (pkg / "calc.py").write_bytes((repo / "calc.py").read_bytes())
    git(repo, "add", "--", "pkg/calc.py")
    git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-m", "new package")
    diff = repo.parent / "candidate.diff"
    diff.write_bytes((PRODUCTION_DIFF.replace("calc.py", "pkg/calc.py") + NEW_TEST_DIFF).encode())
    args = ["rsi", "evaluate-diff", "--scope", "pkg", "--target", "pkg/calc.py",
            "--dev-set", str(dev), "--ledger-dir", str(profile), "--diff-file", str(diff),
            "--preview", "--require-red-green", "--format", "json"]
    with i18n.using("en"):
        assert cli.main([*args, "--repo", str(pkg)]) == 1
        result = json.loads(capsys.readouterr().out)
        assert "Git root" in result["message"] and "--repo" in result["message"]
        assert cli.main([*args, "--repo", str(repo)]) == 0
        assert json.loads(capsys.readouterr().out)["new_tests"] == [NEW_TEST]
    assert not profile.exists()


@pytest.mark.parametrize("size,expected", [
    (snapshot.MAX_FILE_BYTES + 1, 0),
    (snapshot.MAX_EXCERPT_FILE_BYTES, 0),
    (snapshot.MAX_EXCERPT_FILE_BYTES + 1, 1),
])
def test_local_diff_uses_the_existing_explicit_source_limit_without_reading_blobs(
    environment, preview, monkeypatch, size, expected,
):
    repo, _, _ = environment
    path = repo / "calc.py"
    original = path.read_bytes()
    path.write_bytes(original + b"#".ljust(size - len(original) - 1, b" ") + b"\n")
    git(repo, "add", "--", "calc.py")
    git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-m", "large source")
    blocked = Mock(side_effect=AssertionError("unexpected capture in local metadata preview"))
    monkeypatch.setattr(snapshot, "read_inventory", blocked)
    monkeypatch.setattr(snapshot, "oversized_text", blocked)
    code, captured, _ = preview(PRODUCTION_DIFF.encode())
    assert code == expected
    data = json.loads(captured.out)
    if expected == 0:
        assert data["targets"] == ["calc.py"] and data["provider_calls"] == 0
    else:
        assert data["status"] == "invalid"
    blocked.assert_not_called()


def test_preview_rejects_a_dataset_changed_after_sealing(environment, preview):
    _, dev, _ = environment
    (dev / "casos.jsonl").write_text(json.dumps({"id": "changed-fixture"}) + "\n", encoding="utf-8")
    code, _, _ = preview(PRODUCTION_DIFF.encode("utf-8"))
    assert code != 0


@pytest.mark.parametrize("targets", [(), ("tests/test_base.py",), ("calc.py", "./calc.py")])
def test_distinct_production_targets_are_required(preview, targets):
    code, captured, _ = preview(PRODUCTION_DIFF.encode(), targets=targets)
    assert code != 0 and json.loads(captured.out)["status"] == "invalid"


def test_diff_pin_covers_the_original_utf8_bytes(preview):
    payload = PRODUCTION_DIFF.replace(MARKER, "preço").encode()
    for pin, expected in [(sha256(payload).hexdigest().upper(), 0), ("0" * 64, 1)]:
        code, captured, _ = preview(payload, extra=("--diff-sha256", pin))
        assert code == expected
        assert "preço" not in captured.out
        if expected == 0:
            assert json.loads(captured.out)["diff_sha256"] == pin.lower()


@pytest.mark.parametrize("language,title,tests", [
    ("pt", "Avaliação de diff local", "Testes novos"),
    ("en", "Local diff evaluation", "New tests"),
])
def test_local_preview_text_is_translated_and_omits_the_payload(environment, capsys, language, title, tests):
    repo, dev, profile = environment
    diff = repo.parent / "candidate.diff"
    diff.write_bytes((PRODUCTION_DIFF + NEW_TEST_DIFF).encode())
    with i18n.using(language):
        assert cli.main(["rsi", "avaliar-diff", "--repo", str(repo), "--scope", ".",
                         "--dev-set", str(dev), "--ledger-dir", str(profile), "--previa",
                         "--alvo", "calc.py", "--arquivo-diff", str(diff), "--prazo", "60.25"]) == 0
    out, err = capsys.readouterr()
    assert title in out and tests in out and NEW_TEST in out
    assert ("60,25 s" if language == "pt" else "60.25 s") in out
    assert sha256(diff.read_bytes()).hexdigest() in out and MARKER not in out
    assert not err and not profile.exists()


@pytest.mark.parametrize("denied", [[], ["calc.py"], ["tests"]])
def test_offline_preview_observes_path_policy_independently_of_send_permission(
    environment, denied, capsys, monkeypatch,
):
    repo, dev, profile = environment
    policy.set_policy(profile, repo, ["."], denied, allow_send=False)
    before = _files(profile)
    diff = repo.parent / "candidate.diff"
    diff.write_bytes((PRODUCTION_DIFF + NEW_TEST_DIFF).encode())
    unexpected = Mock(side_effect=AssertionError("unexpected provider preparation"))
    monkeypatch.setattr(rsi.implementation, "prepare", unexpected)
    monkeypatch.setattr(rsi.implementation, "send", unexpected)
    code = cli.main(["rsi", "avaliar-diff", "--repo", str(repo), "--scope", ".",
                     "--dev-set", str(dev), "--ledger-dir", str(profile), "--previa",
                     "--alvo", ".\\calc.py", "--arquivo-diff", str(diff), "--format", "json"])
    captured = capsys.readouterr()
    assert code == (1 if denied else 0)
    assert json.loads(captured.out)["status"] == ("invalid" if denied else "preview")
    assert MARKER not in captured.out + captured.err
    unexpected.assert_not_called()
    assert _files(profile) == before
