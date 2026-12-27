"""A question about a whole file starts one parser process, however many functions the file has."""
import pytest

from anaconda_harness import cross_file, processes
from anaconda_harness.chat_context import ChatSettings, GitScope
from anaconda_harness.conversation import Conversation
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.review import ProviderError

FILES = {
    "javascript": {
        "src/orders.js": 'import { taxOf } from "./tax.js";\nimport { say } from "./log.js";\n' + "".join(
            f"export function step{n}(value) {{\n  say(value);\n  return taxOf(value) + {n};\n}}\n" for n in range(6)),
        "src/tax.js": "export function taxOf(value) {\n  return value * 2;\n}\n",
        "src/log.js": "export function say(value) {\n  console.log(value);\n}\n",
    },
    "go": {
        "shop/orders.go": "package shop\n\n" + "".join(
            f"func Step{n}(value int) int {{\n\treturn taxOf(value) + {n}\n}}\n\n" for n in range(6)),
        "shop/tax.go": "package shop\n\nfunc taxOf(value int) int {\n\treturn value * 2\n}\n",
    },
    "rust": {
        "src/orders.rs": "use crate::tax::tax_of;\n\n" + "".join(
            f"pub fn step{n}(value: u32) -> u32 {{\n    tax_of(value) + {n}\n}}\n\n" for n in range(6)),
        "src/tax.rs": "pub fn tax_of(value: u32) -> u32 {\n    value * 2\n}\n",
        "src/lib.rs": "mod orders;\nmod tax;\n",
    },
}


@pytest.fixture
def runs(monkeypatch):
    """Record each parser process by the number of targets it was asked for."""
    seen, capture = [], processes.capture

    def recorded(argv, work, payload, read, deadline, **options):
        if "--deps-batch" in argv:
            seen.append((payload, deadline))
        return capture(argv, work, payload, read, deadline, **options)

    monkeypatch.setattr(processes, "capture", recorded)
    return seen


def preview(tmp_path, language):
    tmp_path.mkdir(exist_ok=True)
    repo = tmp_path / "repo"
    fixture_repository(repo, FILES[language], "whole")
    path = next(iter(FILES[language]))
    return Conversation().preview(f"Explain `{path}`", ChatSettings(budget=200_000), GitScope(repo, ".", tmp_path / "p"))


@pytest.mark.parametrize("language", FILES)
def test_the_functions_of_a_file_share_one_process(tmp_path, runs, language):
    shown = dict(preview(tmp_path, language).lines_by_path)
    target = next(iter(FILES[language]))
    assert set(shown) > {target}  # the file that defines what it calls comes along
    asked = [payload for payload, _ in runs if payload.count(b"tep5") and b'"' in payload]
    assert len(asked) == 1, f"{len(asked)} processes read {target}"


def test_one_process_gives_each_function_the_answer_it_gets_alone(tmp_path):
    path, source = next(iter(FILES["javascript"].items()))
    names = [f"step{n}" for n in range(6)] + ["absent"]
    alone = [cross_file.unresolved_names(path, source, name, tmp_path) for name in names]
    with cross_file.question_cache():
        cross_file.prepare_targets(path, source, names, tmp_path, float("inf"))
        assert [cross_file.unresolved_names(path, source, name, tmp_path) for name in names] == alone
    assert alone[-1] is None and all(alone[:-1])


def test_a_failed_large_batch_recovers_the_same_dependencies_before_the_question_deadline(tmp_path, monkeypatch):
    from anaconda_harness import typescript_context

    expected = dict(preview(tmp_path / "a", "javascript").lines_by_path)
    resolve, sizes, deadlines = typescript_context.resolve_batch, [], []

    def broken(entries, **options):
        deadlines.append(options.get("deadline"))
        if entries[0][0] == "src/orders.js":
            sizes.append(len(entries))
        if len(entries) == 6:
            raise ProviderError("timeout", "slow")
        return resolve(entries, **options)

    monkeypatch.setattr(typescript_context, "resolve_batch", broken)
    assert dict(preview(tmp_path / "b", "javascript").lines_by_path) == expected
    assert set(expected) == set(FILES["javascript"])
    assert sizes == [6, 3, 3]
    assert deadlines[0] == deadlines[-1] and deadlines[1] == deadlines[2] < deadlines[0]


def test_a_failed_shared_process_leaves_each_function_to_be_read_alone(tmp_path, monkeypatch):
    from anaconda_harness import typescript_context

    path, source = next(iter(FILES["javascript"].items()))
    names = [f"step{n}" for n in range(6)]
    expected = [cross_file.unresolved_names(path, source, name, tmp_path) for name in names]
    resolve, failed, singles = typescript_context.resolve_batch, [], []

    def broken(entries, **options):
        if len(entries) > 1:
            failed.append([entry[2] for entry in entries])
            raise ProviderError("timeout", "slow")
        singles.append(entries[0][2])
        return resolve(entries, **options)

    monkeypatch.setattr(typescript_context, "resolve_batch", broken)
    with cross_file.question_cache():
        cross_file.prepare_targets(path, source, names, tmp_path, float("inf"))
        assert [cross_file.unresolved_names(path, source, name, tmp_path) for name in names] == expected
    assert failed == [names, names[:3], names[3:]]
    assert singles == names and all(expected)


def test_only_the_failed_half_is_retried_and_a_missing_target_can_recover_next_question(monkeypatch, tmp_path):
    from anaconda_harness import typescript_context

    path, source = next(iter(FILES["javascript"].items()))
    names = [f"step{n}" for n in range(6)]
    groups = []

    def resolve(entries, **options):
        group = [entry[2] for entry in entries]
        groups.append(group)
        if "step2" in group:
            raise ValueError("invalid result")
        return [({1: name}, ((name, "chamada", "./mod"),)) for name in group]

    with monkeypatch.context() as patch, cross_file.question_cache():
        patch.setattr(typescript_context, "resolve_batch", resolve)
        cross_file.prepare_targets(path, source, [*names, names[0]], tmp_path, float("inf"))
        results = [cross_file.unresolved_names(path, source, name, tmp_path) for name in names]
    assert [r[0].name if r else None for r in results] == ["step0", "step1", None, "step3", "step4", "step5"]
    assert groups == [names, names[:3], ["step0"], ["step1"], ["step2"], names[3:]]
    with cross_file.question_cache():
        assert cross_file.unresolved_names(path, source, "step2", tmp_path)


def test_slow_retries_leave_time_to_verify_imports_already_identified(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from anaconda_harness import context_files, typescript_context

    path, source = next(iter(FILES["javascript"].items()))
    start = context_files.time.monotonic()
    now = [start]
    limit = start + 4.0
    attempts = []

    def slow(entries, *, deadline, **options):
        attempts.append((len(entries), deadline))
        if len(entries) == 1:
            now[0] = deadline
        raise ProviderError("timeout", "slow")

    clock = SimpleNamespace(monotonic=lambda: now[0])
    monkeypatch.setattr(cross_file, "time", clock)
    monkeypatch.setattr(context_files, "time", clock)
    monkeypatch.setattr(typescript_context, "resolve_batch", slow)
    with cross_file.question_cache():
        unresolved = context_files._file_unresolved(path, source, tmp_path, limit)
    assert {item.name for item in unresolved} == {"taxOf", "say"}
    assert attempts[0] == (6, limit)
    assert start < now[0] < limit
    assert [size for size, _ in attempts] == [6, 3, 1]


def test_no_new_groups_after_the_first_retry_exhausts_the_budget(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from anaconda_harness import typescript_context

    path, source = next(iter(FILES["javascript"].items()))
    names = [f"step{n}" for n in range(6)]
    attempts = []

    def fail(entries, *, deadline, **options):
        assert deadline == 2
        attempts.append(len(entries))
        raise ProviderError("timeout", "slow")

    monkeypatch.setattr(cross_file, "time", SimpleNamespace(monotonic=lambda: len(attempts)))
    monkeypatch.setattr(typescript_context, "resolve_batch", fail)
    with cross_file.question_cache():
        cross_file.prepare_targets(path, source, names, tmp_path, 2)
    assert attempts == [6, 3]


def test_the_shared_process_ends_with_the_time_of_the_question(tmp_path, runs):
    path, source = next(iter(FILES["javascript"].items()))
    with cross_file.question_cache():
        cross_file.prepare_targets(path, source, ["step0", "step1"], tmp_path, 1.0)
    (_, deadline), = runs
    assert deadline == 1.0
