"""Incremental path completion must keep the exact results of a fresh inventory scan."""
import random
from itertools import islice
from types import SimpleNamespace

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document

from anaconda_harness import path_completion
from anaconda_harness.console_completion import _ConsoleCompleter
from anaconda_harness.path_completion import PathIndex, candidates


class Traced(str):
    lookups = 0

    def casefold(self):
        Traced.lookups += 1
        return super().casefold()

    def replace(self, *args, **kwargs):
        Traced.lookups += 1
        return super().replace(*args, **kwargs)


def collect(completer, line):
    requested = CompleteEvent(completion_requested=True)
    return [(c.text, c.start_position) for c in completer.get_completions(Document(line), requested)]


def console(paths):
    commands = ("/ler", "/fatiar", "/buscar", "/implementar", "/escopo")
    result = _ConsoleCompleter(dict.fromkeys(commands, "Source"))
    result.paths = paths
    return result


@pytest.mark.parametrize("line", [
    "/ler SRC\\CArt", "/read src/cart", "/slice src/cart", "inspect @src/cart",
    "/buscar defs:cost@src/cart", "/search imports:cart@src/cart",
    "/implementar --alvo=src/cart", "/implement --target=src/cart",
])
def test_a_rare_prefix_is_reused_by_every_path_menu(line):
    inventory = tuple(Traced(f"lib/item{n}.py") for n in range(6000))
    paths = (*inventory[:3000], Traced("src/cart.py"), Traced("src/cart.ts"), *inventory[3000:])
    menu = console(paths)
    expected = collect(menu, line)
    assert len(expected) == 2
    Traced.lookups = 0
    assert collect(menu, line) == expected
    assert collect(menu, line + ".") == collect(console(tuple(map(str, paths))), line + ".")
    assert Traced.lookups < 30


@pytest.mark.parametrize("cut", [1, 10, 99, 100])
def test_an_abandoned_iteration_only_proves_where_matching_begins(cut):
    paths = tuple(Traced(f"lib/part{n:04d}.py") for n in range(7000)) + tuple(
        Traced(f"tests/test_part{n:03d}.py") for n in reversed(range(160)))
    index = PathIndex(paths)
    partial = candidates(index, "ler", "tests/test")
    assert list(islice(partial, cut)) == [(path, "") for path in paths[7000:7000 + cut]]
    Traced.lookups = 0
    assert list(candidates(index, "ler", "tests/test_part000")) == [(paths[-1], "")]
    assert Traced.lookups < 200
    assert list(partial) == [(path, "") for path in paths[7000 + cut:]]
    assert list(candidates(index, "ler", "tests/test")) == [(p, "") for p in paths[7000:]]


def test_a_prefix_only_remembers_raw_candidates_not_their_previous_eligibility(monkeypatch):
    paths = ("src/basket space.py", "src/Basket.md", "other.py", "src/basket.ts", "src/basket.py")
    index = PathIndex(paths)
    assert list(candidates(index, "", "src/bas")) == [(p, "") for p in (paths[1], *paths[3:])]
    assert list(candidates(index, "ler", "src/bask")) == [(p, "") for p in paths if p != "other.py"]
    allowed = set(paths[-1:])
    monkeypatch.setattr(path_completion, "display_path", lambda p: p if p in allowed else "hidden")
    assert list(candidates(index, "fatiar", "src/baske")) == [(paths[-1], "")]
    allowed.clear()
    allowed.add(paths[0])
    assert list(candidates(index, "ler", "src/basket")) == [(paths[0], "")]


def test_a_new_inventory_replaces_the_previous_range_even_for_search_and_target_options():
    options = iter([("aaa.py", "src/a.py"), ("src/b.py", "ccc.py"), (), ("src/c.py", "ccc.py")])
    menu = console(())
    menu.menu = SimpleNamespace(paths=lambda: next(options), listing=None)
    for line, wanted in [("/buscar defs:fee@src/", "src/a.py"), ("/implement --target=src/", "src/b.py"),
                         ("/read src/", None), ("/ler src/", "src/c.py")]:
        assert [p for p, _ in collect(menu, line)] == ([wanted] if wanted else [])
    assert next(options, None) is None


def test_backspace_language_changes_and_disjoint_runs_match_a_fresh_scan():
    rng = random.Random(4819)
    paths = [f"{rng.choice(['LIB', 'src', 'SRC', 'test', 'Lib', 'ßource', 'sub folder'])}/{i:04d}."
             + rng.choice(["py", "ts", "go", "md", "txt"]) for i in range(280)]
    paths.extend(["lib/src.py", "other/SSource.md", "src\\dir\\file.py", "app/bootstrap.py",
                  "src/a:b.py", "src/a::b.py", "src/\x1b[0m.py", "src/\u202e.py"])
    rng.shuffle(paths)
    index = PathIndex(paths)
    prefixes = ["src/", "src/01", "src/010", "src/019", "src/", "src/a:", "src/a::", "src/d", "src",
                "sub", "ss", "ssource", "ssource/", "ssource/0", "l", "lib/", "lib/01", "lib/012",
                "li", "src/", "boot", "tes", "test/", "test/01", "test/010", "app/", "privateinput/unshared"]
    commands = ["ler", "fatiar", "escopo", "defs", "imports", "buscar", ""]
    for prefix in prefixes:
        for command in rng.sample(commands, 3):
            assert list(candidates(index, command, prefix)) == list(candidates(tuple(paths), command, prefix))
    assert "privateinput" not in repr(vars(index))


def test_a_wide_directory_keeps_the_100_item_limit_and_the_first_tab_lazy():
    paths = tuple(Traced(f"lib/item{n:05}.py") for n in range(10_000))
    menu = console(paths)
    Traced.lookups = 0
    expected = [(p, -4) for p in paths[:100]]
    assert collect(menu, "/ler lib/") == expected
    assert Traced.lookups < 250
    assert collect(menu, "/ler lib/") == expected
    assert Traced.lookups < 500


def test_the_last_match_can_be_a_duplicate_after_a_large_gap():
    first = "a/Book.py"
    gap = tuple(f"b/item{i}.py" for i in range(5000))
    paths = (first, "A/BOOK.md", *gap, first, "a/book/index.py", first)
    menu = PathIndex(paths)
    for prefix in ("a/", "a/bo", "a/book", "a/book.", "a/book.p", "a/b", "a/book/i", "a/"):
        assert list(candidates(menu, "ler", prefix)) == list(candidates(paths, "ler", prefix))


@pytest.mark.parametrize("first", [1, 42, 100])
def test_interleaved_menu_requests_can_only_reuse_a_valid_range(first):
    paths = tuple(f"{folder}/{n:05d}.py" for n in range(120) for folder in ["a", "A", "b"])
    index = PathIndex(paths)
    pending = candidates(index, "ler", "a/")
    result = list(islice(pending, first))
    expected = list(candidates(paths, "ler", "a/"))
    assert result == expected[:first]
    assert list(candidates(index, "ler", "b/00099")) == [("b/00099.py", "")]
    assert list(pending) == expected[first:]
    assert list(candidates(index, "ler", "a/001")) == list(candidates(paths, "ler", "a/001"))
    assert list(candidates(index, "ler", "b/00019")) == [("b/00019.py", "")]
