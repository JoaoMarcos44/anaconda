"""Coverage questions must keep the Python package chosen by the question."""
import pytest

from anaconda_harness import conversation, i18n, snapshot
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository


def _shop(package, amount):
    return {
        f"{package}/__init__.py": "",
        f"{package}/rates.py": f"def fee():\n    return {amount}\n\ndef total():\n    return fee() + 1\n",
        f"{package}/tests/__init__.py": "",
        f"{package}/tests/test_rates.py": (
            f"from {package}.rates import fee\n\ndef test_fee():\n    assert fee() == {amount}\n"),
        f"{package}/tests/test_checkout.py": (
            f"from {package}.rates import total\n\ndef test_total():\n    assert total() == {amount + 1}\n"),
    }


def _scope(root, files):
    fixture_repository(root / "repo", files, "Independent shops")
    return GitScope(root / "repo", ".", root / "profile")


@pytest.fixture(scope="module")
def shops(tmp_path_factory):
    return _scope(tmp_path_factory.mktemp("shops"), _shop("north", 7) | _shop("south", 12))


def _sources(scope, question):
    _, _, prompt, _ = Conversation()._prepare(question, ChatSettings(), scope)
    return prompt.sources


def _expected(package):
    return (f"{package}/rates.py", f"{package}/tests/test_rates.py", f"{package}/tests/test_checkout.py")


@pytest.mark.parametrize(("question", "package"), [
    ("Which tests cover rates.fee() in north/rates.py?", "north"),
    (r"Quais testes cobrem `rates.fee` em south\rates.py?", "south"),
    ("Which tests cover fee() in north/rates.py?", "north"),
    ("Quais testes cobrem north.rates.fee()?", "north"),
    ("Which tests cover `south.rates.fee`?", "south"),
    ("Which tests cover north.rates.fee?", "north"),
    ("Is south.rates.fee() tested?", "south"),
])
def test_only_the_matching_direct_and_indirect_tests_are_selected(shops, question, package):
    found = _sources(shops, question)
    module, direct, indirect = _expected(package)
    assert found.paths == (module, direct, indirect)
    assert found.notes == (f"testes que chegam a fee por quem a chama: {indirect}:4 (total)",)
    rows = dict(found.lines_by_path)
    assert rows[module] == (1, 2, 4, 5)
    assert 4 in rows[direct] and 4 in rows[indirect]


def test_an_unqualified_call_keeps_both_packages_and_a_duplicate_basename_stays_ambiguous(shops):
    assert set(_sources(shops, "Which tests cover fee()?").paths) == set(_expected("north") + _expected("south"))
    with pytest.raises(ValueError, match="Mais de um arquivo tem o nome rates.py"):
        _sources(shops, "Quais testes cobrem fee() em rates.py?")


def test_conflicting_module_and_file_never_claim_the_other_tests(shops):
    sources = _sources(shops, "Which tests cover north.rates.fee() in south/rates.py?")
    assert sources.paths == ()
    assert len(sources.notes) == 1 and "north.rates.fee" in sources.notes[0] and "south/rates.py" in sources.notes[0]
    assert "nenhum teste" not in sources.notes[0]
    with i18n.using("en"):
        assert i18n.tr(sources.notes[0]) == "the name north.rates.fee does not match the definition in south/rates.py"


def _conversation(shops, monkeypatch, questions):
    approved, sent = [], []

    def capture(prompt, settings, *, authorized=False, data_dir=None):
        assert authorized
        sent.append(prompt.sources.paths)
        return "Offline.", None, {}

    monkeypatch.setattr(conversation.Prompt, "submit", capture)
    chat = Conversation()
    for question in questions:
        chat.ask(question, ChatSettings(), shops, confirm=lambda sources: approved.append(sources.paths) or True)
    return approved, sent


def test_changing_package_requests_new_approval_even_with_the_same_leaf(shops, monkeypatch):
    questions = ("Which tests cover north.rates.fee()?", "Which tests cover south.rates.fee()?")
    approved, sent = _conversation(shops, monkeypatch, questions)
    assert sent == approved == [_expected("north"), _expected("south")]


def test_module_name_is_not_required_in_the_definition_body_beyond_one_batch(tmp_path):
    files = {f"filler/f{n}.py": "value = 0\n" for n in range(snapshot.MAX_FILES + 1)}
    files.update({"src/shop/prices.py": "def charge():\n    return 13\n",
                  "tests/unit/test_prices.py": "from shop.prices import charge as pay\n\ndef test_price():\n    assert pay() == 13\n"})
    found = _sources(_scope(tmp_path, files), "Which tests cover shop.prices.charge()?")
    assert found.paths == ("src/shop/prices.py", "tests/unit/test_prices.py")
    assert found.notes == ()
    assert dict(found.lines_by_path)["tests/unit/test_prices.py"] == (1, 3, 4)


@pytest.mark.parametrize("question", ["Quais testes cobrem Rates.fee() em Rates.py?",
                                      "Which tests cover `Rates.fee` in Rates.py?"])
def test_actual_method_keeps_its_owner_even_when_the_file_is_named_after_the_class(tmp_path, question):
    files = {"Rates.py": "def fee():\n    return 13\n\nclass Rates:\n    @staticmethod\n    def fee():\n        return 27\n",
             "tests/test_method.py": "from Rates import Rates\n\ndef test_method():\n    assert Rates.fee() == 27\n",
             "tests/test_function.py": "from Rates import fee\n\ndef test_function():\n    assert fee() == 13\n"}
    found = _sources(_scope(tmp_path, files), question)
    assert found.paths == ("Rates.py", "tests/test_method.py")
    assert "return 27" in found.text and "return 13" not in found.text
    assert not found.notes


@pytest.mark.parametrize("first", ["Which tests cover fee() in north/rates.py?",
                                   "Which tests cover north.rates.fee()?"])
def test_a_new_package_overrides_the_previous_file_and_stays_the_subject(shops, monkeypatch, first):
    approved, sent = _conversation(shops, monkeypatch, (first, "Which tests cover south.rates.fee()?", "E os testes?"))
    assert sent == [_expected("north"), _expected("south"), _expected("south")]
    assert approved == [_expected("north"), _expected("south")]


def test_a_package_initializer_and_an_unresolved_call_are_distinct(tmp_path):
    files = {"src/loja/__init__.py": "def cobrar():\n    return 9\n",
             "src/caixa/__init__.py": "def cobrar():\n    return 8\n",
             "tests/test_caixa.py": "from caixa import cobrar\n\ndef test_cobrar():\n    assert cobrar() == 8\n",
             "tests/test_loja.py": "from loja import cobrar\n\ndef test_cobrar():\n    assert cobrar() == 9\n",
             "tests/test_gateway.py": "def test_gateway(service):\n    assert service.cobrar() > 0\n"}
    found = _sources(_scope(tmp_path, files), "Quais testes cobrem loja.cobrar()?")
    assert found.paths == ("src/loja/__init__.py", "tests/test_loja.py", "tests/test_gateway.py")
    assert found.notes == ("usos achados só pelo nome, sem prova do destino: tests/test_gateway.py:2",)


def test_a_test_of_another_package_cannot_hide_the_absence_of_direct_coverage(tmp_path):
    files = _shop("north", 7) | _shop("south", 12)
    del files["north/tests/test_rates.py"]
    found = _sources(_scope(tmp_path, files), "Which tests cover north.rates.fee()?")
    assert found.paths == ("north/rates.py", "north/tests/test_checkout.py")
    assert found.notes == ("nenhum teste do escopo chama diretamente: fee",
                           "testes que chegam a fee por quem a chama: north/tests/test_checkout.py:4 (total)")


def test_a_dotted_prose_reference_does_not_replace_the_called_module(shops):
    question = "At docs.example.org, which tests cover north.rates.fee()?"
    assert _sources(shops, question).paths == _expected("north")


def test_an_unresolved_reference_on_the_same_line_as_another_call_stays_visible(tmp_path):
    files = _shop("north", 7) | _shop("south", 12)
    files["tests/test_mix.py"] = ("from south.rates import fee\n\ndef test_mix(service):\n"
                                  "    assert fee() == service.fee()\n")
    found = _sources(_scope(tmp_path, files), "Which tests cover north.rates.fee()?")
    assert "tests/test_mix.py" in found.paths and "south/tests/test_rates.py" not in found.paths
    assert "usos achados só pelo nome, sem prova do destino: tests/test_mix.py:4" in found.notes
