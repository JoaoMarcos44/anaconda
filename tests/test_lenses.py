"""Lentes por família de falha: seleção local por sinais e foco limitado para o prompt."""
import copy
import json
from pathlib import Path
import re

import pytest

from anaconda_harness import lenses
from anaconda_harness.privacy import privacy_flags
from anaconda_harness.review import render_prompt, submission_prompt


FAMILIAS = ("injecao", "caminho", "desserializacao", "ssrf_xxe_redirect", "segredos")
SUFIXOS = {"python": "py", "java": "java", "typescript": "ts", "rust": "rs", "go": "go"}

POSITIVOS = {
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

NEGATIVOS = {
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

NEUTROS = {
    "python": "def soma(a, b):\n    return a + b\n",
    "java": "int soma(int a, int b) { return a + b; }\n",
    "typescript": "export function soma(a: number, b: number) { return a + b; }\n",
    "rust": "fn soma(a: i32, b: i32) -> i32 { a + b }\n",
    "go": "func soma(a int, b int) int { return a + b }\n",
}

PROIBIDO = re.compile(
    r"https?://|\b(?:curl|wget|powershell|bash|subprocess|execute|executar|execute-o|rode|rodar|run|"
    r"envie|enviar|dispare|disparar|conecte|payload|exploit)\b", re.IGNORECASE)


def _caminho(linguagem: str) -> str:
    return f"src/exemplo.{SUFIXOS[linguagem]}"


@pytest.mark.parametrize("familia,linguagem", sorted(POSITIVOS))
def test_sinal_positivo_seleciona_a_familia(familia, linguagem):
    selecao = lenses.selecionar({_caminho(linguagem): POSITIVOS[familia, linguagem]})
    assert familia in [lente.id for lente in selecao.lentes]
    sinais = selecao.sinais_por_lente[familia]
    assert sinais and all(s.caminho == _caminho(linguagem) and s.linha >= 1 for s in sinais)
    assert any(s.papel == "sink" for s in sinais)


@pytest.mark.parametrize("familia,linguagem", sorted(NEGATIVOS))
def test_controle_negativo_nao_seleciona_a_familia(familia, linguagem):
    selecao = lenses.selecionar({_caminho(linguagem): NEGATIVOS[familia, linguagem]})
    assert familia not in [lente.id for lente in selecao.lentes]
    assert familia not in selecao.sinais_por_lente


def test_cobertura_completa_familia_por_linguagem():
    esperado = {(f, l) for f in FAMILIAS for l in SUFIXOS}
    assert set(POSITIVOS) == esperado == set(NEGATIVOS)


@pytest.mark.parametrize("linguagem", sorted(NEUTROS))
def test_nenhum_sinal_nenhuma_lente(linguagem):
    selecao = lenses.selecionar({_caminho(linguagem): NEUTROS[linguagem]})
    assert selecao.lentes == () and selecao.sinais_por_lente == {} and selecao.omitidas == ()


def test_sufixo_desconhecido_e_omitido_sem_sinal():
    selecao = lenses.selecionar({"docs/notas.md": POSITIVOS["injecao", "python"], "a.py": NEUTROS["python"]})
    assert selecao.lentes == () and selecao.omitidas == ("docs/notas.md",)
    assert lenses.selecionar({}).lentes == ()


def test_linha_do_sinal_e_1_based():
    texto = NEUTROS["go"] + "\n" + POSITIVOS["ssrf_xxe_redirect", "go"]
    sinais = lenses.selecionar({"svc/cliente.go": texto}).sinais_por_lente["ssrf_xxe_redirect"]
    assert [s.linha for s in sinais if s.papel == "sink"] == [3]


def test_selecao_deterministica_e_ordenada_por_prioridade():
    textos = {f"pkg/m{i}.py": POSITIVOS[f, "python"] for i, f in enumerate(FAMILIAS)}
    invertido = dict(reversed(list(textos.items())))
    a, b = lenses.selecionar(textos), lenses.selecionar(invertido)
    assert a == b
    prioridades = [lente.prioridade for lente in a.lentes]
    assert prioridades == sorted(prioridades) and {l.id for l in a.lentes} == set(FAMILIAS)
    assert lenses.foco(a.lentes) == lenses.foco(b.lentes)


def test_selecionar_nao_le_disco(monkeypatch):
    def proibido(*args, **kwargs):
        raise AssertionError("selecionar não deve abrir arquivos")
    lenses.carregar()
    monkeypatch.setattr("builtins.open", proibido)
    monkeypatch.setattr(Path, "read_text", proibido)
    monkeypatch.setattr(Path, "read_bytes", proibido)
    assert lenses.selecionar({"a.py": POSITIVOS["desserializacao", "python"]}).lentes


def test_entrada_invalida_rejeitada():
    with pytest.raises(ValueError):
        lenses.selecionar({"a.py": b"bytes"})
    with pytest.raises(ValueError):
        lenses.selecionar([("a.py", "x")])


def test_lente_por_id_ou_cwe():
    assert lenses.lente("caminho").id == "caminho"
    assert lenses.lente("CWE-89").id == "injecao"
    assert lenses.lente("cwe-502").id == "desserializacao"
    assert lenses.lente(918).id == "ssrf_xxe_redirect"
    assert lenses.lente("798").id == "segredos"
    for desconhecido in ("CWE-0", "xss", 1, "", None):
        with pytest.raises(KeyError):
            lenses.lente(desconhecido)


def test_cwes_exigidos_por_familia():
    exigidos = {
        "injecao": {77, 78, 89, 90, 91, 94, 95, 917, 943},
        "caminho": {22, 23, 36, 73, 59, 434},
        "desserializacao": {502, 915},
        "ssrf_xxe_redirect": {918, 611, 776, 601},
        "segredos": {798, 259, 321, 312, 532, 200},
    }
    for familia, cwes in exigidos.items():
        assert cwes <= set(lenses.lente(familia).cwes)


def test_checklist_alinhado_aos_papeis_do_achado():
    schema = json.loads(Path(lenses.__file__).with_name("schema.json").read_text(encoding="utf-8"))
    achado = schema["properties"]["findings"]["items"]
    papeis_ref = set(achado["properties"]["references"]["items"]["properties"]["role"]["enum"])
    for lente in lenses.carregar():
        papeis = [item.papel for item in lente.checklist]
        assert papeis == ["source", "sink", "guard", "impact", "preconditions"]
        assert {"source", "sink", "guard"} <= papeis_ref
        assert {"impact", "preconditions"} <= set(achado["required"])
        assert lente.controles and lente.hipoteses_humanas


def _dados():
    return json.loads(lenses.ARQUIVO.read_text(encoding="utf-8"))


@pytest.mark.parametrize("estragar", [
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
def test_validacao_estrita_do_json(estragar):
    dados = copy.deepcopy(_dados())
    estragar(dados)
    with pytest.raises(ValueError):
        lenses.validar(dados)


def test_json_versionado_valido():
    todas = lenses.validar(_dados())
    assert [l.id for l in todas] == [l.id for l in lenses.carregar()]
    assert {l.id for l in todas} == set(FAMILIAS)


def _cwes_do_catalogo(dados) -> set[int]:
    encontrados = set()
    def visitar(no):
        if isinstance(no, dict):
            marcador = str(no.get("taxonomia", no.get("fonte", no.get("tipo", no.get("kind", ""))))).upper()
            if marcador == "CWE" and str(no.get("id", "")).isdigit():
                encontrados.add(int(no["id"]))
            for valor in no.values():
                visitar(valor)
        elif isinstance(no, list):
            for valor in no:
                visitar(valor)
        elif isinstance(no, str) and (m := re.fullmatch(r"CWE-(\d+)", no)):
            encontrados.add(int(m.group(1)))
    visitar(dados)
    return encontrados


def test_cwes_existem_no_catalogo_quando_presente():
    catalogo = lenses.ARQUIVO.with_name("catalog-v1.json")
    if not catalogo.exists():
        pytest.skip("catalog-v1.json ainda não gerado")
    conhecidos = _cwes_do_catalogo(json.loads(catalogo.read_text(encoding="utf-8")))
    if not conhecidos:
        pytest.skip("formato do catálogo sem ids CWE reconhecíveis")
    faltando = {c for l in lenses.carregar() for c in l.cwes} - conhecidos
    assert not faltando, f"CWEs fora do catálogo: {sorted(faltando)}"


def test_foco_sem_instrucoes_de_execucao_ou_rede_e_sem_regex():
    texto = lenses.foco(lenses.carregar(), orcamento_bytes=1_000_000)
    assert not PROIBIDO.search(texto)
    assert "\\b" not in texto and "(?" not in texto
    assert "Hipótese para verificação humana" in texto
    for lente in lenses.carregar():
        assert lente.titulo in texto


def test_foco_passa_pela_privacidade_e_entra_no_prompt():
    texto = lenses.foco(lenses.carregar(), orcamento_bytes=1_000_000)
    assert privacy_flags({"investigation.txt": texto}) == []
    files = {"a.py": NEUTROS["python"]}
    prompt = submission_prompt(files, case_focus={"lentes": texto})
    assert prompt == render_prompt(files, case_focus={"lentes": texto})
    assert json.dumps(texto, ensure_ascii=False)[1:40] in prompt


def test_foco_respeita_orcamento_por_prioridade_e_avisa():
    todas = lenses.carregar()
    completo = lenses.foco(todas, orcamento_bytes=1_000_000)
    assert "omitidas" not in completo
    limite = len(lenses.foco(todas[:2], orcamento_bytes=1_000_000).encode("utf-8")) + 120
    cortado = lenses.foco(reversed(todas), orcamento_bytes=limite)
    assert len(cortado.encode("utf-8")) <= limite
    assert todas[0].titulo in cortado and todas[1].titulo in cortado
    assert todas[-1].titulo not in cortado
    assert "Lentes omitidas pelo orçamento" in cortado and todas[-1].id in cortado
    with pytest.raises(ValueError):
        lenses.foco(todas, orcamento_bytes=10)


def test_foco_vazio_e_padrao():
    assert lenses.foco([]) == ""
    assert len(lenses.foco(lenses.carregar()).encode("utf-8")) <= lenses.ORCAMENTO_PADRAO_BYTES


# --- Ciclo 2: recall da seleção (snippets sintéticos genéricos, escritos à mão) ---

CASOS = {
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

CONTROLES_NEUTROS = {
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


def _todos_os_casos():
    return [(f, l, i, c) for (f, l), lista in sorted(CASOS.items()) for i, c in enumerate(lista)]


def test_casos_cobrem_familia_por_linguagem_com_tres_variantes():
    assert set(CASOS) == {(f, l) for f in FAMILIAS for l in SUFIXOS}
    assert all(len(lista) >= 3 for lista in CASOS.values())


@pytest.mark.parametrize("familia,linguagem,indice,codigo", _todos_os_casos())
def test_caso_sintetico_seleciona_a_familia(familia, linguagem, indice, codigo):
    selecao = lenses.selecionar({_caminho(linguagem): codigo})
    assert familia in [l.id for l in selecao.lentes], (familia, linguagem, indice)
    assert selecao.indice is False


@pytest.mark.parametrize("linguagem,indice", [(l, i) for l, v in sorted(CONTROLES_NEUTROS.items())
                                              for i in range(len(v))])
def test_controle_neutro_nao_seleciona_nada(linguagem, indice):
    selecao = lenses.selecionar({_caminho(linguagem): CONTROLES_NEUTROS[linguagem][indice]})
    assert selecao.lentes == (), [l.id for l in selecao.lentes]
    assert selecao.indice is True


def test_metricas_recall_extras_e_foco():
    casos = _todos_os_casos()
    acertos, extras, tamanhos = 0, 0, []
    for familia, linguagem, _, codigo in casos:
        ids = {l.id for l in lenses.selecionar({_caminho(linguagem): codigo}).lentes}
        acertos += familia in ids
        extras += len(ids - {familia})
        tamanhos.append(len(lenses.foco(lenses.selecionar({_caminho(linguagem): codigo}).lentes).encode("utf-8")))
    recall, extras_por_caso = acertos / len(casos), extras / len(casos)
    print(f"\nrecall={recall:.3f} extras/caso={extras_por_caso:.3f} foco_medio={sum(tamanhos) / len(casos):.0f}B "
          f"casos={len(casos)}")
    assert recall >= 0.9
    assert extras_por_caso <= 0.5
    assert sum(tamanhos) / len(casos) <= 2500


def _sinais(texto, caminho="m.py", familia="desserializacao"):
    return lenses.selecionar({caminho: texto}).sinais_por_lente[familia]


def test_wrapper_registra_chamadas_ate_profundidade_dois():
    texto = ("def ajudante(x):\n    return pickle.loads(x)\n\n"
             "def meio(y):\n    return ajudante(y)\n\n"
             "def topo(z):\n    return meio(z)\n\n"
             "def raiz(w):\n    return topo(w)\n")
    sinais = _sinais(texto)
    assert {(s.linha, s.papel) for s in sinais if s.papel in ("sink", "wrapper")} == {
        (2, "sink"), (5, "wrapper"), (8, "wrapper")}


def test_wrapper_vale_entre_arquivos_da_mesma_linguagem():
    textos = {"util.go": 'package u\nfunc Baixar(u string) {\n\thttp.Get(u)\n}\n',
              "main.go": 'package m\nfunc main() {\n\tBaixar(os.Args[1])\n}\n',
              "outro.py": 'Baixar(x)\n'}
    sinais = lenses.selecionar(textos).sinais_por_lente["ssrf_xxe_redirect"]
    assert lenses.Sinal("main.go", 3, "wrapper") in sinais
    assert lenses.Sinal("util.go", 3, "sink") in sinais
    assert not any(s.caminho == "outro.py" for s in sinais)


def test_wrapper_em_linguagens_com_chaves():
    textos = {
        "a.ts": 'function ajuda(t: string) {\n  return eval(t);\n}\nexport const x = ajuda(entrada);\n',
        "A.java": 'class A {\n    Object ler(byte[] b) throws Exception {\n'
                  '        return new ObjectInputStream(new ByteArrayInputStream(b)).readObject();\n    }\n'
                  '    void usar(byte[] c) throws Exception { ler(c); }\n}\n',
        "a.rs": 'fn rodar(p: &str) {\n    Command::new(p).status().unwrap();\n}\nfn main() { rodar(&arg); }\n',
    }
    selecao = lenses.selecionar(textos)
    assert lenses.Sinal("a.ts", 4, "wrapper") in selecao.sinais_por_lente["injecao"]
    assert lenses.Sinal("a.rs", 4, "wrapper") in selecao.sinais_por_lente["injecao"]
    assert lenses.Sinal("A.java", 5, "wrapper") in selecao.sinais_por_lente["desserializacao"]


def test_multilinha_registra_na_linha_inicial_da_chamada():
    texto = 'x = 1\nsubprocess.Popen(\n    comando,\n    shell=True,\n)\n'
    sinais = _sinais(texto, familia="injecao")
    assert [s.linha for s in sinais if s.papel == "sink"] == [2]


def test_multilinha_tem_teto():
    texto = "subprocess.Popen(\n" + "    a,\n" * 40 + "    shell=True,\n)\n"
    selecao = lenses.selecionar({"m.py": texto})
    assert "injecao" not in [l.id for l in selecao.lentes]


def test_indice_quando_nada_e_selecionado():
    selecao = lenses.selecionar({"a.py": NEUTROS["python"]})
    assert selecao.indice is True and selecao.lentes == ()
    assert lenses.foco(selecao.lentes) == ""
    texto = lenses.foco(selecao.lentes, indice=selecao.indice)
    assert texto.startswith("Índice de lentes")
    assert len(texto.encode("utf-8")) <= lenses.ORCAMENTO_INDICE_BYTES <= 1200
    assert texto == lenses.texto_indice()
    for lente in lenses.carregar():
        assert f"[{lente.id}]" in texto
    assert not PROIBIDO.search(texto)
    assert privacy_flags({"investigation.txt": texto}) == []


def test_indice_falso_quando_ha_lente_ou_nada_analisavel():
    assert lenses.selecionar({"a.py": POSITIVOS["injecao", "python"]}).indice is False
    assert lenses.selecionar({}).indice is False
    assert lenses.selecionar({"docs/x.md": "texto"}).indice is False
    lente = lenses.carregar()[0]
    assert lenses.foco([lente], indice=True) == lenses.foco([lente])
