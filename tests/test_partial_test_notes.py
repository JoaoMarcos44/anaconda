"""Avoid displaying a partial traversal of callers as a full list of indirect tests."""
from types import SimpleNamespace

import pytest

from anaconda_harness import i18n, indirect_tests, usage_context
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository


@pytest.mark.parametrize("count, partial", [(0, False), (1, False), (2, True), (3, True), (125, True)])
def test_indirect_budget_is_reported_separately_from_direct_search(tmp_path, monkeypatch, count, partial):
    monkeypatch.setattr(usage_context, "_MAX_SITES", 2)
    files = {
        "fees.py": "def fee(n):\n    return n + 1\n",
        "sale.py": "from fees import fee\ndef charge(n):\n    return fee(n)\n",
        "customer.py": "from sale import charge\n" + "".join(
            f"def buy_{i}(n):\n    return charge(n)\n" for i in range(count)
        ),
        "tests/test_sale.py": "from sale import charge\ndef test_sale():\n    assert charge(3) == 4\n",
    }
    fixture_repository(tmp_path / "shop", files, "Sale")
    scope = GitScope(tmp_path / "shop", ".", tmp_path / "profile")
    prompt = Conversation()._prepare("Which tests cover fee()?", ChatSettings(budget=3000), scope)[2]
    assert prompt.size() <= 3000
    assert "assert charge(3) == 4" in prompt.text
    direct, via = prompt.sources.notes
    assert direct == "nenhum teste do escopo chama diretamente: fee"
    assert "tests/test_sale.py:3 (charge)" in via
    assert ("busca parcial" in via) is partial
    assert via in prompt.text
    with i18n.using("en"):
        assert ("partial search" in i18n.tr(via)) is partial
        assert "tests/test_sale.py:3 (charge)" in i18n.tr(via)


@pytest.mark.parametrize("total", [1, 8, 9, 12])
def test_partial_note_preserves_order_and_list_count_in_both_languages(total):
    def item(i):
        declaration = SimpleNamespace(path=f"tests/test_{i}.py")
        return "charge", SimpleNamespace(definition=declaration, lines={4, 3})

    report = indirect_tests._Reach([], [item(i) for i in range(total)], False)
    pt = indirect_tests.note("fee", report)
    expected = ", ".join(f"tests/test_{i}.py:3 (charge)" for i in range(min(total, 8)))
    assert pt == f"testes indiretos de fee (busca parcial): {expected}" + (f" e mais {total - 8}" if total > 8 else "")
    with i18n.using("en"):
        assert i18n.tr(pt) == (f"indirect tests of fee (partial search): {expected}"
                               + (f" and {total - 8} more" if total > 8 else ""))


def test_no_test_paths_are_invented_for_an_incomplete_search():
    assert indirect_tests.note("fee", indirect_tests._Reach([], [], False)) == ""
