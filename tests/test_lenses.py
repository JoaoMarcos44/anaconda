"""Check local signal selection and the focus budget by family."""
import copy
import json
from pathlib import Path
import re

import pytest

from anaconda_harness import lenses
from anaconda_harness.privacy import privacy_flags
from anaconda_harness.review import render_prompt, submission_prompt

from tests._lens_cases.selection import (
    CASES, CASES_C3, CASES_C3_VARIANTS, CONTROLS_C3, CONTROLS_C3_GENERAL, CONTROLS_NEUTRAL,
)


FAMILIES = ("injecao", "caminho", "desserializacao", "ssrf_xxe_redirect", "segredos")
SUFFIXES = {"python": "py", "java": "java", "typescript": "ts", "rust": "rs", "go": "go"}

POSITIVES = {
    ("injecao", "python"): 'cursor.execute(f"SELECT * FROM itens WHERE nome = {nome}")\n',
    ("injecao", "java"): 'stmt.executeQuery("SELECT * FROM itens WHERE nome = \'" + nome + "\'");\n',
    ("injecao", "typescript"): "db.query(`SELECT * FROM itens WHERE nome = '${nome}'`);\n",
    ("injecao", "rust"): 'let saida = Command::new("sh").arg("-c").arg(&linha).output()?;\n',
    ("injecao", "go"): 'rows, err := db.Query(fmt.Sprintf("SELECT * FROM itens WHERE nome = %q", nome))\n',
    ("caminho", "python"): 'with open(BASE + nome) as arquivo:\n    dados = arquivo.read()\n',
    ("caminho", "java"): 'File alvo = new File(base + nome);\n',
    ("caminho", "typescript"): 'const dados = fs.readFileSync(`${base}/${nome}`);\n',
    ("caminho", "rust"): 'let dados = fs::read_to_string(base.join(&nome))?;\n',
    ("caminho", "go"): 'dados, err := os.ReadFile(filepath.Join(base, nome))\n',
    ("desserializacao", "python"): 'objeto = pickle.loads(corpo)\n',
    ("desserializacao", "java"): 'ObjectInputStream entrada = new ObjectInputStream(fluxo);\n',
    ("desserializacao", "typescript"): 'Object.assign(usuario, req.body);\n',
    ("desserializacao", "rust"): 'let item: Item = bincode::deserialize(&bytes)?;\n',
    ("desserializacao", "go"): 'err := gob.NewDecoder(corpo).Decode(&item)\n',
    ("ssrf_xxe_redirect", "python"): 'resposta = requests.get(destino, timeout=5)\n',
    ("ssrf_xxe_redirect", "java"): 'DocumentBuilderFactory fabrica = DocumentBuilderFactory.newInstance();\n',
    ("ssrf_xxe_redirect", "typescript"): 'res.redirect(req.query.proximo);\n',
    ("ssrf_xxe_redirect", "rust"): 'let corpo = reqwest::get(&destino).await?;\n',
    ("ssrf_xxe_redirect", "go"): 'resp, err := http.Get(destino)\n',
    ("segredos", "python"): 'API_KEY = "valor-fixo-sintetico"\n',
    ("segredos", "java"): 'logger.info("entrada " + usuario + " senha " + password);\n',
    ("segredos", "typescript"): 'console.log("sessao", token);\n',
    ("segredos", "rust"): 'const DB_PASSWORD: &str = "valor-fixo-sintetico";\n',
    ("segredos", "go"): 'log.Printf("cliente %s secret %s", id, secret)\n',
}

NEGATIVES = {
    ("injecao", "python"): 'cursor.execute("SELECT * FROM itens WHERE nome = ?", (nome,))\n',
    ("injecao", "java"): 'PreparedStatement stmt = conn.prepareStatement("SELECT * FROM itens WHERE nome = ?");\n',
    ("injecao", "typescript"): 'db.query("SELECT * FROM itens WHERE nome = $1", [nome]);\n',
    ("injecao", "rust"): 'let linhas = sqlx::query("SELECT * FROM itens WHERE nome = $1").bind(&nome);\n',
    ("injecao", "go"): 'rows, err := db.Query("SELECT * FROM itens WHERE nome = $1", nome)\n',
    ("caminho", "python"): 'with open("padrao.txt") as arquivo:\n    dados = arquivo.read()\n',
    ("caminho", "java"): 'String dados = Files.readString(Path.of("padrao.properties"));\n',
    ("caminho", "typescript"): 'const dados = fs.readFileSync("./padrao.json");\n',
    ("caminho", "rust"): 'let dados = fs::read_to_string("padrao.toml")?;\n',
    ("caminho", "go"): 'dados, err := os.ReadFile("padrao.yaml")\n',
    ("desserializacao", "python"): 'objeto = json.loads(corpo)\nconfig = yaml.safe_load(texto)\n',
    ("desserializacao", "java"): 'Item item = mapper.readValue(texto, Item.class);\n',
    ("desserializacao", "typescript"): 'const { nome } = JSON.parse(texto);\n',
    ("desserializacao", "rust"): 'let item: Item = serde_json::from_str(&texto)?;\n',
    ("desserializacao", "go"): 'err := json.Unmarshal(dados, &config)\n',
    ("ssrf_xxe_redirect", "python"): 'resposta = requests.get("https://status.exemplo.invalid", timeout=5)\n',
    ("ssrf_xxe_redirect", "java"): 'String corpo = rest.getForObject("https://status.exemplo.invalid", String.class);\n',
    ("ssrf_xxe_redirect", "typescript"): 'res.redirect("/inicio");\nconst r = await fetch("/api/estado");\n',
    ("ssrf_xxe_redirect", "rust"): 'let corpo = reqwest::get("https://status.exemplo.invalid").await?;\n',
    ("ssrf_xxe_redirect", "go"): 'http.Redirect(w, r, "/inicio", http.StatusFound)\n',
    ("segredos", "python"): 'API_KEY = os.environ["APP_API_KEY"]\nlogger.info("usuario autenticado")\n',
    ("segredos", "java"): 'String password = System.getenv("APP_PASSWORD");\nlogger.info("pronto");\n',
    ("segredos", "typescript"): 'const token = process.env.APP_TOKEN;\nconsole.log("pronto");\n',
    ("segredos", "rust"): 'let password = std::env::var("APP_PASSWORD")?;\n',
    ("segredos", "go"): 'secret := os.Getenv("APP_SECRET")\nlog.Printf("pronto")\n',
}

NEUTRAL = {
    "python": "def soma(a, b):\n    return a + b\n",
    "java": "int soma(int a, int b) { return a + b; }\n",
    "typescript": "export function soma(a: number, b: number) { return a + b; }\n",
    "rust": "fn soma(a: i32, b: i32) -> i32 { a + b }\n",
    "go": "func soma(a int, b int) int { return a + b }\n",
}

FORBIDDEN = re.compile(
    r"https?://|\b(?:curl|wget|powershell|bash|subprocess|execute|executar|execute-o|rode|rodar|run|"
    r"envie|enviar|dispare|disparar|conecte|payload|exploit)\b", re.IGNORECASE)


def _path(language: str) -> str:
    return f"src/exemplo.{SUFFIXES[language]}"


@pytest.mark.parametrize("family,language", sorted(POSITIVES))
def test_positive_signal_selects_family(family, language):
    selection = lenses.select({_path(language): POSITIVES[family, language]})
    assert family in [lens.id for lens in selection.lenses]
    signals = selection.signals_by_lens[family]
    assert signals and all(s.path == _path(language) and s.line >= 1 for s in signals)
    assert any(s.role == "sink" for s in signals)


@pytest.mark.parametrize("family,language", sorted(NEGATIVES))
def test_negative_control_excludes_family(family, language):
    selection = lenses.select({_path(language): NEGATIVES[family, language]})
    assert family not in [lens.id for lens in selection.lenses]
    assert family not in selection.signals_by_lens


def test_complete_family_by_language_coverage():
    expected = {(f, l) for f in FAMILIES for l in SUFFIXES}
    assert set(POSITIVES) == expected == set(NEGATIVES)


@pytest.mark.parametrize("language", sorted(NEUTRAL))
def test_no_signal_no_lens(language):
    selection = lenses.select({_path(language): NEUTRAL[language]})
    assert selection.lenses == () and selection.signals_by_lens == {} and selection.omitted == ()


def test_unknown_suffix_omitted_without_signal():
    selection = lenses.select({"docs/notas.md": POSITIVES["injecao", "python"], "a.py": NEUTRAL["python"]})
    assert selection.lenses == () and selection.omitted == ("docs/notas.md",)
    assert lenses.select({}).lenses == ()


def test_one_based_signal_line():
    text = NEUTRAL["go"] + "\n" + POSITIVES["ssrf_xxe_redirect", "go"]
    signals = lenses.select({"svc/cliente.go": text}).signals_by_lens["ssrf_xxe_redirect"]
    assert [s.line for s in signals if s.role == "sink"] == [3]


def test_deterministic_selection_in_priority_order():
    texts = {f"pkg/m{i}.py": POSITIVES[f, "python"] for i, f in enumerate(FAMILIES)}
    reversed_value = dict(reversed(list(texts.items())))
    a, b = lenses.select(texts), lenses.select(reversed_value)
    assert a == b
    priorities = [lens.priority for lens in a.lenses]
    assert priorities == sorted(priorities) and {l.id for l in a.lenses} == set(FAMILIES)
    assert lenses.focus(a.lenses) == lenses.focus(b.lenses)


def test_selection_does_not_read_disk(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("selecionar não deve abrir arquivos")
    lenses.load()
    monkeypatch.setattr("builtins.open", forbidden)
    monkeypatch.setattr(Path, "read_text", forbidden)
    monkeypatch.setattr(Path, "read_bytes", forbidden)
    assert lenses.select({"a.py": POSITIVES["desserializacao", "python"]}).lenses


def test_invalid_input_rejected():
    with pytest.raises(ValueError):
        lenses.select({"a.py": b"bytes"})
    with pytest.raises(ValueError):
        lenses.select([("a.py", "x")])


def test_lens_by_id_or_cwe():
    assert lenses.lens("caminho").id == "caminho"
    assert lenses.lens("CWE-89").id == "injecao"
    assert lenses.lens("cwe-502").id == "desserializacao"
    assert lenses.lens(918).id == "ssrf_xxe_redirect"
    assert lenses.lens("798").id == "segredos"
    for unknown in ("CWE-0", "xss", 1, "", None):
        with pytest.raises(KeyError):
            lenses.lens(unknown)


def test_required_cwes_by_family():
    required = {
        "injecao": {77, 78, 89, 90, 91, 94, 95, 917, 943},
        "caminho": {22, 23, 36, 73, 59, 434},
        "desserializacao": {502, 915},
        "ssrf_xxe_redirect": {918, 611, 776, 601},
        "segredos": {798, 259, 321, 312, 532, 200},
    }
    for family, cwes in required.items():
        assert cwes <= set(lenses.lens(family).cwes)


def test_checklist_aligned_with_finding_roles():
    schema = json.loads(Path(lenses.__file__).with_name("schema.json").read_text(encoding="utf-8"))
    finding = schema["properties"]["findings"]["items"]
    roles_ref = set(finding["properties"]["references"]["items"]["properties"]["role"]["enum"])
    for lens in lenses.load():
        roles = [item.role for item in lens.checklist]
        assert roles == ["source", "sink", "guard", "impact", "preconditions"]
        assert {"source", "sink", "guard"} <= roles_ref
        assert {"impact", "preconditions"} <= set(finding["required"])
        assert lens.controls and lens.human_hypotheses


def _data():
    return json.loads(lenses.FILE.read_text(encoding="utf-8"))


@pytest.mark.parametrize("corrupt", [
    lambda d: d.update(extra=1),
    lambda d: d["lentes"][0].update(extra=1),
    lambda d: d["lentes"][0].pop("controles"),
    lambda d: d["lentes"][0].pop("resumo"),
    lambda d: d["lentes"][0].update(resumo="x" * 400),
    lambda d: d["lentes"][1].update(id=d["lentes"][0]["id"]),
    lambda d: d["lentes"][1].update(prioridade=d["lentes"][0]["prioridade"]),
    lambda d: d["lentes"][1]["cwes"].append(d["lentes"][0]["cwes"][0]),
    lambda d: d["lentes"][0]["cwes"].append("89"),
    lambda d: d["lentes"][0]["sinais"]["python"]["sinks"].append("(sem fechar"),
    lambda d: d["lentes"][0]["sinais"].pop("go"),
    lambda d: d["lentes"][0]["sinais"]["rust"].update(sinks=[]),
    lambda d: d["lentes"][0]["checklist"].reverse(),
    lambda d: d["lentes"][0]["hipoteses_humanas"].append("Rode o binário contra o servidor."),
    lambda d: d["lentes"][0]["controles"].append("Use curl para conferir."),
])
def test_strict_json_validation(corrupt):
    data = copy.deepcopy(_data())
    corrupt(data)
    with pytest.raises(ValueError):
        lenses.validate(data)


def test_versioned_json_is_valid():
    all_items = lenses.validate(_data())
    assert [l.id for l in all_items] == [l.id for l in lenses.load()]
    assert {l.id for l in all_items} == set(FAMILIES)


def _cwes_of_catalog(data) -> set[int]:
    found = set()
    def visit(node):
        if isinstance(node, dict):
            marker = str(node.get("taxonomia", node.get("fonte", node.get("tipo", node.get("kind", ""))))).upper()
            if marker == "CWE" and str(node.get("id", "")).isdigit():
                found.add(int(node["id"]))
            for value in node.values():
                visit(value)
        elif isinstance(node, list):
            for value in node:
                visit(value)
        elif isinstance(node, str) and (m := re.fullmatch(r"CWE-(\d+)", node)):
            found.add(int(m.group(1)))
    visit(data)
    return found


def test_cwes_exist_in_catalog_when_present():
    catalog = lenses.FILE.with_name("catalog-v1.json")
    if not catalog.exists():
        pytest.skip("catalog-v1.json ainda não gerado")
    known = _cwes_of_catalog(json.loads(catalog.read_text(encoding="utf-8")))
    if not known:
        pytest.skip("formato do catálogo sem ids CWE reconhecíveis")
    missing = {c for l in lenses.load() for c in l.cwes} - known
    assert not missing, f"CWEs fora do catálogo: {sorted(missing)}"


def test_focus_excludes_execution_network_and_regex():
    text = lenses.focus(lenses.load(), budget_bytes=1_000_000)
    assert not FORBIDDEN.search(text)
    assert "\\b" not in text and "(?" not in text
    assert "Hipótese para verificação humana" in text
    for lens in lenses.load():
        assert lens.title in text


def test_focus_passes_privacy_and_enters_prompt():
    text = lenses.focus(lenses.load(), budget_bytes=1_000_000)
    assert privacy_flags({"investigation.txt": text}) == []
    files = {"a.py": NEUTRAL["python"]}
    prompt = submission_prompt(files, case_focus={"lentes": text})
    assert prompt == render_prompt(files, case_focus={"lentes": text})
    assert json.dumps(text, ensure_ascii=False)[1:40] in prompt


def test_focus_respects_priority_budget_and_warns():
    all_items = lenses.load()
    complete = lenses.focus(all_items, budget_bytes=1_000_000)
    assert "omitidas" not in complete
    limit = len(lenses.focus(all_items[:2], budget_bytes=1_000_000).encode("utf-8")) + 120
    clipped = lenses.focus(reversed(all_items), budget_bytes=limit)
    assert len(clipped.encode("utf-8")) <= limit
    assert all_items[0].title in clipped and all_items[1].title in clipped
    assert all_items[-1].title not in clipped
    assert "Lentes omitidas pelo orçamento" in clipped and all_items[-1].id in clipped
    with pytest.raises(ValueError):
        lenses.focus(all_items, budget_bytes=10)


def test_default_empty_focus():
    assert lenses.focus([]) == ""
    assert len(lenses.focus(lenses.load()).encode("utf-8")) <= lenses.DEFAULT_FOCUS_BUDGET_BYTES


# Round 2 checks recall on generic synthetic snippets.


def _all_os_cases():
    return [(f, l, i, c) for (f, l), sequence in sorted(CASES.items()) for i, c in enumerate(sequence)]


def test_cases_cover_three_variants_per_family_and_language():
    assert set(CASES) == {(f, l) for f in FAMILIES for l in SUFFIXES}
    assert all(len(sequence) >= 3 for sequence in CASES.values())


@pytest.mark.parametrize("family,language,index,code", _all_os_cases())
def test_synthetic_case_selects_family(family, language, index, code):
    selection = lenses.select({_path(language): code})
    assert family in [l.id for l in selection.lenses], (family, language, index)
    assert selection.index is False


@pytest.mark.parametrize("language,index", [(l, i) for l, v in sorted(CONTROLS_NEUTRAL.items())
                                              for i in range(len(v))])
def test_neutral_control_selects_nothing(language, index):
    selection = lenses.select({_path(language): CONTROLS_NEUTRAL[language][index]})
    assert selection.lenses == (), [l.id for l in selection.lenses]
    assert selection.index is True


def test_recall_extra_and_focus_metrics():
    cases = _all_os_cases()
    hits, extras, sizes = 0, 0, []
    for family, language, _, code in cases:
        ids = {l.id for l in lenses.select({_path(language): code}).lenses}
        hits += family in ids
        extras += len(ids - {family})
        sizes.append(len(lenses.focus(lenses.select({_path(language): code}).lenses).encode("utf-8")))
    recall, extras_by_case = hits / len(cases), extras / len(cases)
    print(f"\nrecall={recall:.3f} extras/caso={extras_by_case:.3f} foco_medio={sum(sizes) / len(cases):.0f}B "
          f"casos={len(cases)}")
    assert recall >= 0.9
    assert extras_by_case <= 0.5
    assert sum(sizes) / len(cases) <= 2500


def _signals(text, path="m.py", family="desserializacao"):
    return lenses.select({path: text}).signals_by_lens[family]


def test_wrapper_records_calls_to_depth_two():
    text = ("def ajudante(x):\n    return pickle.loads(x)\n\n"
             "def meio(y):\n    return ajudante(y)\n\n"
             "def topo(z):\n    return meio(z)\n\n"
             "def raiz(w):\n    return topo(w)\n")
    signals = _signals(text)
    assert {(s.line, s.role) for s in signals if s.role in ("sink", "wrapper")} == {
        (2, "sink"), (5, "wrapper"), (8, "wrapper")}


def test_wrapper_across_files_of_same_language():
    texts = {"util.go": 'package u\nfunc Baixar(u string) {\n\thttp.Get(u)\n}\n',
              "main.go": 'package m\nfunc main() {\n\tBaixar(os.Args[1])\n}\n',
              "outro.py": 'Baixar(x)\n'}
    signals = lenses.select(texts).signals_by_lens["ssrf_xxe_redirect"]
    assert lenses.Signal("main.go", 3, "wrapper") in signals
    assert lenses.Signal("util.go", 3, "sink") in signals
    assert not any(s.path == "outro.py" for s in signals)


def test_wrappers_in_brace_languages():
    texts = {
        "a.ts": 'function ajuda(t: string) {\n  return eval(t);\n}\nexport const x = ajuda(entrada);\n',
        "A.java": 'class A {\n    Object ler(byte[] b) throws Exception {\n'
                  '        return new ObjectInputStream(new ByteArrayInputStream(b)).readObject();\n    }\n'
                  '    void usar(byte[] c) throws Exception { ler(c); }\n}\n',
        "a.rs": 'fn rodar(p: &str) {\n    Command::new(p).status().unwrap();\n}\nfn main() { rodar(&arg); }\n',
    }
    selection = lenses.select(texts)
    assert lenses.Signal("a.ts", 4, "wrapper") in selection.signals_by_lens["injecao"]
    assert lenses.Signal("a.rs", 4, "wrapper") in selection.signals_by_lens["injecao"]
    assert lenses.Signal("A.java", 5, "wrapper") in selection.signals_by_lens["desserializacao"]


def test_multiline_call_uses_first_line():
    text = 'x = 1\nsubprocess.Popen(\n    comando,\n    shell=True,\n)\n'
    signals = _signals(text, family="injecao")
    assert [s.line for s in signals if s.role == "sink"] == [2]


def test_multiline_limit():
    text = "subprocess.Popen(\n" + "    a,\n" * 40 + "    shell=True,\n)\n"
    selection = lenses.select({"m.py": text})
    assert "injecao" not in [l.id for l in selection.lenses]


def test_index_when_nothing_selected():
    selection = lenses.select({"a.py": NEUTRAL["python"]})
    assert selection.index is True and selection.lenses == ()
    assert lenses.focus(selection.lenses) == ""
    text = lenses.focus(selection.lenses, index=selection.index)
    assert text.startswith("Índice de lentes")
    assert len(text.encode("utf-8")) <= lenses.INDEX_BUDGET_BYTES <= 1200
    assert text == lenses.text_index()
    for lens in lenses.load():
        assert f"[{lens.id}]" in text
    assert not FORBIDDEN.search(text)
    assert privacy_flags({"investigation.txt": text}) == []


def test_no_index_for_selected_lens_or_no_analyzable_files():
    assert lenses.select({"a.py": POSITIVES["injecao", "python"]}).index is False
    assert lenses.select({}).index is False
    assert lenses.select({"docs/x.md": "texto"}).index is False
    lens = lenses.load()[0]
    assert lenses.focus([lens], index=True) == lenses.focus([lens])


# Round 3 covers data flow and deserialization.



def _all_c3():
    return [(f, l, i, c) for (f, l), sequence in sorted(CASES_C3.items()) for i, c in enumerate(sequence)]


def test_c3_three_variants_per_weakness():
    assert all(len(sequence) >= 3 for sequence in CASES_C3.values())
    for family in ("segredos", "desserializacao"):
        assert {l for f, l in CASES_C3 if f == family} == set(SUFFIXES)


@pytest.mark.parametrize("family,language,index,code", _all_c3())
def test_c3_case_selects_family(family, language, index, code):
    selection = lenses.select({_path(language): code})
    assert family in [l.id for l in selection.lenses], (family, language, index)


@pytest.mark.parametrize("family,language,index", [(f, l, i) for (f, l), v in sorted(CONTROLS_C3.items())
                                                      for i in range(len(v))])
def test_c3_control_excludes_family(family, language, index):
    selection = lenses.select({_path(language): CONTROLS_C3[family, language][index]})
    assert family not in [l.id for l in selection.lenses]


def test_c3_recall_and_extra_metrics():
    cases = _all_c3()
    hits, extras = 0, 0
    for family, language, _, code in cases:
        ids = {l.id for l in lenses.select({_path(language): code}).lenses}
        hits += family in ids
        extras += len(ids - {family})
    recall, extras_by_case = hits / len(cases), extras / len(cases)
    print(f"\nc3 recall={recall:.3f} extras/caso={extras_by_case:.3f} casos={len(cases)}")
    assert recall >= 0.95
    assert extras_by_case <= 0.5


def test_compound_requires_context_in_same_file():
    field = '#[derive(Debug)]\nstruct Credenciais {\n    senha: String,\n}\n'
    assert "segredos" not in [l.id for l in lenses.select({"a.rs": field}).lenses]
    with_usage = field + 'fn f(c: &Credenciais) { println!("{:?}", c); }\n'
    signals = lenses.select({"a.rs": with_usage}).signals_by_lens["segredos"]
    assert lenses.Signal("a.rs", 3, "sink") in signals


@pytest.mark.parametrize("family,language,code", CASES_C3_VARIANTS)
def test_c3_variants_select_family_without_extras(family, language, code):
    assert [l.id for l in lenses.select({_path(language): code}).lenses] == [family]


@pytest.mark.parametrize("language,code", CONTROLS_C3_GENERAL)
def test_c3_general_control_selects_nothing(language, code):
    assert lenses.select({_path(language): code}).lenses == ()


@pytest.mark.parametrize("corrupt", [
    lambda g: g.update(compostos=[{"sink": "x"}]),
    lambda g: g.update(compostos=[{"sink": "x", "exige": "(sem fechar"}]),
    lambda g: g.update(compostos={"sink": "x", "exige": "y"}),
    lambda g: g.update(outro=[]),
])
def test_compounds_validated(corrupt):
    data = copy.deepcopy(_data())
    corrupt(data["lentes"][0]["sinais"]["python"])
    with pytest.raises(ValueError):
        lenses.validate(data)
