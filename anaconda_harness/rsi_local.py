"""Read a single local candidate without preparing a provider request."""
from dataclasses import dataclass, field
from pathlib import Path

from . import implementation, snapshot
from .bounded_io import read_limited
from .engineering_context import is_test_path
from .patch_prompt import MAX_PATCH_REPLY_BYTES, SensitivePatch, sensitive_diff
from .path_spelling import directory_scope, within_directory
from .policy import ScopePolicy, policy_for


@dataclass(frozen=True)
class LocalDiff:
    root: Path
    commit: str
    policy: ScopePolicy
    targets: tuple[str, ...]
    diff: str = field(repr=False)
    timeout_s: float

    def permits_tests(self, location: Path, new_tests: tuple[str, ...]) -> bool:
        directory = directory_scope(self.root, location.resolve())
        return all(within_directory(path, directory) for path in new_tests)


def require_commit(actual: str, expected: str | None) -> None:
    if expected is not None and actual != expected:
        raise ValueError("The selected revision does not match --expected-commit.")


def read_candidate(args, root: Path) -> LocalDiff:
    targets = tuple(implementation.option_path(path) for path in args.target)
    if not targets or len(set(targets)) != len(targets) or any(is_test_path(path) for path in targets):
        raise ValueError("Select one or more distinct production files with --target.")
    policy = policy_for(args.ledger_dir, root)
    index = snapshot.inventory(args.repo, implementation.option_path(args.scope), permits=policy.includes)
    require_commit(index.commit, args.expected_commit)
    eligible = index.entries.keys() | snapshot.large_files(index).keys()
    if index.repo != root or not set(targets) <= eligible:
        raise ValueError("Check that every target is a tracked production file in the permitted scope.")
    try:
        data = read_limited(args.diff_file, MAX_PATCH_REPLY_BYTES, follow_symlinks=False)
        diff = data.decode("utf-8")
    except (OSError, ValueError):
        raise ValueError("Use a regular UTF-8 diff file up to 256 KiB without links.") from None
    if sensitive_diff(diff):
        raise SensitivePatch()
    return LocalDiff(root, index.commit, policy, targets, diff, args.deadline)
