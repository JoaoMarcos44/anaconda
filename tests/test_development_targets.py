"""Select a small, explainable set of files from an authorized HEAD inventory."""
from unittest.mock import Mock

import pytest

from anaconda_harness import retrieval, snapshot
from anaconda_harness.experiment_data import fixture_repository


def index(*paths):
    return snapshot.Inventory(None, "a" * 40, ".", {path: snapshot.Entry("b" * 40, 1) for path in paths}, {})


def select(inventory, text, **options):
    from anaconda_harness.development_targets import find_targets
    return find_targets(inventory, text, **options)


@pytest.mark.parametrize("text", [
    "Fix src/cart.py", "Fix cart.py", "Edite o arquivo src\\cart.py.", 'Refactor "src/cart.py:8"',
    "Review src/cart.py:2", "Fix ./src/cart.py", "Improve the cart feature",
])
def test_resolves_explicit_path_or_feature_and_matches_the_module_test(monkeypatch, text):
    monkeypatch.setattr(retrieval, "search_index", Mock(side_effect=AssertionError("unnecessary read")))
    match = select(index("src/cart.py", "src/cart_service.py", "src/other.py", "tests/test_cart.py",
                         "tests/test_other.py"), text)
    assert match.targets == ("src/cart.py",)
    assert not match.choices
    assert match.tests == ("tests/test_cart.py",)


def test_several_explicit_paths_are_not_split_or_replaced():
    paths = ("source files/PriceRules.java", "web/CheckoutForm.tsx")
    match = select(index(*paths, "other.py"), 'Fix "source files/PriceRules.java" and web/CheckoutForm.tsx')
    assert match.targets == paths
    assert not match.choices


@pytest.mark.parametrize("text", ["Fix total.py", "Improve the total function"])
def test_ambiguous_names_require_a_local_choice(text):
    match = select(index("b/total.py", "a/total.py", "tests/test_total.py"), text)
    assert not match.targets
    assert match.choices == ("a/total.py", "b/total.py")


@pytest.mark.parametrize("reference", [
    "../cart.py", "../../cart.py", "./../cart.py", "/cart.py", r"C:\cart.py", r"\\server\share\cart.py",
    "outside/cart.py", ".hidden/cart.py", "tests/test_cart.py", "conftest.py", "missing.py",
    "docs/../README.md", "docs/.hidden/cart.md", "secrets.md", "docs/password.md", ".env",
])
def test_unknown_unsafe_or_existing_test_never_becomes_a_different_file(reference, monkeypatch):
    monkeypatch.setattr(retrieval, "search_index", Mock(side_effect=AssertionError("unexpected fallback")))
    with pytest.raises(ValueError, match="target|path|file"):
        select(index("cart.py", "tests/test_cart.py", "conftest.py"), "Fix the file " + reference)


def test_read_only_lookup_can_find_an_existing_test_by_name():
    match = select(index("tests/test_cart.py"), "Find the file tests/test_cart.py", explore=True)
    assert match.targets == ("tests/test_cart.py",)


def test_finds_related_files_by_portuguese_terms_and_test_name():
    match = select(index("anaconda_harness/cli.py", "anaconda_harness/model_ui.py",
                         "anaconda_harness/rsi.py", "anaconda_harness/codex_models.py",
                         "tests/test_model_commands.py", "tests/test_model_selection.py"),
                   "Aplique o RSI no repositorio Anaconda. Melhore o design e a documentação da seleção de modelos",
                   repository="Anaconda")
    assert match.targets == ("anaconda_harness/model_ui.py", "docs/skills.md")
    assert match.tests == ("tests/test_model_selection.py",)


def test_doc_only_and_multi_file_requests_are_distinct():
    inv = index("src/cart.py", "src/other.py")
    assert select(inv, "Improve the documentation about cart").targets == ("README.md",)
    assert select(inv, "Update docs/cart.md and src/cart.py").targets == ("docs/cart.md", "src/cart.py")
    assert select(inv, "Improve cart.py and its documentation").targets == ("README.md", "src/cart.py")
    assert select(inv, "Update the README").targets == ("README.md",)
    assert select(inv, "Improve the documentation and design of cart").targets == ("README.md", "src/cart.py")
    assert select(inv, "Improve cart documentation and examples").targets == ("README.md",)
    assert select(inv, "Melhore o design e a documentação de cart").targets == ("README.md", "src/cart.py")


def test_whole_filename_and_definition_use_different_evidence(tmp_path):
    repo = tmp_path / "project"
    fixture_repository(repo, {"card.py": "def unused(): pass\n", "payment.py": "def card(): pass\n"}, "project")
    match = select(snapshot.inventory(repo, "."), "Fix the function card()")
    assert match.targets == ("payment.py",)
    assert match.locations == (("payment.py", 1),)


def test_search_lists_secondary_related_modules_instead_of_hiding_them():
    inv = index("src/cart.py", "src/cart_store.py", "src/other.py", "tests/test_cart.py")
    match = select(inv, "Find files related to cart", explore=True)
    assert "src/cart.py" in match.targets and "src/cart_store.py" in match.targets
    assert "src/other.py" not in match.targets
    assert "tests/test_cart.py" in match.tests or "tests/test_cart.py" in match.targets


def test_explicit_test_search_only_lists_tests():
    inv = index("src/cart.py", "tests/test_cart.py", "tests/test_discount.py")
    assert select(inv, "Find tests", explore=True).targets == ("tests/test_cart.py", "tests/test_discount.py")
    assert select(inv, "Find tests for cart", explore=True).targets == ("tests/test_cart.py",)


def test_too_many_explicit_targets_fail_before_opening_files():
    files = [f"x{i}.py" for i in range(8)]
    with pytest.raises(ValueError, match="path"):
        select(index(*files), "Update " + ", ".join(files))


def test_feature_search_keeps_relevant_modules_first_and_separates_tests():
    inv = index("src/model_ui.py", "src/codex_models.py", "src/login_ui.py", "src/layout.py",
                "tests/test_model_selection.py", "tests/test_codex_models.py")
    match = select(inv, "Find files related to model selection", explore=True)
    assert match.targets == ("src/model_ui.py", "src/codex_models.py")
    assert "tests/test_model_selection.py" in match.tests


@pytest.mark.parametrize("text", ["Fix /models", "Improve the model picker", "Improve model selection",
                                  "Melhore o seletor de modelos"])
def test_model_menu_beats_the_provider_catalog(text):
    inv = index("src/model_ui.py", "src/codex_models.py", "src/other_ui.py", "tests/test_model_selection.py")
    match = select(inv, text)
    assert match.targets == ("src/model_ui.py",)
    assert match.tests == ("tests/test_model_selection.py",)


@pytest.mark.parametrize("text", ["Find the definition of show_models()", "Find files containing the term show_models"])
def test_symbol_search_uses_the_existing_read_budget_for_likely_modules_first(tmp_path, text, monkeypatch):
    repo = tmp_path / "large"
    files = {f"early/{number:03}.py": "# unrelated term\n" for number in range(snapshot.MAX_FILES + 12)}
    files.update({"z/model_ui.py": "def show_models(): pass\n", "z/other.py": "pass\n"})
    fixture_repository(repo, files, "large fixture")
    read = Mock(wraps=snapshot.read_inventory)
    monkeypatch.setattr(snapshot, "read_inventory", read)
    match = select(snapshot.inventory(repo, "."), text, explore=True)
    assert match.targets == ("z/model_ui.py",)
    assert match.locations == (("z/model_ui.py", 1),)
    assert match.partial
    assert sum(len(call.args[1]) for call in read.call_args_list) <= snapshot.MAX_FILES


def test_no_match_does_not_fall_back_to_an_arbitrary_file(tmp_path):
    repo = tmp_path / "project"
    fixture_repository(repo, {"billing.py": "class Billing: pass\n", "other.py": "pass\n"}, "example")
    match = select(snapshot.inventory(repo, "."), "Fix the checkout bug")
    assert not match.targets and not match.choices


def test_definition_lookup_returns_the_committed_location_without_using_worktree_content(tmp_path):
    repo = tmp_path / "project"
    fixture_repository(repo, {"other.py": "pass\n", "helpers.py": "\ndef render_dashboard(): pass\n",
                              "tests/test_helpers.py": "pass\n"}, "example")
    (repo / "helpers.py").write_text("def unrelated(): pass\n")
    (repo / "other.py").write_text("def render_dashboard(): pass\n")
    match = select(snapshot.inventory(repo, "."), "Fix the function render_dashboard()")
    assert match.targets == ("helpers.py",)
    assert match.locations == (("helpers.py", 2),)
    assert match.tests == ("tests/test_helpers.py",)


@pytest.mark.parametrize("text", [
    "Onde está a classe Session?",
    "Where is the class Session?",
    "Find the definition of Session",
    "Encontre a definição de Session",
    "Where is Session defined?",
    "Onde Session é definida?",
])
def test_explicit_definition_preserves_case_and_beats_similar_filenames(tmp_path, text):
    repo = tmp_path / "project"
    fixture_repository(repo, {
        "session_state.py": "# Session is used here\n",
        "Session.py": "class session: pass\n",
        "terminal.py": "\nclass Session: pass\n",
    }, "example")
    match = select(snapshot.inventory(repo, "."), text, explore=True)
    assert match.targets == ("terminal.py",)
    assert match.locations == (("terminal.py", 2),)
    assert match.searched == (3, 3)


@pytest.mark.parametrize("text", [
    "Where is show_models defined?",
    "Find the definition of show_models",
    "Find the function show_models",
    "Onde está a função show_models?",
    "Find the method `show_models`",
])
def test_explicit_function_definition_beats_a_homonymous_file(tmp_path, text):
    repo = tmp_path / "project"
    fixture_repository(repo, {
        "show_models.py": "def Show_Models(): pass\n",
        "terminal.py": "def show_models(): pass\n",
    }, "example")
    match = select(snapshot.inventory(repo, "."), text, explore=True)
    assert match.targets == ("terminal.py",)
    assert match.locations == (("terminal.py", 1),)
    assert match.searched == (2, 2)


@pytest.mark.parametrize(("text", "symbol"), [
    ("Where is show_models?", "show_models"),
    ("Procure por show_models", "show_models"),
    ("Onde fica show_models?", "show_models"),
    ("Find show_models", "show_models"),
    ("Find Show_Models", "Show_Models"),
    ("Find `total`", "total"),
    ("Find modelPicker in the code", "modelPicker"),
    ("Find modelPicker in the shop repository", "modelPicker"),
    ("Procure por show_models no repositório Anaconda", "show_models"),
    ("Find show_models, do not send anything", "show_models"),
])
def test_short_identifier_uses_case_preserving_definition_search(text, symbol, monkeypatch):
    search = Mock(return_value={
        "results": [{"path": "src/result.py", "start_line": 2, "exact_match": True,
                     "signals": {"lexical": 1}}],
        "coverage": {"read_files": 2, "searchable_files": 2, "unread_files": 0, "omitted_results": 0},
    })
    monkeypatch.setattr(retrieval, "search_index", search)
    match = select(index("src/show_models.py", "src/result.py"), text, explore=True)
    assert search.call_args.args[1] == "defs:" + symbol
    assert match.locations == (("src/result.py", 2),)
    assert match.searched == (2, 2)


@pytest.mark.parametrize("text", [
    "Find source files for login",
    "Find source files for login, do not send anything",
    "Encontre arquivos de login, não envie nada",
])
def test_search_ignores_filler_and_local_only_instructions(text, monkeypatch):
    monkeypatch.setattr(retrieval, "search_index", Mock(side_effect=AssertionError("unnecessary read")))
    match = select(index("src/login.py", "src/source.py", "src/send.py", "src/envie.py"), text, explore=True)
    assert match.targets == ("src/login.py",)
    assert match.searched is None


@pytest.mark.parametrize("text", [
    "List all source files",
    "List all source files, do not send anything",
    "Liste todos os arquivos, não envie nada",
])
def test_general_file_list_ignores_filler_and_does_not_read_content(text, monkeypatch):
    monkeypatch.setattr(retrieval, "search_index", Mock(side_effect=AssertionError("unnecessary read")))
    match = select(index("src/login.py", "tests/test_login.py"), text, explore=True)
    assert dict(match.layout) == {"src/": 1, "tests/": 1}
    assert match.searched is None


def test_lookup_reports_searchable_files_against_all_candidates(tmp_path, monkeypatch):
    from anaconda_harness import development_targets

    monkeypatch.setattr(development_targets, "MAX_SEARCH_BATCHES", 1)
    repo = tmp_path / "large"
    files = {f"early/{number:03}.py": "pass\n" for number in range(snapshot.MAX_FILES + 2)}
    fixture_repository(repo, files, "example")
    match = select(snapshot.inventory(repo, "."), "Find the function MissingName", explore=True)
    assert not match.targets
    assert match.partial
    assert match.searched == (snapshot.MAX_FILES, len(files))


def test_large_local_definitions_are_counted_once_and_can_be_patch_targets(tmp_path):
    repo = tmp_path / "project"
    large = "def calculate_total(): pass\n" + "# padding\n" * 6000
    fixture_repository(repo, {"src/a.py": "pass\n", "src/b.py": large,
                              "tests/test_large.py": large}, "project")
    inv = snapshot.inventory(repo, ".")
    match = select(inv, "Find the function calculate_total", explore=True)
    assert match.locations == (("src/b.py", 1),)
    assert match.searched == (2, 2) and not match.partial
    assert select(inv, "Fix the function calculate_total").targets == ("src/b.py",)  # a part of it goes with the request
    assert select(snapshot.inventory(repo, "src/b.py"), "Find the function calculate_total",
                  explore=True).locations == (("src/b.py", 1),)


def test_large_file_search_is_not_repeated_for_every_small_file_batch(tmp_path, monkeypatch):
    repo = tmp_path / "project"
    files = {f"early/{n:02}.py": "pass\n" for n in range(snapshot.MAX_FILES)}
    files["last.py"] = "def actual(): pass\n"
    files["huge.py"] = "# padding\n" * 6000
    fixture_repository(repo, files, "project")
    search = Mock(wraps=retrieval.search_index)
    monkeypatch.setattr(retrieval, "search_index", search)
    result = select(snapshot.inventory(repo, "."), "Find the function actual", explore=True)
    assert result.locations == (("last.py", 1),)
    assert [list(call.args[0].oversized) for call in search.call_args_list] == [["huge.py"], []]


def test_definition_search_tries_later_batches_once_without_expanding_each_read(tmp_path, monkeypatch):
    repo = tmp_path / "project"
    files = {f"early/{n:02}.py": "pass\n" for n in range(snapshot.MAX_FILES)}
    files["session_state.py"] = "PLACEHOLDER = 0\n"
    files["terminal.py"] = "class Session: pass\n"
    fixture_repository(repo, files, "project")
    inv = snapshot.inventory(repo, ".")
    read = Mock(wraps=snapshot.read_inventory)
    monkeypatch.setattr(snapshot, "read_inventory", read)
    progress = Mock()
    result = select(inv, "Onde está a classe Session?", explore=True, progress=progress)
    assert result.locations == (("terminal.py", 1),)
    assert result.searched == (len(files), len(files)) and not result.partial
    assert progress.call_count == read.call_count == 2
    visited = []
    for call in read.call_args_list:
        batch = call.args[1]
        assert len(batch) <= snapshot.MAX_FILES
        assert sum(inv.entries[p].size for p in batch) <= snapshot.MAX_TOTAL_BYTES
        visited.extend(batch)
    assert sorted(visited) == sorted(files)


def test_large_definition_lookup_stops_at_byte_budget_and_honors_cancellation(tmp_path, monkeypatch):
    repo = tmp_path / "project"
    files = {f"early/{n:02}.py": "#" + " " * (snapshot.MAX_FILE_BYTES - 1) for n in range(2)}
    files["last.py"] = "def actual(): pass\n"
    fixture_repository(repo, files, "project")
    inv = snapshot.inventory(repo, ".")
    progress = Mock(side_effect=[None, KeyboardInterrupt])
    with pytest.raises(KeyboardInterrupt):
        select(inv, "Find the function actual", explore=True, progress=progress)
    assert progress.call_count == 2


@pytest.mark.parametrize(("read_files", "searchable_files", "expected"), [
    (0, 0, None),
    (2, 0, (0, 2)),
    (2, 1, (1, 2)),
])
def test_lookup_reports_only_searchable_content(monkeypatch, read_files, searchable_files, expected):
    search = Mock(return_value={
        "results": [],
        "coverage": {"read_files": read_files, "searchable_files": searchable_files,
                     "unread_files": 2 - read_files, "omitted_results": 0},
    })
    monkeypatch.setattr(retrieval, "search_index", search)
    match = select(index("first.py", "second.py"), "Find the function MissingName", explore=True)
    assert match.searched == expected
    assert search.call_args.args[1] == "defs:MissingName"


def test_explicit_path_does_not_report_a_content_search(monkeypatch):
    monkeypatch.setattr(retrieval, "search_index", Mock(side_effect=AssertionError("unnecessary read")))
    match = select(index("src/session.py", "src/terminal.py"), "Find class Session in src/session.py", explore=True)
    assert match.targets == ("src/session.py",)
    assert match.searched is None


@pytest.mark.parametrize("text", [
    "Find files containing checkout",
    "Find files that mention checkout",
    "Procure arquivos que contêm checkout",
    "Liste os arquivos que mencionam checkout",
])
def test_content_request_needs_text_evidence_even_if_a_filename_matches(tmp_path, text):
    repo = tmp_path / "project"
    fixture_repository(repo, {"checkout.py": "value = 1\n",
                              "cart.py": "value = 1\nname = 'checkout'\n",
                              "other.py": "def checkout_unrelated(): pass\n"}, "example")
    match = select(snapshot.inventory(repo, "."), text, explore=True)
    assert match.targets == ("cart.py",) and match.locations == (("cart.py", 2),)
    assert match.searched == (3, 3)


def test_content_misses_do_not_report_just_a_filename(tmp_path):
    repo = tmp_path / "project"
    fixture_repository(repo, {"checkout.py": "value = 1\n", "other.py": "def checkout_extra(): pass\n"}, "example")
    match = select(snapshot.inventory(repo, "."), "Find files containing checkout", explore=True)
    assert not match.targets and not match.locations
