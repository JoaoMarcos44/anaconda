"""Exercise lens controls using hand-written synthetic fixtures."""
import copy
import importlib.util
import json
import re
import time
from pathlib import Path

import pytest

from anaconda_harness import lenses
from anaconda_harness._lenses import prefilter

from tests._lens_cases.bindings import (
    ALIAS_RETAINED, ALIAS_SAFE, AMBIGUOUS_C2, CONTEXT_NOT_SHIFTS_PROGRAM, DEBUG_DERIVED,
    DECLARATION_IN_MULTIPLE_LINES, FIELDS_WITHOUT_VALUE, FIELDS_WITH_LITERAL, HELPERS_INSUFFICIENT,
    HELPERS_SAFE, IDIOMS_SAFE, IMPORTS_WITHOUT_USAGE, INJECTION_RETAINED, MAC_IN_OTHER_DATA, RECALL_C2,
    SHELL_WITH_COMMAND_DYNAMIC, SQL_COMPOUND_SAFE, SQL_COMPOUND_UNSAFE, SWAP_OF_VARIABLE,
)
from tests._lens_cases.call_shapes import CALL_SHAPES
from tests._lens_cases.cycle5 import _cycle5_cases
from tests._lens_cases.cycle5b import _cycle5b_cases
from tests._lens_cases.cycle6 import _cycle6_cases
from tests._lens_cases.families import AMBIGUOUS, NEGATIVES_WITH_CONTROL, RECALL
from tests._lens_cases.guard_placement import (
    CONTROL_WITHOUT_PROOF, GUARD_IN_LOOP, SKEPTIC_3F, SKEPTIC_3G, SKEPTIC_3G_SAFE,
)
from tests._lens_cases.guard_shapes import GUARD_SHAPES
from tests._lens_cases.immutable_guards import (
    OIS_TRY_WITH_FILTER, OIS_WITHOUT_PROOF, SKEPTIC_3D, SKEPTIC_3E, STARTSWITH_IGNORED, _GUARDS_3D,
    _with_list_immutable,
)
from tests._lens_cases.precision import (
    GO_TYPES_C7, POPEN_C7, PROBES_7B, UPPERCASE_CONSTANTS, UPPERCASE_WITH_DATA,
)
from tests._lens_cases.value_shapes import VALUE_SHAPES


SUFFIXES = {"python": "py", "java": "java", "typescript": "ts", "rust": "rs", "go": "go"}


def _ids(language: str, code: str) -> list[str]:
    return [l.id for l in lenses.select({f"src/caso.{SUFFIXES[language]}": code}).lenses]





def _cases(group):
    return [(f, l, i, c) for (f, l), sequence in sorted(group.items()) for i, c in enumerate(sequence)]


@pytest.mark.parametrize("family,language,index,code", _cases(NEGATIVES_WITH_CONTROL))
def test_recognized_control_suppresses_family_lens(family, language, index, code):
    assert _ids(language, code) == [], (family, language, index)


@pytest.mark.parametrize("family,language,index,code", _cases(AMBIGUOUS))
def test_partial_or_ambiguous_control_keeps_lens(family, language, index, code):
    assert family in _ids(language, code), (family, language, index)


@pytest.mark.parametrize("family,language,index,code", _cases(RECALL))
def test_recall_selects_family_without_index(family, language, index, code):
    assert _ids(language, code) == [family], (family, language, index)


def test_controls_cover_all_families_and_languages():
    assert {(f, l) for f, l in NEGATIVES_WITH_CONTROL} == {
        (f, l) for f in ("injecao", "caminho", "desserializacao", "ssrf_xxe_redirect", "segredos") for l in SUFFIXES}


def test_neutralized_sink_becomes_guard_without_selection():
    code = NEGATIVES_WITH_CONTROL["injecao", "go"][1]
    selection = lenses.select({"a.go": code})
    assert selection.lenses == () and selection.index is True


def test_control_applies_only_in_same_function():
    code = ('def checar(ordem):\n    if ordem not in COLUNAS:\n        raise ValueError()\n\n'
              'def listar(cur, ordem):\n    cur.execute(f"SELECT id FROM itens ORDER BY {ordem}")\n')
    assert "injecao" in _ids("python", code)


def test_one_uncontrolled_sink_keeps_lens_and_lists_both():
    code = ('func a(origem string) error {\n\treturn exec.Command("convert", "--", origem).Run()\n}\n\n'
              'func b(linha string) error {\n\treturn exec.Command("sh", "-c", linha).Run()\n}\n')
    selection = lenses.select({"a.go": code})
    assert [l.id for l in selection.lenses] == ["injecao"]
    roles = {(s.line, s.role) for s in selection.signals_by_lens["injecao"]}
    assert (2, "guard") in roles and (6, "sink") in roles


def test_secret_in_configuration_file():
    selection = lenses.select({"app.py": "def soma(a, b):\n    return a + b\n",
                                 "config/application.properties": "spring.datasource.password=SENTINELA_FALSA_SENHA\n"})
    assert [l.id for l in selection.lenses] == ["segredos"]
    assert lenses.Signal("config/application.properties", 1, "sink") in selection.signals_by_lens["segredos"]
    for text in ("spring.datasource.password=${DB_PASSWORD}\n", "token_ttl: 3600\n", "nome: app\n",
                  "senha_minima: 8\n", "api_key: \"\"\n"):
        assert lenses.select({"a.py": "x = 1\n", ".env.yaml": text}).lenses == (), text
    assert lenses.select({".env": "API_TOKEN=SENTINELA_FALSA_TOKEN\n"}).lenses[0].id == "segredos"


@pytest.mark.parametrize("family,language,index,code", _cases(SHELL_WITH_COMMAND_DYNAMIC))
def test_dynamic_shell_command_never_neutralized(family, language, index, code):
    assert family in _ids(language, code), (family, language, index)


@pytest.mark.parametrize("code", CONTEXT_NOT_SHIFTS_PROGRAM)
def test_context_argument_does_not_shift_program(code):
    assert "injecao" in _ids("go", code)


@pytest.mark.parametrize("family,language,index,code", _cases(DECLARATION_IN_MULTIPLE_LINES))
def test_multiline_declaration_binds_variable(family, language, index, code):
    assert _ids(language, code) == [], (family, language, index)


@pytest.mark.parametrize("code", DEBUG_DERIVED)
def test_derived_debug_remains_sink(code):
    assert "segredos" in _ids("rust", code)


@pytest.mark.parametrize("family,language,index,code", _cases(SWAP_OF_VARIABLE))
def test_control_on_another_variable_does_not_suppress(family, language, index, code):
    assert family in _ids(language, code), (family, language, index)


@pytest.mark.parametrize("family,language,index,code", _cases(IDIOMS_SAFE))
def test_safe_idiom_suppresses_lens(family, language, index, code):
    assert _ids(language, code) == [], (family, language, index)


@pytest.mark.parametrize("family,language,index,code", _cases(AMBIGUOUS_C2))
def test_partial_idiom_keeps_lens(family, language, index, code):
    assert family in _ids(language, code), (family, language, index)


@pytest.mark.parametrize("family,language,index,code", _cases(RECALL_C2))
def test_c2_recall_selects_family(family, language, index, code):
    assert _ids(language, code) == [family], (family, language, index)


def test_evidence_pair_always_linked_to_sink():
    for lens in _data()["lentes"]:
        for language, group in lens["sinais"].items():
            for n in group.get("neutralizadores", []):
                loose = n["sink"] == "." and "vincular" not in n
                assert not (loose and len(n.get("controle", [])) > 1), (lens["id"], language, n)


@pytest.mark.parametrize("corrupt", [
    lambda g: g.update(neutralizadores=[{"sink": "x", "vincular": "talvez"}]),
    lambda g: g.update(neutralizadores=[{"sink": "(?P<v>x)", "vincular": "todos", "controle": ["@v@"]}]),
    lambda g: g.update(neutralizadores=[{"sink": "x", "vincular": "todos", "limpa": "(sem"}]),
])
def test_binding_validated(corrupt):
    data = copy.deepcopy(_data())
    corrupt(data["lentes"][0]["sinais"]["python"])
    with pytest.raises(ValueError):
        lenses.validate(data)


@pytest.mark.parametrize("family,language,index,code", _cases(HELPERS_SAFE))
def test_helper_with_control_suppresses(family, language, index, code):
    assert _ids(language, code) == [], (family, language, index)


@pytest.mark.parametrize("family,language,index,code", _cases(HELPERS_INSUFFICIENT))
def test_helper_without_dominating_control_retained(family, language, index, code):
    assert family in _ids(language, code), (family, language, index)


def test_helper_in_another_file():
    hints = ('PERMITIDOS = frozenset({"a.pdf", "b.pdf"})\n\ndef seguro(rel):\n'
              '    if rel not in PERMITIDOS:\n        raise PermissionError(rel)\n    return rel\n')
    usage = 'from ajudas import seguro\n\ndef baixar(rel):\n    p = seguro(rel)\n    with open(p, "rb") as f:\n        return f.read()\n'
    assert lenses.select({"src/ajudas.py": hints, "src/uso.py": usage}).lenses == ()
    assert [l.id for l in lenses.select({"src/uso.py": usage}).lenses] == ["caminho"]


@pytest.mark.parametrize("language", sorted(IMPORTS_WITHOUT_USAGE))
def test_import_alone_is_not_sink(language):
    assert _ids(language, IMPORTS_WITHOUT_USAGE[language]) == []


def test_import_with_call_remains_sink():
    code = 'from pickle import loads\n\ndef ler(b):\n    return loads(b)\n'
    assert _ids("python", code) == ["desserializacao"]


@pytest.mark.parametrize("language", sorted(MAC_IN_OTHER_DATA))
def test_mac_on_other_data_retained(language):
    assert "desserializacao" in _ids(language, MAC_IN_OTHER_DATA[language])


@pytest.mark.parametrize("language", sorted(SQL_COMPOUND_SAFE))
def test_compound_sql_with_allowlist(language):
    assert _ids(language, SQL_COMPOUND_SAFE[language]) == []


@pytest.mark.parametrize("language", sorted(SQL_COMPOUND_UNSAFE))
def test_compound_sql_without_allowlist_retained(language):
    assert "injecao" in _ids(language, SQL_COMPOUND_UNSAFE[language])


@pytest.mark.parametrize("language", sorted(FIELDS_WITHOUT_VALUE))
def test_field_declaration_is_not_exposure(language):
    assert "segredos" not in _ids(language, FIELDS_WITHOUT_VALUE[language])


@pytest.mark.parametrize("language", sorted(FIELDS_WITH_LITERAL))
def test_field_with_literal_remains_secret(language):
    assert "segredos" in _ids(language, FIELDS_WITH_LITERAL[language])


def test_many_helpers_finish_quickly(monkeypatch):
    py = "PERMITIDOS = {'a'}\n\n" + "".join(
        f"def h{i}(x):\n    if x not in PERMITIDOS:\n        raise ValueError(x)\n    return x\n\n"
        f"def c{i}(x, y):\n    if not h{i}(y):\n        raise ValueError(y)\n    return requests.get(h{i}(x) + y)\n\n"
        for i in range(3000))
    choice, spent = _measured({"a.py": py}, monkeypatch)
    assert not choice.exhausted
    assert spent <= 700_000  # measured 465_152 deterministic units (12k lines, 6000 helpers)


def _measured(files, monkeypatch):
    """Selection plus the deterministic work units it spent (machine-independent, unlike wall-clock time)."""
    indices = []
    original = lenses._Index.__init__

    def store(self, *args, **kwargs):
        original(self, *args, **kwargs)
        indices.append(self)

    monkeypatch.setattr(lenses._Index, "__init__", store)
    choice = lenses.select(files)
    return choice, indices[-1].spent


@pytest.mark.parametrize("family,language,index,code", _cases(INJECTION_RETAINED))
def test_injection_recall_preserved(family, language, index, code):
    assert family in _ids(language, code), (family, language, index)


def test_unused_import_appears_as_guard():
    code = 'from pickle import loads\n\ndef ler(texto):\n    return yaml.load(texto)\n'
    selection = lenses.select({"a.py": code})
    roles = {(s.line, s.role) for s in selection.signals_by_lens["desserializacao"]}
    assert (1, "guard") in roles and (4, "sink") in roles


@pytest.mark.parametrize("language,index,code", [(l, i, c) for l, cs in sorted(ALIAS_RETAINED.items())
                                                      for i, c in enumerate(cs)])
def test_function_alias_retains_injection(language, index, code):
    assert "injecao" in _ids(language, code), (language, index)


@pytest.mark.parametrize("language", sorted(ALIAS_SAFE))
def test_alias_with_literal_command_excluded(language):
    assert "injecao" not in _ids(language, ALIAS_SAFE[language])


@pytest.mark.parametrize("name,language,lens,code", SKEPTIC_3D, ids=[c[0] for c in SKEPTIC_3D])
def test_skeptic_3d_keeps_lens(name, language, lens, code):
    assert lens in _ids(language, code), name


@pytest.mark.parametrize("name,language,lens,code", _GUARDS_3D, ids=[c[0] for c in _GUARDS_3D])
def test_skeptic_3d_immutable_list_keeps_lens(name, language, lens, code):
    assert lens in _ids(language, _with_list_immutable(code)), name

@pytest.mark.parametrize("name,lens,files", SKEPTIC_3E, ids=[c[0] for c in SKEPTIC_3E])
def test_skeptic_3e_keeps_lens(name, lens, files):
    assert lens in [l.id for l in lenses.select(files).lenses], name


@pytest.mark.parametrize("code", OIS_WITHOUT_PROOF)
def test_unproven_ois_filter_keeps_lens(code):
    assert "desserializacao" in _ids("java", code)


def test_ois_filter_in_try_with_resources_recognized():
    assert "desserializacao" not in _ids("java", OIS_TRY_WITH_FILTER)


@pytest.mark.parametrize("language", sorted(STARTSWITH_IGNORED))
def test_ignored_startswith_result_keeps_lens(language):
    assert "caminho" in _ids(language, STARTSWITH_IGNORED[language])


@pytest.mark.parametrize("name,lens,files", SKEPTIC_3F, ids=[c[0] for c in SKEPTIC_3F])
def test_skeptic_3f_keeps_lens(name, lens, files):
    assert lens in [l.id for l in lenses.select(files).lenses], name


@pytest.mark.parametrize("code", GUARD_IN_LOOP)
def test_loop_guard_keeps_lens(code):
    assert "desserializacao" in _ids("typescript", code)


@pytest.mark.parametrize("family,language,code", CONTROL_WITHOUT_PROOF)
def test_unproven_control_keeps_lens(family, language, code):
    assert family in _ids(language, code)


@pytest.mark.parametrize("name,lens,files", SKEPTIC_3G, ids=[c[0] for c in SKEPTIC_3G])
def test_skeptic_3g_keeps_lens(name, lens, files):
    assert lens in [l.id for l in lenses.select(files).lenses], name


@pytest.mark.parametrize("name,lens,files", SKEPTIC_3G_SAFE, ids=[c[0] for c in SKEPTIC_3G_SAFE])
def test_skeptic_3g_correct_form_neutralized(name, lens, files):
    assert lens not in [l.id for l in lenses.select(files).lenses], name


_CYCLE5 = {**_cycle5_cases(), **_cycle5b_cases(), **_cycle6_cases()}
SKEPTIC_5 = [(n, l, a) for n, (l, a, kept) in _CYCLE5.items() if kept]
SKEPTIC_5_SAFE = [(n, l, a) for n, (l, a, kept) in _CYCLE5.items() if not kept]


@pytest.mark.parametrize("name,lens,files", SKEPTIC_5, ids=[c[0] for c in SKEPTIC_5])
def test_cycle5_keeps_lens(name, lens, files):
    assert lens in [l.id for l in lenses.select(files).lenses], name


@pytest.mark.parametrize("name,lens,files", SKEPTIC_5_SAFE, ids=[c[0] for c in SKEPTIC_5_SAFE])
def test_cycle5_recognized_control(name, lens, files):
    assert lens not in [l.id for l in lenses.select(files).lenses], name


# Keep the selection conservative if the global scan budget is exhausted.

def _java_large(n: int) -> str:
    body = [f"class C{n} {{", '    static final Set<String> ALLOWED = Set.of("a", "b");']
    k = 0
    while len(body) < 1995:
        body += [f"    ResultSet m{k}(Statement st, String col, String raw) throws SQLException {{",
                  "        String x = raw.trim();",
                  "        if (!ALLOWED.contains(col)) throw new IllegalArgumentException(col);",
                  '        log.info("consulta " + x);',
                  '        return st.executeQuery("SELECT * FROM t ORDER BY " + col);',
                  "    }"]
        k += 1
    return "\n".join(body + ["}"]) + "\n"


def _rust_large(n: int) -> str:
    body = ['const ALLOWED: [&str; 2] = ["a", "b"];']
    k = 0
    while len(body) < 1995:
        body += [f"fn m{k}(conn: &Connection, col: &str) -> Result<()> {{", "    if !ALLOWED.contains(&col) {",
                  '        bail!("x");', "    }", '    conn.execute(&format!("SELECT * FROM t ORDER BY {}", col), [])?;',
                  "    Ok(())", "}"]
        k += 1
    return "\n".join(body) + "\n"


def _keys_open(n: int) -> str:
    return "".join(f"void m{k}(String a) {{\n  if (a.isEmpty()) {{\n    Runtime.getRuntime().exec(a);\n" for k in range(667))


_PROJECTS_LARGE = {
    "java": lambda: {f"src/C{i}.java": _java_large(i) for i in range(10)},
    "rust": lambda: {f"src/m{i}.rs": _rust_large(i) for i in range(10)},
    "chaves-abertas": lambda: {f"src/A{i}.java": _keys_open(i) for i in range(10)},
    "indentacao-funda": lambda: {"src/a.py": "".join("    " * k + f"if x{k}:\n" for k in range(3000))
                                 + " " * 12000 + "os.system(x)\n"},
}


# deterministic work units measured per project (bounds ~1.4x, all below WORK_BUDGET)
_WORK_LARGE = {"chaves-abertas": (570_270, 800_000), "indentacao-funda": (268_147, 400_000),
                     "java": (444_940, 650_000), "rust": (324_190, 480_000)}


@pytest.mark.parametrize("name", sorted(_PROJECTS_LARGE))
def test_large_project_keeps_lenses_within_budget(name, monkeypatch):
    choice, spent = _measured(_PROJECTS_LARGE[name](), monkeypatch)
    assert not choice.exhausted, name
    assert spent <= _WORK_LARGE[name][1] < lenses.WORK_BUDGET, (name, spent)
    assert "injecao" in [l.id for l in choice.lenses], name


def _work(files, monkeypatch) -> int:
    choice, spent = _measured(files, monkeypatch)
    assert not choice.exhausted
    return spent


def test_calibrated_budget_handles_20_files_of_2000_lines(monkeypatch):
    # Work units track regex calls (prefilter bytes, candidate lines x patterns), blanking, the constants and
    # definitions passes, brace walks and neutralization attempts. Calibrated on the (slow) reference machine
    # at ~65-95k units/s at scale (idle): WORK_BUDGET trips at ~10-15 s idle and stays below the 120 s
    # wall-clock cap even 4-5x slower under load. Expected capacity: >= 20 files x 2000 lines of
    # allowlist-guarded Java sinks; 60 such files exhaust it.
    by_file = _work({f"src/C{i}.java": _java_large(i) for i in range(2)}, monkeypatch) / 2
    assert 20 * by_file <= lenses.WORK_BUDGET < 60 * by_file
    assert lenses.TIME_BUDGET_SECONDS >= 4 * lenses.WORK_BUDGET / 100_000
    assert _work({f"src/C{i}.java": _java_large(i) for i in range(2)}, monkeypatch) == 2 * by_file


def test_exhausted_budget_fails_open_deterministically(monkeypatch):
    code = 'COLUNAS = frozenset({"nome"})\n\ndef soma(a, b):\n    return a + b\n'
    normal = lenses.select({"src/a.py": code})
    assert normal.lenses == () and not normal.exhausted
    monkeypatch.setattr(lenses, "WORK_BUDGET", 3)
    choices = [lenses.select({"src/a.py": code}) for _ in range(2)]
    assert choices[0] == choices[1]
    assert choices[0].exhausted
    assert [l.id for l in choices[0].lenses] == [l.id for l in lenses.load()]
    assert not lenses.select({}).exhausted


# Neutralizer schema

def _data():
    return json.loads(lenses.FILE.read_text(encoding="utf-8"))


def test_neutralizers_present_and_loaded():
    for item in lenses.load():
        assert any(n for _, n in item.neutralizers), item.id


@pytest.mark.parametrize("corrupt", [
    lambda g: g.update(neutralizadores=[{"controle": ["x"]}]),
    lambda g: g.update(neutralizadores=[{"sink": "(sem fechar"}]),
    lambda g: g.update(neutralizadores=[{"sink": "x", "controle": "y"}]),
    lambda g: g.update(neutralizadores=[{"sink": "x", "controle": ["(sem"]}]),
    lambda g: g.update(neutralizadores=[{"sink": "x", "escopo": "mundo"}]),
    lambda g: g.update(neutralizadores=[{"sink": "x", "extra": 1}]),
    lambda g: g.update(neutralizadores=[{"sink": "x", "controle": ["@v@"]}]),
    lambda g: g.update(neutralizadores={"sink": "x"}),
])
def test_neutralizers_validated(corrupt):
    data = copy.deepcopy(_data())
    corrupt(data["lentes"][0]["sinais"]["python"])
    with pytest.raises(ValueError):
        lenses.validate(data)


def test_config_accepts_only_sinks():
    data = copy.deepcopy(_data())
    data["lentes"][0]["sinais"]["config"] = {"fontes": [], "sinks": ["x"]}
    with pytest.raises(ValueError):
        lenses.validate(data)


# Check long input lines under a bounded runtime.

ADVERSARIAL = [
    "a" * 100_000,
    "\"" * 100_000,
    "(" * 50_000 + ")" * 50_000,
    "password=" + "x" * 100_000,
    "logger.info(" + "token, " * 14_000,
    "cur.execute(f\"SELECT " + "{a}" * 30_000 + "\")",
    "fetch(`https://" + "a." * 50_000 + "`)",
    "x" * 50_000 + "://" + "u" * 25_000 + ":" + "p" * 25_000,
    "  " * 50_000 + "= \"" + "k" * 1_000,
    "[" * 30_000 + "\"__proto__\"" + "]" * 30_000,
    "{" * 50_000 + "}" * 50_000,
    "Bearer " * 14_000,
    "requests.get(" + "a, " * 30_000 + ")",
    "open(f\"" + "{shlex.quote(x)}" * 6_000 + "\")",
    "alvo = os.path.realpath(" + "alvo." * 20_000 + ")",
    "subprocess.run(f\"" + "\\\"" * 30_000 + "\")",
    "fs.readFileSync(path.join(RAIZ, `" + "${a}" * 20_000 + "`))",
    "if not ok(" + "a, " * 30_000 + "):",
    "x = h(" * 20_000,
    "partes.append(f\"" + "{c}" * 20_000 + "\")",
    "    return " + "f(" * 20_000 + ")" * 20_000,
]


@pytest.mark.parametrize("language", sorted(SUFFIXES) + ["config"])
def test_long_adversarial_lines_finish_quickly(language, monkeypatch):
    path = "c.properties" if language == "config" else f"c.{SUFFIXES[language]}"
    text = "\n".join(ADVERSARIAL) + "\ndef f(x):\n    " + "\n    ".join(ADVERSARIAL) + "\n"
    lenses.load()
    start = time.perf_counter()
    choice, spent = _measured({path: text}, monkeypatch)
    assert not choice.exhausted
    assert spent <= 20_000  # measured 13.5k-14.2k units per language
    # Backstop only: regex backtracking inside one long line is invisible to the work counter (2-7 s measured).
    assert time.perf_counter() - start < 60.0


def test_regex_has_no_nested_unbounded_quantifiers():
    import re
    nested = re.compile(r"\((?:[^()\\]|\\.)*[+*]\)[+*]")
    text = lenses.FILE.read_text(encoding="utf-8")
    for regex in re.findall(r'"((?:[^"\\]|\\.)*)"', text):
        assert not nested.search(json.loads(f'"{regex}"')), regex


def test_many_sinks_in_one_file_finish_quickly(monkeypatch):
    py = "".join(f"r{i} = requests.get(url{i}, timeout=5)\nlogger.info('x', mask(token{i}))\n" for i in range(3000))
    go = "func f() {\n" + "".join(f"\trows, _ := db.Query(q{i}, x)\n\tq{i} := \"SELECT 1 WHERE a = ?\"\n"
                                   for i in range(3000)) + "}\n"
    choice, spent = _measured({"a.py": py, "b.go": go}, monkeypatch)
    assert not choice.exhausted
    assert spent <= 320_000  # measured 211_634 deterministic units (12k lines, 6000 sinks)


def test_cycle6_deterministic_binding_scan_in_pathological_file():
    """L2: unbalanced `((((` lines plus many constant-concatenated sinks: the whole-file binding scan and the
    literal-constant check are cached and charged to the work budget, so two runs agree and finish fast."""
    import time
    lines = ["import java.sql.*;", "class P {", '    private static final String col = "id";']
    lines += ["((((((((((((((((((((" for _ in range(300)]
    lines += ["    void q(Statement st) throws SQLException {"]
    lines += ["        int x%d = ((((((((((1;" % k for k in range(300)]  # L2: unbalanced statements in the sink's method
    lines += ['        st.executeQuery("SELECT * FROM t ORDER BY " + col);' for _ in range(200)]
    lines += ["    }", "}"]
    files = {"src/P%d.java" % k: "\n".join(lines).replace("class P {", "class P%d {" % k) + "\n" for k in range(3)}
    start = time.monotonic()
    first, second = lenses.select(files), lenses.select(files)
    assert time.monotonic() - start < 60
    assert first.exhausted == second.exhausted
    assert [l.id for l in first.lenses] == [l.id for l in second.lenses]


def test_cycle6_constants_scale_within_budget():
    """30 files x ~800 lines, 5 distinct literal constants per file used in 50 sinks plus ordinary code: the new
    whole-file scans are charged like the existing ones (1/8 unit per line), so the budget is not exhausted and
    every constant sink is credited."""
    files = {}
    for f in range(30):
        ls = ["import java.sql.*;", "import java.util.*;", "", "class R%d {" % f]
        ls += ['    private static final String col%d = "v%d";' % (c, c) for c in range(5)]
        ls += ["    private final List<String> itens = new ArrayList<>();", ""]
        m = 0
        while len(ls) < 790:
            ls += ["    public int metodo%d(Statement st, int n) throws SQLException {" % m, "        int soma = 0;",
                   "        for (int i = 0; i < n; i++) {", "            soma += i * 2;",
                   "            if (soma > 100) { soma -= 7; }", "        }", '        String rotulo = "r" + soma;',
                   "        itens.add(rotulo);"]
            if m < 50:
                ls += ['        st.executeQuery("SELECT * FROM t ORDER BY " + col%d);' % (m % 5)]
            ls += ["        return soma;", "    }", ""]
            m += 1
        files["src/R%d.java" % f] = "\n".join(ls + ["}"]) + "\n"
    selection = lenses.select(files)
    assert not selection.exhausted
    assert [l.id for l in selection.lenses] == []


# --- C7-1: whole-file prefilter per (file, lens) before the per-line scan ---

def _java_without_sink(f: int, n: int = 2000) -> str:
    ls = ["package app.core;", "", "import java.util.*;", "", "public class Calc%d {" % f,
          "    private final List<Integer> itens = new ArrayList<>();", ""]
    m = 0
    while len(ls) < n - 2:
        ls += ["    public int metodo%d(int n, String rotulo) {" % m, "        int soma = 0;",
               "        for (int i = 0; i < n; i++) {", "            soma += i * 2;",
               "            if (soma > 100) { soma -= 7; }", "        }",
               "        StringBuilder sb = new StringBuilder(rotulo);", "        sb.append(soma).append(':');",
               "        itens.add(soma);", "        return sb.length() + soma;", "    }", ""]
        m += 1
    return "\n".join(ls + ["}"]) + "\n"


def _padding(language: str, f: int, n: int = 2000) -> str:
    """Sink-free filler of about `n` lines in each language."""
    if language == "java":
        return _java_without_sink(f, n)
    bodies = {
        "python": (["def soma%d(n, rotulo):", "    total = 0", "    for i in range(n):", "        total += i * 2",
                    "        if total > 100:", "            total -= 7", "    itens.append(total)",
                    "    return len(rotulo) + total", ""], ["itens = []", ""], []),
        "typescript": (["export function soma%d(n: number, rotulo: string): number {", "  let total = 0;",
                        "  for (let i = 0; i < n; i++) {", "    total += i * 2;", "    if (total > 100) { total -= 7; }",
                        "  }", "  itens.push(total);", "  return rotulo.length + total;", "}", ""],
                       ["const itens: number[] = [];", ""], []),
        "go": (["func Soma%d(n int, rotulo string) int {", "\ttotal := 0", "\tfor i := 0; i < n; i++ {",
                "\t\ttotal += i * 2", "\t\tif total > 100 {", "\t\t\ttotal -= 7", "\t\t}", "\t}",
                "\titens = append(itens, total)", "\treturn len(rotulo) + total", "}", ""],
               ["package calc", "", "var itens []int", ""], []),
        "rust": (["pub fn soma%d(n: usize, rotulo: &str, itens: &mut Vec<usize>) -> usize {", "    let mut total = 0;",
                  "    for i in 0..n {", "        total += i * 2;", "        if total > 100 {", "            total -= 7;",
                  "        }", "    }", "    itens.push(total);", "    rotulo.len() + total", "}", ""], [], []),
    }
    body, ls, _ = bodies[language]
    ls, m = list(ls), 0
    while len(ls) < n:
        ls += [body[0] % m] + body[1:]
        m += 1
    return "\n".join(ls) + "\n"


_REPO_SQL = ('import java.sql.*;\nclass Repo {\n    ResultSet q(Statement st, String id) throws SQLException {\n'
             '        return st.executeQuery("SELECT * FROM t WHERE id=" + id);\n    }\n}\n')
_SINK_BY_LENS = {
    "injecao": ("src/app/Repo.java", _REPO_SQL),
    "caminho": ("app/baixar.py", 'import os\nfrom flask import request\n\n\ndef baixar():\n    nome = request.args["f"]\n'
                '    with open(os.path.join("/srv/dados", nome)) as f:\n        return f.read()\n'),
    "desserializacao": ("web/carga.ts", RECALL[("desserializacao", "typescript")][0]),
    "ssrf_xxe_redirect": ("svc/proxy.go", 'package svc\n\nimport "net/http"\n\n'
                          'func Proxy(w http.ResponseWriter, r *http.Request) {\n'
                          '\tresp, _ := http.Get(r.URL.Query().Get("url"))\n\tdefer resp.Body.Close()\n}\n'),
    "segredos": ("cfg/src/chave.rs", RECALL[("segredos", "rust")][0]),
}


@pytest.mark.parametrize("lens", sorted(_SINK_BY_LENS))
def test_cycle7_scale_sink_selects_only_its_lens(lens):
    path, code = _SINK_BY_LENS[lens]
    assert [l.id for l in lenses.select({path: code}).lenses] == [lens]


def test_cycle7_200_java_files_without_sink_fit_budget():
    """200 sink-free Java files x 2000 lines: every (file, lens) is skipped by the whole-file prefilter, so the
    budget is not exhausted (it was at b9fa7ef: fail-open with all five lenses) and no lens is selected."""
    files = {"src/app/Calc%d.java" % f: _java_without_sink(f) for f in range(200)}
    selection = lenses.select(files)
    assert not selection.exhausted
    assert [l.id for l in selection.lenses] == []
    files["src/app/Repo.java"] = _REPO_SQL  # one real SQL concatenation sink: injection only
    selection = lenses.select(files)
    assert not selection.exhausted
    assert [l.id for l in selection.lenses] == ["injecao"]


def test_cycle7_large_mixed_repo_selects_exact_sink_lenses():
    """Python/TS/Go/Rust/Java filler (200 files x 2000 lines) plus one sink per lens, each in a different file."""
    suffixes = {"python": "py", "typescript": "ts", "go": "go", "rust": "rs", "java": "java"}
    files = {f"src/{lang}/m{f}.{suf}": _padding(lang, f) for lang, suf in suffixes.items() for f in range(40)}
    files.update(_SINK_BY_LENS.values())
    selection = lenses.select(files)
    assert not selection.exhausted
    assert sorted(l.id for l in selection.lenses) == sorted(_SINK_BY_LENS)
    for lens, (path, _) in _SINK_BY_LENS.items():
        assert {s.path for s in selection.signals_by_lens[lens] if s.role == "sink"} == {path}, lens


def test_cycle7_prefilter_preserves_selection(monkeypatch):
    """The prefilter is a strict over-approximation: forcing it to 'may match' gives the same lenses and the same
    signals on a representative probe set (controls, ambiguous, recall, cycle-5/6 probes, the mixed repo sinks)."""
    entries = [{f"src/caso.{SUFFIXES[l]}": c} for group in (NEGATIVES_WITH_CONTROL, AMBIGUOUS, RECALL)
                for (_, l), sequence in sorted(group.items()) for c in sequence]
    entries += [files for _, (_, files, _) in sorted(_CYCLE5.items())]
    entries += [dict(_SINK_BY_LENS.values())]
    entries += [a for _, a in UPPERCASE_WITH_DATA.values()] + list(UPPERCASE_CONSTANTS.values())
    entries += [{"app/r.py": c} for c, _ in POPEN_C7.values()] + [{"q/q.go": c} for c, _ in GO_TYPES_C7.values()]
    entries += [a for _, a, _ in globals().get("SONDAS_7B", {}).values()]
    # Load a fresh copy to keep this comparison independent of test collection order.
    spec = importlib.util.spec_from_file_location("_lenses_recall_7b_sondas",
                                                  Path(__file__).with_name("test_lenses_recall_7b.py"))
    recall_7b = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(recall_7b)
    entries += recall_7b.probes_7b()  # cycle 7b recall probes (code-defined sinks too)

    def summary(files):
        s = lenses.select(files)
        return ([l.id for l in s.lenses], {k: sorted(map(repr, v)) for k, v in s.signals_by_lens.items()},
                s.exhausted)
    with_prefilter = [summary(a) for a in entries]
    monkeypatch.setattr(prefilter, "_can_match", lambda *a, **k: True)
    assert [summary(a) for a in entries] == with_prefilter


def test_cycle7_prefilter_covers_every_lens_pattern():
    """Every sink/source/composite pattern of every lens yields a requirement, and a pattern match on a probe line
    always passes the prefilter (sampled on all probe lines)."""
    lines = {ln for group in (NEGATIVES_WITH_CONTROL, AMBIGUOUS, RECALL) for sequence in group.values() for c in sequence
              for ln in c.splitlines()}
    for lens_ in lenses.load():
        for lang, patterns in lens_.sinks:
            all_items = tuple(patterns) + dict(lens_.sources).get(lang, ()) + tuple(
                p for p, _ in dict(lens_.compounds).get(lang, ()))
            assert lenses._prefilter(all_items) is not None, (lens_.id, lang)
            for p in all_items:
                for ln in lines:
                    if p.search(ln.lstrip()):
                        assert lenses._can_match((p,), ln), (lens_.id, lang, p.pattern[:60], ln)


@pytest.mark.parametrize("name", sorted(UPPERCASE_WITH_DATA))
def test_cycle7_uppercase_with_data_keeps_lens(name):
    lens, files = UPPERCASE_WITH_DATA[name]
    assert lens in [l.id for l in lenses.select(files).lenses], name


@pytest.mark.parametrize("name", sorted(UPPERCASE_CONSTANTS))
def test_cycle7_uppercase_constant_literal_credited(name):
    assert [l.id for l in lenses.select(UPPERCASE_CONSTANTS[name]).lenses] == [], name


@pytest.mark.parametrize("name", sorted(POPEN_C7))
def test_cycle7_multiline_interpreter_popen(name):
    code, kept = POPEN_C7[name]
    assert (_ids("python", code) == ["injecao"]) == kept, name


@pytest.mark.parametrize("name", sorted(GO_TYPES_C7))
def test_cycle7_multiline_go_type_parameters(name):
    code, kept = GO_TYPES_C7[name]
    assert (_ids("go", code) == ["injecao"]) == kept, name


@pytest.mark.parametrize("name", sorted(PROBES_7B))
def test_cycle7b_precision_classes(name):
    lens, files, kept = PROBES_7B[name]
    assert (lens in [l.id for l in lenses.select(files).lenses]) == kept, name


PROBES_C8 = CALL_SHAPES | GUARD_SHAPES | VALUE_SHAPES


@pytest.mark.parametrize("name", sorted(PROBES_C8))
def test_cycle8_probes(name):
    lens, files, kept = PROBES_C8[name]
    assert (lens in [l.id for l in lenses.select(files).lenses]) == kept, name


def _java_identifiers(f: int, n: int = 2000) -> str:
    """Identifier-heavy Java without any sink call syntax: sink words as names (`executeQueryCount`,
    `readObject`, `getRuntime`, a variable named `ProcessBuilder`)."""
    ls = ["package app.core;", "", "public class Ident%d {" % f]
    m = 0
    while len(ls) < n - 2:
        ls += ["    int executeQueryCount%d(int readObject, int getRuntime) {" % m,
               "        int ProcessBuilder = readObject + getRuntime;",
               "        int exec = ProcessBuilder * 2; int openStream = exec;",
               "        return ProcessBuilder + openStream;", "    }", ""]
        m += 1
    return "\n".join(ls + ["}"]) + "\n"


def test_cycle8_b1_counter_decides_identifiers(monkeypatch):
    """B-1: 200 identifier-heavy files x 2000 lines. With the wall clock frozen only the deterministic counter can
    end the scan; two runs give the same selection, and it is a real one (no sink: no lens, not exhausted)."""
    files = {"src/app/Ident%d.java" % f: _java_identifiers(f) for f in range(200)}
    monkeypatch.setattr(lenses.time, "monotonic", lambda: 0.0)
    results = []
    for _ in range(2):
        s = lenses.select(files)
        results.append(([l.id for l in s.lenses], s.exhausted,
                           {k: sorted(map(repr, v)) for k, v in s.signals_by_lens.items()}))
    assert results[0] == results[1]
    assert results[0][:2] == ([], False)


def test_cycle8_b1_trie_matches_alternation():
    """B-1: the prefix-factored presence regex finds a literal exactly when the flat alternation does."""
    words = ["exec", "executequery", "execute", "readobject", "getruntime", "processbuilder", "a.b(", "x|y"]
    trie = re.compile(lenses._trie(words))
    flat = re.compile("|".join(map(re.escape, words)))
    for text in ["", "exe", "execu", "readobjec", "int readobject", "a.b", "a.b(", "x|", "x|y", "zz getruntime"]:
        assert (trie.search(text) is None) == (flat.search(text) is None), text
