"""Tab should not re-sort the inventory or reuse stale visibility across questions."""
import random
from types import SimpleNamespace

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document

from anaconda_harness import path_completion
from anaconda_harness.console_completion import _ConsoleCompleter


def suggest(completer, text):
    event = CompleteEvent(completion_requested=True)
    return [(item.text, item.start_position) for item in completer.get_completions(Document(text), event)]


def menu(*paths):
    result = _ConsoleCompleter({"/ler": "Read", "/fatiar": "Slice", "/escopo": "Scope"})
    result.paths = paths
    return result


@pytest.mark.parametrize("suffix", ["", "?", "@", "a", "@a", "@ab\n", "\x60x", "x" * 513, "a/" * 30_000],
                         ids=["empty", "punctuation", "at", "short", "short-at", "newline", "quoted", "cut", "long"])
def test_incomplete_or_truncated_question_tokens_do_not_load_git(suffix):
    completer = menu()
    completer.load_paths = lambda: pytest.fail("an invalid question token must not load Git")
    assert suggest(completer, "see " + suffix) == []


def test_full_512_character_word_after_a_delimiter_is_a_valid_token():
    word = "a" * 512
    path = word + ".py"
    # Check the word boundary independently of the display policy for long paths.
    seen = []

    def files():
        seen.append(True)
        yield path

    list(path_completion.in_question(files(), "see (" + word))
    assert seen == [True]
    seen.clear()
    list(path_completion.in_question(files(), "see /" + word))
    assert seen == []


@pytest.mark.parametrize("argument,expected", [
    ("see abc", [("lib/abc.py", -3)]),
    ("see @abc", [("lib/abc.py", -4)]),
    ("/ler abc", [("abc demo/main.py", -3)]),
])
def test_unquotable_direct_match_does_not_hide_a_valid_name_in_a_question(argument, expected):
    completer = menu("abc demo/main.py", "lib/abc.py")
    assert suggest(completer, argument) == expected


@pytest.mark.parametrize("command", ["ler", "analisar", "fatiar", "escopo", ""])
def test_one_shot_inventory_preserves_fallback_order(command):
    paths = ("b/LoggerFactory.py", "b/logger.py", "z/logger.go", "a/Logger.py")
    assert list(path_completion.candidates(iter(paths), command, "log")) == [
        ("a/Logger.py", ""), ("b/logger.py", ""), ("z/logger.go", ""), ("b/LoggerFactory.py", ""),
    ]


def test_repeated_tabs_reuse_name_order_without_bypassing_privacy_or_the_limit(monkeypatch):
    class Traced(str):
        scans = 0

        def rfind(self, *args):
            Traced.scans += 1
            return super().rfind(*args)

        def replace(self, *args):
            Traced.scans += 1
            return super().replace(*args)

    paths = tuple(Traced(f"src/{n}/module{n:05}.py") for n in reversed(range(10_000)))
    completer = menu(*paths)
    hidden = set()
    monkeypatch.setattr(path_completion, "display_path", lambda p: "hidden" if p in hidden else p)
    ranked = sorted(paths)
    assert suggest(completer, "/ler mo") == [(p, -2) for p in ranked[:100]]
    hidden.update(ranked[:110])
    Traced.scans = 0
    assert suggest(completer, "see @mod") == [(p, -4) for p in ranked[110:210]]
    assert Traced.scans < 1000
    hidden.clear()
    assert suggest(completer, "/fatiar module") == [(p + ":", -6) for p in ranked[:100]]


def test_menu_revalidation_discards_the_cached_order_even_at_constant_cardinality():
    completer = menu()
    paths = [("old/log.py",), ("new/log.py",), (), ("next/log.py",)]
    listing = SimpleNamespace(listing=None)

    def load():
        current = paths.pop(0)
        listing.listing = path_completion.Listing(None, current)
        return current

    listing.paths = load
    completer.menu = listing
    assert suggest(completer, "/ler lo") == [("old/log.py", -2)]
    assert suggest(completer, "see log") == [("new/log.py", -3)]
    assert suggest(completer, "/ler log") == []
    assert suggest(completer, "/ler log") == [("next/log.py", -3)]
    assert not paths


def test_order_matches_a_fresh_search_through_edits_and_command_switches():
    rng = random.Random(123)
    paths = [f"src/{n}/" + rng.choice(["mod.py", "mod.ts", "module.md", "Module.js", "mode.go", "model.py"])
             for n in range(350)]
    paths.extend(["mod example.py", "api/other.py", "docs/LongFileName.md", "tools/\u00dfample.py"])
    rng.shuffle(paths)
    warm = menu(*paths)
    for query in ("see mo", "/ler mod", "/fatiar mod", "/ler modul", "/ler mo", "see MODu",
                  "/ler ot", "/fatiar oth", "/ler mo", "/ler ss", "see ssa", "/ler src/23", "see src/2"):
        assert suggest(warm, query) == suggest(menu(*paths), query)


def test_a_direct_result_does_not_drain_a_one_shot_source():
    def entries():
        yield "src/main.py"
        pytest.fail("a direct match should be available before reading the next path")

    assert next(path_completion.candidates(entries(), "ler", "sr")) == ("src/main.py", "")


def test_a_previously_hidden_direct_match_still_wins_on_the_next_tab(monkeypatch):
    visible = False
    monkeypatch.setattr(path_completion, "display_path", lambda p: p if visible or p.startswith("lib/") else "hidden")
    completer = menu("Module/logger.py", "lib/Module.js")
    assert suggest(completer, "/ler mo") == [("lib/Module.js", -2)]
    visible = True
    assert suggest(completer, "/ler mod") == [("Module/logger.py", -3)]


@pytest.mark.parametrize("text", ["see mod", "/ler mod", "/fatiar mo", "see @mo"])
def test_name_fallback_rechecks_visibility_and_excludes_unsafe_paths(text):
    paths = ["lib/module.py", "src/\x1b[2J/module.py", "lib/\u202estuff/module.py", "docs/a b/module.rs",
             "src/ghp_" + "pqR5" * 9 + "/module.py"]
    completer = menu(*paths)
    suggest(completer, "/ler mo")
    expected = ["lib/module.py"] if text.startswith("see") else ["docs/a b/module.rs", "lib/module.py"]
    if text.startswith("/fatiar"):
        expected = [p + ":" for p in expected]
    assert [item for item, _ in suggest(completer, text)] == expected


def test_empty_matches_do_not_retain_words_from_a_question():
    completer = menu("src/main.py", "src/cart.py")
    assert suggest(completer, "see mai") == [("src/main.py", -3)]
    assert suggest(completer, "please explain myunpublishednote") == []
    assert "myunpublishednote" not in repr(vars(completer._path_index))
    assert suggest(completer, "see main") == [("src/main.py", -4)]


def test_new_words_after_a_failed_search_keep_unicode_and_direct_paths():
    class Traced(str):
        scans = 0

        def replace(self, *args):
            Traced.scans += 1
            return super().replace(*args)

    paths = [Traced(f"src/mod{n}.py") for n in range(2000)]
    completer = menu(*paths, "test/\u00dfample.py", "entry/\u00e9t\u00e9.py")
    assert suggest(completer, "see un") == []
    Traced.scans = 0
    assert suggest(completer, "see unknown") == []
    assert Traced.scans == 0
    assert suggest(completer, "see ssa") == [("test/\u00dfample.py", -3)]
    assert suggest(completer, "see \u00c9t") == [("entry/\u00e9t\u00e9.py", -2)]
    assert suggest(completer, "/ler ent") == [("entry/\u00e9t\u00e9.py", -3)]
    completer.paths = ("utils/unknown.py",)
    assert suggest(completer, "see unknown") == [("utils/unknown.py", -7)]
