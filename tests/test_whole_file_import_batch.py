"""Whole-file imports may share the isolated parser only within the same question and budget."""
from io import BytesIO
import json
from types import SimpleNamespace

import pytest

from anaconda_harness import cross_file, git_cache, processes, snapshot, typescript_context
from anaconda_harness.chat_context import ChatSettings, GitScope
from anaconda_harness.conversation import Conversation
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.review import ProviderError
from tests.test_hostile_routes_r5 import SIBLING, _paths, _payload
from tests.test_whole_file_processes import FILES


def _preview(directory, files, scope="."):
    repo = directory / "repo"
    directory.mkdir(exist_ok=True)
    fixture_repository(repo, files, "whole-file imports")
    question = "Explique `" + next(iter(files)) + "`"
    return Conversation().preview(question, ChatSettings(budget=200_000), GitScope(repo, scope, directory / "p")).lines_by_path


@pytest.fixture
def batches(monkeypatch):
    requests, capture = [], processes.capture

    def recorded(argv, work, payload, read, deadline, **options):
        if "--deps-batch" in argv:
            requests.append((json.loads(payload), deadline))
        return capture(argv, work, payload, read, deadline, **options)

    monkeypatch.setattr(processes, "capture", recorded)
    return requests


@pytest.mark.parametrize("suffix", [".ts", ".rs"])
def test_long_files_still_prove_every_cited_line_and_their_sibling_in_one_process(tmp_path, batches, suffix):
    target, sibling = _paths(suffix)
    files = {target: _payload(suffix, "newlines"), sibling: SIBLING[suffix]}
    assert _preview(tmp_path, files) == ((target, (2, 3, 4, 6, 11006)), (sibling, (1, 2)))
    (batch, _), = batches
    assert batch == [[suffix, files[target], [["soma_total", []]]], [suffix, files[sibling], [["g", []]]]]


_STEPS = tuple(line for n in range(6) for line in range(3 + 4 * n, 6 + 4 * n))
_JS = FILES["javascript"]


def test_an_entire_question_shares_one_checked_batch_but_new_repositories_start_fresh(tmp_path, batches):
    for n in (2, 3):
        files = {**_JS, "src/tax.js": _JS["src/tax.js"].replace("* 2", f"* {n}")}
        assert _preview(tmp_path / str(n), files) == (
            ("src/orders.js", _STEPS), ("src/tax.js", (1, 2)), ("src/log.js", (1, 2)),
        )
        (batch, _), = batches
        assert batch == [
            [".tsx", files["src/orders.js"], [[f"step{i}", []] for i in range(6)]],
            [".tsx", files["src/tax.js"], [["taxOf", []]]],
            [".tsx", files["src/log.js"], [["say", []]]],
        ]
        batches.clear()


@pytest.mark.parametrize("bad", ["private", "unproven"])
def test_a_valid_sibling_never_authorizes_another_dependency(tmp_path, batches, bad):
    secret = "artificial-private-proof-9281"
    text = _JS["src/tax.js"] + f'const password="{secret}";\n' if bad == "private" else "// taxOf\nexport const cost=2;\n"
    files = {**_JS, "src/tax.js": text, "src/other.js": "export function taxOf(value) { return 77; }\n"}
    assert _preview(tmp_path, files) == (("src/orders.js", (1, *_STEPS)), ("src/log.js", (1, 2)))
    (batch, _), = batches
    assert secret not in json.dumps(batch)
    expected = [files["src/orders.js"]]
    if bad == "unproven":
        expected.append(text)
    assert [entry[1] for entry in batch] == [*expected, files["src/log.js"]]


@pytest.mark.parametrize("failure", ["timeout", "invalid_second_answer"])
def test_a_failed_pair_retries_the_target_and_dependency_separately_without_extending_time(tmp_path, monkeypatch, failure):
    target, sibling = _paths(".ts")
    files = {target: _payload(".ts", "newlines"), sibling: SIBLING[".ts"]}
    attempts, capture = [], processes.capture

    def fail_once(argv, work, payload, read, deadline, **options):
        if "--deps-batch" in argv:
            attempts.append(([part[1] for part in json.loads(payload)], deadline))
            if len(attempts) == 1:
                if failure == "timeout":
                    raise ProviderError("timeout", "simulated")
                # The first record looks valid but is part of a broken response. Neither answer can be cached.
                return read(BytesIO(b'[[{"rows":[],"unresolved":[]}],[{"rows":[0],"unresolved":[]}]]'))
        return capture(argv, work, payload, read, deadline, **options)

    monkeypatch.setattr(processes, "capture", fail_once)
    assert _preview(tmp_path, files) == ((target, (2, 3, 4, 6, 11006)), (sibling, (1, 2)))
    pair, primary, dependency = attempts
    assert pair[0] == list(files.values()) and primary[0] == [files[target]] and dependency[0] == [files[sibling]]
    assert primary[1] < pair[1] == dependency[1]


@pytest.mark.parametrize("limit", ["files", "bytes"])
@pytest.mark.parametrize("over", [0, 1])
def test_a_single_additional_file_or_byte_preserves_capture_order_and_the_final_answer(tmp_path, batches, limit, over):
    target, sibling = _paths(".ts")
    files = {target: _payload(".ts", "newlines"), sibling: SIBLING[".ts"]}
    if limit == "files":
        for i in range(snapshot.MAX_FILES - len(files) + over):
            files[f"src/other{i}.ts"] = "export const marker = 1;\n"
    else:
        files["src/other.ts"] = "x" * snapshot.MAX_FILE_BYTES
        room = snapshot.MAX_TOTAL_BYTES - sum(len(text.encode("utf-8")) for text in files.values())
        files["src/more.ts"] = "é" * (room // 2) + "x" * (room % 2 + over)
    assert _preview(tmp_path, files) == ((target, (2, 3, 4, 6, 11006)), (sibling, (1, 2)))
    left, right = files[target], files[sibling]
    assert [[item[1] for item in request] for request, _ in batches] == (
        [[left], [right]] if over else [[left, right]]
    )


def test_outside_scope_is_neither_read_nor_submitted_even_when_explicitly_imported(tmp_path, batches, monkeypatch):
    target, sibling = _paths(".ts")
    source = ('import { extra } from "../lib";\nimport { g } from "./y";\n'
              'export function use() {\n return g()+extra();\n}\n')
    files = {target: source, sibling: SIBLING[".ts"], "lib.ts": "export function extra(){return 5;}\n"}
    seen, read = [], snapshot._read_blobs

    def track(repo, rows, *args, **kwargs):
        seen.extend(path for path, *_ in rows)
        return read(repo, rows, *args, **kwargs)

    monkeypatch.setattr(snapshot, "_read_blobs", track)
    assert _preview(tmp_path, files, scope="src") == ((target, (1, 3, 4)), (sibling, (1, 2)))
    assert seen == [target, sibling]
    (batch, _), = batches
    assert [part[1] for part in batch] == [source, files[sibling]]


def test_a_warm_primary_never_launches_a_worker_just_for_imports_or_adds_seconds_to_its_deadline(tmp_path, monkeypatch):
    calls = []
    main = ("a.ts", "export function a(){return 1;}", "a")
    first = ("b.ts", "export function b(){return 2;}", "b")
    second = ("c.ts", "export function c(){return 3;}", "c")

    def recorded(argv, work, payload, read, deadline, **options):
        assert "--deps-batch" in argv
        groups = json.loads(payload)
        calls.append(([part[1] for part in groups], deadline))
        return read(BytesIO(json.dumps([[{"rows": [1], "unresolved": []}] for _ in groups]).encode("utf-8")))

    monkeypatch.setattr(typescript_context, "time", SimpleNamespace(monotonic=lambda: 100.0))
    monkeypatch.setattr(processes, "capture", recorded)
    with git_cache.during(git_cache.GitCache()):
        for entry, extra in ((main, first), (main, second), (first, second), (second, first)):
            assert typescript_context.resolve_batch([entry], repo=tmp_path, prefetch=[extra]) == [({1: entry[1]}, ())]
        assert calls == [([main[1], first[1]], 106.0), ([second[1]], 106.0)]
    assert typescript_context.resolve_batch([main], repo=tmp_path, prefetch=[first], deadline=104.5) == [({1: main[1]}, ())]
    assert calls[2:] == [([main[1]], 104.5)]


@pytest.mark.parametrize("failure", ["temporary", "permanent", "deadline"])
def test_optional_early_read_cannot_displace_normal_proof_or_restart_expired_work(tmp_path, batches, monkeypatch, failure):
    target, sibling = _paths(".ts")
    files = {target: _payload(".ts", "newlines"), sibling: SIBLING[".ts"]}
    attempts, deadlines, inventory = [], [], cross_file.read_inventory

    def read(index, paths, *, deadline):
        attempts.append(list(paths))
        deadlines.append(deadline)
        if failure == "deadline":
            monkeypatch.setattr(cross_file, "time", SimpleNamespace(monotonic=lambda: float("inf")))
        if len(attempts) == 1 or failure == "permanent":
            raise OSError("synthetic interrupted read")
        return inventory(index, paths, deadline=deadline)

    monkeypatch.setattr(cross_file, "read_inventory", read)
    shown = _preview(tmp_path, files)
    assert attempts == [[sibling]] * (1 if failure == "deadline" else 2)
    assert len(set(deadlines)) == 1 and all(limit == deadlines[0] for _, limit in batches)
    if failure == "temporary":
        assert shown == ((target, (2, 3, 4, 6, 11006)), (sibling, (1, 2)))
        assert [[part[1] for part in batch] for batch, _ in batches] == [[files[target]], [files[sibling]]]
    else:
        assert shown == ((target, (1, 2, 3, 4, 6, 11006)),)
        assert [part[1] for batch, _ in batches for part in batch] == ([] if failure == "deadline" else [files[target]])
