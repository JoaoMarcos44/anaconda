"""Exercise the context benchmark with synthetic fixtures and no provider."""
import importlib.util
import json
from pathlib import Path
import shutil

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "benchmarks" / "ab_contexto.py"
_SPEC = importlib.util.spec_from_file_location("ab_contexto", SCRIPT)
ab = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(ab)

BUDGET = 3000
QUERY_PYTHON = "Explique a função `calcular_total` em `src/calculo.py`."
QUERY_JAVA = "Explique o método `saldo` em `src/Conta.java`."


def synthetic_python():
    padding = "".join(f"def auxiliar_{i}(x):\n    y = x + {i}\n    return y * 2\n\n" for i in range(25))
    target = (
        "def calcular_total(itens, taxa):\n"
        "    soma = 0\n"
        "    for item in itens:\n"
        "        soma += item\n"
        "    return soma * (1 + taxa)\n\n"
    )
    text = "import math\n\n" + padding + target + padding
    first = next(n for n, line in enumerate(text.splitlines(), 1) if line.startswith("def calcular_total"))
    return text, first


def synthetic_java():
    before = "".join(f"    int aux{i}(int x) {{\n        return x + {i};\n    }}\n" for i in range(30))
    target = "    int saldo(int a, int b) {\n        int r = a - b;\n        return r;\n    }\n"
    after = "".join(f"    int outro{i}(int x) {{\n        return x * {i};\n    }}\n" for i in range(30))
    text = "package demo;\npublic class Conta {\n" + before + target + after + "}\n"
    first = next(n for n, line in enumerate(text.splitlines(), 1) if "int saldo(" in line)
    return text, first


def write_root(root, cases):
    """Each case supplies an ID, language, path, text, query, symbol, essential lines and relevant lines."""
    lines_cases, lines_oracle = [], []
    for ident, language, file, text, query, symbol, essential, relevant in cases:
        destination = root / "casos" / ident / file
        destination.parent.mkdir(parents=True)
        destination.write_bytes(text.encode("utf-8"))
        lines_cases.append({"id": ident, "language": language, "files": [file], "query": query,
                             "target": {"file": file, "symbol": symbol}})
        lines_oracle.append({"id": ident, "defeito": "sintético", "essenciais": {file: essential},
                                "relevantes": {file: relevant}})
    for name, lines in (("casos.jsonl", lines_cases), ("gabarito.jsonl", lines_oracle)):
        (root / name).write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")


def python_case(root):
    text, first = synthetic_python()
    write_root(root, [("py-1", "python", "src/calculo.py", text, QUERY_PYTHON, "calcular_total",
                          [first + 4], list(range(first, first + 5)))])
    return first, len(text.splitlines())


def case_in_memory(**changes):
    base = dict(
        id="m-1", language="python", files={"a.py": "um\ndois\ntres\nquatro\ncinco\n", "b.py": "x\ny\n"},
        query="", target_file="a.py", target_symbol="tres", defect="",
        essential=frozenset({("a.py", 2)}), relevant=frozenset({("a.py", 3)}),
    )
    return ab.Case(**{**base, **changes})


def test_recall_precision_and_completeness():
    case = case_in_memory()
    selection = ab.Selection(frozenset({("a.py", 1), ("a.py", 2), ("a.py", 4)}), "um\ndois\nquatro", "um\ndois\nquatro")
    metrics = ab.calculate_metrics(selection, case, lambda text: len(text))
    assert metrics["recall_essenciais"] == 1.0 and metrics["completo"] is True
    # Of the relevant lines 2 and 3 in a.py, only line 2 was selected.
    assert metrics["recall_relevantes"] == 0.5
    assert metrics["precisao_relevantes"] == pytest.approx(1 / 3)
    assert metrics["linhas"] == 3 and metrics["bytes"] == metrics["bytes_linhas"] == 14
    assert metrics["tokens_aprox"] == 14


def test_incomplete_or_empty_selection():
    case = case_in_memory(essential=frozenset({("a.py", 2), ("a.py", 5)}))
    partial = ab.calculate_metrics(ab.Selection(frozenset({("a.py", 2)})), case, len)
    assert partial["recall_essenciais"] == 0.5 and partial["completo"] is False
    empty = ab.calculate_metrics(ab.Selection(), case, len)
    assert (empty["recall_essenciais"], empty["precisao_relevantes"], empty["bytes"]) == (0.0, 0.0, 0)


def test_token_count_without_tiktoken_uses_bytes_over_four(monkeypatch):
    monkeypatch.setattr(ab.importlib.util, "find_spec", lambda name: None)
    count, method = ab.token_counter()
    assert method == "bytes/4" and (count(""), count("abcd"), count("abcde"), count("ação")) == (0, 1, 2, 2)


def test_missing_tokenizer_cache_never_downloads(monkeypatch, tmp_path):
    pytest.importorskip("tiktoken")
    from tiktoken import load, registry

    monkeypatch.setenv("TIKTOKEN_CACHE_DIR", str(tmp_path))
    monkeypatch.delitem(registry.ENCODINGS, "cl100k_base", raising=False)
    monkeypatch.setattr(load, "read_file", lambda url: pytest.fail("unexpected tokenizer download"))

    count, method = ab.token_counter()

    assert method == "bytes/4"
    assert count("ação") == 2
    assert not list(tmp_path.iterdir())


def test_incomplete_tokenizer_cache_is_left_intact(monkeypatch, tmp_path):
    pytest.importorskip("tiktoken")
    from tiktoken import load, registry

    monkeypatch.setenv("TIKTOKEN_CACHE_DIR", str(tmp_path))
    monkeypatch.delitem(registry.ENCODINGS, "cl100k_base", raising=False)
    monkeypatch.setattr(load, "read_file", lambda url: pytest.fail("unexpected tokenizer download"))
    vocab = tmp_path / "9b5ad71b2ce5302211f9c61530b329a4922fc6a4"  # tiktoken cache key for cl100k_base
    vocab.write_bytes(b"incomplete test vocabulary")

    count, method = ab.token_counter()

    assert (method, count("ação")) == ("bytes/4", 2)
    assert vocab.read_bytes() == b"incomplete test vocabulary"


def test_baseline_arms_select_target_all_files_and_grep_window():
    text = "".join(f"linha {n}\n" for n in range(1, 41)).replace("linha 20", "alvo()")
    case = case_in_memory(files={"a.py": text, "b.py": "alvo()\nsegunda\n"}, target_symbol="alvo()",
                           essential=frozenset({("a.py", 20)}))
    assert ab.select_target_file(case).lines == {("a.py", n) for n in range(1, 41)}
    assert len(ab.select_all_files(case).lines) == 42
    window = ab.select_grep_window(case).lines
    assert {n for file, n in window if file == "a.py"} == set(range(5, 36))
    assert {n for file, n in window if file == "b.py"} == {1, 2}


def test_qualified_symbol_grep_falls_back_to_last_component():
    case = case_in_memory(files={"A.java": "class A {\n  int saldo() { return 1; }\n}\n"}, target_file="A.java",
                           target_symbol="Conta.saldo")
    assert ("A.java", 2) in ab.select_grep_window(case).lines


def test_only_target_function_lines_returned_for_python(tmp_path):
    root = tmp_path / "raiz"
    python_case(root)
    case, = ab.load_cases(root)
    _, first = synthetic_python()
    selection = ab.select_anaconda(case, BUDGET, tmp_path / "trabalho")
    numbers = {number for _, number in selection.lines}
    assert set(range(first, first + 5)) <= numbers
    assert len(numbers) < 10 and {file for file, _ in selection.lines} == {"src/calculo.py"}
    assert selection.extras["recorte"] is True and "return soma * (1 + taxa)" in selection.text
    assert len(selection.text.encode("utf-8")) < BUDGET


def test_python_case_compares_all_four_arms(tmp_path):
    root = tmp_path / "raiz"
    first, total_lines = python_case(root)
    result = ab.measure(root, BUDGET)
    arms = result["casos"][0]["bracos"]
    assert set(arms) == set(ab.ARMS)
    assert all(arm["completo"] and "erro" not in arm for arm in arms.values())
    assert arms["arquivo_alvo"]["linhas"] == arms["todos_arquivos"]["linhas"] == total_lines
    assert arms["anaconda"]["bytes"] < arms["arquivo_alvo"]["bytes"]
    assert arms["anaconda"]["precisao_relevantes"] > arms["arquivo_alvo"]["precisao_relevantes"]
    overall = result["agregados"]["geral"]["anaconda"]
    assert (overall["casos"], overall["completos"], overall["falhas"]) == (1, 1, 0)
    assert overall["bytes_por_caso_completo"] == overall["bytes_total"]
    assert result["agregados"]["por_linguagem"]["python"]["anaconda"] == overall


def test_failure_is_recorded_without_aborting_batch(tmp_path):
    from anaconda_harness.chat_prompt import source_budget

    root = tmp_path / "raiz"
    python_case(root)
    settings = ab.ChatSettings()
    # Leave one byte for source even when the conversation guide changes size.
    result = ab.measure(root, settings.budget - source_budget(settings, QUERY_PYTHON) + 1)
    arms = result["casos"][0]["bracos"]
    assert "orçamento" in arms["anaconda"]["erro"] and not arms["anaconda"]["completo"]
    assert arms["anaconda"]["bytes"] == 0 and arms["grep_janela"]["completo"] is True
    assert result["agregados"]["geral"]["anaconda"]["falhas"] == 1


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_only_target_method_lines_returned_for_java(tmp_path):
    text, first = synthetic_java()
    root = tmp_path / "raiz"
    write_root(root, [("java-1", "java", "src/Conta.java", text, QUERY_JAVA, "saldo",
                          [first + 1], list(range(first, first + 4)))])
    case, = ab.load_cases(root)
    selection = ab.select_anaconda(case, BUDGET, tmp_path / "trabalho")
    numbers = {number for _, number in selection.lines}
    # C4 omits the method's standalone closing brace.
    assert set(range(first, first + 3)) <= numbers and len(numbers) < 12
    assert ab.calculate_metrics(selection, case, len)["completo"] is True


def test_cli_writes_json_and_prints_markdown_summary(tmp_path, capsys):
    root, output = tmp_path / "raiz", tmp_path / "saida.json"
    python_case(root)
    assert ab.main([str(root), str(output), "--budget-bytes", str(BUDGET)]) == 0
    printed = capsys.readouterr().out
    assert "# A/B de contexto (orçamento 3000 bytes" in printed and "| anaconda | 1 | 0 |" in printed
    saved = json.loads(output.read_text(encoding="utf-8"))
    assert saved["orcamento_bytes"] == BUDGET and saved["ambiente"]["metodo_tokens"] in {
        "bytes/4", "tiktoken:cl100k_base"}
    assert [case["id"] for case in saved["casos"]] == ["py-1"]


def test_oracle_must_include_essential_lines(tmp_path):
    root = tmp_path / "raiz"
    python_case(root)
    (root / "gabarito.jsonl").write_text(json.dumps({"id": "py-1", "essenciais": {}}) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="sem linhas essenciais"):
        ab.load_cases(root)
