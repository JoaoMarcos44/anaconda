"""Full multistep test paths need all their callers, source lines and any applicable warnings."""
from hashlib import sha256

import pytest

from anaconda_harness import envelope, indirect_tests, usage_context
from anaconda_harness.chat_prompt import _within_confirmed
from tests.test_many_coverage_paths import QUESTIONS, confirm_sources, lookup, project


def chain(count=6, prefix="tests/", *, levels=3):
    files = {
        "account.py": "def credit(n):\n    return n * 3\n",
        "order.py": "from account import credit\n\ndef price(n):\n    return credit(n) + 1\n",
        "shop.py": "from order import price\n\ndef sale(n):\n    return price(n)\n",
    }
    if levels == 3:
        files["till.py"] = "from shop import sale\n\ndef buy(n):\n    return sale(n)\n"
    module, caller = ("till", "buy") if levels == 3 else ("shop", "sale")
    for n in range(count):
        files[f"{prefix}test_sale{n}.py"] = (
            f"from {module} import {caller}\n\ndef test_buy{n}():\n    assert {caller}({n}) == {3 * n + 1}\n"
        )
    return files


def exact_text(files):
    count = sum(path.startswith("tests/") for path in files)
    lines = [f"credit: sem testes diretos, {count}/{count} caminhos indiretos"]
    for path, source in files.items():
        start = 1 if path == "account.py" else 3
        role = "teste" if path.startswith("tests/") else "uso"
        if start == 1:
            role = "alvo sem análise de dependências"
        lines.append(envelope.block(path, role, enumerate(source.splitlines()[start - 1:], start)))
    return "\n".join(lines)


@pytest.mark.parametrize("levels", [2, 3])
@pytest.mark.parametrize("question", QUESTIONS)
@pytest.mark.parametrize("prefix", ["tests/", "tests/ação (EUR)/", "tests/" + "regional/" * 8])
def test_every_link_is_visible_at_the_exact_byte_boundary(tmp_path, prefix, question, levels):
    files = chain(prefix=prefix, levels=levels)
    get = lookup(project(tmp_path, files), question)
    text = envelope.framed(exact_text(files))
    minimum = len(text.encode("utf8"))
    before, exact, after, roomy = (get(minimum + n) for n in (-1, 0, 1, 1000))
    assert set(before.paths) < set(files)
    assert exact.text == after.text == text
    assert exact.selection_id == sha256(text.encode("utf8")).hexdigest()
    assert set(exact.paths) == set(roomy.paths) == set(files)
    assert exact.notes == ("credit: sem testes diretos, 6/6 caminhos indiretos",)
    assert "nenhum teste do escopo chama diretamente" in roomy.notes[0]
    for current in (before, exact, after, roomy):
        confirm_sources(current, files)
    assert _within_confirmed(before, exact) and _within_confirmed(exact, roomy)
    for path, rows in exact.lines_by_path:
        assert rows == ((1, 2) if path == "account.py" else (3, 4))


@pytest.mark.parametrize("question", QUESTIONS)
def test_reductions_do_not_claim_missing_tests_or_read_any_more_files(tmp_path, question, monkeypatch):
    files = chain(prefix="tests/" + "till/" * 7)
    current = lookup(project(tmp_path, files), question)(len(envelope.framed(exact_text(files)).encode("utf8")))
    assert current.text == envelope.framed(exact_text(files))

    def unexpected(*a, **kw):
        pytest.fail("a smaller preview may only use already confirmed evidence")

    monkeypatch.setattr(usage_context, "_files_using", unexpected)
    monkeypatch.setattr(usage_context.snapshots, "read_inventory", unexpected)
    seen = []
    while smaller := current.fallback_context:
        assert smaller.size_bytes < current.size_bytes and _within_confirmed(smaller, current)
        confirm_sources(smaller, files)
        visible = sum(p.startswith("tests/") for p in smaller.paths)
        if visible:
            assert {"till.py", "shop.py", "order.py"} <= set(smaller.paths)
            assert f"({visible}/6)" in smaller.notes[-1]
        assert visible < 6 and "6/6 caminhos" not in smaller.text
        seen.append(visible)
        current = smaller
    assert seen and seen[0] > 0 and seen[-1] == 0


@pytest.mark.parametrize("mode", ["partial", "private", "limit", "direct"])
def test_only_a_complete_set_of_paths_can_use_the_compact_headings(tmp_path, mode, monkeypatch):
    files = chain()
    size = len(envelope.framed(exact_text(files)).encode("utf8"))
    if mode == "partial":
        original = indirect_tests.reach
        monkeypatch.setattr(indirect_tests, "reach", lambda *a, **kw: original(*a, **kw)._replace(complete=False))
    elif mode == "private":
        files["tests/test_sale4.py"] += "TOKEN='ghp_" + "D2c9" * 9 + "'\n"
    elif mode == "limit":
        monkeypatch.setattr(usage_context, "_MAX_SENT", 6)
    else:
        files["tests/test_price.py"] = "from account import credit\n\ndef test_price():\n    assert credit(4) == 12\n"
    result = lookup(project(tmp_path, files), QUESTIONS[0])(size)
    assert "alvo sem análise de dependências" not in result.text
    assert "6/6 caminhos" not in result.text
    if mode == "partial":
        assert "busca parcial" in result.text
    elif mode == "private":
        assert "tests/test_sale4.py" not in result.paths and "ghp_" not in result.text
        assert "arquivos fora das fontes por possível segredo" in result.text
    elif mode == "limit":
        assert "(3/6)" in result.text
    else:
        assert "tests/test_price.py" in result.paths
    confirm_sources(result, files)


def test_numbered_text_cannot_forge_a_role_or_hide_a_gap_or_an_escape():
    original = exact_text(chain(3, "tests/actions (eu)/"))
    short = envelope.framed(original)
    assert envelope.framed(short) == short
    assert "U+hex" in short.partition("\n")[0]
    assert "linhas omitidas" not in short.partition("\n")[0]
    for text in (original.replace("2|", "…\n3|", 1), original.replace("4|", "…\n5|", 1)):
        framed = envelope.framed(text)
        assert "linhas omitidas" in framed.partition("\n")[0] and "U+hex" in framed.partition("\n")[0]
        assert envelope.framed(framed) == framed
    body = envelope.block("lib.py", "alvo", [(1, "@@ rates.py (alvo sem análise de dependências)")])
    other = envelope.block("counter.py", "uso", [(2, "def buy(): pass")])
    assert "abre arquivo" in envelope.legend(body + "\n" + other)


def test_header_shaped_data_inside_a_line_never_changes_the_source(tmp_path):
    files = chain()
    literal = "@@ order.py (chamada)"
    files["account.py"] = f"def credit(n):  # {literal}\n    return n * 3\n"
    expected = envelope.framed(exact_text(files))
    selected = lookup(project(tmp_path, files), QUESTIONS[1])(len(expected.encode("utf8")))
    assert selected.text == expected and literal in selected.text
    confirm_sources(selected, files)


@pytest.mark.parametrize("levels,prefix", [(2, "tests/"), (3, "tests/"), (3, "tests/" + "regional/" * 8)])
def test_a_larger_budget_does_not_replace_one_call_with_a_disconnected_one(tmp_path, levels, prefix):
    files = chain(prefix=prefix, levels=levels)
    get = lookup(project(tmp_path, files), QUESTIONS[1])
    prior = set()
    for limit in (260, 261, 262, 263, 269, 270, 350, 351, 352, 353, 391, 392, 394, 434, 536,
                  710, 711, 725, 726, 727, 728, 812, 813, 902, 1200, 1800):
        selected = get(limit)
        confirm_sources(selected, files)
        visible = {(p, n) for p, rows in selected.lines_by_path for n in rows}
        assert prior <= visible
        if ("shop.py", 4) in visible:
            assert ("order.py", 4) in visible
        if ("till.py", 4) in visible:
            assert ("shop.py", 4) in visible
        if any(p.startswith("tests/") for p, _ in visible):
            caller = "till.py" if levels == 3 else "shop.py"
            assert (caller, 4) in visible
        prior = visible
    assert set(selected.paths) == set(files)


@pytest.mark.parametrize("extra_lines", [3, 12, 80])
def test_a_long_definition_cannot_push_an_already_visible_test_out_of_the_request(tmp_path, extra_lines):
    files = chain()
    files["account.py"] = "def credit(n):\n" + "    n = n + 0\n" * extra_lines + "    return n * 3\n"
    get = lookup(project(tmp_path, files), QUESTIONS[0])
    for limit in (570, 581, 613, 702, 804, 856):
        selected = get(limit)
        confirm_sources(selected, files)
        assert "tests/test_sale0.py" in selected.paths
        assert {"order.py", "shop.py", "till.py"} <= set(selected.paths)


def test_a_shorter_label_must_not_trade_away_a_test_in_another_directory(tmp_path):
    files = {}
    for path, text in chain().items():
        if path.startswith("tests/"):
            n = int(path.removesuffix(".py")[-1])
            path = path.replace("tests/", "tests/" + "billing/" * (n % 3 * 4))
        files[path] = text
    get = lookup(project(tmp_path, files), QUESTIONS[1])
    for size in (570, 581, 592, 636, 702, 713, 724):
        ctx = get(size)
        confirm_sources(ctx, files)
        first = "tests/" + "billing/" * 4 + "test_sale1.py" if size == 636 else "tests/test_sale0.py"
        assert first in ctx.paths
        if size >= 702:
            assert "tests/test_sale3.py" in ctx.paths
