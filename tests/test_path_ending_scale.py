"""Right-of-cursor text narrows file matches before language detection, spelling and paging."""
from itertools import islice
import random

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document

from anaconda_harness import commands, path_completion as pc
from anaconda_harness.console_completion import _ConsoleCompleter


def console(files):
    result = _ConsoleCompleter(commands.COMMANDS)
    result.paths = files
    return result


class Traced(str):
    spellings = 0
    endings = 0

    def casefold(self):
        Traced.spellings += 1
        return super().casefold()

    def rpartition(self, *args):
        Traced.spellings += 1
        return super().rpartition(*args)

    def endswith(self, *args):
        Traced.endings += 1
        return super().endswith(*args)

    @classmethod
    def reset(cls):
        cls.spellings = cls.endings = 0


def menu_items(menu, left, right):
    items = menu.get_completions(Document(left + right, cursor_position=len(left)),
                                 CompleteEvent(completion_requested=True))
    return [(c.text, c.start_position) for c in items]


@pytest.mark.parametrize("lead", [
    "/read ", "/ler ", "/slice ", "/buscar defs:fee@", "/search imports:fee@",
    "/implement --target=", "/analisar ", "inspect @",
])
@pytest.mark.parametrize("ending", [".py", ".missing"])
def test_an_unrelated_extension_requires_no_spelling_work(lead, ending):
    files = tuple(Traced(f"src/part{i}.rs") for i in range(5_000)) + (Traced("src/particle.py"),)
    actual = console(files)
    plain = console(tuple(map(str, files)))
    left = lead + "src/par"
    reference = menu_items(plain, left, ending)
    assert bool(reference) == (ending == ".py")
    Traced.reset()
    assert menu_items(actual, left, ending) == reference
    assert Traced.spellings < 30
    if reference:
        Traced.reset()
        assert menu_items(actual, left + "t", ending) == menu_items(plain, left + "t", ending)
        assert Traced.endings < 30 and Traced.spellings < 30
    assert menu_items(actual, left, ".rs") == menu_items(plain, left, ".rs")
    assert menu_items(actual, left, "") == menu_items(plain, left, "")


@pytest.mark.parametrize("prefix,command", [("src/", "defs"), ("src/", "imports"), ("", "ler")])
def test_languages_are_classified_only_after_the_ending_fits(monkeypatch, prefix, command):
    inventory = tuple(f"src/model{i}.py" for i in range(6_000)) + ("src/models_rare.py",)
    old = pc.language_for
    seen = []

    def classified(path):
        seen.append(path)
        return old(path)

    monkeypatch.setattr(pc, "language_for", classified)
    data = pc.PathIndex(inventory)
    assert list(pc.candidates(data, command, prefix, languages=("Python",), ending="_rare.py")) == [
        ("src/models_rare.py", "")
    ]
    assert seen == ["src/models_rare.py"]
    assert list(islice(pc.candidates(data, command, prefix, languages=("Python",)), 2)) == [
        ("src/model0.py", ""), ("src/model1.py", "")
    ]


@pytest.mark.parametrize("query", ["disc", "unrelated"])
def test_basename_search_does_not_rank_an_incompatible_ending_or_poison_later_queries(query):
    raw = tuple(Traced(f"pkg/discount{i}.ts") for i in range(5_000))
    files = (*raw, Traced("discount.zip"), Traced("shop/discount.py"), Traced("long/discount_alt.py"))
    index = pc.PathIndex(files)
    expected = [("shop/discount.py", ""), ("long/discount_alt.py", "")] if query == "disc" else []
    Traced.reset()
    assert list(pc.candidates(index, "ler", query, ending=".py")) == expected
    assert Traced.spellings < 20
    assert list(pc.candidates(index, "ler", "disco")) == [("discount.zip", "")]
    assert list(pc.candidates(index, "ler", "disco", ending=".zip")) == [("discount.zip", "")]


@pytest.mark.parametrize("second", [".kt", "9.kt"])
def test_repeated_basename_does_not_rank_again_or_mask_an_unrelated_direct_match(second):
    nested = tuple(Traced(f"src/module_{i:05}.kt") for i in range(5_000))
    files = (Traced("module_00.py"), Traced("module_00.kt/payload.rs"), *nested)
    index = pc.PathIndex(files)
    assert list(islice(pc.candidates(index, "ler", "module_", ending=".kt"), 100)) == [
        (p, "") for p in nested[:100]
    ]
    expected = [(p, "") for p in nested if p.endswith(second)][:100]
    Traced.reset()
    assert list(islice(pc.candidates(index, "ler", "module_", ending=second), 100)) == expected
    assert Traced.spellings < 20
    assert Traced.endings <= (202 if second == ".kt" else 1_100)
    assert list(pc.candidates(index, "escopo", "module_", ending=".kt")) == [("module_00.kt", "pasta")]
    assert list(pc.candidates(index, "ler", "module_", ending=".py")) == [("module_00.py", "")]
    assert list(pc.candidates(index, "ler", "module_")) == [(p, "") for p in files[:2]]


def test_no_file_with_the_requested_ending_needs_only_one_pass_and_retains_no_query():
    files = tuple(Traced(f"src/module_{i}.kt") for i in range(5_000))
    index = pc.PathIndex(files)
    for ending in (".unpublished", "private-draft-name.kt", ".KT"):
        Traced.reset()
        assert list(pc.candidates(index, "ler", "module_", ending=ending)) == []
        assert Traced.endings <= len(files) + 1
        assert Traced.spellings < 20
        assert ending not in repr(vars(index))
    assert next(pc.candidates(index, "ler", "module_", ending=".kt")) == (files[0], "")


def test_basename_cache_respects_language_changes_and_an_exactly_spelled_tail():
    files = ("ßETA.py", "dir/ßeta.py", "sub/ßeta.py", "sub/ßETA.PY", "sub/ßeta.kt")
    data = pc.PathIndex(files)
    for cmd, prefix, right, langs in (
        ("ler", "ss", ".py", ("Kotlin",)), ("ler", "ss", ".py", ("Python",)),
        ("fatiar", "sse", "ta.py", ()), ("ler", "ss", ".PY", ()),
        ("ler", "sse", ".kt", ()), ("ler", "sse", "", ()),
    ):
        expected = list(pc.candidates(iter(files), cmd, prefix, languages=langs, ending=right))
        assert list(pc.candidates(data, cmd, prefix, languages=langs, ending=right)) == expected


def test_first_page_of_a_common_ending_remains_lazy():
    index = pc.PathIndex(Traced(f"demo/line{i}.py") for i in range(20_000))
    Traced.reset()
    page = list(islice(pc.candidates(index, "ler", "demo/", ending=".py"), 100))
    assert [p for p, _ in page] == list(index.paths[:100])
    assert Traced.endings <= 202 and Traced.spellings <= 202


@pytest.mark.parametrize("cut", [1, 10, 100])
def test_partial_iteration_duplicate_names_and_language_switches_keep_the_same_order(cut):
    part = tuple(f"src/part{i}.py" for i in range(132))
    paths = ("src/PART.ts", *part, *("other/" + p for p in part), part[0], "SRC/Part_mode.py")
    index = pc.PathIndex(paths)
    matches = pc.candidates(index, "ler", "src/p", ending=".py")
    assert list(islice(matches, cut)) == [(p, "") for p in part[:cut]]
    assert list(pc.candidates(index, "ler", "src/p", ending=".ts")) == [(paths[0], "")]
    assert list(pc.candidates(index, "ler", "src/part", ending="mode.py")) == [(paths[-1], "")]
    assert list(matches) == [(p, "") for p in (*part[cut:], part[0], paths[-1])]
    assert list(pc.candidates(index, "ler", "src/", languages=("TypeScript",))) == [(paths[0], "")]
    for ending in (".py", "rt0.py", ".PY", ".ts", "", "0.py"):
        fresh = pc.candidates(iter(paths), "ler", "src/", ending=ending)
        assert list(pc.candidates(index, "ler", "src/", ending=ending)) == list(fresh)


def test_random_paths_remain_equivalent_to_an_uncached_iterator():
    rng = random.Random(892)
    files = [f"{folder}/{name}{idx}{ext}" for idx in range(5)
             for folder in ("Straße", "STRASSE", "lib", "src (a)", "src/order")
             for name in ("item", "it em", "ßfile") for ext in (".py", ".rs", ".Py", ".txt", "")]
    rng.shuffle(files)
    index = pc.PathIndex(files)
    for _ in range(320):
        prefix = rng.choice(("", "it", "lib/", "strass", "strasse/i", "src/", "src/or", "ssfi", "l"))
        cmd = rng.choice(("ler", "escopo", "defs", "imports", "fatiar", "", "analisar"))
        langs = rng.choice(((), ("Python",), ("Rust",), ("Python", "Rust")))
        right = rng.choice(("", ".py", "2.py", ".Py", "m0", "der", "private-draft-value", ".rs", ".txt"))
        result = list(pc.candidates(index, cmd, prefix, languages=langs, ending=right))
        assert result == list(pc.candidates(iter(files), cmd, prefix, languages=langs, ending=right))
        assert "private-draft-value" not in repr(vars(index))
