"""Bound Python work within a single context build, with no retained session parser state."""
import ast
from collections import Counter
import gc
import weakref
from unittest.mock import patch

import pytest

from anaconda_harness import python_calls
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope, Prompt
from anaconda_harness.experiment_data import fixture_repository

TARGET = "shop/calc.py"
CALLER = "shop/cart.py"
QUESTION = "Explain total() in shop/calc.py for `checkout` and `invoice`"
FILES = {
    TARGET: "def total(): return 17  # preço\n" + "".join(f"def other_{i}(): return {i}\n" for i in range(180)),
    CALLER: "from .calc import total as fee\ndef checkout(): return fee() * 2\ndef invoice(): return fee() * 3\n",
}


@pytest.fixture
def scope(tmp_path):
    repo = tmp_path / "repo"
    fixture_repository(repo, FILES, "Two mentions in one file [skip ci]")
    return GitScope(repo, ".", tmp_path / "profile")


def test_each_source_and_caller_import_map_are_analyzed_once_per_preview(scope, monkeypatch):
    counts, modules = Counter(), Counter()
    parse, bindings = ast.parse, python_calls._module_bindings

    def observe(text, *args, **kwargs):
        for path, source in FILES.items():
            if source == text:
                counts[path] += 1
        return parse(text, *args, **kwargs)

    def record(path, node, *args, **kwargs):
        if isinstance(node, ast.Module):
            modules[path] += 1
        return bindings(path, node, *args, **kwargs)

    monkeypatch.setattr(ast, "parse", observe)
    monkeypatch.setattr(python_calls, "_module_bindings", record)
    chat = Conversation()
    for turn in (1, 2):
        preview = chat.preview(QUESTION, ChatSettings(budget=4000), scope)
        assert dict(preview.lines_by_path) == {TARGET: (1,), CALLER: (1, 2, 3)}
        assert counts == {TARGET: turn, CALLER: turn}
        assert modules[CALLER] == turn
    assert not chat.history and chat.context is None


def test_interrupted_preview_releases_the_parsed_modules(scope, monkeypatch):
    seen = []
    parse = ast.parse

    def watch(text, *args, **kwargs):
        tree = parse(text, *args, **kwargs)
        if text in FILES.values():
            seen.append(weakref.ref(tree))
        return tree

    monkeypatch.setattr(ast, "parse", watch)
    chat = Conversation()
    with patch.object(python_calls, "_module_bindings", side_effect=KeyboardInterrupt):
        with pytest.raises(KeyboardInterrupt):
            chat.preview(QUESTION, ChatSettings(budget=4000), scope)
    gc.collect()
    assert seen and all(ref() is None for ref in seen)
    with patch.object(Prompt, "submit", side_effect=AssertionError("provider")):
        assert CALLER in dict(chat.preview(QUESTION, ChatSettings(budget=4000), scope).lines_by_path)


def test_parse_reuse_is_bounded_and_ends_even_for_a_copied_context():
    from contextvars import copy_context

    from anaconda_harness.python_bindings import parse_source
    from anaconda_harness.python_parsing import reuse_module_trees
    from anaconda_harness.snapshot import MAX_FILE_BYTES

    code = "price"
    large = "# " + "é" * (MAX_FILE_BYTES // 2)
    with reuse_module_trees():
        saved = copy_context()
        outer = parse_source(code)
        assert parse_source(code) is outer
        assert isinstance(parse_source(code, mode="eval"), ast.Expression)
        with reuse_module_trees():
            assert parse_source(code) is not outer
        assert parse_source(code) is outer
        assert parse_source(large) is not parse_source(large)
        for i in range(4):
            parse_source(f"other_{i}")
        assert parse_source(code) is not outer

    assert parse_source(code) is not parse_source(code)
    assert saved.run(parse_source, code) is not saved.run(parse_source, code)


def test_source_check_is_shared_by_caller_choices_and_expires_between_previews(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from anaconda_harness import context_callers

    package = "shop/__init__.py"
    caller = ("from shop import price as fee\ndef checkout():\n    amount = fee()\n"
              "    title = '" + "語" * 110 + "'\n    return amount, title\n"
              "def invoice():\n    value = fee()\n    return value\n")
    files = {TARGET: FILES[TARGET], package: "from .calc import total as price\n", CALLER: caller}
    repo = tmp_path / "repo"
    fixture_repository(repo, files, "Two ways to fit the same source [skip ci]")
    scope = GitScope(repo, ".", tmp_path / "profile")
    seen = Counter()
    withheld = set()

    def check(inputs):
        assert all(files[path] == source for path, source in inputs.items())
        seen.update(inputs.keys())
        return list(withheld.intersection(inputs))

    monkeypatch.setattr(context_callers, "privacy", SimpleNamespace(privacy_flags=check))
    chat = Conversation()
    settings = ChatSettings(budget=4200)
    assert set(dict(chat.preview(QUESTION, settings, scope).lines_by_path)) == set(files)
    assert seen == {CALLER: 1, package: 1}
    for path in (package, CALLER):
        seen.clear()
        withheld.clear()
        withheld.add(path)
        assert set(dict(chat.preview(QUESTION, settings, scope).lines_by_path)) == {TARGET}
        assert seen[path] == 1


def test_one_question_does_not_read_the_target_blob_twice(scope, monkeypatch):
    from anaconda_harness import snapshot

    reads = Counter()
    run = snapshot._run

    def observe(repo, args, env, deadline, data=None):
        if args == ["cat-file", "--batch"]:
            reads.update(data.decode("ascii").splitlines())
        return run(repo, args, env, deadline, data)

    monkeypatch.setattr(snapshot, "_run", observe)
    index = snapshot.inventory(scope.location, scope.scope)
    chat = Conversation()
    for turn in (1, 2):
        preview = chat.preview(QUESTION, ChatSettings(budget=4000), scope)
        assert dict(preview.lines_by_path) == {TARGET: (1,), CALLER: (1, 2, 3)}
        assert reads == Counter({entry.oid: turn for entry in index.entries.values()})
    assert chat.context is None


def test_interrupted_selection_releases_blob_reuse_even_in_a_copied_context(scope, monkeypatch):
    from contextvars import copy_context

    from anaconda_harness import conversation, snapshot

    reads = []
    run = snapshot._run
    index = snapshot.inventory(scope.location, scope.scope)
    saved = []

    def record(repo, args, env, deadline, data=None):
        if args == ["cat-file", "--batch"]:
            reads.append(data)
        return run(repo, args, env, deadline, data)

    def interrupt(*args, **kwargs):
        saved.append(copy_context())
        assert snapshot.read_inventory(index, [TARGET]).files[TARGET] == FILES[TARGET]
        assert snapshot.read_inventory(index, [TARGET]).files[TARGET] == FILES[TARGET]
        raise KeyboardInterrupt

    monkeypatch.setattr(snapshot, "_run", record)
    monkeypatch.setattr(conversation, "_build_context", interrupt)
    with pytest.raises(KeyboardInterrupt):
        Conversation().preview(QUESTION, ChatSettings(budget=4000), scope)
    assert len(reads) == 1
    saved[0].run(snapshot.read_inventory, index, [TARGET])
    saved[0].run(snapshot.read_inventory, index, [TARGET])
    snapshot.read_inventory(index, [TARGET])
    assert len(reads) == 4


@pytest.mark.parametrize("initial,read,write", [
    ("[4]", "sum(items)", "append"),
    ("list((4,))", "sum(items)", "append"),
    ("{4}", "sum(items)", "add"),
    ("set()", "sum(items)", "add"),
    ("{0: 4}", "sum(items.values())", "update"),
    ("dict(rate=4)", "sum(items.values())", "update"),
])
@pytest.mark.parametrize("receiver", ["items", "ref"])
@pytest.mark.parametrize("capture", ["default", "stored", "both"])
def test_aggregate_preview_keeps_only_the_relevant_write_history(tmp_path, initial, read, write, receiver, capture):
    def record(amount):
        value = f"price={amount}" if write == "update" else str(amount)
        return f"{receiver}.{write}({value})"

    source = [f"items = {initial}"]
    if receiver == "ref":
        source.append("ref = items")
    source.append(record(12))
    if capture == "default":
        source.extend([f"def total(saved={read}): return saved", record(39)])
    else:
        expression = f"saved + {read}" if capture == "both" else "saved"
        source.extend([f"saved = {read}", record(39), f"def total(): return {expression}"])
    repo = tmp_path / "repo"
    fixture_repository(repo, {TARGET: "\n".join(source) + "\n"}, "Check a stored value and a live total")
    scope = GitScope(repo, ".", tmp_path / "profile")
    preview = Conversation().preview(f"Explain total() in {TARGET}", ChatSettings(budget=3200), scope)
    (path, lines), = preview.lines_by_path
    assert path == TARGET and preview.prompt_bytes <= 3200
    selected = [source[i - 1] for i in lines] if lines else source
    assert selected == [line for line in source if capture == "both" or line != record(39)]
