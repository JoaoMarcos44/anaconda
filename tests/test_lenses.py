"""Check local signal selection and the focus budget by family."""
import copy
import json
from pathlib import Path
import re

import pytest

from anaconda_harness import lenses
from anaconda_harness.privacy import privacy_flags
from anaconda_harness.review import render_prompt, submission_prompt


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

CASES = {
    ("injecao", "python"): [
        'import os\n\ndef limpar(pasta):\n    os.system("rm -rf " + pasta)\n',
        'import sqlite3\n\ndef _rodar(conexao, texto):\n    return conexao.execute(texto).fetchall()\n\n'
        'def buscar(conexao, nome):\n    consulta = "SELECT id FROM contas WHERE nome = \'%s\'" % nome\n'
        '    return _rodar(conexao, consulta)\n',
        'import subprocess\n\ndef converter(origem, destino):\n    subprocess.run(\n'
        '        f"convert {origem} {destino}",\n        shell=True,\n        check=True,\n    )\n',
        'def calcular(expressao):\n    return eval(expressao, {"__builtins__": {}})\n',
    ],
    ("injecao", "java"): [
        'Process p = Runtime.getRuntime().exec(new String[]{"sh", "-c", comando});\n',
        'class Repo {\n    ResultSet consultar(String sql) throws SQLException {\n'
        '        Statement st = conexao.createStatement();\n        return st.executeQuery(sql);\n    }\n'
        '    ResultSet porNome(String nome) throws SQLException {\n'
        '        return consultar("SELECT * FROM contas WHERE nome = \'" + nome + "\'");\n    }\n}\n',
        'ScriptEngine motor = new ScriptEngineManager().getEngineByName("js");\nObject r = motor.eval(\n'
        '    "var x = " + expressao + ";"\n);\n',
    ],
    ("injecao", "typescript"): [
        'import { execSync } from "child_process";\nexport function versao(pacote: string) {\n'
        '  return execSync("npm view " + pacote + " version").toString();\n}\n',
        'import * as vm from "vm";\nfunction avaliar(texto: string) {\n  return vm.runInNewContext(texto, {});\n}\n'
        'export function calcular(formula: string) { return avaliar(formula); }\n',
        'const linhas = await pool.query(\n  `SELECT * FROM pedidos WHERE cliente = \'${cliente}\'`\n);\n',
    ],
    ("injecao", "rust"): [
        'use std::process::Command;\nfn rodar(programa: &str, args: &[String]) {\n'
        '    Command::new(programa).args(args).status().unwrap();\n}\n',
        'fn montar(tabela: &str, filtro: &str) -> String {\n'
        '    format!("SELECT * FROM {} WHERE dono = \'{}\'", tabela, filtro)\n}\n'
        'fn rodar(conn: &Conexao, dono: &str) { conn.executar(&montar("itens", dono)); }\n',
        'let saida = Command::new("sh")\n    .arg("-c")\n    .arg(format!("tar czf {} {}", destino, origem))\n'
        '    .output()?;\n',
    ],
    ("injecao", "go"): [
        'out, err := exec.Command("git", "log", ramo).Output()\n',
        'func consulta(db *sql.DB, q string) (*sql.Rows, error) {\n\treturn db.Query(q)\n}\n'
        'func porNome(db *sql.DB, nome string) (*sql.Rows, error) {\n'
        '\treturn consulta(db, "SELECT id FROM contas WHERE nome = \'"+nome+"\'")\n}\n',
        'rows, err := db.QueryContext(\n\tctx,\n\tfmt.Sprintf("SELECT * FROM itens ORDER BY %s", coluna),\n)\n',
    ],
    ("caminho", "python"): [
        'from pathlib import Path\nBASE = Path("/srv/dados")\ndef ler(nome):\n    return (BASE / nome).read_text()\n',
        'import os\ndef _caminho_de(pasta, nome):\n    return os.path.join(pasta, nome)\n'
        'def baixar(nome):\n    with open(_caminho_de(PASTA, nome), "rb") as f:\n        return f.read()\n',
        'import tarfile\ndef importar(arquivo, destino):\n    with tarfile.open(arquivo) as pacote:\n'
        '        pacote.extractall(\n            path=destino,\n        )\n',
    ],
    ("caminho", "java"): [
        'byte[] dados = Files.readAllBytes(raiz.resolve(nome));\n',
        'InputStream abrir(String nome) throws IOException {\n'
        '    return new FileInputStream(diretorio + File.separator + nome);\n}\n'
        'void servir(HttpServletRequest req, OutputStream out) throws IOException {\n'
        '    abrir(req.getParameter("arquivo")).transferTo(out);\n}\n',
        'while ((entrada = zip.getNextEntry()) != null) {\n    Path alvo = Paths.get(\n        destino,\n'
        '        entrada.getName());\n    Files.copy(zip, alvo);\n}\n',
    ],
    ("caminho", "typescript"): [
        'import { createReadStream } from "fs";\nexport function enviar(nome: string, res: ServerResponse) {\n'
        '  createReadStream(join(PASTA, nome)).pipe(res);\n}\n',
        'import { promises as fsp } from "fs";\nasync function conteudo(p: string) { return fsp.readFile(p, "utf8"); }\n'
        'export async function modelo(nome: string) { return conteudo(path.resolve(BASE, nome)); }\n',
        'fs.writeFileSync(\n  path.join(destino, upload.nome),\n  upload.dados,\n);\n',
    ],
    ("caminho", "rust"): [
        'let mut f = File::open(&caminho)?;\n',
        'fn abrir(base: &Path, nome: &str) -> io::Result<String> {\n    fs::read_to_string(base.join(nome))\n}\n'
        'fn tratar(req: &Pedido) -> io::Result<String> { abrir(Path::new("/srv"), &req.nome) }\n',
        'let destino = OpenOptions::new()\n    .write(true)\n    .create(true)\n    .open(raiz.join(&entrada.nome))?;\n',
    ],
    ("caminho", "go"): [
        'http.ServeFile(w, r, filepath.Join(raiz, r.URL.Path))\n',
        'func carregar(nome string) ([]byte, error) {\n\treturn os.ReadFile(nome)\n}\n'
        'func handler(w http.ResponseWriter, r *http.Request) {\n'
        '\tdados, _ := carregar(path.Join(base, r.URL.Query().Get("f")))\n\tw.Write(dados)\n}\n',
        'for _, f := range leitor.File {\n\talvo := filepath.Join(\n\t\tdestino,\n\t\tf.Name,\n\t)\n'
        '\tsaida, _ := os.Create(alvo)\n}\n',
    ],
    ("desserializacao", "python"): [
        'import marshal\ncodigo = marshal.loads(blob)\n',
        'import pickle\ndef restaurar(dados):\n    return pickle.loads(dados)\n'
        'def sessao(cookie):\n    return restaurar(base64.b64decode(cookie))\n',
        'def atualizar(usuario, campos):\n    for chave, valor in campos.items():\n        setattr(\n'
        '            usuario, chave, valor\n        )\n',
    ],
    ("desserializacao", "java"): [
        'Object o = new ObjectInputStream(socket.getInputStream()).readObject();\n',
        'Object decodificar(byte[] b) throws Exception {\n'
        '    try (XMLDecoder d = new XMLDecoder(new ByteArrayInputStream(b))) { return d.readObject(); }\n}\n',
        'for (Map.Entry<String, String> e : campos.entrySet()) {\n    Field f = Usuario.class.getDeclaredField(\n'
        '        e.getKey());\n    f.setAccessible(true);\n    f.set(usuario, e.getValue());\n}\n',
    ],
    ("desserializacao", "typescript"): [
        'function mesclar(alvo: any, fonte: any) {\n  for (const k in fonte) {\n'
        '    if (typeof fonte[k] === "object") mesclar(alvo[k] ??= {}, fonte[k]);\n    else alvo[k] = fonte[k];\n  }\n}\n',
        'import v8 from "v8";\nfunction ler(b: Buffer) { return v8.deserialize(b); }\n',
        'Object.assign(\n  conta,\n  JSON.parse(corpo),\n);\n',
    ],
    ("desserializacao", "rust"): [
        'let cab: Cabecalho = unsafe { std::mem::transmute(bytes) };\n',
        'fn ler_cabecalho(buf: &[u8]) -> &Cabecalho {\n    unsafe { &*(buf.as_ptr() as *const Cabecalho) }\n}\n',
        'let msg = unsafe {\n    std::ptr::read(\n        dados.as_ptr() as *const Mensagem,\n    )\n};\n',
    ],
    ("desserializacao", "go"): [
        'dec := gob.NewDecoder(conn)\nvar m Mensagem\ndec.Decode(&m)\n',
        'func aplicar(alvo any, campos map[string]string) {\n\tv := reflect.ValueOf(alvo).Elem()\n'
        '\tfor k, val := range campos {\n\t\tv.FieldByName(k).SetString(val)\n\t}\n}\n',
        'err := gob.NewDecoder(\n\tbytes.NewReader(corpo),\n).Decode(&estado)\n',
    ],
    ("ssrf_xxe_redirect", "python"): [
        'with urllib.request.urlopen(url, timeout=3) as r:\n    corpo = r.read()\n',
        'import http.client\ndef _obter(host, caminho):\n    conexao = http.client.HTTPSConnection(host)\n'
        '    conexao.request("GET", caminho)\n    return conexao.getresponse().read()\n',
        'self.send_response(302)\nself.send_header(\n    "Location", destino\n)\n',
        'import xml.etree.ElementTree as ET\narvore = ET.fromstring(corpo)\n',
    ],
    ("ssrf_xxe_redirect", "java"): [
        'HttpURLConnection c = (HttpURLConnection) new URL(endereco).openConnection();\n',
        'HttpResponse<String> buscar(String alvo) throws Exception {\n'
        '    HttpRequest req = HttpRequest.newBuilder(URI.create(alvo)).build();\n'
        '    return cliente.send(req, BodyHandlers.ofString());\n}\n',
        'resp.setHeader(\n    "Location", req.getParameter("volta"));\nresp.setStatus(302);\n',
        'SAXParser p = SAXParserFactory.newInstance().newSAXParser();\n',
    ],
    ("ssrf_xxe_redirect", "typescript"): [
        'https.get(destino, (r) => r.pipe(res));\n',
        'async function puxar(u: string) { return (await fetch(u)).text(); }\n'
        'export async function previa(req: Request) { return puxar(req.query.url as string); }\n',
        'res.writeHead(302, {\n  Location: proximo,\n});\nres.end();\n',
    ],
    ("ssrf_xxe_redirect", "rust"): [
        'let mut s = TcpStream::connect(format!("{}:{}", host, porta))?;\n',
        'fn redirecionar(destino: &str) -> String {\n'
        '    format!("HTTP/1.1 302 Found\\r\\nLocation: {}\\r\\n\\r\\n", destino)\n}\n',
        'let corpo = ureq::get(\n    &alvo,\n).call()?;\n',
    ],
    ("ssrf_xxe_redirect", "go"): [
        'req, _ := http.NewRequest("GET", alvo, nil)\nresp, err := cliente.Do(req)\n',
        'func baixar(u string) ([]byte, error) {\n\tr, err := http.Get(u)\n\tif err != nil {\n\t\treturn nil, err\n\t}\n'
        '\treturn io.ReadAll(r.Body)\n}\n',
        'w.Header().Set(\n\t"Location", r.FormValue("next"),\n)\nw.WriteHeader(http.StatusFound)\n',
        'proxy := httputil.NewSingleHostReverseProxy(alvo)\n',
    ],
    ("segredos", "python"): [
        'SECRET_KEY = "s3gr3d0-fixo-sintetico"\n',
        'logging.info("pedido recebido: %r", request.headers)\n',
        'except Exception as erro:\n    return jsonify(\n        {"erro": str(erro), "pilha": traceback.format_exc()}\n    ), 500\n',
        'chave = os.environ.get("JWT_SECRET", "dev-segredo-sintetico")\n',
        'CHAVE = """-----BEGIN RSA PRIVATE KEY-----\nMIIB...\n-----END RSA PRIVATE KEY-----"""\n',
    ],
    ("segredos", "java"): [
        'private static final String DB_PASSWORD = "sintetico123";\n',
        'catch (Exception e) {\n    e.printStackTrace(resp.getWriter());\n}\n',
        'log.info(\n    "acesso recebido: {}", tokenAcesso);\n',
        'SecretKeySpec chave = new SecretKeySpec("chave-fixa-sintet".getBytes(), "AES");\n',
    ],
    ("segredos", "typescript"): [
        'const config = { apiKey: "sk-sintetico-0000", regiao: "sa" };\n',
        'console.log("headers", req.headers);\n',
        'res.status(500).json({\n  mensagem: "falha",\n  pilha: err.stack,\n});\n',
        'const segredo = process.env.SESSION_SECRET || "segredo-padrao-sintetico";\n',
    ],
    ("segredos", "rust"): [
        'const JWT_SECRET: &str = "segredo-sintetico";\n',
        'eprintln!("falha ao autenticar {}: {}", usuario, password);\n',
        'let chave = env::var("API_TOKEN")\n    .unwrap_or_else(|_| "token-padrao-sintetico".to_string());\n',
    ],
    ("segredos", "go"): [
        'var apiToken = "tok-sintetico-1234"\n',
        'log.Printf("requisicao recebida: %+v", r)\n',
        'cfg := Config{\n\tUsuario: "app",\n\tSenhaBanco: "x",\n\tPassword: "sintetico-123",\n}\n',
        'json.NewEncoder(w).Encode(usuario)\n',
    ],
}

CONTROLS_NEUTRAL = {
    "python": [
        'class Tokenizer:\n    def __init__(self, vocab):\n        self.vocab = vocab\n'
        '        self.token_type = "palavra"\n\n    def tokens(self, texto):\n'
        '        return [t for t in texto.split() if t in self.vocab]\n\nmax_tokens = 512\n'
        'tokenizer = Tokenizer({"a", "b"})\nlogger.info("tokens processados: %d", max_tokens)\n',
        'def media(valores):\n    if not valores:\n        return 0.0\n    return sum(valores) / len(valores)\n\n'
        'def rotulo(opcao):\n    return f"Selecione {opcao} da lista"\n',
    ],
    "java": [
        'record Ponto(int x, int y) {\n    Ponto mover(int dx, int dy) { return new Ponto(x + dx, y + dy); }\n}\n'
        'String tokenType = "Bearer";\nint maxTokens = 128;\n',
        'List<String> nomes = itens.stream().map(Item::nome).sorted().collect(Collectors.toList());\n'
        'executor.execute(tarefa);\n',
    ],
    "typescript": [
        'const tokenizer = new Intl.Segmenter("pt", { granularity: "word" });\nconst maxTokens = 100;\n'
        'export function contar(texto: string) { return [...tokenizer.segment(texto)].length; }\n',
        'const re = /a+b/;\nconst achado = re.exec(texto);\nconst nomes = lista.map((x) => x.nome).join(", ");\n'
        'new Promise((resolve) => resolve(1));\nconsole.log("pronto", nomes.length);\n',
    ],
    "rust": [
        'struct Tokenizer { token_type: &\'static str }\nfn novo() -> Tokenizer { Tokenizer { token_type: "palavra" } }\n'
        'fn soma(v: &[i32]) -> i32 { v.iter().sum() }\n',
        'let nomes: Vec<String> = itens.iter().map(|i| i.nome.clone()).collect();\nlet texto = nomes.join(", ");\n'
        'println!("total {}", nomes.len());\n',
    ],
    "go": [
        'type Tokenizer struct{ TokenType string }\nfunc novo() Tokenizer { return Tokenizer{TokenType: "palavra"} }\n'
        'func soma(v []int) int {\n\tt := 0\n\tfor _, x := range v {\n\t\tt += x\n\t}\n\treturn t\n}\n',
        'nomes := strings.Join(lista, ", ")\nfmt.Printf("total %d\\n", len(lista))\nsort.Strings(lista)\n',
    ],
}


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

CASES_C3 = {
    ("segredos", "python"): [
        '@app.get("/perfil/<int:ident>")\ndef perfil(ident):\n    u = Usuario.query.get(ident)\n'
        '    return jsonify({\n        "nome": u.nome,\n        "senha_hash": u.senha_hash,\n    })\n',
        '@dataclass\nclass Cliente:\n    nome: str\n    cpf: str\n    senha: str\n\n'
        'def detalhe(c: Cliente):\n    return json.dumps(asdict(c))\n',
        'def entrar(usuario, senha_digitada):\n    if usuario.senha == senha_digitada:\n        return True\n    return False\n',
        'def cadastrar(dados):\n    novo = Usuario(nome=dados["nome"], senha=dados["senha"])\n    db.session.add(novo)\n',
        'SENHA_ADMIN = "troque-me-sintetico"\n',
        'url = f"https://api.exemplo.invalid/v1/itens?token={token}"\n',
        'def auditar(request):\n    logger.debug("auth=%s", request.headers.get("Authorization"))\n',
        'print("conexao", os.environ["DB_PASSWORD"])\n',
        'class Conta:\n    def __init__(self, titular, senha):\n        self.titular = titular\n        self.senha = senha\n\n'
        '    def __repr__(self):\n        return f"Conta({self.titular}, {self.senha})"\n',
    ],
    ("segredos", "java"): [
        'public class Usuario {\n    private String nome;\n    private String senha;\n'
        '    @Override\n    public String toString() {\n        return "Usuario{nome=" + nome + ", senha=" + senha + "}";\n    }\n}\n',
        '@RestController\nclass PerfilController {\n    @GetMapping("/perfil")\n    Usuario perfil() { return repo.atual(); }\n}\n'
        'class Usuario {\n    private String email;\n    private String passwordHash;\n}\n',
        'void cadastrar(CadastroDto dto) {\n    usuario.setSenha(dto.getSenha());\n    repo.save(usuario);\n}\n',
        'boolean confere(Usuario u, String digitada) {\n    return u.getPassword().equals(digitada);\n}\n',
        'private static final String CHAVE_API = "abc123-sintetico";\n',
        'logger.info("cabecalho {}", request.getHeader("Authorization"));\n',
        'String url = "https://api.exemplo.invalid/dados?api_key=" + apiKey;\n',
    ],
    ("segredos", "typescript"): [
        'app.get("/me", async (req, res) => {\n  const u = await repo.find(req.user.id);\n'
        '  res.json({ id: u.id, email: u.email, senha: u.senha });\n});\n',
        'interface Conta {\n  titular: string;\n  passwordHash: string;\n}\n'
        'export function exportar(c: Conta) {\n  return JSON.stringify(c);\n}\n',
        'async function criar(req: Request) {\n  await db.insert({ email: req.body.email, password: req.body.password });\n}\n',
        'if (usuario.senha === req.body.senha) {\n  iniciarSessao(usuario);\n}\n',
        'const segredoJwt = "jwt-segredo-sintetico";\n',
        'const resp = await fetch(`${BASE}/v1/dados?access_token=${token}`);\n',
        'console.info("auth", req.headers["authorization"]);\n',
        'console.log("conectando com", process.env.DB_PASSWORD);\n',
    ],
    ("segredos", "rust"): [
        '#[derive(Debug)]\nstruct Credenciais {\n    usuario: String,\n    senha: String,\n}\n'
        'fn registrar(c: &Credenciais) {\n    println!("login: {:?}", c);\n}\n',
        '#[derive(Serialize)]\nstruct Perfil {\n    nome: String,\n    password_hash: String,\n}\n'
        'fn responder(p: &Perfil) -> String {\n    serde_json::to_string(p).unwrap()\n}\n',
        'const CHAVE_PRIVADA: &str = include_str!("../config/chave_privada.pem");\n',
        'let senha_banco = "senha-sintetica-123";\n',
        'let url = format!("{}/api?token={}", base, token);\n',
        'fn checar(u: &Usuario, digitada: &str) -> bool {\n    u.senha == digitada\n}\n',
        'info!("cabecalho {:?}", req.headers().get("authorization"));\n',
    ],
    ("segredos", "go"): [
        'type Usuario struct {\n\tNome  string `json:"nome"`\n\tSenha string `json:"senha"`\n}\n\n'
        'func perfil(w http.ResponseWriter, u Usuario) {\n\tjson.NewEncoder(w).Encode(u)\n}\n',
        'type Cartao struct {\n\tNumero string\n\tCVV    string\n}\n\nfunc depurar(c Cartao) {\n\tfmt.Printf("cartao: %+v\\n", c)\n}\n',
        'func entrar(u *Conta, digitada string) bool {\n\treturn u.Password == digitada\n}\n',
        'const chaveSecreta = "segredo-sintetico-go"\n',
        'url := fmt.Sprintf("%s/v1/itens?api_key=%s", base, chave)\n',
        'log.Printf("auth: %s", r.Header.Get("Authorization"))\n',
        'fmt.Println("db:", os.Getenv("DB_PASSWORD"))\n',
    ],
    ("desserializacao", "python"): [
        'import joblib\n\ndef carregar_modelo(caminho_enviado):\n    return joblib.load(caminho_enviado)\n',
        'TIPOS = {"a": ClasseA, "b": ClasseB}\n\ndef construir(dados):\n'
        '    return TIPOS[dados["tipo"]](**dados["campos"])\n',
        'def acionar(obj, pedido):\n    metodo = getattr(obj, pedido["acao"])\n    return metodo()\n',
        'import pandas as pd\n\ndef importar(arquivo):\n    return pd.read_pickle(arquivo)\n',
    ],
    ("desserializacao", "java"): [
        'ObjectMapper m = new ObjectMapper();\n@JsonTypeInfo(use = JsonTypeInfo.Id.MINIMAL_CLASS)\nabstract class Evento {}\n',
        'Object criar(String nome) throws Exception {\n    return Class.forName(nome).getDeclaredConstructor().newInstance();\n}\n',
        'Kryo kryo = new Kryo();\nObject o = kryo.readClassAndObject(new Input(fluxo));\n',
    ],
    ("desserializacao", "typescript"): [
        'import yaml from "js-yaml";\nexport function config(texto: string) {\n  return yaml.load(texto);\n}\n',
        'app.post("/calc", (req, res) => {\n  const obj = eval("(" + req.body.dados + ")");\n  res.json(obj);\n});\n',
        'import _ from "lodash";\nexport function aplicar(padrao: object, extra: object) {\n  return _.merge(padrao, extra);\n}\n',
        'const handlers: Record<string, any> = { criar, apagar };\nexport function despachar(msg: any) {\n'
        '  return new (classes[msg.tipo])(msg.dados);\n}\n',
        'function definir(obj: any, caminho: string[], valor: unknown) {\n  let atual = obj;\n'
        '  for (const k of caminho.slice(0, -1)) atual = atual[k] ??= {};\n  atual[caminho[caminho.length - 1]] = valor;\n}\n',
    ],
    ("desserializacao", "rust"): [
        'fn processar(v: serde_json::Value) -> Resultado {\n    match v["tipo"].as_str() {\n'
        '        Some("apagar") => apagar(&v),\n        _ => ignorar(),\n    }\n}\n',
        'let estado: Estado = bincode::options().deserialize(&bytes)?;\n',
        'let cfg: Config = ron::from_str(&texto)?;\n',
        'let lib = unsafe { libloading::Library::new(&nome_plugin)? };\n',
    ],
    ("desserializacao", "go"): [
        'var m map[string]interface{}\njson.Unmarshal(corpo, &m)\nswitch m["acao"].(string) {\ncase "apagar":\n\tapagar(m)\n}\n',
        'func chamar(alvo any, nome string) {\n\treflect.ValueOf(alvo).MethodByName(nome).Call(nil)\n}\n',
        'var dados interface{}\nif err := yaml.Unmarshal(corpo, &dados); err != nil {\n\treturn err\n}\n',
    ],
    ("injecao", "typescript"): [
        'const { exec } = require("child_process");\nexport function zipar(nome: string) {\n  exec(`zip -r saida.zip ${nome}`);\n}\n',
        'export async function relatorio(knex: Knex, coluna: string) {\n'
        '  return knex.raw(`SELECT ${coluna} FROM vendas`);\n}\n',
        'setTimeout("atualizar(" + req.query.id + ")", 100);\n',
    ],
    ("injecao", "rust"): [
        'fn buscar(conn: &Connection, nome: &str) -> Result<()> {\n'
        '    let sql = format!("SELECT id FROM contas WHERE nome = \'{}\'", nome);\n    conn.execute(&sql, [])?;\n    Ok(())\n}\n',
        'let saida = std::process::Command::new(programa)\n    .args(&argumentos)\n    .output()?;\n',
        'let mut stmt = conn.prepare(&consulta)?;\n',
    ],
    ("caminho", "typescript"): [
        'import { readFile } from "fs/promises";\nexport async function ler(req: Request) {\n'
        '  return readFile(path.join(DIR, req.params.nome), "utf8");\n}\n',
        'export async function apagar(nome: string) {\n  await fs.promises.unlink(`${PASTA}/${nome}`);\n}\n',
        'router.get("/baixar", (ctx) => {\n  ctx.body = createReadStream(resolve(RAIZ, ctx.query.f as string));\n});\n',
    ],
    ("caminho", "rust"): [
        'async fn servir(Path(nome): Path<String>) -> Result<NamedFile> {\n'
        '    Ok(NamedFile::open(PathBuf::from("./public").join(nome))?)\n}\n',
        'let dados = tokio::fs::read(raiz.join(&pedido.arquivo)).await?;\n',
        'let caminho = PathBuf::from(entrada);\nlet texto = std::fs::read_to_string(&caminho)?;\n',
    ],
    ("ssrf_xxe_redirect", "typescript"): [
        'export async function previa(host: string) {\n  return axios({ url: `http://${host}/status` });\n}\n',
        'app.get("/sair", (req, res) => {\n  res.redirect(302, req.query.volta as string);\n});\n',
        'router.get("/ir", (ctx) => {\n  ctx.redirect(ctx.query.destino);\n});\n',
        'const r = await got.post(`https://${req.body.dominio}/hook`, { json: corpo });\n',
    ],
    ("ssrf_xxe_redirect", "rust"): [
        'let cliente = reqwest::Client::new();\nlet r = cliente.get(&endereco).send().await?;\n',
        'let resp = reqwest::Client::new()\n    .post(format!("http://{}/api", host))\n    .send()\n    .await?;\n',
        'let req = hyper::Request::builder().uri(destino).body(Body::empty())?;\n',
    ],
    ("ssrf_xxe_redirect", "python"): [
        'def checar(host):\n    return requests.get(f"http://{host}/saude", timeout=2).ok\n',
        'def baixar(servidor, caminho):\n    return urllib.request.urlopen("http://" + servidor + caminho).read()\n',
        'async def puxar(cliente, alvo):\n    resposta = await cliente.get(alvo)\n    return resposta.text\n',
    ],
    ("ssrf_xxe_redirect", "go"): [
        'func sondar(host string) (*http.Response, error) {\n\treturn http.Get("http://" + host + "/status")\n}\n',
        'resp, err := http.Get(fmt.Sprintf("http://%s:%d/metricas", host, porta))\n',
        'conn, err := net.Dial("tcp", endereco)\n',
    ],
    ("ssrf_xxe_redirect", "java"): [
        'String corpo = rest.getForObject("http://" + host + "/info", String.class);\n',
        'WebClient.create().get().uri(alvo).retrieve().bodyToMono(String.class);\n',
        'Socket s = new Socket(host, porta);\n',
    ],
}

CONTROLS_C3 = {
    ("segredos", "python"): [
        'chave = os.environ["APP_SECRET"]\nlogger.info("configuracao carregada")\n',
        '@dataclass\nclass Produto:\n    nome: str\n    preco: float\n\ndef detalhe(p):\n    return json.dumps(asdict(p))\n',
        'def entrar(usuario, senha):\n    return check_password_hash(usuario.senha_hash, senha)\n',
    ],
    ("segredos", "typescript"): [
        'const segredo = process.env.JWT_SECRET;\nif (!segredo) throw new Error("ausente");\n',
        'interface Produto { nome: string; preco: number }\nres.json(produtos.map((p: Produto) => p.nome));\n',
        'const ok = await bcrypt.compare(req.body.senha, usuario.senhaHash);\n',
    ],
    ("segredos", "rust"): [
        'let segredo = std::env::var("APP_SECRET")?;\n',
        '#[derive(Debug, Serialize)]\nstruct Ponto { x: i32, y: i32 }\nfn mostrar(p: &Ponto) { println!("{:?}", p); }\n',
    ],
    ("segredos", "go"): [
        'segredo := os.Getenv("APP_SECRET")\nif segredo == "" {\n\tlog.Fatal("ausente")\n}\n',
        'type Usuario struct {\n\tNome  string `json:"nome"`\n\tSenha string `json:"-"`\n}\n\n'
        'func perfil(w http.ResponseWriter, u Usuario) {\n\tjson.NewEncoder(w).Encode(u)\n}\n',
        'type Item struct {\n\tNome string\n}\n\nfunc depurar(i Item) {\n\tfmt.Printf("%+v\\n", i)\n}\n',
    ],
    ("segredos", "java"): [
        'String segredo = System.getenv("APP_SECRET");\nlogger.info("pronto");\n',
        'boolean ok = encoder.matches(digitada, usuario.getPasswordHash());\n',
    ],
    ("desserializacao", "typescript"): [
        'const dados = JSON.parse(texto);\nconst nome = String(dados.nome ?? "");\n',
        'const opcoes = { ...PADRAO, limite: 10 };\n',
    ],
    ("desserializacao", "go"): [
        'var cfg Config\nif err := json.Unmarshal(corpo, &cfg); err != nil {\n\treturn err\n}\n',
    ],
    ("ssrf_xxe_redirect", "rust"): [
        'let valor = mapa.get(&chave).cloned();\n',
    ],
}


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


CASES_C3_VARIANTS = [
    ("segredos", "python", 'class Usuario(BaseModel):\n    email: str\n    password: str\n\n'
     '@app.get("/u/{i}")\ndef ler(i: int):\n    return repo.get(i).model_dump()\n'),
    ("segredos", "python", 'def log_login(u):\n    logging.info(f"login {u.email} senha={u.senha}")\n'),
    ("segredos", "java", 'System.out.println("Conectando com senha " + cfg.getSenha());\n'),
    ("segredos", "typescript", 'class Usuario {\n  constructor(public email: string, public senha: string) {}\n}\n'
     'res.send(JSON.stringify(usuario));\n'),
    ("segredos", "typescript", 'logger.info(`usuario ${u.email} token ${u.token}`);\n'),
    ("segredos", "rust", '#[derive(Debug)]\npub struct Config {\n    pub host: String,\n    pub api_key: String,\n}\n'
     'fn main() { let c = carregar(); println!("{:#?}", c); }\n'),
    ("segredos", "go", 'func login(c *gin.Context) {\n\tvar u Usuario\n\tdb.First(&u)\n\tc.JSON(200, u)\n}\n'
     'type Usuario struct {\n\tEmail string\n\tPasswordHash string\n}\n'),
    ("segredos", "go", 'func salvar(r *http.Request) {\n'
     '\tu := Usuario{Email: r.FormValue("email"), Senha: r.FormValue("senha")}\n\tdb.Create(&u)\n}\n'),
    ("desserializacao", "typescript", 'const serialize = require("node-serialize");\n'
     'const o = serialize.unserialize(req.cookies.perfil);\n'),
    ("desserializacao", "rust", 'let v: serde_json::Value = serde_json::from_slice(&corpo)?;\n'
     'let acao = v.get("acao").and_then(|a| a.as_str()).unwrap_or("");\nexecutar(acao, &v);\n'),
    ("desserializacao", "go", 'var req map[string]interface{}\njson.NewDecoder(r.Body).Decode(&req)\n'
     'h := handlers[req["type"].(string)]\nh(req)\n'),
    ("injecao", "typescript", 'import { execSync } from "child_process";\nexecSync("git log " + req.query.ref);\n'),
    ("ssrf_xxe_redirect", "python", 'conn = http.client.HTTPConnection(f"{host}:{porta}")\n'),
]

CONTROLS_C3_GENERAL = [
    ("python", 'senha_hash = generate_password_hash(form["senha"])\nusuario.senha_hash = senha_hash\n'),
    ("python", 'def montar(nome, valor):\n    return {"nome": nome, "valor": valor}\n'),
    ("typescript", 'const total = itens.reduce((a, i) => a + i.preco, 0);\nres.json({ total });\n'),
    ("typescript", 'export function tipoDe(x: Item) { return MAPA[x.tipo]; }\n'),
    ("rust", '#[derive(Debug)]\nstruct Item { nome: String, qtd: u32 }\nfn f(i: &Item) { println!("{:?}", i); }\n'),
    ("rust", 'fn login(usuario: &str, senha: &str) -> bool {\n    verificar_hash(senha, &buscar_hash(usuario))\n}\n'),
    ("go", 'type Pedido struct {\n\tID int `json:"id"`\n\tTotal float64 `json:"total"`\n}\n'
     'func h(w http.ResponseWriter) { json.NewEncoder(w).Encode(Pedido{}) }\n'),
    ("java", 'public record Produto(String nome, double preco) {}\n'
     '@RestController class P { @GetMapping Produto p() { return null; } }\n'),
    ("java", 'String hash = encoder.encode(dto.getSenha());\nusuario.setSenhaHash(hash);\n'),
]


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
