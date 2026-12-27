"""A Git command that failed during preparation cannot own a concurrent editor save."""
from hashlib import sha256

import pytest

from anaconda_harness import implementation, ledger, sandbox_git
from anaconda_harness.experiment_data import fixture_repository
from tests.test_implementation import git


def _edit(name):
    return (f"diff --git a/{name} b/{name}\n--- a/{name}\n+++ b/{name}\n"
            "@@ -1,2 +1,2 @@\n-total = 3\n+total = 17\n resumo = total\n")


_BASE = b"total = 3\nresumo = total\n"
_PREFIX = b"total = 17\n"
_ADDED = ("diff --git a/novo.py b/novo.py\nnew file mode 100644\n--- /dev/null\n+++ b/novo.py\n"
          "@@ -0,0 +1 @@\n+total = 17\n")


def _proposal(tmp_path, case):
    root, profile = tmp_path / "repo", tmp_path / "profile"
    head = fixture_repository(root, {"antes.py": _BASE.decode(), "total.py": _BASE.decode(), "sibling": "one\n"},
                              "synthetic totals")
    (root / "sibling").write_bytes(b"two\n")
    git(root, "add", "--", "sibling")
    (root / "sibling").write_bytes(b"three\r\n")
    target = root / ("novo.py" if case == "new" else "total.py")
    diff = _ADDED if case == "new" else _edit(target.name)
    files = [target.name]
    if case == "second":
        # The CRLF file and the addition are applied together, before the LF file.
        (root / "antes.py").write_bytes(_BASE.replace(b"\n", b"\r\n"))
        diff = _edit("antes.py") + _ADDED + diff
        files = ["antes.py", "novo.py", target.name]
    with ledger.patch_attempt(profile, commit_base=head, request_sha256=sha256(b"total").hexdigest()) as pid:
        ledger.transition_patch(profile, pid, "VALIDADO", diff_sha256=sha256(diff.encode()).hexdigest(),
                                files=files, outcomes={"diff": diff})
    return root, profile, pid, target


def _tree(root):
    return {p.name: (p.read_bytes(), p.stat().st_mode) for p in root.iterdir() if p.is_file()}


@pytest.mark.parametrize("case", ["existing", "second", "new"])
@pytest.mark.parametrize("stage", ["_git_executable", "_environment", "after-write"])
@pytest.mark.parametrize("error", [ValueError, OSError, KeyboardInterrupt])
def test_rollback_excludes_only_a_command_that_could_not_start(tmp_path, monkeypatch, case, stage, error):
    monkeypatch.chdir(tmp_path)
    root, profile, pid, target = _proposal(tmp_path, case)
    head = git(root, "rev-parse", "HEAD")
    index = (root / ".git/index").read_bytes()
    saved = ledger.patch_record(profile, pid)
    expected = _tree(root)
    git_command, launch = implementation._git, sandbox_git.subprocess.run
    stopped = []
    failure = error("synthetic interruption")

    def stop(*args, **kwargs):
        if case == "second":
            assert (root / "antes.py").read_bytes() == b"total = 17\r\nresumo = total\r\n"
            assert (root / "novo.py").read_bytes() == b"total = 17\r\n"
        if stage == "after-write":
            assert launch(*args, **kwargs).returncode == 0
            assert target.read_bytes() == (_PREFIX if case == "new" else _PREFIX + b"resumo = total\n")
        else:
            # Save a prefix on an existing path, or exactly the proposed contents on a new one.
            target.write_bytes(_PREFIX)
            expected[target.name] = (target.read_bytes(), target.stat().st_mode)
        stopped.append(stage)
        raise failure

    def interrupt(directory, args, stdin=None):
        if (directory == root and "apply" in args and "--check" not in args
                and f"+++ b/{target.name}\n".encode() in stdin):
            with monkeypatch.context() as local:
                if stage == "after-write":
                    local.setattr(sandbox_git.subprocess, "run", stop)
                else:
                    local.setattr(sandbox_git, stage, stop)
                return git_command(directory, args, stdin)
        return git_command(directory, args, stdin)

    monkeypatch.setattr(implementation, "_git", interrupt)
    with pytest.raises(error) as interrupted:
        implementation.apply(profile, root, pid)
    assert interrupted.value is failure and stopped == [stage]
    assert ledger.patch_record(profile, pid) == saved and saved["estado"] == "VALIDADO"
    assert git(root, "rev-parse", "HEAD") == head and (root / ".git/index").read_bytes() == index
    assert _tree(root) == expected
