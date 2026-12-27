"""Keep import evidence whose scope or guard is not covered by a dependency definition."""
import pytest

from anaconda_harness import conversation, envelope
from anaconda_harness.conversation import Revision
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.policy import ScopePolicy


TARGET = "pkg/checkout.py"
QUESTION = f"Explique total() em `{TARGET}`."
FILLER = "".join(f"# unrelated filler {number} IGNORED\n" for number in range(120))


def _context(tmp_path, source, files, budget):
    repo = tmp_path / "repo"
    commit = fixture_repository(repo, {TARGET: source + FILLER, **files}, "Scoped imports")
    revision = Revision(repo, repo, commit, ".", tmp_path / "profile", ScopePolicy())
    return conversation._build_context(revision, budget, conversation._question_target(QUESTION), question=QUESTION)


@pytest.mark.parametrize("budget", [2048, 16000], ids=["bounded", "closure"])
@pytest.mark.parametrize("local_import, local_name", [
    ("from .refund import price", "price"),
    ("from .refund import price as refund_price", "refund_price"),
], ids=["same-name", "alias-control"])
def test_dependency_does_not_cover_an_import_in_an_inner_function(tmp_path, budget, local_import, local_name):
    source = ("from .sale import price\n\n"
              "def total(amount):\n"
              "    charge = price(amount)\n"
              "    def refund():\n"
              f"        {local_import}\n"
              f"        return {local_name}(amount)\n"
              "    return charge - refund()\n")
    context = _context(tmp_path, source, {
        "pkg/sale.py": "def price(amount):\n    return amount * 2\n",
        "pkg/refund.py": "def price(amount):\n    return amount\n",
        "pkg/unrelated.py": "def price(amount):\n    return 999\n",
    }, budget)

    assert context.paths == (TARGET, "pkg/sale.py")
    rows = envelope.blocks(context.text, context.paths)[TARGET].rows
    assert 1 not in rows  # The ordinary module import is covered by the sent definition.
    assert rows[6] == f"        {local_import}"
    assert rows[7] == f"        return {local_name}(amount)"
    assert tuple(rows) == dict(context.lines_by_path)[TARGET]
    assert "return amount * 2" in context.text and "IGNORED" not in context.text and "999" not in context.text


@pytest.mark.parametrize("budget", [2048, 16000], ids=["bounded", "closure"])
def test_dependency_does_not_cover_a_type_checking_import(tmp_path, budget):
    source = ("from __future__ import annotations\n"
              "from typing import TYPE_CHECKING\n"
              "if TYPE_CHECKING:\n"
              "    from .models import Model\n\n"
              "def total(model: Model):\n"
              "    return model.value\n")
    context = _context(tmp_path, source, {
        "pkg/models.py": "class Model:\n    value = 1\n",
        "pkg/unrelated.py": "class Model:\n    value = 999\n",
    }, budget)

    assert context.paths == (TARGET, "pkg/models.py")
    rows = envelope.blocks(context.text, context.paths)[TARGET].rows
    assert rows[2] == "from typing import TYPE_CHECKING"
    assert rows[3] == "if TYPE_CHECKING:"
    assert rows[4] == "    from .models import Model"
    assert rows[6] == "def total(model: Model):"
    assert tuple(rows) == dict(context.lines_by_path)[TARGET]
    assert "class Model:" in context.text and "IGNORED" not in context.text and "999" not in context.text


@pytest.mark.parametrize("budget", [2048, 16000], ids=["bounded", "closure"])
def test_grouped_import_in_nested_function_keeps_its_exact_physical_lines(tmp_path, budget):
    source = ("from .sale import price\n"
              "def total(amount):\n"
              "    charge = price(amount)\n"
              "    def refund():\n"
              "        from .refund import (\n"
              "            price,\n"
              "        )\n"
              "        return price(amount)\n"
              "    return charge - refund()\n")
    context = _context(tmp_path, source, {
        "pkg/sale.py": "def price(amount):\n    return amount * 2\n",
        "pkg/refund.py": "def price(amount):\n    return amount\n",
        "pkg/unrelated.py": "def price(amount):\n    return 999\n",
    }, budget)

    assert context.paths == (TARGET, "pkg/sale.py")
    rows = envelope.blocks(context.text, context.paths)[TARGET].rows
    assert rows == dict(enumerate(source.splitlines()[1:], start=2))
    assert tuple(rows) == dict(context.lines_by_path)[TARGET]
    assert "return amount * 2" in context.text and "IGNORED" not in context.text and "999" not in context.text
