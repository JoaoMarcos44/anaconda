"""Exercise offline lens selection on synthetic cases."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess

import pytest

from anaconda_harness import lenses


SCRIPT = Path(__file__).resolve().parents[1] / "benchmarks" / "ab_lentes.py"
_SPEC = importlib.util.spec_from_file_location("ab_lentes", SCRIPT)
ab = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(ab)

INJECTION_PY = "import os\n\ndef gerar(nome):\n    os.system('convert ' + nome)\n"
PICKLE_PY = "import pickle\n\ndef ler(dados):\n    return pickle.loads(dados)\n"
NEUTRAL_PY = "def somar(a, b):\n    return a + b\n"


def _jsonl(path, lines):
    path.write_text("".join(json.dumps(l, ensure_ascii=False) + "\n" for l in lines), encoding="utf-8")


def build(root, cases):
    """Each case supplies an ID, language, relative paths and source texts, plus an oracle."""
    entries, oracles = [], []
    for ident, language, files, oracle in cases:
        paths = []
        for relative, text in files.items():
            target = root / "casos" / ident / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(text.encode("utf-8"))
            paths.append(f"casos/{ident}/{relative}")
        entries.append({"id": ident, "linguagem": language, "arquivos": paths})
        if oracle is not None:
            oracles.append({"id": ident, **oracle})
    _jsonl(root / "casos.jsonl", entries)
    _jsonl(root / "gabarito.jsonl", oracles)
    return root


def pos(family, hard=False):
    return {"positivo": True, "familia": family, "dificil": hard}


def neg(decoy, hard=False):
    return {"positivo": False, "familia_isca": decoy, "dificil": hard}


def res(positive, expected, selected, *, index=False, decoy=None, bytes_focus=0, language="python",
        family="f", hard=False):
    """Build a result in the same format as evaluate_case."""
    return ab.case_result("c", language, positive, family, hard, expected, decoy,
                             list(selected), index, bytes_focus)


# Family to lens mapping

def test_all_five_families_exist_in_product():
    assert ab.FAMILY_LENS == {"injecao": "injecao", "travessia_caminho": "caminho",
                                "desserializacao_insegura": "desserializacao",
                                "ssrf_xxe_redirect": "ssrf_xxe_redirect", "segredos_exposicao": "segredos"}
    ids = {l.id for l in lenses.load()}
    for family in ab.FAMILY_LENS:
        assert ab.family_lens(family) in ids


def test_unknown_family_has_clear_error():
    with pytest.raises(ValueError, match="Família desconhecida.*xss"):
        ab.family_lens("xss")


def test_family_requires_product_lens(monkeypatch):
    monkeypatch.setattr(ab, "FAMILY_LENS", {**ab.FAMILY_LENS, "nova": "lente_inexistente"})
    with pytest.raises(ValueError, match="lente_inexistente"):
        ab.family_lens("nova")


# --- Loading and neutral paths ----------------------------------------------------------------

def test_neutral_keys_hide_case_id_and_directory(tmp_path):
    root = build(tmp_path / "holdout-xyz", [
        ("caso-secreto-7", "typescript", {"src/x.ts": "let a = 1;\n", "handler.ts": "let b = 2;\n"}, pos("injecao"))])
    [case] = ab.load_cases(root)
    assert sorted(case.files) == ["handler.ts", "src/x.ts"]
    for key in case.files:
        assert "caso-secreto-7" not in key and "holdout" not in key and "casos" not in key


def test_reads_utf8_bytes_without_newline_conversion(tmp_path):
    root = build(tmp_path, [("a", "python", {"m.py": "x = 'é'\r\ny = 2\r\n"}, pos("injecao"))])
    [case] = ab.load_cases(root)
    assert case.files["m.py"] == "x = 'é'\r\ny = 2\r\n"


def test_missing_file_has_clear_error(tmp_path):
    root = build(tmp_path, [("a", "python", {"m.py": NEUTRAL_PY}, pos("injecao"))])
    (root / "casos" / "a" / "m.py").unlink()
    with pytest.raises(ValueError, match="Arquivo ausente.*a.*m.py"):
        ab.load_cases(root)


def test_missing_oracle_has_clear_error(tmp_path):
    root = build(tmp_path, [("a", "python", {"m.py": NEUTRAL_PY}, pos("injecao")),
                             ("b", "python", {"m.py": NEUTRAL_PY}, None)])
    with pytest.raises(ValueError, match="Gabarito ausente.*'b'"):
        ab.load_cases(root)


def test_rejects_unknown_oracle_family(tmp_path):
    root = build(tmp_path, [("a", "python", {"m.py": NEUTRAL_PY}, pos("xss"))])
    with pytest.raises(ValueError, match="Família desconhecida"):
        ab.load_cases(root)


def test_rejects_file_outside_case_directory(tmp_path):
    root = build(tmp_path, [("a", "python", {"m.py": NEUTRAL_PY}, pos("injecao"))])
    (root / "solto.py").write_text(NEUTRAL_PY, encoding="utf-8")
    _jsonl(root / "casos.jsonl", [{"id": "a", "linguagem": "python", "arquivos": ["solto.py"]}])
    with pytest.raises(ValueError, match="pasta do caso"):
        ab.load_cases(root)


@pytest.mark.parametrize("path", [
    "/private/a/m.py", r"C:\private\a\m.py", r"C:casos\a\m.py",
    r"\\server\share\casos\a\m.py", "casos/a/../a/m.py",
])
def test_rejects_absolute_drive_and_parent_paths(path):
    with pytest.raises(ValueError, match="pasta do caso"):
        ab._neutral_key("a", path)


def test_rejects_absolute_source_even_when_it_names_a_case_file(tmp_path):
    root = build(tmp_path, [("a", "python", {"m.py": NEUTRAL_PY}, pos("injecao"))])
    absolute = str(root / "casos" / "a" / "m.py")
    _jsonl(root / "casos.jsonl", [{"id": "a", "linguagem": "python", "arquivos": [absolute]}])
    with pytest.raises(ValueError, match="pasta do caso"):
        ab.load_cases(root)


@pytest.mark.parametrize("linked", ["file", "subdirectory", "case", "cases"])
def test_rejects_source_symlinks_at_every_case_path_component(tmp_path, linked):
    root = build(tmp_path / "dataset", [("a", "python", {"sub/m.py": NEUTRAL_PY}, pos("injecao"))])
    target = root / "casos" / "a" / "sub" / "m.py"
    path = {"file": target, "subdirectory": target.parent, "case": target.parent.parent,
            "cases": root / "casos"}[linked]
    outside = tmp_path / "external"
    path.rename(outside)
    try:
        path.symlink_to(outside, target_is_directory=linked != "file")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    with pytest.raises(ValueError, match="sem links"):
        ab.load_cases(root)


def test_rejects_even_an_internal_source_symlink(tmp_path):
    root = build(tmp_path, [("a", "python", {"m.py": NEUTRAL_PY}, pos("injecao"))])
    original = root / "casos" / "a" / "m.py"
    target = original.with_name("real.py")
    original.rename(target)
    try:
        original.symlink_to(target.name)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    with pytest.raises(ValueError, match="sem links"):
        ab.load_cases(root)


@pytest.mark.skipif(os.name != "nt", reason="Windows junction")
def test_rejects_case_directory_junction(tmp_path):
    root = build(tmp_path / "dataset", [("a", "python", {"m.py": NEUTRAL_PY}, pos("injecao"))])
    case = root / "casos" / "a"
    outside = tmp_path / "external"
    case.rename(outside)
    result = subprocess.run(["cmd", "/c", "mklink", "/J", str(case), str(outside)],
                            capture_output=True, text=True)
    if result.returncode:
        pytest.skip("junction creation unavailable")
    with pytest.raises(ValueError, match="sem links"):
        ab.load_cases(root)


def test_explicit_dataset_root_may_have_a_trusted_linked_ancestor(tmp_path):
    actual = build(tmp_path / "actual" / "dataset", [("a", "python", {"m.py": NEUTRAL_PY}, pos("injecao"))])
    alias = tmp_path / "alias"
    try:
        alias.symlink_to(actual.parent, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    case, = ab.load_cases(alias / "dataset")
    assert case.files == {"m.py": NEUTRAL_PY}


def test_case_loader_preserves_relative_prefixes_and_windows_separators(tmp_path):
    target = tmp_path / "fixtures" / "a" / "sub" / "m.py"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"value = 1\r\n")
    assert ab._read_files(tmp_path, "a", [r"fixtures\a\sub\m.py"]) == {"sub/m.py": "value = 1\r\n"}


# Evaluate one case through the product code

def test_case_uses_product_selection_and_focus(tmp_path):
    root = build(tmp_path, [("a", "python", {"m.py": INJECTION_PY, "p.py": PICKLE_PY}, pos("injecao"))])
    [case] = ab.load_cases(root)
    r = ab.evaluate_case(case)
    choice = lenses.select(case.files)
    assert r["selecionadas"] == [l.id for l in choice.lenses] == ["injecao", "desserializacao"]
    assert r["acerto"] and r["coberto"] and r["extras"] == 1 and r["indice"] is False
    text = lenses.focus([lenses.lens(i) for i in r["selecionadas"]], index=choice.index)
    assert r["bytes_foco"] == len(text.encode("utf-8"))


def test_unmatched_case_falls_back_to_index(tmp_path):
    root = build(tmp_path, [("a", "python", {"m.py": NEUTRAL_PY}, pos("segredos_exposicao"))])
    r = ab.evaluate_case(ab.load_cases(root)[0])
    assert r["selecionadas"] == [] and r["indice"] is True
    assert not r["acerto"] and r["coberto"] and r["extras"] == 0
    assert r["bytes_foco"] == len(lenses.text_index().encode("utf-8"))


def test_unsupported_language_has_no_index(tmp_path):
    root = build(tmp_path, [("a", "python", {"notas.txt": "nada"}, pos("injecao"))])
    r = ab.evaluate_case(ab.load_cases(root)[0])
    assert r["indice"] is False and not r["coberto"] and r["bytes_foco"] == 0


# Hand-calculated examples

def test_case_records_hit_coverage_extras_and_decoys():
    correct = res(True, "injecao", ["injecao"])
    assert (correct["acerto"], correct["coberto"], correct["extras"]) == (True, True, 0)
    wrong = res(True, "injecao", ["caminho", "segredos"])
    assert (wrong["acerto"], wrong["coberto"], wrong["extras"]) == (False, False, 2)
    index = res(True, "injecao", [], index=True)
    assert (index["acerto"], index["coberto"]) == (False, True)
    decoy = res(False, None, ["caminho"], decoy="caminho")
    assert decoy["falso_alarme_qualquer"] and decoy["falso_alarme_isca"] and decoy["extras"] == 1
    other = res(False, None, ["segredos"], decoy="caminho")
    assert other["falso_alarme_qualquer"] and not other["falso_alarme_isca"]
    clean = res(False, None, [], decoy="caminho", index=True)
    assert not clean["falso_alarme_qualquer"] and not clean["falso_alarme_isca"]


def test_metrics_match_hand_calculation():
    results = [
        res(True, "injecao", ["injecao"], bytes_focus=100),                      # Exact match
        res(True, "caminho", ["caminho", "segredos"], bytes_focus=300),          # One hit and one extra
        res(True, "segredos", [], index=True, bytes_focus=50),                  # Index fallback counts as covered.
        res(True, "desserializacao", ["injecao"], bytes_focus=200),              # erro: 1 extra
        res(False, None, [], decoy="injecao", index=True, bytes_focus=40),       # True negative
        res(False, None, ["injecao"], decoy="injecao", bytes_focus=100),          # Decoy alarm.
        res(False, None, ["caminho", "segredos"], decoy="injecao", bytes_focus=160),  # False alarm outside the decoy
    ]
    m = ab.metrics(results)
    assert (m["casos"], m["positivos"], m["negativos"]) == (7, 4, 3)
    assert (m["acerto"], m["coberto"]) == (2, 3)
    assert m["extras_total"] == 2 and m["extras_por_caso"] == 0.5
    assert (m["falso_alarme_qualquer"], m["falso_alarme_isca"]) == (2, 1)
    assert m["lentes_selecionadas"] == 7
    assert m["precisao_lentes"] == round(2 / 7, 4)
    assert m["recall"] == 0.5
    p, r = 2 / 7, 0.5
    assert m["f1"] == round(2 * p * r / (p + r), 4)
    assert m["investigacao_certa"] == 2 and m["fracao_investigacao_certa"] == round(2 / 7, 4)
    assert m["bytes_foco_medio_positivos"] == 162.5
    assert m["bytes_foco_medio_negativos"] == 100.0


def test_metrics_handle_no_positives_or_no_selection():
    m = ab.metrics([res(False, None, [], decoy="injecao")])
    assert m["recall"] is None and m["precisao_lentes"] is None and m["f1"] is None
    assert m["bytes_foco_medio_positivos"] is None and m["extras_por_caso"] is None
    assert m["investigacao_certa"] == 1


def test_aggregate_by_family_language_and_difficulty():
    results = [res(True, "injecao", ["injecao"], family="injecao", language="go", hard=True),
                  res(False, None, ["injecao"], decoy="injecao", family="injecao", language="java"),
                  res(True, "caminho", [], family="travessia_caminho", language="go")]
    a = ab.aggregate(results)
    assert a["geral"]["casos"] == 3
    assert sorted(a["por_familia"]) == ["injecao", "travessia_caminho"]
    assert a["por_familia"]["injecao"]["falso_alarme_isca"] == 1
    assert a["por_linguagem"]["go"]["positivos"] == 2 and a["por_linguagem"]["go"]["acerto"] == 1
    assert sorted(a["por_dificil"]) == ["false", "true"]
    assert a["por_dificil"]["true"]["acerto"] == 1


# Output

def test_main_writes_deterministic_json_and_summary(tmp_path, capsys):
    root = build(tmp_path / "raiz", [
        ("p1", "python", {"m.py": INJECTION_PY}, pos("injecao")),
        ("p2", "python", {"p.py": PICKLE_PY}, pos("desserializacao_insegura", hard=True)),
        ("n1", "python", {"m.py": NEUTRAL_PY}, neg("injecao"))])
    first, second = tmp_path / "a.json", tmp_path / "b.json"
    assert ab.main([str(root), str(first)]) == 0
    summary = capsys.readouterr().out
    assert ab.main([str(root), str(second)]) == 0
    assert first.read_bytes() == second.read_bytes()
    data = json.loads(first.read_text(encoding="utf-8"))
    assert [c["id"] for c in data["casos"]] == ["n1", "p1", "p2"]
    assert data["agregados"]["geral"]["acerto"] == 2
    assert str(tmp_path) not in first.read_text(encoding="utf-8")
    assert "| geral |" in summary and "precisão" in summary


def test_exhaustion_reported_per_case_and_overall_without_changing_metrics(tmp_path, monkeypatch):
    root = build(tmp_path / "raiz", [
        ("p1", "python", {"m.py": INJECTION_PY}, pos("injecao")),
        ("n1", "python", {"m.py": NEUTRAL_PY}, neg("injecao"))])
    normal = ab.measure(root)
    assert [c["esgotado"] for c in normal["casos"]] == [False, False]
    assert normal["agregados"]["geral"]["esgotado"] == 0
    assert "esgotado (falha aberta): 0/2 casos" in ab.markdown_summary(normal)
    monkeypatch.setattr(lenses, "WORK_BUDGET", 1)
    exhausted = ab.measure(root)
    assert [c["esgotado"] for c in exhausted["casos"]] == [True, True]
    assert exhausted["agregados"]["geral"]["esgotado"] == 2
    assert exhausted["agregados"]["por_familia"]["injecao"]["esgotado"] == 2
    without_exhaustion = {k: v for k, v in exhausted["agregados"]["geral"].items() if k != "esgotado"}
    rebuilt = ab.metrics([{**c, "esgotado": False} for c in exhausted["casos"]])
    assert without_exhaustion == {k: v for k, v in rebuilt.items() if k != "esgotado"}
