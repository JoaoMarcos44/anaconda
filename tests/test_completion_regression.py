"""Language completion should stay responsive without reusing stale index results."""
from types import SimpleNamespace

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document

from anaconda_harness import console_completion, path_completion


@pytest.fixture
def completer():
    return console_completion._ConsoleCompleter({"/buscar": "Busca", "/analisar": "Análise", "/indexar": "Índice"})


def options(completer, line):
    return [(item.text, item.start_position) for item in completer.get_completions(
        Document(line), CompleteEvent(completion_requested=True))]


def test_repeated_tabs_classify_each_path_once_but_revalidate_the_menu(monkeypatch, completer):
    paths = tuple(f"src/module{i}.py" for i in range(20_000)) + ("lib.rs", "readme.txt")
    completer.paths = paths
    calls = checks = 0
    original = console_completion.language_for

    def classify(path):
        nonlocal calls
        calls += 1
        return original(path)

    def refresh():
        nonlocal checks
        checks += 1
        return menu.listing.paths

    menu = SimpleNamespace(paths=refresh, listing=path_completion.Listing(None, paths))
    completer.menu = menu
    monkeypatch.setattr(console_completion, "language_for", classify)
    for prefix in ("P", "pY", "PYT", "python"):
        assert options(completer, "/search --language=" + prefix) == [("Python", -len(prefix))]
    assert options(completer, "/forense --linguagem=Ru") == [("Rust", -2)]
    assert checks == 5
    assert calls == len(paths)
    menu.listing = path_completion.Listing(None, ("src/item.go",))
    assert completer.stale_paths()
    assert options(completer, "/buscar --linguagem=") == [("Go", 0)]
    assert not completer.stale_paths()
    assert calls == len(paths) + 1


def test_replacing_the_index_even_with_the_same_file_count_invalidates_labels(completer):
    completer.paths = ("src/site.js",)
    assert options(completer, "/search --language=J") == [("JavaScript", -1)]
    completer.paths = ("src/Site.java",)
    assert options(completer, "/search --language=J") == [("Java", -1)]


@pytest.mark.parametrize("line", [
    "/search --language=.rs,",
    "/forensics --language=rs,",
    "/buscar --linguagem=RUST,",
    "/forense --lote=1 --linguagem Rust --language=",
])
def test_omit_selected_languages_including_extension_aliases(completer, line):
    completer.paths = ("lib.rs", "main.py", "main.pyw", "notes.txt")
    assert options(completer, line) == [("Python", 0)]


def test_index_can_still_switch_languages_without_loading_the_inventory(completer):
    completer.paths = ("src/site.js",)
    completer.menu = SimpleNamespace(paths=lambda: pytest.fail("unexpected inventory refresh"))
    assert options(completer, "/index --language=JavaScript,Jav") == [("Java", -3)]
    assert options(completer, "/indexar --linguagem=Jav") == [("Java", -3), ("JavaScript", -3)]


@pytest.mark.parametrize("line", [
    "/search --language=Rust,,P",
    "/buscar --linguagem=desconhecida --linguagem=P",
    "/forensics --batch=0 --language=P",
])
def test_invalid_prior_filters_stop_before_loading_paths(completer, line):
    completer.paths = ("main.py",)
    completer.menu = SimpleNamespace(paths=lambda: pytest.fail("unexpected inventory refresh"))
    assert options(completer, line) == []


@pytest.mark.parametrize("prior", ['--language="Visual Basic" ', "--linguagem 'Visual Basic' ", "--language=vb\t"])
def test_leading_filters_use_console_quoting(completer, prior):
    completer.paths = ("a.py", "b.vb")
    assert options(completer, "/search " + prior + "--language=") == [("Python", 0)]


def test_retry_empty_listing_after_revision_changes(completer):
    completer.paths = ("old.java",)
    menu = path_completion.Menu(None)
    results = iter([(), ("recovered.py",)])

    def refresh():
        menu.listing = path_completion.Listing(None, next(results))
        return menu.listing.paths

    menu.paths = refresh
    completer.menu = menu
    assert options(completer, "/search --language=") == []
    assert options(completer, "/search --language=") == [("Python", 0)]
