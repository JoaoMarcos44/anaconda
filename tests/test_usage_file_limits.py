"""Find coverage even when the matching files alone exceed one bounded inference read."""

from collections import Counter
from types import SimpleNamespace

import pytest

from anaconda_harness import usage_context
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository


def _production(n, symbol, module, padding=""):
    return {f"adapters/p_{i:03}.py": f"from {module} import {symbol}\n\n"
            f"def net_{i}(n):\n    return {symbol}(n)\n" + padding
            for i in range(n)}


def _prepare(tmp_path, files, question, budget=6000):
    fixture_repository(tmp_path / "repo", files, "Coverage in a wide package")
    scope = GitScope(tmp_path / "repo", ".", tmp_path / "state")
    prompt = Conversation()._prepare(question, ChatSettings(budget=budget), scope)[2]
    assert prompt.size() <= budget
    return prompt.sources


@pytest.mark.parametrize("via", [False, True])
@pytest.mark.parametrize("pressure", ["paths", "bytes"])
def test_coverage_and_definition_survive_many_production_callers(tmp_path, pressure, via):
    count, padding = (131, "") if pressure == "paths" else (11, "# " + "x" * 40000 + "\n")
    symbol, module = ("due", "zz_cart") if via else ("fee", "zz_price")
    files = {
        "zz_price.py": "def fee(n):\n    return n * 4\n",
        "tests/test_total.py": f"from {module} import {symbol}\n\ndef test_five():\n    assert {symbol}(5) == 20\n" + padding,
        **_production(count, symbol, module, padding),
    }
    if via:
        files["zz_cart.py"] = "from zz_price import fee\n\ndef due(n):\n    return fee(n)\n"
    src = _prepare(tmp_path, files, "Which tests cover fee()?")
    assert set(src.paths) == {"zz_price.py", "tests/test_total.py"} | ({"zz_cart.py"} if via else set())
    assert "return n * 4" in src.text
    assert f"assert {symbol}(5) == 20" in src.text
    assert any("busca parcial" in note for note in src.notes)
    if via:
        assert "return fee(n)" in src.text
        assert "tests/test_total.py:4 (due)" in src.notes[-1]


def test_many_tests_cannot_hide_the_definition(tmp_path):
    files = {"zz_price.py": "def fee(n):\n    return n * 4\n"}
    for i in range(131):
        files[f"tests/test_{i:03}.py"] = f"from zz_price import fee\n\ndef test_{i}():\n    assert fee(1) == 4\n"
    src = _prepare(tmp_path, files, "Quais testes cobrem fee()?", budget=32000)
    assert src.paths[0] == "zz_price.py"
    assert src.paths[1:] == tuple(f"tests/test_{n:03}.py" for n in range(usage_context._MAX_SENT))
    assert "busca parcial" in src.notes[0] and "40 de 100" in src.notes[0]


def test_an_ordinary_lookup_preserves_the_target_and_prefers_production_calls(tmp_path):
    files = {"zz_price.py": "def fee(n):\n    return n * 4\n",
             "tests/test_late.py": "from zz_price import fee\ndef test_late():\n    assert fee(5) == 20\n",
             **_production(130, "fee", "zz_price")}
    src = _prepare(tmp_path, files, "Who calls fee() in zz_price.py?", budget=32000)
    assert "zz_price.py" in src.paths and "tests/test_late.py" not in src.paths
    assert "adapters/p_000.py" in src.paths
    assert "busca parcial" in src.notes[0]


def test_read_limit_does_not_expand_for_an_explicit_request(monkeypatch):
    counts = Counter()
    entries = {f"a{i}.py": SimpleNamespace(size=90) for i in range(6)}
    entries.update({"zz_target.py": SimpleNamespace(size=90), "tests/test_one.py": SimpleNamespace(size=90)})
    index = SimpleNamespace(entries=entries, oversized={})
    monkeypatch.setattr(usage_context.scope_lookup, "exceeds_capture", lambda *_: True)
    monkeypatch.setattr(usage_context.scope_lookup, "files_naming",
                        lambda *_a, **_k: [(p, p == "zz_target.py") for p in entries])
    monkeypatch.setattr(usage_context.scope_lookup, "oversized_texts", lambda *_: {})
    monkeypatch.setattr(usage_context, "_INFERENCE_MAX_FILES", 3)
    monkeypatch.setattr(usage_context, "_INFERENCE_MAX_BYTES", 190)

    def read(_, batch):
        counts.update(batch)
        return SimpleNamespace(files=dict.fromkeys(batch, "fee(1)\n"))

    monkeypatch.setattr(usage_context.snapshots, "read_inventory", read)
    result = usage_context._files_using(index, "fee", prefer_tests=True)
    assert counts == {"zz_target.py": 1, "tests/test_one.py": 1}
    assert list(result.files) == ["zz_target.py", "tests/test_one.py"] and result.partial


@pytest.mark.parametrize("prefer_tests", [False, True])
def test_all_fitting_inputs_retain_the_regular_order_and_no_extra_reads(prefer_tests):
    paths = ["tests/test_z.py", "m.py", "a.py", "tests/test_b.py"]
    index = SimpleNamespace(entries={p: SimpleNamespace(size=1024) for p in paths})
    assert usage_context._usage_paths(index, paths, set(paths), prefer_tests, "m.py") == [
        "a.py", "m.py", "tests/test_b.py", "tests/test_z.py",
    ]


@pytest.mark.parametrize("prefer_tests", [False, True])
def test_even_when_every_call_looks_like_a_declaration_the_anchor_is_kept(monkeypatch, prefer_tests):
    paths = [f"src/a{n:04}.js" for n in range(180)] + ["src/z.js", "test/first.test.js", "test/late.test.js"]
    index = SimpleNamespace(entries={p: SimpleNamespace(size=10) for p in paths})
    counts = Counter()
    classify = usage_context._is_test

    def observe(p):
        counts[p] += 1
        return classify(p)

    monkeypatch.setattr(usage_context, "_is_test", observe)
    chosen = usage_context._usage_paths(index, paths, set(paths), prefer_tests, "src/z.js")
    assert counts == Counter(paths)
    assert len(chosen) == usage_context._INFERENCE_MAX_FILES
    assert "src/z.js" in chosen
    assert ("test/first.test.js" in chosen) is prefer_tests
    assert "test/late.test.js" not in chosen
    assert chosen == usage_context._usage_paths(index, paths[::-1], set(paths), prefer_tests, "src/z.js")


@pytest.mark.parametrize("file_limit", [2, 5, 10, 20])
@pytest.mark.parametrize("byte_limit", [4, 11, 18, 40])
@pytest.mark.parametrize("prefer_tests", [False, True])
def test_admission_is_bounded_and_remaining_space_is_used(monkeypatch, file_limit, byte_limit, prefer_tests):
    names = ["a.py", "z.py", "b.py", "y.py", "c.py", "tests/test_a.py", "tests/test_z.py", "x.py"]
    sizes = dict(zip(names, (4, 2, 1, 8, 3, 2, 7, 5), strict=True))
    index = SimpleNamespace(entries={name: SimpleNamespace(size=size) for name, size in sizes.items()})
    monkeypatch.setattr(usage_context, "_INFERENCE_MAX_FILES", file_limit)
    monkeypatch.setattr(usage_context, "_INFERENCE_MAX_BYTES", byte_limit)
    selected = usage_context._usage_paths(index, names, {"y.py", "z.py"}, prefer_tests, "z.py")
    assert "z.py" in selected
    assert len(set(selected)) == len(selected) <= file_limit
    assert selected == sorted(selected, key=lambda p: (p.startswith("tests/"), p))
    used = sum(sizes[p] for p in selected)
    assert used <= byte_limit
    if prefer_tests:
        assert "tests/test_a.py" in selected
    if len(selected) < file_limit:
        assert all(size + used > byte_limit for path, size in sizes.items() if path not in selected)
