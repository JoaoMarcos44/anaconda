"""Tab should respect a command's language filter before ranking paths or limiting a page."""
from types import SimpleNamespace

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document

from anaconda_harness import path_completion, policy
from anaconda_harness.console_completion import _ConsoleCompleter
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.terminal import Session, completion_commands


def suggestions(ui, text):
    event = CompleteEvent(completion_requested=True)
    return [(item.text, item.start_position) for item in ui.get_completions(Document(text), event)]


@pytest.fixture
def ui():
    menu = _ConsoleCompleter(completion_commands())
    menu.paths = ("src/total.py", "src/total.java", "src/Total.RS", "src/total.ts", "src/form.js",
                  "src/chart.h", "src/visual basic.vb", "src/arquivo.md", "src/total final.rs")
    return menu


@pytest.mark.parametrize("command,prefix,expected", [
    ("/buscar --linguagem=Rust defs:total@", "src/to", ["src/Total.RS", "src/total final.rs"]),
    ("/search --language=.rs imports:std@", "src/", ["src/Total.RS", "src/total final.rs"]),
    ("/buscar --lote=1 --linguagem=Java,Rust defs:total@", "src/to",
     ["src/total.java", "src/Total.RS", "src/total final.rs"]),
    ("/search --language=java --linguagem py defs:total@", "src/to", ["src/total.py", "src/total.java"]),
    ("/search --language=Java callers:total@", "src/", []),
    ("/buscar --linguagem=Rust calls:total@", "src/", []),
    ("/search --language=Java,Python callers:total@", "src/", ["src/total.py"]),
    ("/analisar --language=Python ", "src/", ["src/total.py"]),
    ("/forense --linguagem=Rust ", "total", ["src/Total.RS", "src/total final.rs"]),
    ("/forensics --language=C++ ", "src/", ["src/chart.h"]),
    ('/forensics --language="Visual Basic" ', "src/", ["src/visual basic.vb"]),
    ("/forense --lote 1 --linguagem='Visual Basic' ", '"src/v', ['"src/visual basic.vb"']),
    ("/forensics --language=Go ", "", []),
])
def test_filter_applies_to_path_and_only_the_typed_part_is_replaced(ui, command, prefix, expected):
    assert suggestions(ui, command + prefix) == [(path, -len(prefix)) for path in expected]


@pytest.mark.parametrize("line", [
    "/buscar --linguagem=Rust,,C defs:total@src/",
    "/search --language=Unknown imports:std@src/",
    "/search --batch=0 --language=Python defs:item@src/",
    "/analisar --lote=1 --batch=2 src/",
    "/forensics --language=invalid src/",
    "/search --language=Go calls:total@",
    "/buscar --linguagem=Java,Rust callers:total@src/",
])
def test_invalid_or_incompatible_filters_do_not_load_git(ui, line):
    refreshed = []
    ui.menu = SimpleNamespace(paths=lambda: refreshed.append(True) or (), listing=None)
    assert suggestions(ui, line) == []
    assert not refreshed


def test_language_match_is_required_before_spending_any_of_the_100_places(ui):
    selected = tuple(f"src/t{n:03}.rs" for n in range(110))
    ui.paths = (tuple(f"src/t{n:03}.py" for n in range(5_000)) +
                ("src/t\x1b[2J.rs", "src/t\u202e.rs") + selected)
    assert suggestions(ui, "/search --language=Rust defs:total@src/t") == [(p, -5) for p in selected[:100]]
    assert suggestions(ui, "/forense --linguagem=Rust src/t") == [(p, -5) for p in selected[:100]]


def test_other_language_direct_hits_must_not_mask_a_name_or_cache_a_false_miss(ui):
    ui.paths = ("total/main.py", "lib/total.rs", "total/other.py", "web/total.ts")
    assert suggestions(ui, "/forensics --language=Rust to") == [("lib/total.rs", -2)]
    assert suggestions(ui, "/forensics --language=Python tot") == [("total/main.py", -3), ("total/other.py", -3)]
    assert suggestions(ui, "/forense --linguagem=ts total") == [("web/total.ts", -5)]
    assert suggestions(ui, "/read tot") == [("total/main.py", -3), ("total/other.py", -3)]


def test_cached_name_order_is_shared_but_the_filter_is_local_to_each_command(ui):
    ui.paths = ("lib/total.rs", "lib/total.py", "src/total.ts", "src/total.js")
    assert suggestions(ui, "/forense --linguagem=Python to") == [("lib/total.py", -2)]
    assert suggestions(ui, "/forensics --language=.ts tot") == [("src/total.ts", -3)]
    assert suggestions(ui, "/forense --linguagem=Rust total") == [("lib/total.rs", -5)]
    assert suggestions(ui, "/read total") == [(p, -5) for p in sorted(ui.paths)]


def test_next_tab_rereads_the_listing_even_when_the_number_of_files_is_the_same(ui):
    series = iter([("a.py", "b.rs"), ("b.rs", "c.py"), (), ("d.py", "e.go")])
    menu = SimpleNamespace(listing=None)

    def refresh():
        menu.listing = path_completion.Listing(None, next(series))
        return menu.listing.paths

    menu.paths = refresh
    ui.menu = menu
    for expected in (["a.py"], ["c.py"], [], ["d.py"]):
        assert suggestions(ui, "/buscar --linguagem=py defs:total@") == [(p, 0) for p in expected]


def test_first_direct_page_classifies_only_candidates_until_the_limit(ui, monkeypatch):
    ui.paths = tuple(f"src/file{n}.py" for n in range(20_000))
    classified = []
    original = path_completion.language_for

    def trace(path):
        classified.append(path)
        return original(path)

    monkeypatch.setattr(path_completion, "language_for", trace)
    assert suggestions(ui, "/analisar --language=Python src/") == [(p, -4) for p in ui.paths[:100]]
    assert len(classified) <= 100 and set(classified) <= set(ui.paths[:100])


def test_open_menu_follows_real_policy_changes_and_intersects_the_filtered_index(ui, tmp_path, capsys):
    repo, profile = tmp_path / "shop", tmp_path / "profile"
    fixture_repository(repo, {
        "src/old.py": "def price(): return 1\n",
        "src/new price.py": "def price(): return 2\n",
        "src/shop.rs": "fn price() {}\n",
        "other/price.py": "def price(): return 3\n",
    }, "Inventory")
    policy.set_policy(profile, repo, ["src"], ["src/new price.py"], False)
    session = Session(repo=repo, data_dir=profile, scope="src")
    ui.menu = path_completion.Menu(session)
    query = "/search --language=.py defs:price@src/"
    assert suggestions(ui, query) == [("src/old.py", -4)]

    policy.set_policy(profile, repo, ["src"], ["src/old.py"], False)
    assert ui.stale_paths()
    assert suggestions(ui, query) == [("src/new price.py", -4)]
    assert not ui.stale_paths()
    (path, start), = suggestions(ui, query)
    session.execute(query[:start] + path)
    assert "src/new price.py:1" in capsys.readouterr().out

    session.execute("/index --language=Rust")
    assert suggestions(ui, query) == []
    assert suggestions(ui, "/read src/") == [("src/shop.rs", -4)]
    session.execute("/index")
    assert suggestions(ui, query) == [("src/new price.py", -4)]
