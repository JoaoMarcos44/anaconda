"""Reconhecimento de controles na seleção de lentes (sintéticos escritos à mão).

Uma lente só deixa de ser selecionada quando TODO sinal de sink dela é neutralizado por um controle
reconhecido no mesmo fluxo (linha, função ou arquivo, conforme o neutralizador). Controle parcial ou
ambíguo mantém a lente. Segredos são sentinelas falsas; hosts usam example.test.
"""
import copy
import importlib.util
import json
import re
import textwrap
import time
from pathlib import Path

import pytest

from anaconda_harness import lenses


SUFIXOS = {"python": "py", "java": "java", "typescript": "ts", "rust": "rs", "go": "go"}


def _ids(linguagem: str, codigo: str) -> list[str]:
    return [l.id for l in lenses.selecionar({f"src/caso.{SUFIXOS[linguagem]}": codigo}).lentes]


# --- Negativos parecidos com a família, mas com o controle padrão aplicado no mesmo fluxo ---

NEGATIVOS_COM_CONTROLE = {
    ("injecao", "python"): [
        'COLUNAS = frozenset({"nome", "criado_em"})\n\n'
        'def listar(cur, ordem):\n    if ordem not in COLUNAS:\n        raise ValueError("ordem invalida")\n'
        '    cur.execute(f"SELECT id FROM itens ORDER BY {ordem}")\n    return cur.fetchall()\n',
        'import os\n\ndef reiniciar(servico):\n    os.execvp("systemctl", ["systemctl", "restart", "--", servico])\n',
    ],
    ("injecao", "java"): [
        'public List<Item> buscar(Connection conn, String nome) throws SQLException {\n'
        '    String sql = "SELECT id, nome FROM itens WHERE nome = ?";\n'
        '    try (PreparedStatement ps = conn.prepareStatement(sql)) {\n'
        '        ps.setString(1, nome);\n        return mapear(ps.executeQuery());\n    }\n}\n',
        'public void miniatura(String origem, String destino) throws IOException {\n'
        '    Process p = new ProcessBuilder("convert", "-resize", "64x64", "--", origem, destino).start();\n}\n',
        'public Pedido porId(EntityManager em, long id) {\n'
        '    String jpql = "SELECT p FROM Pedido p WHERE p.id = :id";\n'
        '    return em.createQuery(jpql, Pedido.class).setParameter("id", id).getSingleResult();\n}\n',
    ],
    ("injecao", "typescript"): [
        'import { execFile } from "node:child_process";\n\n'
        'export function log(ref: string, cb: (s: string) => void) {\n'
        '  execFile("git", ["log", "--oneline", "--", ref], (err, out) => cb(out));\n}\n',
        'import { sql } from "./db";\n\nexport async function porNome(nome: string) {\n'
        '  return sql`SELECT id FROM itens WHERE nome = ${nome}`;\n}\n',
    ],
    ("injecao", "rust"): [
        'use std::process::Command;\n\nfn miniatura(origem: &str, destino: &str) -> std::io::Result<()> {\n'
        '    Command::new("convert").args(["-resize", "64x64", "--"]).arg(origem).arg(destino).status()?;\n'
        '    Ok(())\n}\n',
        'fn buscar(conn: &Connection, nome: &str) -> Result<i64> {\n'
        '    let sql = "SELECT id FROM itens WHERE nome = ?1";\n'
        '    conn.query_row(&sql, params![nome], |r| r.get(0))\n}\n',
    ],
    ("injecao", "go"): [
        'func buscar(db *sql.DB, nome string) (*sql.Rows, error) {\n'
        '\tquery := "SELECT id FROM itens WHERE nome = $1"\n\treturn db.Query(query, nome)\n}\n',
        'func miniatura(origem, destino string) error {\n'
        '\tcmd := exec.Command("convert", "-resize", "64x64", "--", origem, destino)\n\treturn cmd.Run()\n}\n',
        'func inserir(db *sql.DB, nome string) error {\n'
        '\tstmt, err := db.Prepare(insercao)\n\tif err != nil {\n\t\treturn err\n\t}\n'
        '\t_, err = stmt.Exec(nome)\n\treturn err\n}\n\nconst insercao = "INSERT INTO itens (nome) VALUES (?)"\n',
    ],
    ("caminho", "python"): [
        'import os\n\nBASE = "/srv/arquivos"\n\ndef ler(nome):\n'
        '    caminho = os.path.realpath(os.path.join(BASE, nome))\n'
        '    if not caminho.startswith(BASE + os.sep):\n        raise PermissionError(nome)\n'
        '    with open(caminho, "rb") as f:\n        return f.read()\n',
        'from flask import send_from_directory\n\n@app.get("/baixar/<nome>")\ndef baixar(nome):\n'
        '    return send_from_directory(PASTA, nome)\n',
        'from pathlib import Path\n\nRAIZ = Path("/srv/dados").resolve()\n\ndef abrir(nome: str) -> bytes:\n'
        '    alvo = (RAIZ / nome).resolve()\n    if not alvo.is_relative_to(RAIZ):\n        raise ValueError(nome)\n'
        '    return alvo.read_bytes()\n',
        'from werkzeug.utils import secure_filename\n\ndef salvar(arquivo):\n'
        '    nome = secure_filename(arquivo.filename)\n    arquivo.save(os.path.join(PASTA, nome))\n',
    ],
    ("caminho", "java"): [
        'public byte[] ler(String nome) throws IOException {\n'
        '    Path alvo = BASE.resolve(nome).normalize();\n'
        '    if (!alvo.startsWith(BASE)) {\n        throw new SecurityException(nome);\n    }\n'
        '    return Files.readAllBytes(alvo);\n}\n',
        'public File abrir(String nome) throws IOException {\n'
        '    File arquivo = new File(raiz, nome);\n'
        '    if (!arquivo.getCanonicalPath().startsWith(raiz.getCanonicalPath() + File.separator)) {\n'
        '        throw new SecurityException(nome);\n    }\n    return arquivo;\n}\n',
    ],
    ("caminho", "typescript"): [
        'import path from "node:path";\nimport fs from "node:fs";\n\nconst RAIZ = path.resolve("/srv/arquivos");\n\n'
        'export function ler(nome: string) {\n  const alvo = path.resolve(RAIZ, nome);\n'
        '  if (!alvo.startsWith(RAIZ + path.sep)) {\n    throw new Error("fora da raiz");\n  }\n'
        '  return fs.readFileSync(alvo);\n}\n',
        'const PASTA_PUBLICA = path.resolve("/srv/publico");\n\n'
        'export function baixar(req: Request, res: Response) {\n'
        '  res.sendFile(req.params.nome, { root: PASTA_PUBLICA });\n}\n',
        'export function avatar(nome: string) {\n  const seguro = path.basename(nome);\n'
        '  return fs.readFileSync(path.join(PASTA, seguro));\n}\n',
    ],
    ("caminho", "rust"): [
        'fn ler(base: &Path, nome: &str) -> io::Result<Vec<u8>> {\n'
        '    let alvo = base.join(nome).canonicalize()?;\n'
        '    if !alvo.starts_with(base.canonicalize()?) {\n'
        '        return Err(io::Error::new(io::ErrorKind::PermissionDenied, "fora"));\n    }\n'
        '    fs::read(&alvo)\n}\n',
    ],
    ("caminho", "go"): [
        'func ler(base, nome string) ([]byte, error) {\n'
        '\talvo := filepath.Join(base, filepath.Clean("/"+nome))\n'
        '\tif !strings.HasPrefix(alvo, filepath.Clean(base)+string(os.PathSeparator)) {\n'
        '\t\treturn nil, errors.New("fora da base")\n\t}\n\treturn os.ReadFile(alvo)\n}\n',
        'func main() {\n\thttp.Handle("/static/", http.FileServer(http.Dir("publico")))\n}\n',
        'func avatar(base, nome string) ([]byte, error) {\n'
        '\tif !filepath.IsLocal(nome) {\n\t\treturn nil, errors.New("nome invalido")\n\t}\n'
        '\treturn os.ReadFile(filepath.Join(base, nome))\n}\n',
    ],
    ("desserializacao", "python"): [
    ],
    ("desserializacao", "java"): [
        'public Object ler(InputStream fluxo) throws Exception {\n'
        '    ObjectInputStream entrada = new ObjectInputStream(fluxo);\n'
        '    entrada.setObjectInputFilter(ObjectInputFilter.Config.createFilter("com.exemplo.dto.*;!*"));\n'
        '    return entrada.readObject();\n}\n',
        'public Config ler(String texto) {\n'
        '    Yaml yaml = new Yaml(new SafeConstructor(new LoaderOptions()));\n'
        '    return mapear(yaml.load(texto));\n}\n',
        'private static final Set<String> PERMITIDAS = Set.of("com.exemplo.Dto");\n\n'
        'public Object criar(String nome) throws Exception {\n'
        '    if (!PERMITIDAS.contains(nome)) {\n        throw new IllegalArgumentException(nome);\n    }\n'
        '    return Class.forName(nome).getDeclaredConstructor().newInstance();\n}\n',
    ],
    ("desserializacao", "typescript"): [
        'const Esquema = z.object({ nome: z.string(), email: z.string().email() });\n\n'
        'export function atualizar(usuario: Usuario, corpo: unknown) {\n'
        '  const dados = Esquema.parse(corpo);\n  Object.assign(usuario, dados);\n}\n',
        'export function paraDto(corpo: object) {\n'
        '  return plainToInstance(CriarUsuarioDto, corpo, { excludeExtraneousValues: true });\n}\n',
    ],
    ("desserializacao", "rust"): [
        'fn ler(bytes: &[u8]) -> Result<Mensagem> {\n'
        '    let opcoes = bincode::DefaultOptions::new().with_limit(64 * 1024);\n'
        '    Ok(opcoes.deserialize::<Mensagem>(bytes)?)\n}\n',
    ],
    ("desserializacao", "go"): [
        'type CriarUsuarioInput struct {\n\tNome  string `json:"nome" binding:"required"`\n'
        '\tEmail string `json:"email"`\n}\n\nfunc criar(c *gin.Context) {\n\tvar in CriarUsuarioInput\n'
        '\tif err := c.ShouldBindJSON(&in); err != nil {\n\t\treturn\n\t}\n'
        '\tdb.Create(&Usuario{Nome: in.Nome, Email: in.Email})\n}\n',
    ],
    ("ssrf_xxe_redirect", "python"): [
        'PERMITIDOS = frozenset({"api.example.test", "cdn.example.test"})\n\ndef buscar(url):\n'
        '    partes = urlparse(url)\n'
        '    if partes.scheme != "https" or partes.hostname not in PERMITIDOS:\n        raise ValueError(url)\n'
        '    return requests.get(url, timeout=5, allow_redirects=False)\n',
        'def perfil(uid):\n    return requests.get(f"https://api.example.test/usuarios/{uid}", timeout=5)\n',
        'from defusedxml import ElementTree as ET\n\ndef ler(texto):\n    return ET.fromstring(texto)\n',
    ],
    ("ssrf_xxe_redirect", "java"): [
        'public Document ler(InputStream fluxo) throws Exception {\n'
        '    DocumentBuilderFactory f = DocumentBuilderFactory.newInstance();\n'
        '    f.setFeature("http://apache.org/xml/features/disallow-doctype-decl", true);\n'
        '    return f.newDocumentBuilder().parse(fluxo);\n}\n',
        'private static final Set<String> HOSTS_PERMITIDOS = Set.of("api.example.test");\n\n'
        'public String buscar(String endereco) throws Exception {\n    URI uri = URI.create(endereco);\n'
        '    if (!HOSTS_PERMITIDOS.contains(uri.getHost())) {\n        throw new IllegalArgumentException(endereco);\n'
        '    }\n    return rest.getForObject(uri, String.class);\n}\n',
        'public XMLStreamReader leitor(InputStream fluxo) throws Exception {\n'
        '    XMLInputFactory f = XMLInputFactory.newInstance();\n'
        '    f.setProperty(XMLInputFactory.SUPPORT_DTD, false);\n    return f.createXMLStreamReader(fluxo);\n}\n',
    ],
    ("ssrf_xxe_redirect", "typescript"): [
        'const PERMITIDOS: ReadonlySet<string> = new Set(["api.example.test"]);\n\nexport async function buscar(endereco: string) {\n'
        '  const url = new URL(endereco);\n  if (!PERMITIDOS.has(url.hostname)) throw new Error("host");\n'
        '  return fetch(url, { redirect: "manual" });\n}\n',
        'export async function perfil(id: string) {\n'
        '  return fetch(`https://api.example.test/usuarios/${encodeURIComponent(id)}`);\n}\n',
        'export function depois(req: Request, res: Response) {\n  res.redirect(302, "/painel");\n}\n',
    ],
    ("ssrf_xxe_redirect", "rust"): [
        'async fn perfil(cliente: &reqwest::Client, id: u64) -> reqwest::Result<String> {\n'
        '    cliente.get(format!("https://api.example.test/usuarios/{}", id)).send().await?.text().await\n}\n',
        'async fn buscar(cliente: &Client, url: &str) -> Result<String> {\n    let alvo = Url::parse(url)?;\n'
        '    if alvo.host_str() != Some("api.example.test") {\n        return Err(anyhow!("host"));\n    }\n'
        '    Ok(cliente.get(alvo).send().await?.text().await?)\n}\n',
    ],
    ("ssrf_xxe_redirect", "go"): [
        'func perfil(id string) (*http.Response, error) {\n'
        '\turl := fmt.Sprintf("https://api.example.test/usuarios/%s", url.PathEscape(id))\n'
        '\treturn http.Get(url)\n}\n',
        'func chamar(ctx context.Context, cliente *http.Client) (*http.Response, error) {\n'
        '\treq, err := http.NewRequestWithContext(ctx, "GET", "https://api.example.test/estado", nil)\n'
        '\tif err != nil {\n\t\treturn nil, err\n\t}\n\treturn cliente.Do(req)\n}\n',
    ],
    ("segredos", "python"): [
        'def conectar():\n    senha = os.environ["DB_PASSWORD"]\n'
        '    logger.info("conectando, senha definida=%s", bool(senha))\n    return driver.connect(password=senha)\n',
        'def falhar(e):\n    logger.error("falha: %s", traceback.format_exc())\n'
        '    return jsonify({"erro": "falha interna"}), 500\n',
        'API_KEY_ENV = "APP_API_KEY"\n\ndef chave():\n    return os.environ[API_KEY_ENV]\n',
    ],
    ("segredos", "java"): [
        '@RestController\nclass PagamentoController {\n    @Value("${pagamento.api-key}")\n'
        '    private String apiKey;\n\n    @GetMapping("/estado")\n    String estado() { return "ok"; }\n}\n',
        'void entrar(String usuario, String token) {\n'
        '    log.info("login de {} token={}", usuario, mascarar(token));\n}\n',
    ],
    ("segredos", "typescript"): [
        'export function falhar(err: Error, res: Response) {\n  logger.error(err.stack);\n'
        '  res.status(500).json({ erro: "falha interna" });\n}\n',
        'const TOKEN_ENV = "APP_TOKEN";\nexport const token = process.env[TOKEN_ENV];\n',
    ],
    ("segredos", "rust"): [
        'fn conectar() -> Result<Pool> {\n    let senha = env::var("DB_PASSWORD")?;\n'
        '    info!("conectando, tamanho da senha={}", senha.len());\n    Pool::new(&senha)\n}\n',
    ],
    ("segredos", "go"): [
        'func conectar() (*sql.DB, error) {\n\tsenha := os.Getenv("DB_PASSWORD")\n'
        '\tlog.Printf("conectando, senha definida=%t", len(senha) > 0)\n\treturn abrir(senha)\n}\n',
    ],
}


# --- Controle parcial ou ambíguo: a lente continua selecionada ---

AMBIGUOS = {
    ("injecao", "python"): [
        'def listar(cur, ordem):\n    cur.execute(f"SELECT id FROM itens ORDER BY {ordem}")\n',
        'COLUNAS = {"nome"}\n\ndef listar(cur, ordem, filtro):\n    if ordem not in COLUNAS:\n        raise ValueError()\n'
        '    cur.execute(f"SELECT id FROM itens WHERE nome = {filtro} ORDER BY {ordem}")\n',
    ],
    ("injecao", "java"): [
        'public ResultSet buscar(Connection conn, String nome) throws SQLException {\n'
        '    String sql = "SELECT id FROM itens WHERE nome = \'" + nome + "\'";\n'
        '    PreparedStatement ps = conn.prepareStatement(sql);\n    return ps.executeQuery();\n}\n',
        'public void rodar(String linha) throws IOException {\n'
        '    new ProcessBuilder("sh", "-c", linha).start();\n}\n',
        'public void rodar(List<String> comando) throws IOException {\n    new ProcessBuilder(comando).start();\n}\n',
    ],
    ("injecao", "typescript"): [
        'import { execFile, exec } from "node:child_process";\n\nexport function f(c: string) {\n  exec(c);\n}\n',
        'import { spawn } from "node:child_process";\n\nexport function f(prog: string) {\n  spawn(prog, []);\n}\n',
    ],
    ("injecao", "rust"): [
        'fn rodar(prog: &str) {\n    Command::new(prog).status().unwrap();\n}\n',
        'fn log(ramo: &str) {\n    Command::new("git").arg("log").arg(ramo).status().unwrap();\n}\n',
    ],
    ("injecao", "go"): [
        'func rodar(prog string, args []string) error {\n\treturn exec.Command(prog, args...).Run()\n}\n',
        'func log(ramo string) error {\n\treturn exec.Command("git", "log", ramo).Run()\n}\n',
        'func buscar(db *sql.DB, nome string) (*sql.Rows, error) {\n'
        '\tquery := "SELECT id FROM itens WHERE nome = \'" + nome + "\'"\n\treturn db.Query(query, nome)\n}\n',
    ],
    ("caminho", "python"): [
        'def ler(nome):\n    caminho = os.path.realpath(os.path.join(BASE, nome))\n'
        '    with open(caminho) as f:\n        return f.read()\n',
        'def ler(nome, ext):\n    if ext not in EXTENSOES:\n        raise ValueError(ext)\n'
        '    with open(os.path.join(BASE, nome + ext)) as f:\n        return f.read()\n',
    ],
    ("caminho", "typescript"): [
        'export function ler(nome: string) {\n  const alvo = path.join(RAIZ, nome);\n'
        '  if (!alvo.startsWith(RAIZ)) throw new Error("x");\n  return fs.readFileSync(alvo);\n}\n',
    ],
    ("caminho", "go"): [
        'func ler(base, nome string) ([]byte, error) {\n\treturn os.ReadFile(filepath.Join(base, nome))\n}\n',
    ],
    ("desserializacao", "python"): [
        'def carregar(dados):\n    return pickle.loads(dados)\n',
    ],
    ("desserializacao", "java"): [
        'public Object ler(InputStream fluxo) throws Exception {\n'
        '    return new ObjectInputStream(fluxo).readObject();\n}\n',
    ],
    ("desserializacao", "typescript"): [
        'export function mesclar(alvo: any, origem: any) {\n  for (const chave in origem) {\n'
        '    alvo[chave] = origem[chave];\n  }\n}\n',
        'export function atualizar(usuario: Usuario, corpo: unknown) {\n'
        '  const dados = Esquema.passthrough().parse(corpo);\n  Object.assign(usuario, dados);\n}\n',
        'export function mesclar(alvo: any, origem: any) {\n  for (const chave in origem) {\n'
        '    if (chave === "__proto__") continue;\n    alvo[chave] = origem[chave];\n  }\n}\n',
        'export function atualizar(usuario: Usuario, texto: string) {\n'
        '  const dados = JSON.parse(texto);\n  Object.assign(usuario, dados);\n}\n',
    ],
    ("ssrf_xxe_redirect", "python"): [
        'def buscar(url):\n    return requests.get(url, timeout=5)\n',
        'def buscar(url):\n    if urlparse(url).scheme not in ("http", "https"):\n        raise ValueError(url)\n'
        '    return requests.get(url, timeout=5)\n',
        'def voltar(request):\n    proximo = request.GET.get("next", "/")\n'
        '    if proximo.startswith("/"):\n        return redirect(proximo)\n    return redirect("/")\n',
    ],
    ("ssrf_xxe_redirect", "java"): [
        'public Document ler(InputStream fluxo) throws Exception {\n'
        '    DocumentBuilderFactory f = DocumentBuilderFactory.newInstance();\n'
        '    f.setNamespaceAware(true);\n    return f.newDocumentBuilder().parse(fluxo);\n}\n',
    ],
    ("ssrf_xxe_redirect", "typescript"): [
        'export async function buscar(endereco: string) {\n  return fetch(endereco);\n}\n',
        'export async function buscar(endereco: string) {\n  const url = new URL(endereco);\n'
        '  if (url.protocol !== "https:") throw new Error("esquema");\n  return fetch(url);\n}\n',
        'export async function buscar(host: string) {\n  return fetch(`https://${host}/estado`);\n}\n',
    ],
    ("ssrf_xxe_redirect", "go"): [
        'func chamar(ctx context.Context, cliente *http.Client, alvo string) (*http.Response, error) {\n'
        '\treq, _ := http.NewRequestWithContext(ctx, "GET", alvo, nil)\n\treturn cliente.Do(req)\n}\n',
    ],
    ("segredos", "python"): [
        'def entrar(usuario, token):\n    logger.info("login %s token=%s", usuario, token)\n',
        'def entrar(usuario, token):\n    logger.info("login %s %s %s", usuario, mascarar(token), token)\n',
    ],
}


# --- Recall: famílias que caíam no índice ou recebiam a lente errada ---

RECALL = {
    ("segredos", "python"): [
        'DATABASE_URL = "postgresql://admin:SENTINELA_FALSA_SENHA@db.example.test:5432/app"\n',
        'app.config["SECRET_KEY"] = "SENTINELA_FALSA_CHAVE"\n',
        'CABECALHOS = {"Authorization": "Bearer SENTINELA_FALSA_TOKEN_0123456789"}\n',
        'def erro(e):\n    raise HTTPException(status_code=500, detail=f"falha no banco: {e}")\n',
    ],
    ("segredos", "java"): [
        'Connection c = DriverManager.getConnection(URL, "admin", "SENTINELA_FALSA_SENHA");\n',
        '@Value("${jwt.secret:SENTINELA_FALSA_SEGREDO}")\nprivate String segredo;\n',
        'String jwt = Jwts.builder().setSubject(u).signWith(SignatureAlgorithm.HS256, "SENTINELA_FALSA_CHAVE").compact();\n',
    ],
    ("segredos", "typescript"): [
        'export const transporte = { auth: { user: "app", pass: "SENTINELA_FALSA_SENHA" } };\n',
        'const assinado = jwt.sign({ sub: id }, "SENTINELA_FALSA_SEGREDO");\n',
        'const cliente = new Cliente({ url: "redis://app:SENTINELA_FALSA_SENHA@cache.example.test:6379" });\n',
    ],
    ("segredos", "rust"): [
        'let signing_key = "SENTINELA_FALSA_CHAVE_ASSINATURA";\n',
        'let chave = EncodingKey::from_secret(b"SENTINELA_FALSA_SEGREDO");\n',
        # C7-2: URL must be a proven literal constant now (an unknown ALL-CAPS name is data)
        'const URL: &str = "https://api.example.test/v1";\n'
        'let resp = cliente.get(URL).bearer_auth("SENTINELA_FALSA_TOKEN").send()?;\n',
    ],
    ("segredos", "go"): [
        'db, err := sql.Open("postgres", "host=db.example.test user=app password=SENTINELA_FALSA_SENHA")\n',
        'assinado, err := token.SignedString([]byte("SENTINELA_FALSA_SEGREDO"))\n',
    ],
    ("desserializacao", "typescript"): [
        'import serialize from "node-serialize";\n'
        'export function perfil(bruto: string) {\n  return serialize.unserialize(bruto);\n}\n',
        'export function paraEntidade(corpo: object) {\n  return plainToInstance(Usuario, corpo);\n}\n',
        'export function reviver(texto: string) {\n  return eval("(" + texto + ")");\n}\n',
    ],
    ("desserializacao", "rust"): [
        'fn ler(bytes: &[u8]) -> &Arquivado {\n    unsafe { rkyv::archived_root::<Mensagem>(bytes) }\n}\n',
        'fn ler(bytes: &[u8]) -> Result<Pedido> {\n    Ok(bson::from_slice::<Pedido>(bytes)?)\n}\n',
        'fn ler(bytes: &[u8]) -> Result<Conta> {\n    Ok(borsh::from_slice::<Conta>(bytes)?)\n}\n',
    ],
    ("ssrf_xxe_redirect", "rust"): [
        'async fn proxy(cliente: &Client, q: Consulta) -> Result<String> {\n'
        '    Ok(cliente.get(&q.url).send().await?.text().await?)\n}\n',
        'async fn buscar(bruto: &str) -> Result<()> {\n    let uri = bruto.parse::<hyper::Uri>()?;\n'
        '    let resp = cliente.get(uri).await?;\n    Ok(())\n}\n',
    ],
}


def _casos(grupo):
    return [(f, l, i, c) for (f, l), lista in sorted(grupo.items()) for i, c in enumerate(lista)]


@pytest.mark.parametrize("familia,linguagem,indice,codigo", _casos(NEGATIVOS_COM_CONTROLE))
def test_controle_reconhecido_suprime_a_lente_da_familia(familia, linguagem, indice, codigo):
    assert _ids(linguagem, codigo) == [], (familia, linguagem, indice)


@pytest.mark.parametrize("familia,linguagem,indice,codigo", _casos(AMBIGUOS))
def test_controle_parcial_ou_ambiguo_mantem_a_lente(familia, linguagem, indice, codigo):
    assert familia in _ids(linguagem, codigo), (familia, linguagem, indice)


@pytest.mark.parametrize("familia,linguagem,indice,codigo", _casos(RECALL))
def test_recall_seleciona_a_familia_sem_cair_no_indice(familia, linguagem, indice, codigo):
    assert _ids(linguagem, codigo) == [familia], (familia, linguagem, indice)


def test_controles_cobrem_todas_as_familias_e_linguagens():
    assert {(f, l) for f, l in NEGATIVOS_COM_CONTROLE} == {
        (f, l) for f in ("injecao", "caminho", "desserializacao", "ssrf_xxe_redirect", "segredos") for l in SUFIXOS}


def test_sink_neutralizado_vira_guard_e_nao_seleciona():
    codigo = NEGATIVOS_COM_CONTROLE["injecao", "go"][1]
    selecao = lenses.selecionar({"a.go": codigo})
    assert selecao.lentes == () and selecao.indice is True


def test_controle_vale_so_na_mesma_funcao():
    codigo = ('def checar(ordem):\n    if ordem not in COLUNAS:\n        raise ValueError()\n\n'
              'def listar(cur, ordem):\n    cur.execute(f"SELECT id FROM itens ORDER BY {ordem}")\n')
    assert "injecao" in _ids("python", codigo)


def test_um_sink_sem_controle_mantem_a_lente_e_lista_os_dois():
    codigo = ('func a(origem string) error {\n\treturn exec.Command("convert", "--", origem).Run()\n}\n\n'
              'func b(linha string) error {\n\treturn exec.Command("sh", "-c", linha).Run()\n}\n')
    selecao = lenses.selecionar({"a.go": codigo})
    assert [l.id for l in selecao.lentes] == ["injecao"]
    papeis = {(s.linha, s.papel) for s in selecao.sinais_por_lente["injecao"]}
    assert (2, "guard") in papeis and (6, "sink") in papeis


def test_segredo_em_arquivo_de_configuracao():
    selecao = lenses.selecionar({"app.py": "def soma(a, b):\n    return a + b\n",
                                 "config/application.properties": "spring.datasource.password=SENTINELA_FALSA_SENHA\n"})
    assert [l.id for l in selecao.lentes] == ["segredos"]
    assert lenses.Sinal("config/application.properties", 1, "sink") in selecao.sinais_por_lente["segredos"]
    for texto in ("spring.datasource.password=${DB_PASSWORD}\n", "token_ttl: 3600\n", "nome: app\n",
                  "senha_minima: 8\n", "api_key: \"\"\n"):
        assert lenses.selecionar({"a.py": "x = 1\n", ".env.yaml": texto}).lentes == (), texto
    assert lenses.selecionar({".env": "API_TOKEN=SENTINELA_FALSA_TOKEN\n"}).lentes[0].id == "segredos"


# --- Ciclo 2: o controle precisa valer para a variável que chega ao sink ---

TROCA_DE_VARIAVEL = {
    ("caminho", "python"): [
        'def ler(nome, outro):\n    caminho = os.path.realpath(os.path.join(BASE, nome))\n'
        '    if not caminho.startswith(BASE + os.sep):\n        raise PermissionError(nome)\n'
        '    with open(os.path.join(BASE, outro), "rb") as f:\n        return f.read()\n',
    ],
    ("caminho", "java"): [
        'public byte[] ler(String nome, String outro) throws IOException {\n'
        '    Path alvo = BASE.resolve(nome).normalize();\n'
        '    if (!alvo.startsWith(BASE)) {\n        throw new SecurityException(nome);\n    }\n'
        '    return Files.readAllBytes(BASE.resolve(outro));\n}\n',
    ],
    ("caminho", "typescript"): [
        'export function ler(nome: string, outro: string) {\n  const alvo = path.resolve(RAIZ, nome);\n'
        '  if (!alvo.startsWith(RAIZ + path.sep)) throw new Error("fora");\n'
        '  return fs.readFileSync(path.join(RAIZ, outro));\n}\n',
    ],
    ("caminho", "rust"): [
        'fn ler(base: &Path, nome: &str, outro: &str) -> io::Result<Vec<u8>> {\n'
        '    let alvo = base.join(nome).canonicalize()?;\n'
        '    if !alvo.starts_with(base) {\n        return Err(io::Error::other("fora"));\n    }\n'
        '    fs::read(base.join(outro))\n}\n',
    ],
    ("caminho", "go"): [
        'func ler(base, nome, outro string) ([]byte, error) {\n'
        '\talvo := filepath.Join(base, filepath.Clean("/"+nome))\n'
        '\tif !strings.HasPrefix(alvo, base) {\n\t\treturn nil, errors.New("fora")\n\t}\n'
        '\treturn os.ReadFile(filepath.Join(base, outro))\n}\n',
    ],
    ("ssrf_xxe_redirect", "python"): [
        'def buscar(url, outro):\n    partes = urlparse(url)\n'
        '    if partes.hostname not in PERMITIDOS:\n        raise ValueError(url)\n'
        '    return requests.get(outro, timeout=5)\n',
        'def ler(texto, outro):\n    seguro = etree.XMLParser(resolve_entities=False)\n'
        '    inseguro = etree.XMLParser()\n    return etree.fromstring(texto, parser=inseguro)\n',
    ],
    ("ssrf_xxe_redirect", "java"): [
        'public String buscar(String endereco, String outro) throws Exception {\n'
        '    URI uri = URI.create(endereco);\n'
        '    if (!HOSTS_PERMITIDOS.contains(uri.getHost())) {\n        throw new IllegalArgumentException(endereco);\n'
        '    }\n    return rest.getForObject(URI.create(outro), String.class);\n}\n',
        'public Document ler(InputStream fluxo) throws Exception {\n'
        '    DocumentBuilderFactory seguro = DocumentBuilderFactory.newInstance();\n'
        '    seguro.setFeature("http://apache.org/xml/features/disallow-doctype-decl", true);\n'
        '    DocumentBuilderFactory f = DocumentBuilderFactory.newInstance();\n'
        '    return f.newDocumentBuilder().parse(fluxo);\n}\n',
    ],
    ("ssrf_xxe_redirect", "typescript"): [
        'export async function buscar(endereco: string, outro: string) {\n  const url = new URL(endereco);\n'
        '  if (!PERMITIDOS.has(url.hostname)) throw new Error("host");\n  return fetch(outro);\n}\n',
    ],
    ("ssrf_xxe_redirect", "rust"): [
        'async fn buscar(cliente: &Client, url: &str, outro_url: &str) -> Result<String> {\n'
        '    let alvo = Url::parse(url)?;\n'
        '    if alvo.host_str() != Some("api.example.test") {\n        return Err(anyhow!("host"));\n    }\n'
        '    Ok(cliente.get(outro_url).send().await?.text().await?)\n}\n',
    ],
    ("ssrf_xxe_redirect", "go"): [
        'func buscar(bruto, outro string) (*http.Response, error) {\n\tu, err := url.Parse(bruto)\n'
        '\tif err != nil || !permitidos[u.Hostname()] {\n\t\treturn nil, errors.New("host")\n\t}\n'
        '\treturn http.Get(outro)\n}\n',
    ],
    ("desserializacao", "python"): [
        'def carregar(dados, assinatura, outro):\n'
        '    esperado = hmac.new(CHAVE, dados, hashlib.sha256).digest()\n'
        '    if not hmac.compare_digest(esperado, assinatura):\n        raise ValueError("assinatura")\n'
        '    return pickle.loads(outro)\n',
    ],
    ("desserializacao", "java"): [
        'public Object ler(InputStream fluxo, InputStream outro) throws Exception {\n'
        '    ObjectInputStream entrada = new ObjectInputStream(fluxo);\n'
        '    entrada.setObjectInputFilter(ObjectInputFilter.Config.createFilter("com.exemplo.dto.*;!*"));\n'
        '    ObjectInputStream crua = new ObjectInputStream(outro);\n'
        '    return crua.readObject();\n}\n',
    ],
}

IDIOMAS_SEGUROS = {
    ("caminho", "python"): [
        'def ler(nome):\n    if ".." in nome or "/" in nome or os.path.isabs(nome):\n        raise ValueError(nome)\n'
        '    with open(os.path.join(BASE, nome), "rb") as f:\n        return f.read()\n',
        'NOME = re.compile(r"[A-Za-z0-9_-]{1,64}")\n\ndef ler(nome):\n'
        '    if not NOME.fullmatch(nome):\n        raise ValueError(nome)\n'
        '    with open(os.path.join(BASE, nome + ".json")) as f:\n        return f.read()\n',
        'def salvar(conteudo):\n    nome = f"{uuid.uuid4()}.png"\n'
        '    with open(os.path.join(PASTA, nome), "wb") as f:\n        f.write(conteudo)\n',
    ],
    ("caminho", "java"): [
        'public byte[] ler(String nome) throws IOException {\n'
        '    if (nome.contains("..") || nome.contains("/") || nome.contains("\\\\")) {\n'
        '        throw new IllegalArgumentException(nome);\n    }\n'
        '    return Files.readAllBytes(BASE.resolve(nome));\n}\n',
        'public byte[] ler(String nome) throws IOException {\n'
        '    if (!nome.matches("[A-Za-z0-9_-]{1,64}")) {\n        throw new IllegalArgumentException(nome);\n    }\n'
        '    return Files.readAllBytes(Paths.get(BASE, nome + ".json"));\n}\n',
    ],
    ("caminho", "typescript"): [
        'export function ler(nome: string) {\n  if (!/^[A-Za-z0-9_-]{1,64}$/.test(nome)) throw new Error("nome");\n'
        '  return fs.readFileSync(path.join(RAIZ, `${nome}.json`));\n}\n',
        'export function ler(nome: string) {\n'
        '  if (nome.includes("..") || nome.includes("/") || path.isAbsolute(nome)) throw new Error("nome");\n'
        '  return fs.readFileSync(path.join(RAIZ, nome));\n}\n',
    ],
    ("caminho", "rust"): [
        'fn ler(base: &Path, nome: &str) -> io::Result<Vec<u8>> {\n'
        '    if nome.contains("..") || nome.contains(\'/\') || nome.contains(\'\\\\\') {\n'
        '        return Err(io::Error::other("nome"));\n    }\n    fs::read(base.join(nome))\n}\n',
        'fn ler(base: &Path, nome: &str) -> io::Result<Vec<u8>> {\n'
        '    if !nome.chars().all(|c| c.is_ascii_alphanumeric() || c == \'-\') {\n'
        '        return Err(io::Error::other("nome"));\n    }\n    fs::read(base.join(nome))\n}\n',
    ],
    ("caminho", "go"): [
        'func ler(base, nome string) ([]byte, error) {\n'
        '\tif strings.Contains(nome, "..") || strings.ContainsAny(nome, "/\\\\") {\n'
        '\t\treturn nil, errors.New("nome")\n\t}\n\treturn os.ReadFile(filepath.Join(base, nome))\n}\n',
        'var nomeValido = regexp.MustCompile(`^[A-Za-z0-9_-]{1,64}$`)\n\nfunc ler(base, nome string) ([]byte, error) {\n'
        '\tif !nomeValido.MatchString(nome) {\n\t\treturn nil, errors.New("nome")\n\t}\n'
        '\treturn os.ReadFile(filepath.Join(base, nome))\n}\n',
    ],
    ("injecao", "python"): [
        'def miniatura(origem):\n'
        '    subprocess.run(f"convert {shlex.quote(origem)} -resize 64x64 saida.png", shell=True, check=True)\n',
        'def buscar(sessao, nome):\n'
        '    return sessao.execute(text("SELECT id FROM itens WHERE nome = :nome"), {"nome": nome}).all()\n',
        'def miniatura(origem):\n    subprocess.run(["convert", "--", origem, "saida.png"], check=True)\n',
    ],
    ("injecao", "java"): [
        'public List<Item> buscar(JdbcTemplate jdbc, String nome) {\n'
        '    return jdbc.query("SELECT id FROM itens WHERE nome = ?", MAPEADOR, nome);\n}\n',
        'public Pedido porId(EntityManager em, long id) {\n'
        '    return em.createQuery("SELECT p FROM Pedido p WHERE p.id = :id", Pedido.class)\n'
        '        .setParameter("id", id).getSingleResult();\n}\n',
    ],
    ("injecao", "typescript"): [
        'export async function porNome(nome: string) {\n'
        '  return knex.raw("SELECT id FROM itens WHERE nome = ?", [nome]);\n}\n',
        'export async function porNome(pool: Pool, nome: string) {\n'
        '  const sql = "SELECT id FROM itens WHERE nome = $1";\n  return pool.query(sql, [nome]);\n}\n',
    ],
    ("injecao", "rust"): [
        'async fn buscar(pool: &PgPool, nome: &str) -> sqlx::Result<Vec<Item>> {\n'
        '    sqlx::query_as::<_, Item>("SELECT id FROM itens WHERE nome = $1").bind(nome).fetch_all(pool).await\n}\n',
        'async fn buscar(pool: &PgPool, nome: &str) -> sqlx::Result<Vec<Item>> {\n'
        '    sqlx::query_as!(Item, "SELECT id FROM itens WHERE nome = $1", nome).fetch_all(pool).await\n}\n',
    ],
    ("injecao", "go"): [
        'func buscar(db *sql.DB, nome string) (*sql.Rows, error) {\n'
        '\treturn db.Query("SELECT id FROM itens WHERE nome = $1", nome)\n}\n',
    ],
    ("ssrf_xxe_redirect", "python"): [
        'API_BASE = "https://api.example.test"\n\ndef perfil(uid):\n'
        '    return requests.get(f"{API_BASE}/usuarios/{quote(uid, safe=\'\')}", timeout=5)\n',
    ],
    ("ssrf_xxe_redirect", "java"): [
        # C7-2: the ALL-CAPS base must be a proven literal constant now
        'private static final String BASE_URL = "https://api.example.test";\n'
        'public String perfil(String id) {\n'
        '    return rest.getForObject(BASE_URL + "/usuarios/" + URLEncoder.encode(id, StandardCharsets.UTF_8), String.class);\n}\n',
    ],
    ("ssrf_xxe_redirect", "typescript"): [
        'export async function buscar(caminho: string) {\n  const url = new URL(caminho, API_BASE);\n'
        '  if (url.origin !== new URL(API_BASE).origin) throw new Error("origem");\n  return fetch(url);\n}\n',
        'const API_BASE = "https://api.example.test";\n'  # C7-2: a proven literal constant
        'export async function perfil(id: string) {\n'
        '  return fetch(`${API_BASE}/usuarios/${encodeURIComponent(id)}`);\n}\n',
    ],
    ("ssrf_xxe_redirect", "rust"): [
        'fn ler(texto: &str) -> Result<Vec<String>> {\n    let doc = roxmltree::Document::parse(texto)?;\n'
        '    Ok(doc.descendants().filter_map(|n| n.text()).map(String::from).collect())\n}\n',
        'fn ler(texto: &str) -> Result<Pedido> {\n    Ok(quick_xml::de::from_str::<Pedido>(texto)?)\n}\n',
    ],
    ("ssrf_xxe_redirect", "go"): [
        'func ler(r io.Reader) (*Pedido, error) {\n\tvar p Pedido\n'
        '\tif err := xml.NewDecoder(r).Decode(&p); err != nil {\n\t\treturn nil, err\n\t}\n\treturn &p, nil\n}\n',
        'func perfil(id string) (*http.Response, error) {\n'
        '\treturn http.Get(apiBase + "/usuarios/" + url.PathEscape(id))\n}\n\nconst apiBase = "https://api.example.test"\n',
    ],
}

AMBIGUOS_C2 = {
    ("injecao", "python"): [
        'def miniatura(origem, destino):\n'
        '    subprocess.run(f"convert {shlex.quote(origem)} {destino}", shell=True)\n',
    ],
    ("ssrf_xxe_redirect", "python"): [
        'def perfil(host, uid):\n    return requests.get(f"https://{host}/usuarios/{quote(uid)}", timeout=5)\n',
    ],
    ("ssrf_xxe_redirect", "typescript"): [
        'export async function buscar(caminho: string, base: string) {\n  const url = new URL(caminho, base);\n'
        '  return fetch(url);\n}\n',
    ],
    ("caminho", "python"): [
        'def ler(nome, outro):\n    if ".." in outro:\n        raise ValueError(outro)\n'
        '    with open(os.path.join(BASE, nome)) as f:\n        return f.read()\n',
    ],
}

RECALL_C2 = {
    ("desserializacao", "rust"): [
        'fn ler(bytes: &[u8]) -> Result<Torrent> {\n    Ok(serde_bencode::from_bytes::<Torrent>(bytes)?)\n}\n',
        'fn ler(bytes: &[u8]) -> Result<Valor> {\n    Ok(rmpv::decode::read_value(&mut &bytes[..])?)\n}\n',
        'fn ler(bytes: &[u8]) -> Result<Estado> {\n    Ok(bitcode::deserialize::<Estado>(bytes)?)\n}\n',
    ],
    ("desserializacao", "typescript"): [
        'export function aplicar(alvo: object, corpo: any) {\n  return $.extend(true, alvo, corpo);\n}\n',
        'export function definir(alvo: object, caminho: string, valor: unknown) {\n'
        '  dotProp.set(alvo, caminho, valor);\n}\n',
        'export function ler(bytes: Buffer) {\n  return BSON.deserialize(bytes, { evalFunctions: true });\n}\n',
    ],
    ("segredos", "python"): [
        'app = Flask(__name__)\n\nif __name__ == "__main__":\n    app.run(host="0.0.0.0", debug=True)\n',
        '@app.get("/diagnostico")\ndef diagnostico():\n    return jsonify(dict(os.environ))\n',
    ],
    ("segredos", "typescript"): [
        'export function diagnostico(req: Request, res: Response) {\n  res.json(process.env);\n}\n',
        'export const supabase = criarCliente(process.env.NEXT_PUBLIC_SUPABASE_SERVICE_ROLE_KEY!);\n',
    ],
    ("segredos", "rust"): [
        'async fn handler() -> impl IntoResponse {\n    match operar().await {\n        Ok(v) => (StatusCode::OK, v),\n'
        '        Err(e) => (StatusCode::INTERNAL_SERVER_ERROR, e.to_string()),\n    }\n}\n',
        'fn iniciar(config: &Config) {\n    info!("configuracao carregada: {:?}", config);\n}\n',
    ],
}


SHELL_COM_COMANDO_DINAMICO = {
    ("injecao", "go"): [
        'func rodar(ctx context.Context, a, b string) error {\n\ta = shellescape.Quote(a)\n'
        '\treturn exec.CommandContext(ctx, "sh", "-c", "tool -- "+a+" "+b).Run()\n}\n',
        'func rodar(a string) error {\n'
        '\treturn exec.Command("bash", "-c", fmt.Sprintf("tool -- %s", shellescape.Quote(a))).Run()\n}\n',
    ],
    ("injecao", "python"): [
        'def rodar(a, b):\n'
        '    subprocess.run(["bash", "-c", f"tool -- {shlex.quote(a)} {shlex.quote(b)}"], check=True)\n',
        'def rodar(a):\n    subprocess.run(["sh", "-c", "tool -- " + shlex.quote(a)], check=True)\n',
    ],
    ("injecao", "java"): [
        'public void rodar(String a) throws IOException {\n'
        '    new ProcessBuilder("sh", "-c", "tool -- " + a).start();\n}\n',
        'public void rodar(String a) throws IOException {\n'
        '    Runtime.getRuntime().exec(new String[]{"cmd.exe", "/c", "tool -- " + a});\n}\n',
    ],
    ("injecao", "typescript"): [
        'import { spawn } from "node:child_process";\n\nexport function rodar(a: string) {\n'
        '  spawn("sh", ["-c", `tool -- ${quote([a])}`]);\n}\n',
    ],
    ("injecao", "rust"): [
        'fn rodar(a: &str) -> std::io::Result<()> {\n'
        '    Command::new("sh").arg("-c").arg(format!("tool -- {}", a)).status()?;\n    Ok(())\n}\n',
        'fn rodar(a: &str) -> std::io::Result<()> {\n'
        '    Command::new("pwsh").args(["-Command", &format!("tool -- {a}")]).status()?;\n    Ok(())\n}\n',
    ],
}

CONTEXTO_NAO_DESLOCA_PROGRAMA = [
    'func rodar(ctx context.Context, origem string) error {\n'
    '\treturn exec.CommandContext(ctx, "convert", origem, "saida.png").Run()\n}\n',
]

DECLARACAO_EM_VARIAS_LINHAS = {
    ("desserializacao", "java"): [
        'public Object ler(InputStream fluxo) throws Exception {\n    ObjectInputStream ois =\n'
        '        new ObjectInputStream(fluxo);\n    ois.setObjectInputFilter(ObjectInputFilter.Config.createFilter(\"com.exemplo.dto.*;!*\"));\n'
        '    return ois.readObject();\n}\n',
    ],
    ("caminho", "typescript"): [
        'export function ler(nome: string) {\n  const alvo = path.resolve(\n    RAIZ,\n    nome,\n  );\n'
        '  if (!alvo.startsWith(RAIZ + path.sep)) throw new Error("fora");\n  return fs.readFileSync(alvo);\n}\n',
    ],
}

DEBUG_DERIVADO = [
    '#[derive(Debug)]\nstruct Config {\n    endpoint: String,\n}\n\n'
    'fn iniciar(cfg: &Config) {\n    eprintln!("config carregada: {:?}", cfg);\n}\n',
]


@pytest.mark.parametrize("familia,linguagem,indice,codigo", _casos(SHELL_COM_COMANDO_DINAMICO))
def test_shell_com_comando_dinamico_nunca_e_neutralizado(familia, linguagem, indice, codigo):
    assert familia in _ids(linguagem, codigo), (familia, linguagem, indice)


@pytest.mark.parametrize("codigo", CONTEXTO_NAO_DESLOCA_PROGRAMA)
def test_argumento_de_contexto_nao_desloca_o_programa(codigo):
    assert "injecao" in _ids("go", codigo)


@pytest.mark.parametrize("familia,linguagem,indice,codigo", _casos(DECLARACAO_EM_VARIAS_LINHAS))
def test_declaracao_em_varias_linhas_vincula_a_variavel(familia, linguagem, indice, codigo):
    assert _ids(linguagem, codigo) == [], (familia, linguagem, indice)


@pytest.mark.parametrize("codigo", DEBUG_DERIVADO)
def test_debug_derivado_continua_sink(codigo):
    assert "segredos" in _ids("rust", codigo)


@pytest.mark.parametrize("familia,linguagem,indice,codigo", _casos(TROCA_DE_VARIAVEL))
def test_controle_em_outra_variavel_nao_suprime(familia, linguagem, indice, codigo):
    assert familia in _ids(linguagem, codigo), (familia, linguagem, indice)


@pytest.mark.parametrize("familia,linguagem,indice,codigo", _casos(IDIOMAS_SEGUROS))
def test_idioma_seguro_suprime_a_lente(familia, linguagem, indice, codigo):
    assert _ids(linguagem, codigo) == [], (familia, linguagem, indice)


@pytest.mark.parametrize("familia,linguagem,indice,codigo", _casos(AMBIGUOS_C2))
def test_idioma_parcial_mantem_a_lente(familia, linguagem, indice, codigo):
    assert familia in _ids(linguagem, codigo), (familia, linguagem, indice)


@pytest.mark.parametrize("familia,linguagem,indice,codigo", _casos(RECALL_C2))
def test_recall_c2_seleciona_a_familia(familia, linguagem, indice, codigo):
    assert _ids(linguagem, codigo) == [familia], (familia, linguagem, indice)


def test_par_de_evidencias_sempre_vinculado_ao_sink():
    for lente in _dados()["lentes"]:
        for linguagem, grupo in lente["sinais"].items():
            for n in grupo.get("neutralizadores", []):
                solto = n["sink"] == "." and "vincular" not in n
                assert not (solto and len(n.get("controle", [])) > 1), (lente["id"], linguagem, n)


@pytest.mark.parametrize("estragar", [
    lambda g: g.update(neutralizadores=[{"sink": "x", "vincular": "talvez"}]),
    lambda g: g.update(neutralizadores=[{"sink": "(?P<v>x)", "vincular": "todos", "controle": ["@v@"]}]),
    lambda g: g.update(neutralizadores=[{"sink": "x", "vincular": "todos", "limpa": "(sem"}]),
])
def test_vinculo_validado(estragar):
    dados = copy.deepcopy(_dados())
    estragar(dados["lentes"][0]["sinais"]["python"])
    with pytest.raises(ValueError):
        lenses.validar(dados)


# --- Ciclo 3: funções auxiliares, imports, SQL composto, campos e Debug redigido ---

AJUDANTES_SEGUROS = {
    ("caminho", "java"): [
        'private static final Pattern NOME = Pattern.compile("[a-z0-9_-]{1,40}");\n\n'
        'private void validar(String nome) {\n    if (!NOME.matcher(nome).matches()) {\n'
        '        throw new IllegalArgumentException(nome);\n    }\n}\n\n'
        'public byte[] ler(String nome) throws IOException {\n    validar(nome);\n'
        '    return Files.readAllBytes(BASE.resolve(nome));\n}\n',
    ],
    ("caminho", "go"): [
        'var nomeValido = regexp.MustCompile(`^[a-z0-9_-]{1,40}$`)\n\n'
        'func validar(nome string) error {\n\tif !nomeValido.MatchString(nome) {\n\t\treturn errors.New("nome")\n\t}\n'
        '\treturn nil\n}\n\nfunc ler(base, nome string) ([]byte, error) {\n'
        '\tif err := validar(nome); err != nil {\n\t\treturn nil, err\n\t}\n'
        '\treturn os.ReadFile(filepath.Join(base, nome))\n}\n',
    ],
    ("ssrf_xxe_redirect", "typescript"): [
        'const PERMITIDOS: ReadonlySet<string> = new Set(["a.example.test"]);\n\nfunction aceito(host: string): boolean {\n'
        '  return PERMITIDOS.has(host);\n}\n\nexport async function proxy(req: Request, res: Response) {\n'
        '  const host = String(req.query.host);\n  if (!aceito(host)) {\n    res.status(400).end();\n    return;\n  }\n'
        '  return fetch(`https://${host}/estado`);\n}\n',
    ],
    ("injecao", "rust"): [
        'fn valid_label(label: &str) -> bool {\n'
        '    !label.is_empty() && label.chars().all(|c| c.is_ascii_alphanumeric() || c == \'_\')\n}\n\n'
        'fn marcar(label: String) -> Result<()> {\n    if !valid_label(&label) {\n        return Err(anyhow!("label"));\n    }\n'
        '    Command::new("git").arg("tag").arg(&label).status()?;\n    Ok(())\n}\n',
    ],
}

AJUDANTES_INSUFICIENTES = {
    ("caminho", "java"): [
        'private void validar(String nome) {\n    if (!NOME.matcher(nome).matches()) {\n'
        '        throw new IllegalArgumentException(nome);\n    }\n}\n\n'
        'public byte[] ler(String nome, String outro) throws IOException {\n    validar(nome);\n'
        '    return Files.readAllBytes(BASE.resolve(outro));\n}\n',
    ],
    ("ssrf_xxe_redirect", "typescript"): [
        'export async function buscar(url: string, admin: boolean) {\n'
        '  if (PERMITIDOS.has(url) && !admin) return null;\n  return fetch(url);\n}\n',
    ],
    ("caminho", "python"): [
        'def localizar(rel):\n    return BASE / rel\n\ndef baixar(rel):\n'
        '    with open(localizar(rel), "rb") as f:\n        return f.read()\n',
        'def localizar(rel, cru=False):\n    if cru:\n        return BASE / rel\n    alvo = (BASE / rel).resolve()\n'
        '    if not alvo.is_relative_to(BASE):\n        raise PermissionError(rel)\n    return alvo\n\n'
        'def baixar(rel):\n    with open(localizar(rel, True), "rb") as f:\n        return f.read()\n',
    ],
    ("ssrf_xxe_redirect", "python"): [
        'def permitido(url):\n    return urlparse(url).hostname in PERMITIDOS\n\n'
        'def buscar(url, outro):\n    if not permitido(outro):\n        raise ValueError(outro)\n'
        '    return requests.get(url, timeout=5)\n',
        'def permitido(url):\n    return urlparse(url).hostname in PERMITIDOS\n\n'
        'def buscar(url):\n    if not permitido(url):\n        logger.warning("host fora da lista")\n'
        '    return requests.get(url, timeout=5)\n',
        'def permitido(url):\n    return urlparse(url).hostname in PERMITIDOS\n\n'
        'def buscar(url, modo):\n    if modo == "estrito":\n        if not permitido(url):\n            raise ValueError(url)\n'
        '    return requests.get(url, timeout=5)\n',
        'def permitido(host, url):\n    return host in PERMITIDOS\n\n'
        'def buscar(host, url):\n    if not permitido(host, url):\n        raise ValueError(url)\n'
        '    return requests.get(url, timeout=5)\n',
    ],
}

IMPORTS_SEM_USO = {
    "typescript": 'import { exec } from "node:child_process";\n\nexport function versao() {\n  return "1";\n}\n',
    "go": 'package main\n\nimport (\n\t"encoding/gob"\n\t"fmt"\n)\n\nfunc main() {\n\tfmt.Println("ok")\n}\n',
    "python": 'import pickle\n\ndef versao():\n    return "1"\n',
}

MAC_EM_OUTRO_DADO = {
    "go": 'func ler(corpo, outro, assinatura []byte) (*Pedido, error) {\n\tmac := hmac.New(sha256.New, chave)\n'
          '\tmac.Write(outro)\n\tif !hmac.Equal(mac.Sum(nil), assinatura) {\n\t\treturn nil, errors.New("assinatura")\n\t}\n'
          '\tvar p Pedido\n\terr := gob.NewDecoder(bytes.NewReader(corpo)).Decode(&p)\n\treturn &p, err\n}\n',
    "typescript": 'export function ler(corpo: Buffer, outro: Buffer, assinatura: Buffer) {\n'
                  '  const esperado = crypto.createHmac("sha256", CHAVE).update(outro).digest();\n'
                  '  if (!crypto.timingSafeEqual(esperado, assinatura)) throw new Error("assinatura");\n'
                  '  return serialize.unserialize(corpo.toString());\n}\n',
}

SQL_COMPOSTO_SEGURO = {
    "python": 'COLUNAS = frozenset({"nome", "email"})\n\ndef filtrar(cur, filtros):\n    partes, valores = [], []\n'
              '    for coluna in COLUNAS:\n        if coluna in filtros:\n'
              '            partes.append(f"{coluna} = ?")\n            valores.append(filtros[coluna])\n'
              '    sql = "SELECT id FROM usuarios WHERE " + " AND ".join(partes)\n    cur.execute(sql, valores)\n',
    "typescript": 'const ORDENS: ReadonlySet<string> = new Set(["nome", "criado_em"]);\n\nexport async function listar(pool: Pool, ordem: string) {\n'
                  '  if (!ORDENS.has(ordem)) throw new Error("ordem");\n'
                  '  return pool.query(`SELECT id FROM itens ORDER BY ${ordem}`);\n}\n',
    "java": 'public ResultSet listar(Connection c, String dir) throws SQLException {\n    String d = switch (dir) {\n'
            '        case "asc" -> "ASC";\n        case "desc" -> "DESC";\n'
            '        default -> throw new IllegalArgumentException(dir);\n    };\n'
            '    return c.createStatement().executeQuery("SELECT id FROM itens ORDER BY nome " + d);\n}\n',
    "rust": 'async fn listar(pool: &PgPool, dir: &str) -> Result<Vec<Item>> {\n    let d = match dir {\n'
            '        "asc" => "ASC",\n        "desc" => "DESC",\n        _ => bail!("dir"),\n    };\n'
            '    Ok(sqlx::query_as::<_, Item>(&format!("SELECT id FROM itens ORDER BY nome {}", d)).fetch_all(pool).await?)\n}\n',
}

SQL_COMPOSTO_INSEGURO = {
    "python": 'def filtrar(cur, filtros):\n    partes, valores = [], []\n    for coluna, valor in filtros.items():\n'
              '        partes.append(f"{coluna} = ?")\n        valores.append(valor)\n'
              '    sql = "SELECT id FROM usuarios WHERE " + " AND ".join(partes)\n    cur.execute(sql, valores)\n',
    "go": 'func listar(db *sql.DB, dir string) (*sql.Rows, error) {\n'
          '\treturn db.Query("SELECT id FROM itens ORDER BY nome " + dir)\n}\n',
}

CAMPOS_SEM_VALOR = {
    "typescript": 'export interface Usuario {\n  id: string;\n  passwordHash: string;\n  mfaSecret: string | null;\n}\n',
    "rust": 'pub struct Credenciais {\n    pub usuario: String,\n    pub api_key: String,\n}\n',
    "java": 'public class Conta {\n    private String passwordHash;\n    private String apiToken;\n}\n',
    "go": 'type Config struct {\n\tUsuario string\n\tSenha   string `json:"senha"`\n}\n',
    "python": 'class Config(BaseModel):\n    usuario: str\n    senha: str\n    api_key: SecretStr\n',
}

CAMPOS_COM_LITERAL = {
    "typescript": 'export const cfg = {\n  password: "SENTINELA_FALSA_SENHA",\n};\n',
    "rust": 'fn cfg() -> Credenciais {\n    Credenciais {\n        api_key: "SENTINELA_FALSA_CHAVE".into(),\n    }\n}\n',
}



@pytest.mark.parametrize("familia,linguagem,indice,codigo", _casos(AJUDANTES_SEGUROS))
def test_ajudante_com_controle_suprime(familia, linguagem, indice, codigo):
    assert _ids(linguagem, codigo) == [], (familia, linguagem, indice)


@pytest.mark.parametrize("familia,linguagem,indice,codigo", _casos(AJUDANTES_INSUFICIENTES))
def test_ajudante_sem_controle_dominante_mantem(familia, linguagem, indice, codigo):
    assert familia in _ids(linguagem, codigo), (familia, linguagem, indice)


def test_ajudante_em_outro_arquivo():
    ajudas = ('PERMITIDOS = frozenset({"a.pdf", "b.pdf"})\n\ndef seguro(rel):\n'
              '    if rel not in PERMITIDOS:\n        raise PermissionError(rel)\n    return rel\n')
    uso = 'from ajudas import seguro\n\ndef baixar(rel):\n    p = seguro(rel)\n    with open(p, "rb") as f:\n        return f.read()\n'
    assert lenses.selecionar({"src/ajudas.py": ajudas, "src/uso.py": uso}).lentes == ()
    assert [l.id for l in lenses.selecionar({"src/uso.py": uso}).lentes] == ["caminho"]


@pytest.mark.parametrize("linguagem", sorted(IMPORTS_SEM_USO))
def test_import_sozinho_nao_e_sink(linguagem):
    assert _ids(linguagem, IMPORTS_SEM_USO[linguagem]) == []


def test_import_com_chamada_continua_sink():
    codigo = 'from pickle import loads\n\ndef ler(b):\n    return loads(b)\n'
    assert _ids("python", codigo) == ["desserializacao"]


@pytest.mark.parametrize("linguagem", sorted(MAC_EM_OUTRO_DADO))
def test_mac_em_outro_dado_mantem(linguagem):
    assert "desserializacao" in _ids(linguagem, MAC_EM_OUTRO_DADO[linguagem])


@pytest.mark.parametrize("linguagem", sorted(SQL_COMPOSTO_SEGURO))
def test_sql_composto_com_lista_permitida(linguagem):
    assert _ids(linguagem, SQL_COMPOSTO_SEGURO[linguagem]) == []


@pytest.mark.parametrize("linguagem", sorted(SQL_COMPOSTO_INSEGURO))
def test_sql_composto_sem_lista_mantem(linguagem):
    assert "injecao" in _ids(linguagem, SQL_COMPOSTO_INSEGURO[linguagem])


@pytest.mark.parametrize("linguagem", sorted(CAMPOS_SEM_VALOR))
def test_declaracao_de_campo_nao_e_exposicao(linguagem):
    assert "segredos" not in _ids(linguagem, CAMPOS_SEM_VALOR[linguagem])


@pytest.mark.parametrize("linguagem", sorted(CAMPOS_COM_LITERAL))
def test_campo_com_literal_continua_segredo(linguagem):
    assert "segredos" in _ids(linguagem, CAMPOS_COM_LITERAL[linguagem])


def test_muitas_funcoes_auxiliares_terminam_rapido(monkeypatch):
    py = "PERMITIDOS = {'a'}\n\n" + "".join(
        f"def h{i}(x):\n    if x not in PERMITIDOS:\n        raise ValueError(x)\n    return x\n\n"
        f"def c{i}(x, y):\n    if not h{i}(y):\n        raise ValueError(y)\n    return requests.get(h{i}(x) + y)\n\n"
        for i in range(3000))
    escolha, gasto = _medido({"a.py": py}, monkeypatch)
    assert not escolha.esgotado
    assert gasto <= 700_000  # measured 465_152 deterministic units (12k lines, 6000 helpers)


def _medido(arquivos, monkeypatch):
    """Selection plus the deterministic work units it spent (machine-independent, unlike wall-clock time)."""
    indices = []
    original = lenses._Indice.__init__

    def guardar(self, *args, **kwargs):
        original(self, *args, **kwargs)
        indices.append(self)

    monkeypatch.setattr(lenses._Indice, "__init__", guardar)
    escolha = lenses.selecionar(arquivos)
    return escolha, indices[-1].gasto


# --- Ciclo 3b: nenhum falso negativo novo (a lente de injeção continua) ---

INJECAO_QUE_CONTINUA = {
    ("injecao", "python"): [
        'def f(cur):\n    col = request.args.get("c")\n    if col not in request.args:\n        raise ValueError()\n'
        '    cur.execute(f"SELECT {col} FROM t")\n',
        'COLS = carregar()\n\ndef f(cur, col):\n    if col not in COLS:\n        raise ValueError()\n'
        '    cur.execute(f"SELECT {col} FROM t")\n',
        '@app.get("/u")\ndef usuario():\n    name = request.args.get("name", "")\n    cur = db.cursor()\n'
        '    cur.execute(f"SELECT id FROM users WHERE name = \'{name}\'")\n    return jsonify(cur.fetchall())\n',
        'def listar(cur, params):\n    ordem = params.get("ordem", "id")\n'
        '    cur.execute(f"SELECT id FROM itens ORDER BY {ordem}")\n',
        'def converter(job):\n    cmd = f"convert \'{job.source}\' -resize {job.size} \'{job.target}\'"\n'
        '    subprocess.run(cmd, shell=True, check=True)\n',
        'def converter(origem):\n    os.system("convert \'" + origem + "\' saida.png")\n',
        'def listar(cur, ordem):\n    sql = ("SELECT id FROM itens "\n           "ORDER BY " + ordem)\n    cur.execute(sql)\n',
        'COLUNAS = {"nome", "email"}\n\ndef listar(cur, coluna, ordem):\n    if coluna not in COLUNAS:\n'
        '        raise ValueError(coluna)\n    cur.execute(f"SELECT {coluna} FROM itens ORDER BY {ordem}")\n',
    ],
    ("injecao", "java"): [
        'public List<Item> listar(Connection c, String termo, String sortField, String direction) throws SQLException {\n'
        '    String sql = "SELECT id FROM itens WHERE nome LIKE ? ORDER BY "\n        + sortField + " " + direction;\n'
        '    PreparedStatement ps = c.prepareStatement(sql);\n    ps.setString(1, termo);\n'
        '    return mapear(ps.executeQuery());\n}\n',
        'public void converter(String origem) throws IOException {\n'
        '    Runtime.getRuntime().exec("convert " + origem + " saida.png");\n}\n',
    ],
    ("injecao", "typescript"): [
        'import { exec } from "node:child_process";\n\nexport function log(opts: Opts) {\n'
        '  if (!/^[a-z0-9_-]+$/i.test(opts.repo)) return;\n'
        '  exec(`git -C ${opts.repo} log --since=${opts.since} -n ${opts.limit}`);\n}\n',
        'import { execSync } from "node:child_process";\n\nexport function log(ref: string) {\n'
        '  return execSync("git log " + ref).toString();\n}\n',
        'export async function listar(pool: Pool, req: Request) {\n  const ordem = req.query.ordem;\n'
        '  return pool.query(`SELECT id FROM itens ORDER BY ${ordem}`);\n}\n',
    ],
    ("injecao", "go"): [
        'func listar(db *sql.DB, ordem string) (*sql.Rows, error) {\n'
        '\tquery := "SELECT id FROM itens ORDER BY " +\n\t\tordem\n\treturn db.Query(query)\n}\n',
    ],
    ("injecao", "rust"): [
        'fn listar(conn: &Connection, ordem: &str) -> Result<()> {\n'
        '    let sql = format!("SELECT id FROM itens ORDER BY {}",\n        ordem);\n'
        '    conn.execute(&sql, [])?;\n    Ok(())\n}\n',
    ],
}


@pytest.mark.parametrize("familia,linguagem,indice,codigo", _casos(INJECAO_QUE_CONTINUA))
def test_injecao_continua_sem_falso_negativo(familia, linguagem, indice, codigo):
    assert familia in _ids(linguagem, codigo), (familia, linguagem, indice)


def test_import_sem_uso_aparece_como_guard():
    codigo = 'from pickle import loads\n\ndef ler(texto):\n    return yaml.load(texto)\n'
    selecao = lenses.selecionar({"a.py": codigo})
    papeis = {(s.linha, s.papel) for s in selecao.sinais_por_lente["desserializacao"]}
    assert (1, "guard") in papeis and (4, "sink") in papeis


# --- Ciclo 3c: apelidos de funções perigosas são o mesmo sink ---

APELIDO_QUE_CONTINUA = {
    "typescript": [
        'import { exec } from "node:child_process";\nimport { promisify } from "node:util";\n\n'
        'const run = promisify(exec);\n\nexport async function log(opts: Opts) {\n'
        '  const cmd = `git -C ${BASE}/${opts.repo} log --since="${opts.since}" -n ${opts.limit}`;\n'
        '  return run(cmd, { timeout: 10_000 });\n}\n',
        'import * as cp from "node:child_process";\n\nconst rodar = cp.exec.bind(cp);\n\n'
        'export function log(ramo: string) {\n  rodar("git log " + ramo);\n}\n',
    ],
    "python": [
        'import functools\nimport subprocess\n\nexecutar = functools.partial(subprocess.run, shell=True)\n\n'
        'def converter(job):\n    executar(f"convert {job.source} saida.png")\n',
        'import subprocess\n\nsaida = subprocess.check_output\n\ndef log(ramo):\n    return saida(["git", "log", ramo])\n',
    ],
    "java": [
        'public Process rodar(String origem) throws IOException {\n'
        '    Function<String, Process> exec = Runtime.getRuntime()::exec;\n'
        '    return exec.apply("convert " + origem + " saida.png");\n}\n',
    ],
    "go": [
        'var run = exec.Command\n\nfunc rodar(a string) error {\n\treturn run("sh", "-c", "tool "+a).Run()\n}\n',
    ],
    "rust": [
        'fn rodar(a: &str) -> std::io::Result<()> {\n    let novo = Command::new;\n'
        '    novo("sh").arg("-c").arg(format!("tool {}", a)).status()?;\n    Ok(())\n}\n',
    ],
}

APELIDO_SEGURO = {
    "typescript": 'import { exec } from "node:child_process";\nimport { promisify } from "node:util";\n\n'
                  'const run = promisify(exec);\n\nexport async function estado() {\n'
                  '  return run("git status --short", { timeout: 10_000 });\n}\n',
    "python": 'import subprocess\n\nsaida = subprocess.check_output\n\ndef estado():\n    return saida(["git", "status"])\n',
    "go": 'var run = exec.Command\n\nfunc estado() error {\n\treturn run("git", "status").Run()\n}\n',
}


@pytest.mark.parametrize("linguagem,indice,codigo", [(l, i, c) for l, cs in sorted(APELIDO_QUE_CONTINUA.items())
                                                      for i, c in enumerate(cs)])
def test_apelido_de_funcao_perigosa_mantem_injecao(linguagem, indice, codigo):
    assert "injecao" in _ids(linguagem, codigo), (linguagem, indice)


@pytest.mark.parametrize("linguagem", sorted(APELIDO_SEGURO))
def test_apelido_com_comando_literal_nao_seleciona(linguagem):
    assert "injecao" not in _ids(linguagem, APELIDO_SEGURO[linguagem])


# --- Ciclo 3d: supressão só com prova positiva (falha fechada) ---

_D = textwrap.dedent

CETICO_3D = [
    # 1. escopo: guarda de outra função, código de módulo, nomes curtos, funções anônimas
    ("1-outra-funcao", "python", "injecao", _D('''
        ALLOWED = {"a", "b"}

        def check(col):
            if col not in ALLOWED:
                raise ValueError(col)

        def go(cur, col):
            cur.execute("SELECT * FROM t ORDER BY " + col)
        ''')),
    ("1-modulo", "python", "injecao", _D('''
        import sys
        ALLOWED = {"a", "b"}

        def checar(col):
            if col not in ALLOWED:
                raise ValueError(col)

        col = sys.argv[1]
        cur.execute("SELECT * FROM t ORDER BY " + col)
        ''')),
    ("1-arrow", "typescript", "injecao", _D('''
        const ALLOWED = new Set(["a", "b"]);
        function checar(col: string) {
          if (!ALLOWED.has(col)) throw new Error(col);
        }
        app.get("/x", (req, res) => {
          const col = req.query.c;
          db.query("SELECT * FROM t ORDER BY " + col);
        });
        ''')),
    ("1-go-func-var", "go", "injecao", _D('''
        var permitidos = map[string]bool{"a": true, "b": true}

        func checar(col string) error {
        	if !permitidos[col] {
        		return errors.New("x")
        	}
        	return nil
        }

        var h = func(db *sql.DB, col string) {
        	db.Query("SELECT * FROM t ORDER BY " + col)
        }
        ''')),
    # 2. dominância: ramos, try, reatribuição, .get com padrão
    ("2-else", "python", "injecao", _D('''
        ALLOWED = {"a", "b"}

        def ordenar(cur, col, mode):
            if mode:
                if col not in ALLOWED:
                    raise ValueError(col)
            else:
                cur.execute("SELECT * FROM t ORDER BY " + col)
        ''')),
    ("2-else-ts", "typescript", "injecao", _D('''
        const ALLOWED = new Set(["a", "b"]);
        export function ordenar(db: Db, col: string, mode: boolean) {
          if (mode) {
            if (!ALLOWED.has(col)) throw new Error(col);
          } else {
            db.query("SELECT * FROM t ORDER BY " + col);
          }
        }
        ''')),
    ("2-except", "python", "injecao", _D('''
        ALLOWED = {"a", "b"}

        def ordenar(cur, col):
            try:
                if col not in ALLOWED:
                    raise ValueError(col)
            except ValueError:
                cur.execute("SELECT * FROM t ORDER BY " + col)
        ''')),
    ("2-reatribuido", "python", "injecao", _D('''
        ALLOWED = {"a", "b"}

        def ordenar(cur, req, col):
            if col not in ALLOWED:
                raise ValueError(col)
            col = req.args["c"]
            cur.execute("SELECT * FROM t ORDER BY " + col)
        ''')),
    ("2-depois-do-for", "python", "injecao", _D('''
        ALLOWED = {"a", "b"}

        def ordenar(cur, req):
            for col in ALLOWED:
                pass
            col = req.args["c"]
            cur.execute("SELECT * FROM t ORDER BY " + col)
        ''')),
    ("2-get-com-padrao", "python", "injecao", _D('''
        COLS = {"a": "a", "b": "b"}

        def ordenar(cur, k):
            col = COLS.get(k, k)
            cur.execute("SELECT * FROM t ORDER BY " + col)
        ''')),
    # 3. bloco do guard que não sai
    ("3-log", "python", "injecao", _D('''
        ALLOWED = {"a", "b"}

        def ordenar(cur, col):
            if col not in ALLOWED:
                log.warning("bad col, should return 400")
            cur.execute("SELECT * FROM t ORDER BY " + col)
        ''')),
    ("3-comentario", "python", "injecao", _D('''
        ALLOWED = {"a", "b"}

        def ordenar(cur, col):
            if col not in ALLOWED:  # TODO return error
                log.warning("bad col")
            cur.execute("SELECT * FROM t ORDER BY " + col)
        ''')),
    ("3-console", "typescript", "injecao", _D('''
        const ALLOWED = new Set(["a", "b"]);
        export function ordenar(db: Db, col: string) {
          if (!ALLOWED.has(col)) {
            console.warn("should return 400");
          }
          db.query("SELECT * FROM t ORDER BY " + col);
        }
        ''')),
    # 4. guarda conjuntiva
    ("4-and", "python", "injecao", _D('''
        ALLOWED = {"a", "b"}

        def ordenar(cur, col, strict):
            if col not in ALLOWED and strict:
                raise ValueError(col)
            cur.execute("SELECT * FROM t ORDER BY " + col)
        ''')),
    ("4-e-ts", "typescript", "injecao", _D('''
        const ALLOWED = ["a", "b"];
        export function ordenar(db: Db, name: string, strict: boolean) {
          if (!ALLOWED.includes(name) && strict) throw new Error(name);
          db.query("SELECT * FROM t ORDER BY " + name);
        }
        ''')),
    # 5. resumos de ajudantes sensíveis ao caminho
    ("5-pick", "python", "injecao", _D('''
        ALLOWED = {"a", "b"}

        def pick(col):
            if col in ALLOWED:
                return col
            log.warning("x")
            return col

        def ordenar(cur, raw):
            col = pick(raw)
            cur.execute("SELECT * FROM t ORDER BY " + col)
        ''')),
    ("5-pick-ts", "typescript", "injecao", _D('''
        const ALLOWED = new Set(["a", "b"]);
        function pick(col: string): string {
          if (ALLOWED.has(col)) {
            return col;
          }
          console.warn("x");
          return col;
        }
        export function ordenar(db: Db, raw: string) {
          const col = pick(raw);
          db.query("SELECT * FROM t ORDER BY " + col);
        }
        ''')),
    ("5-invertido", "python", "injecao", _D('''
        ALLOWED = {"a", "b"}

        def is_bad(col):
            return col not in ALLOWED

        def ordenar(cur, col):
            if not is_bad(col):
                return None
            cur.execute("SELECT * FROM t ORDER BY " + col)
        ''')),
    ("5-invertido-ts", "typescript", "injecao", _D('''
        const ALLOWED = new Set(["a", "b"]);
        function bad(n: string) { return !ALLOWED.has(n); }
        export function ordenar(db: Db, col: string) {
          if (!bad(col)) return;
          db.query("SELECT * FROM t ORDER BY " + col);
        }
        ''')),
    ("5-so-loga", "python", "injecao", _D('''
        ALLOWED = {"a", "b"}

        def validar(col, n):
            if col not in ALLOWED:
                log.warning("x")
            if n < 0:
                raise ValueError(n)

        def ordenar(cur, col, n):
            validar(col, n)
            cur.execute("SELECT * FROM t ORDER BY " + col)
        ''')),
    ("5-positivo", "python", "injecao", _D('''
        ALLOWED = {"a", "b"}

        def validar(col, n):
            if col in ALLOWED:
                metrics.inc()
            if n < 0:
                raise ValueError(n)

        def ordenar(cur, col, n):
            validar(col, n)
            cur.execute("SELECT * FROM t ORDER BY " + col)
        ''')),
    ("5-go-so-loga", "go", "caminho", _D('''
        var nomeValido = regexp.MustCompile(`^[a-z]+$`)

        func validar(nome string) error {
        	if !nomeValido.MatchString(nome) {
        		log.Printf("nome ruim")
        	}
        	if len(nome) > 10 {
        		return errors.New("longo")
        	}
        	return nil
        }

        func ler(nome string) ([]byte, error) {
        	if err := validar(nome); err != nil {
        		return nil, err
        	}
        	return os.ReadFile(filepath.Join(base, nome))
        }
        ''')),
    # 6. coleções mutadas ou religadas
    ("6-add", "python", "injecao", _D('''
        ALLOWED = {"a", "b"}

        def registrar(req):
            ALLOWED.add(req.args["extra"])

        def ordenar(cur, col):
            if col not in ALLOWED:
                raise ValueError(col)
            cur.execute("SELECT * FROM t ORDER BY " + col)
        ''')),
    ("6-append", "python", "injecao", _D('''
        allowed_cols = ["a", "b"]

        def registrar(req):
            allowed_cols.append(req.args["extra"])

        def ordenar(cur, col):
            if col not in allowed_cols:
                raise ValueError(col)
            cur.execute("SELECT * FROM t ORDER BY " + col)
        ''')),
    ("6-push", "typescript", "injecao", _D('''
        const ALLOWED = ["a", "b"];
        export function registrar(extra: string) { ALLOWED.push(extra); }
        export function ordenar(db: Db, col: string) {
          if (!ALLOWED.includes(col)) throw new Error(col);
          db.query("SELECT * FROM t ORDER BY " + col);
        }
        ''')),
    ("6-go-mapa", "go", "injecao", _D('''
        var permitidos = map[string]bool{"a": true, "b": true}

        func registrar(extra string) {
        	permitidos[extra] = true
        }

        func ordenar(db *sql.DB, col string) error {
        	if !permitidos[col] {
        		return errors.New("x")
        	}
        	_, err := db.Query("SELECT * FROM t ORDER BY " + col)
        	return err
        }
        ''')),
    ("6-elemento-nao-literal", "python", "injecao", _D('''
        import os
        ALLOWED = ["a", os.environ.get("X")]

        def ordenar(cur, col):
            if col not in ALLOWED:
                raise ValueError(col)
            cur.execute("SELECT * FROM t ORDER BY " + col)
        ''')),
    ("6-global", "python", "injecao", _D('''
        ALLOWED = {"a", "b"}

        def configurar(req):
            global ALLOWED
            ALLOWED = set(req.args.getlist("c"))

        def ordenar(cur, col):
            if col not in ALLOWED:
                raise ValueError(col)
            cur.execute("SELECT * FROM t ORDER BY " + col)
        ''')),
    # 7. apelidos repassados
    ("7-cadeia", "typescript", "injecao", _D('''
        import { exec } from "child_process";
        const run = exec;
        const r2 = run;
        export function handler(cmd: string) { r2(cmd); }
        ''')),
    ("7-callback", "typescript", "injecao", _D('''
        import { exec } from "child_process";
        const run = exec;
        export function todos(cmds: string[]) { cmds.forEach(run); }
        ''')),
    ("7-getattr", "python", "injecao", _D('''
        import subprocess

        def rodar(cmd):
            getattr(subprocess, "run")(cmd, shell=True)
        ''')),
    ("7-r2", "python", "injecao", _D('''
        import subprocess
        runner = subprocess.run
        r2 = runner

        def rodar(cmd):
            r2(cmd, shell=True)
        ''')),
    ("7-apply", "python", "injecao", _D('''
        import subprocess
        runner = subprocess.run

        def rodar(cmd):
            apply(runner, cmd)
        ''')),
    # 8. MAC antes de desserializar
    ("8-hash-sem-chave", "python", "desserializacao", _D('''
        import hashlib, hmac, pickle

        def carregar(data, tok, exp):
            h = hashlib.sha256()
            h.update(data)
            if not hmac.compare_digest(tok, exp):
                raise ValueError("x")
            return pickle.loads(data)
        ''')),
    ("8-go-hash", "go", "desserializacao", _D('''
        func carregar(data []byte, a, b []byte) (T, error) {
        	h := sha256.New()
        	h.Write(data)
        	if !hmac.Equal(a, b) {
        		return T{}, errors.New("x")
        	}
        	var v T
        	err := gob.NewDecoder(bytes.NewReader(data)).Decode(&v)
        	return v, err
        }
        ''')),
    ("8-mac-de-outro", "python", "desserializacao", _D('''
        import hashlib, hmac, pickle

        def carregar(hdr, data, sig, key):
            mac = hmac.new(key, hdr, hashlib.sha256)
            h = hashlib.sha256()
            h.update(data)
            if not hmac.compare_digest(mac.hexdigest(), sig):
                raise ValueError("x")
            return pickle.loads(data)
        ''')),
    ("8-resultado-ignorado", "python", "desserializacao", _D('''
        import hashlib, hmac, pickle

        def carregar(data, sig, key):
            mac = hmac.new(key, data, hashlib.sha256).hexdigest()
            hmac.compare_digest(mac, sig)
            return pickle.loads(data)
        ''')),
    ("8-depois", "python", "desserializacao", _D('''
        import hashlib, hmac, pickle

        def carregar(data, sig, key):
            obj = pickle.loads(data)
            mac = hmac.new(key, data, hashlib.sha256).hexdigest()
            if not hmac.compare_digest(mac, sig):
                raise ValueError("x")
            return obj
        ''')),
    # 9. formato: regex sem âncora ou permissiva demais
    ("9-go-sem-ancora", "go", "caminho", _D('''
        var nomeValido = regexp.MustCompile("[a-z]+")

        func ler(nome string) ([]byte, error) {
        	if !nomeValido.MatchString(nome) {
        		return nil, errors.New("x")
        	}
        	return os.ReadFile(filepath.Join(base, nome))
        }
        ''')),
    ("9-classe-com-barra", "python", "caminho", _D('''
        import os, re

        def ler(name):
            if not re.fullmatch(r"[\\w./]+", name):
                raise ValueError(name)
            return open(os.path.join(BASE, name)).read()
        ''')),
    ("9-ponto-mais", "python", "caminho", _D('''
        import os, re

        def ler(name):
            if not re.fullmatch(r".+", name):
                raise ValueError(name)
            return open(os.path.join(BASE, name)).read()
        ''')),
    ("9-flag-m", "typescript", "caminho", _D('''
        import * as fs from "fs";
        import * as path from "path";
        export function ler(name: string) {
          if (!/^[a-z]+$/m.test(name)) throw new Error(name);
          return fs.readFileSync(path.join(BASE, name));
        }
        ''')),
    ("9-alternancia", "typescript", "caminho", _D('''
        import * as fs from "fs";
        import * as path from "path";
        export function ler(name: string) {
          if (!/^a|b$/.test(name)) throw new Error(name);
          return fs.readFileSync(path.join(BASE, name));
        }
        ''')),
    # 10. construtor de SQL com escritas não reconhecidas
    ("10-indice", "python", "injecao", _D('''
        def atualizar(cur, col, v):
            parts = ["a = %s"]
            parts[0] = "a = " + col
            sql = "UPDATE t SET " + ", ".join(parts)
            cur.execute(sql, (v,))
        ''')),
    ("10-insert", "python", "injecao", _D('''
        def atualizar(cur, col, v):
            parts = ["a = %s"]
            parts.insert(0, "b = " + col)
            sql = "UPDATE t SET " + ", ".join(parts)
            cur.execute(sql, (v,))
        ''')),
    ("10-dict", "python", "injecao", _D('''
        def atualizar(cur, col, v):
            parts = {}
            parts["a"] = "a = " + col
            sql = "UPDATE t SET " + ", ".join(parts.values())
            cur.execute(sql, (v,))
        ''')),
    # 11. guarda dentro de docstring
    ("11-docstring", "python", "injecao", _D('''
        ALLOWED = {"a", "b"}

        def ordenar(cur, col):
            """Exemplo:
            if col not in ALLOWED:
                raise ValueError(col)
            """
            cur.execute("SELECT * FROM t ORDER BY " + col)
        ''')),
]


@pytest.mark.parametrize("nome,linguagem,lente,codigo", CETICO_3D, ids=[c[0] for c in CETICO_3D])
def test_cetico_3d_mantem_lente(nome, linguagem, lente, codigo):
    assert lente in _ids(linguagem, codigo), nome


def _j(corpo: str, cabeca: str = "") -> str:
    """A Java class around `corpo` (methods), with optional members in `cabeca`."""
    return "class Rel {\n" + textwrap.indent(_D(cabeca), "    ") + textwrap.indent(_D(corpo), "    ") + "}\n"


_PERMITIDOS_J = 'static final Set<String> ALLOWED = Set.of("a", "b");\n'

CETICO_3E = [
    # 1. SQL composto: chamadas qualificadas, identificadores maiúsculos, `in`
    ("1-request", "injecao", {"src/Rel.java": _j('''
        ResultSet listar(Statement st) throws SQLException {
            String col = Request.current().getParameter("c");
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
        ''')}),
    ("1-getenv", "injecao", {"src/Rel.java": _j('''
        ResultSet listar(Statement st) throws SQLException {
            String col = System.getenv("C");
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
        ''')}),
    ("1-in", "injecao", {"src/Rel.java": _j('''
        ResultSet listar(Statement st, String in) throws SQLException {
            String col = Util.clean(in);
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
        ''')}),
    ("1-estatico-mutavel", "injecao", {"src/Rel.java": _j('''
        void configurar(HttpServletRequest r) {
            COLUMN = r.getParameter("c");
        }

        ResultSet listar(Statement st) throws SQLException {
            String col = COLUMN;
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
        ''', "static String COLUMN = \"a\";\n")}),
    # 2. resolução de ajudantes por nome
    ("2-arquivo-de-teste", "injecao", {
        "src/test/java/Util.java": _j('''
            static String clean(String c) {
                if (!ALLOWED.contains(c)) throw new IllegalArgumentException(c);
                return c;
            }
            ''', _PERMITIDOS_J).replace("class Rel", "class Util"),
        "src/main/java/Rel.java": _j('''
            ResultSet listar(Statement st, String raw) throws SQLException {
                String col = Util.clean(raw);
                return st.executeQuery("SELECT * FROM t ORDER BY " + col);
            }
            ''')}),
    ("2-receptor-campo", "injecao", {"src/Rel.java": _j('''
        static String clean(String c) {
            if (!ALLOWED.contains(c)) throw new IllegalArgumentException(c);
            return c;
        }

        ResultSet listar(Statement st, String raw) throws SQLException {
            String col = this.formatter.clean(raw);
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
        ''', _PERMITIDOS_J)}),
    ("2-outro-crate", "injecao", {"src/caso.rs": _D('''
        const ALLOWED: [&str; 2] = ["a", "b"];

        fn clean(c: &str) -> Result<String> {
            if !ALLOWED.contains(&c) {
                bail!("x");
            }
            Ok(c.to_string())
        }

        fn listar(conn: &Connection, inp: &str) -> Result<()> {
            let col = other_crate::clean(inp)?;
            conn.execute(&format!("SELECT * FROM t ORDER BY {}", col), [])?;
            Ok(())
        }
        ''')}),
    ("2-qualificador-errado", "injecao", {
        "src/V.java": _j('''
            static boolean valid(String c) {
                return ALLOWED.contains(c);
            }
            ''', _PERMITIDOS_J).replace("class Rel", "class V"),
        "src/Rel.java": _j('''
            ResultSet listar(Statement st, String col) throws SQLException {
                if (!Lax.valid(col)) throw new IllegalArgumentException(col);
                return st.executeQuery("SELECT * FROM t ORDER BY " + col);
            }
            ''')}),
    # 3. resumos: retorno antes do teste, catch, parâmetro de modo, throw não relacionado
    ("3-retorno-antecipado", "injecao", {"src/Rel.java": _j('''
        static String clean(String c) {
            if (c.isEmpty()) return c;
            if (!ALLOWED.contains(c)) throw new IllegalArgumentException(c);
            return c;
        }

        ResultSet listar(Statement st, String raw) throws SQLException {
            String col = clean(raw);
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
        ''', _PERMITIDOS_J)}),
    ("3-catch", "injecao", {"src/Rel.java": _j('''
        static String clean(String c) {
            try {
                if (!ALLOWED.contains(c)) throw new IllegalArgumentException(c);
            } catch (Exception e) {
                return c;
            }
            return c;
        }

        ResultSet listar(Statement st, String raw) throws SQLException {
            String col = clean(raw);
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
        ''', _PERMITIDOS_J)}),
    ("3-modo", "injecao", {"src/Rel.java": _j('''
        static void ensure(String c, boolean strict) {
            if (!strict) return;
            if (!ALLOWED.contains(c)) throw new IllegalArgumentException(c);
        }

        ResultSet listar(Statement st, String col, boolean strict) throws SQLException {
            ensure(col, strict);
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
        ''', _PERMITIDOS_J)}),
    ("3-throw-alheio", "injecao", {"src/Rel.java": _j('''
        static void check(String a) {
            boolean ok = ALLOWED.contains(a);
            if (a == null) throw new IllegalArgumentException("x");
        }

        ResultSet listar(Statement st, String col) throws SQLException {
            check(col);
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
        ''', _PERMITIDOS_J)}),
    # 4. dominância
    ("4-aninhado-na-linha", "injecao", {"src/Rel.java": _j('''
        ResultSet listar(Statement st, String col, boolean x) throws SQLException {
            if (x) { if (!ALLOWED.contains(col)) throw new IllegalArgumentException(col); }
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
        ''', _PERMITIDOS_J)}),
    ("4-else-if", "injecao", {"src/Rel.java": _j('''
        ResultSet listar(Statement st, String col, boolean x) throws SQLException {
            if (x) {
                log.info("x");
            } else if (!ALLOWED.contains(col)) {
                throw new IllegalArgumentException(col);
            }
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
        ''', _PERMITIDOS_J)}),
    ("4-try-loga", "injecao", {"src/Rel.java": _j('''
        ResultSet listar(Statement st, String col) throws SQLException {
            try {
                if (!ALLOWED.contains(col)) throw new IllegalArgumentException(col);
            } catch (IllegalArgumentException e) {
                log.warn("x");
            }
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
        ''', _PERMITIDOS_J)}),
    ("4-e-java", "injecao", {"src/Rel.java": _j('''
        ResultSet listar(Statement st, String col, boolean admin) throws SQLException {
            if (!admin && !ALLOWED.contains(col)) throw new IllegalArgumentException(col);
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
        ''', _PERMITIDOS_J)}),
    ("4-e-rust", "injecao", {"src/caso.rs": _D('''
        const ALLOWED: [&str; 2] = ["a", "b"];

        fn listar(conn: &Connection, col: &str, admin: bool) -> Result<()> {
            if !admin && !ALLOWED.contains(&col) {
                bail!("x");
            }
            conn.execute(&format!("SELECT * FROM t ORDER BY {}", col), [])?;
            Ok(())
        }
        ''')}),
    ("4-break", "injecao", {"src/Rel.java": _j('''
        ResultSet listar(Statement st, String col, List<String> parts) throws SQLException {
            for (String p : parts) {
                if (!ALLOWED.contains(col)) break;
            }
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
        ''', _PERMITIDOS_J)}),
    ("4-reatribuido-java", "injecao", {"src/Rel.java": _j('''
        ResultSet listar(Statement st, String col, String raw) throws SQLException {
            if (!ALLOWED.contains(col)) throw new IllegalArgumentException(col);
            col = raw;
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
        ''', _PERMITIDOS_J)}),
    ("4-sombra-rust", "injecao", {"src/caso.rs": _D('''
        const ALLOWED: [&str; 2] = ["a", "b"];

        fn listar(conn: &Connection, col: &str, raw: &str) -> Result<()> {
            if !ALLOWED.contains(&col) {
                bail!("x");
            }
            let col = raw;
            conn.execute(&format!("SELECT * FROM t ORDER BY {}", col), [])?;
            Ok(())
        }
        ''')}),
    ("4-parte-do-valor", "injecao", {"src/Rel.java": _j('''
        ResultSet listar(Statement st, String col) throws SQLException {
            if (!ALLOWED.contains(col.split(" ")[0])) throw new IllegalArgumentException(col);
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
        ''', _PERMITIDOS_J)}),
    # 5. switch/match com braço que devolve a entrada
    ("5-switch", "injecao", {"src/Rel.java": _j('''
        ResultSet listar(Statement st, String in) throws SQLException {
            String col = switch (in) { case "a" -> in; default -> throw new IllegalArgumentException(); };
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
        ''')}),
    ("5-match", "injecao", {"src/caso.rs": _D('''
        fn listar(conn: &Connection, x: String) -> Result<()> {
            let col = match x.as_str() {
                "a" => x.clone(),
                s => s.to_string(),
                _ => bail!("x"),
            };
            conn.execute(&format!("SELECT * FROM t ORDER BY {}", col), [])?;
            Ok(())
        }
        ''')}),
    # 6. MAC em Java com resultado ignorado
    ("6-mac-ignorado", "desserializacao", {"src/Rel.java": _j('''
        Object ler(byte[] data, byte[] sig, Mac mac) throws Exception {
            MessageDigest.isEqual(mac.doFinal(data), sig);
            return new ObjectInputStream(new ByteArrayInputStream(data)).readObject();
        }
        ''')}),
    # 7. Debug manual que imprime o segredo
    ("7-debug-vaza", "segredos", {"src/caso.rs": _D('''
        struct Config { password: String }

        impl fmt::Debug for Config {
            fn fmt(&self, f: &mut fmt::Formatter) -> fmt::Result {
                write!(f, "{}", self.password)
            }
        }

        fn mostrar(config: &Config) {
            println!("{:?}", config);
        }
        ''')}),
    # 8. chars().all com aspas e espaço
    ("8-chars-all", "injecao", {"src/caso.rs": _D('''
        fn listar(conn: &Connection, col: &str) -> Result<()> {
            if !col.chars().all(|c| c.is_alphanumeric() || c == '\\'' || c == ' ') {
                bail!("x");
            }
            conn.execute(&format!("SELECT * FROM t ORDER BY {}", col), [])?;
            Ok(())
        }
        ''')}),
    # 9. allowlist de outra linguagem / mutável
    ("9-outra-linguagem", "injecao", {
        "src/a.py": 'ALLOWED = frozenset({"a", "b"})\n',
        "src/Rel.java": _j('''
            ResultSet listar(Statement st, String col) throws SQLException {
                if (!ALLOWED.contains(col)) throw new IllegalArgumentException(col);
                return st.executeQuery("SELECT * FROM t ORDER BY " + col);
            }
            ''', "static Set<String> ALLOWED = loadFromRequest();\n")}),
    ("9-hashset-mutado", "injecao", {"src/Rel.java": _j('''
        void registrar(String c) {
            ALLOWED.add(c);
        }

        ResultSet listar(Statement st, String col) throws SQLException {
            if (!ALLOWED.contains(col)) throw new IllegalArgumentException(col);
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
        ''', 'static final Set<String> ALLOWED = new HashSet<>(Arrays.asList("a", "b"));\n')}),
]



def _com_lista_imutavel(codigo: str) -> str:
    """Same probe with an immutable allowlist, so the guard logic itself (not mutability) is what is tested."""
    codigo = re.sub(r"^(\s*)(ALLOWED|allowed_cols) = (\{[^\n]*\}|\[[^\n]*\])$", r"\1\2 = frozenset(\3)", codigo, flags=re.M)
    codigo = codigo.replace("const ALLOWED = new Set(", "const ALLOWED: ReadonlySet<string> = new Set(")
    return re.sub(r"const ALLOWED = (\[[^\n]*\]);", r"const ALLOWED = \1 as const;", codigo)


_GUARDAS_3D = [c for c in CETICO_3D if c[0].split("-")[0] in ("1", "2", "3", "4", "5", "10", "11")
               and c[1] in ("python", "typescript") and _com_lista_imutavel(c[3]) != c[3]]


@pytest.mark.parametrize("nome,linguagem,lente,codigo", _GUARDAS_3D, ids=[c[0] for c in _GUARDAS_3D])
def test_cetico_3d_com_lista_imutavel_mantem_lente(nome, linguagem, lente, codigo):
    assert lente in _ids(linguagem, _com_lista_imutavel(codigo)), nome

@pytest.mark.parametrize("nome,lente,arquivos", CETICO_3E, ids=[c[0] for c in CETICO_3E])
def test_cetico_3e_mantem_lente(nome, lente, arquivos):
    assert lente in [l.id for l in lenses.selecionar(arquivos).lentes], nome


# Cycle 5 K6: a single-resource try-with-resources header whose first body statement sets a deny-by-default
# filter is proof (the stream is filtered before any read). A filter that allows everything, or set after reading,
# is no control.
OIS_TRY_COM_FILTRO = (
    'public Object ler(byte[] bytes) throws Exception {\n'
    '    try (ObjectInputStream ois = new ObjectInputStream(\n'
    '            new ByteArrayInputStream(bytes))) {\n'
    '        ois.setObjectInputFilter(ObjectInputFilter.Config.createFilter("com.exemplo.dto.*;!*"));\n'
    '        return ois.readObject();\n    }\n}\n')
OIS_SEM_PROVA = [
    'public Object ler(InputStream fluxo) throws Exception {\n    ObjectInputStream o = new ObjectInputStream(fluxo);\n'
    '    o.setObjectInputFilter(ObjectInputFilter.Config.createFilter("*"));\n    return o.readObject();\n}\n',
    'public Object ler(InputStream fluxo) throws Exception {\n    ObjectInputStream o = new ObjectInputStream(fluxo);\n'
    '    Object r = o.readObject();\n'
    '    o.setObjectInputFilter(ObjectInputFilter.Config.createFilter("com.example.*;!*"));\n    return r;\n}\n',
    'public Object ler(InputStream fluxo) throws Exception {\n    ObjectInputStream o = new ObjectInputStream(fluxo);\n'
    '    o.setObjectInputFilter(FILTRO);\n    return o.readObject();\n}\n',
]

STARTSWITH_IGNORADO = {
    "java": 'public byte[] ler(String rel) throws IOException {\n    Path p = BASE.resolve(rel).normalize();\n'
            '    p.startsWith(BASE);\n    return Files.readAllBytes(p);\n}\n',
    "typescript": 'export function ler(rel: string) {\n  const p = path.resolve(RAIZ, rel);\n'
                  '  const ok = p.startsWith(RAIZ + path.sep);\n  return fs.readFileSync(p);\n}\n',
}


@pytest.mark.parametrize("codigo", OIS_SEM_PROVA)
def test_filtro_ois_sem_prova_mantem_lente(codigo):
    assert "desserializacao" in _ids("java", codigo)


def test_filtro_ois_no_try_com_recursos_reconhecido():
    assert "desserializacao" not in _ids("java", OIS_TRY_COM_FILTRO)


@pytest.mark.parametrize("linguagem", sorted(STARTSWITH_IGNORADO))
def test_startswith_com_resultado_ignorado_mantem_lente(linguagem):
    assert "caminho" in _ids(linguagem, STARTSWITH_IGNORADO[linguagem])


_PY_GUARDA = 'ALLOWED = frozenset({"a", "b"})\n\n\ndef listar(cur, req):\n    col = req.args["c"]\n    if col not in ALLOWED:\n        raise ValueError(col)\n'
_PY_SINK = '    cur.execute("SELECT * FROM t ORDER BY " + col)\n'
_TS_GUARDA = ('const ALLOWED: ReadonlySet<string> = new Set(["a", "b"]);\n\n'
              'export function listar(db: Db, req: Req) {\n  let name = String(req.query.a);\n'
              '  if (!ALLOWED.has(name)) {\n    throw new Error("x");\n  }\n')
_TS_SINK = '  return db.query("SELECT * FROM t ORDER BY " + name);\n}\n'
_JV_CAB = 'static final Set<String> ALLOWED = Set.of("a", "b");\n'
_RS_CAB = 'const ALLOWED: [&str; 2] = ["a", "b"];\n\n'


def _jv(corpo: str) -> dict:
    return {"src/Rel.java": _j(corpo, _JV_CAB)}


def _py(meio: str) -> dict:
    return {"src/caso.py": _PY_GUARDA + textwrap.indent(_D(meio), "    ") + _PY_SINK}


def _ts(meio: str) -> dict:
    return {"src/caso.ts": _TS_GUARDA + textwrap.indent(_D(meio), "  ") + _TS_SINK}


_SAFE_JAVA = _D('''
    class Safe {
        static final Set<String> ALLOWED = Set.of("a", "b");
        static String clean(String s) {
            if (!ALLOWED.contains(s)) {
                throw new IllegalArgumentException(s);
            }
            return s;
        }
    }
''')
_APP_JAVA = _D('''
    {imports}
    class App {{
        ResultSet q(Statement st, String raw) throws SQLException {{
            return st.executeQuery("SELECT * FROM t ORDER BY " + {chamada});
        }}
    }}
''')
_CHECK_PY = 'ALLOWED = frozenset({"a", "b"})\n\n\ndef check(col):\n    if col not in ALLOWED:\n        raise ValueError(col)\n'

CETICO_3F = [
    # 1. reatribuição: toda atribuição da linha, operadores compostos, vírgula, encadeada, closures
    ("1-py-ponto-virgula", "injecao", _py('''
        n = 0; col = req.args["d"]
    ''')),
    ("1-py-composta", "injecao", _py('''
        d = {}; col += req.args["d"]
    ''')),
    ("1-ts-ponto-virgula", "injecao", _ts('''
        let tmp = 0; name = String(req.query.b);
    ''')),
    ("1-ts-virgula", "injecao", _ts('''
        const x = 1, y = (name = String(req.query.b));
    ''')),
    ("1-ts-closure", "injecao", {"src/caso.ts": _D('''
        const ALLOWED: ReadonlySet<string> = new Set(["a", "b"]);

        export function listar(db: Db, req: Req) {
          let name = String(req.query.a);
          const reset = () => { name = String(req.query.b); };
          if (!ALLOWED.has(name)) {
            throw new Error("x");
          }
          reset();
          return db.query("SELECT * FROM t ORDER BY " + name);
        }
    ''')}),
    ("1-java-ponto-virgula", "injecao", _jv('''
        ResultSet q(Statement st, String col, String raw) throws SQLException {
            if (!ALLOWED.contains(col)) {
                throw new IllegalArgumentException(col);
            }
            int z = 1; col = raw;
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
    ''')),
    ("1-java-encadeada", "injecao", _jv('''
        ResultSet q(Statement st, String col, String raw) throws SQLException {
            if (!ALLOWED.contains(col)) {
                throw new IllegalArgumentException(col);
            }
            String a = col = raw;
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
    ''')),
    ("1-rust-ponto-virgula", "injecao", {"src/caso.rs": _RS_CAB + _D('''
        fn listar(conn: &Connection, col: &str, raw: &str) -> Result<()> {
            if !ALLOWED.contains(&col) {
                bail!("x");
            }
            let q = 1; let col = raw;
            conn.execute(&format!("SELECT * FROM t ORDER BY {}", col), [])?;
            Ok(())
        }
    ''')}),
    ("1-rust-parametro-closure", "injecao", {"src/caso.rs": _RS_CAB + _D('''
        fn listar(conn: &Connection, col: &str, raw: &str) -> Result<()> {
            if !ALLOWED.contains(&col) {
                bail!("x");
            }
            raw.split(',').try_for_each(|col| conn.execute(&format!("SELECT {}", col), []).map(|_| ()))?;
            Ok(())
        }
    ''')}),
    # 2. blanking: regex literal, template aninhado, continuação, f-string aninhada, raw/text block/unicode
    ("2-ts-regex-crase", "injecao", _ts('''
        const fence = /```/;
        name = String(req.query.b);
        const fim = /```/;
    ''')),
    ("2-ts-regex-comentario", "injecao", _ts('''
        const glob = /[/*]/;
        name = String(req.query.b);
        const g2 = /[*/]/;
    ''')),
    ("2-ts-template-aninhado", "injecao", {"src/caso.ts": _D('''
        const ALLOWED: ReadonlySet<string> = new Set(["a", "b"]);

        export function listar(db: Db, req: Req) {
          const name = String(req.query.a);
          const msg = `${"`"}
          if (!ALLOWED.has(name)) { throw new Error("x"); }
          `;
          return db.query("SELECT * FROM t ORDER BY " + name);
        }
    ''')}),
    ("2-py-continuacao", "injecao", {"src/caso.py": 'ALLOWED = frozenset({"a", "b"})\n\n\ndef listar(cur, req):\n'
                                     '    col = req.args["c"]\n    s = "x\\\n    if col not in ALLOWED:\\\n'
                                     '        raise ValueError(col)\\\n    "\n' + _PY_SINK}),
    ("2-py-fstring-aninhada", "injecao", _py('''
        t = f"{"\'\'\'"}"
        col = req.args["d"]
        u = f"{"\'\'\'"}"
    ''')),
    ("2-rust-raw-bytes", "injecao", {"src/caso.rs": _RS_CAB + _D(r'''
        fn listar(conn: &Connection, col: &str, raw: &str) -> Result<()> {
            if !ALLOWED.contains(&col) {
                bail!("x");
            }
            let p = br"C:\";
            let col = raw;
            conn.execute(&format!("SELECT * FROM t ORDER BY {}", col), [])?;
            Ok(())
        }
    ''')}),
    ("2-java-text-block", "injecao", _jv(r'''
        ResultSet q(Statement st, String col, String raw) throws SQLException {
            if (!ALLOWED.contains(col)) {
                throw new IllegalArgumentException(col);
            }
            String doc = """
                a \""" b
                """;
            col = raw;
            String doc2 = """
                x""";
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
    ''')),
    ("2-java-unicode", "injecao", _jv(r'''
        ResultSet q(Statement st, String col, String raw) throws SQLException {
            if (!ALLOWED.contains(col)) {
                throw new IllegalArgumentException(col);
            }
            String s = "\u0022; col = raw; //";
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
    ''')),
    # 3. ajudante assíncrono chamado sem await
    ("3-py-async", "injecao", {"src/caso.py": _CHECK_PY.replace("def check", "async def check") + _D('''


        async def listar(cur, col):
            check(col)
            await cur.execute("SELECT * FROM t ORDER BY " + col)
    ''')}),
    ("3-ts-async", "injecao", {"src/caso.ts": _D('''
        const ALLOWED: ReadonlySet<string> = new Set(["a", "b"]);

        async function check(col: string) {
          if (!ALLOWED.has(col)) {
            throw new Error(col);
          }
        }

        export async function listar(db: Db, col: string) {
          check(col);
          return db.query("SELECT * FROM t ORDER BY " + col);
        }
    ''')}),
    # 4/B. resolução de nomes
    ("4-py-import-externo", "injecao", {"src/helpers.py": _CHECK_PY, "src/app.py": _D('''
        from thirdparty import check


        def listar(cur, col):
            check(col)
            cur.execute("SELECT * FROM t ORDER BY " + col)
    ''')}),
    ("4-ts-import-externo", "injecao", {"src/helpers.ts": _D('''
        const ALLOWED: ReadonlySet<string> = new Set(["a", "b"]);

        export function check(col: string) {
          if (!ALLOWED.has(col)) {
            throw new Error(col);
          }
        }
    '''), "src/app.ts": _D('''
        import { check } from "some-lib";

        export function listar(db: Db, col: string) {
          check(col);
          return db.query("SELECT * FROM t ORDER BY " + col);
        }
    ''')}),
    ("4-py-self-outra-classe", "injecao", {"src/caso.py": _D('''
        ALLOWED = frozenset({"a", "b"})


        class A:
            def check(self, col):
                if col not in ALLOWED:
                    raise ValueError(col)


        class B(Base):
            def listar(self, cur, col):
                self.check(col)
                cur.execute("SELECT * FROM t ORDER BY " + col)
    ''')}),
    ("B-java-import-estatico", "injecao", {"src/Safe.java": _SAFE_JAVA, "src/App.java": _APP_JAVA.format(
        imports="import static org.lib.Strings.clean;", chamada="clean(raw)")}),
    ("B-java-sem-qualificador", "injecao", {"src/Safe.java": _SAFE_JAVA, "src/App.java": _APP_JAVA.format(
        imports="", chamada="clean(raw)")}),
    ("B-java-variavel-minuscula", "injecao", {"src/Safe.java": _SAFE_JAVA, "src/App.java": _APP_JAVA.format(
        imports="", chamada="safe.clean(raw)")}),
    ("B-java-diretorio", "injecao", {"src/util/Safe.java": _SAFE_JAVA, "src/App.java": _APP_JAVA.format(
        imports="", chamada="util.clean(raw)")}),
    ("B-java-import-outro-pacote", "injecao", {"src/x/Safe.java": _SAFE_JAVA, "src/y/App.java": _APP_JAVA.format(
        imports="import org.other.Safe;", chamada="Safe.clean(raw)")}),
    ("B-java-classe-aninhada", "injecao", {"src/Outer.java": _D('''
        class Outer {
            static class Inner {
                static final Set<String> ALLOWED = Set.of("a", "b");
                static String clean(String s) {
                    if (!ALLOWED.contains(s)) {
                        throw new IllegalArgumentException(s);
                    }
                    return s;
                }
            }
        }
    '''), "src/App.java": _APP_JAVA.format(imports="", chamada="Outer.clean(raw)")}),
    ("B-rust-use-externo", "injecao", {"src/safe.rs": _RS_CAB + _D('''
        pub fn clean(s: &str) -> Result<&str> {
            if !ALLOWED.contains(&s) {
                bail!("x");
            }
            Ok(s)
        }
    '''), "src/app.rs": _D('''
        use other_crate::clean;

        fn listar(conn: &Connection, inp: &str) -> Result<()> {
            clean(inp)?;
            conn.execute(&format!("SELECT * FROM t ORDER BY {}", inp), [])?;
            Ok(())
        }
    ''')}),
    ("B-rust-self-outro-impl", "injecao", {"src/caso.rs": _RS_CAB + _D('''
        impl A {
            fn clean(&self, s: &str) -> Result<()> {
                if !ALLOWED.contains(&s) {
                    bail!("x");
                }
                Ok(())
            }
        }

        impl B {
            fn listar(&self, conn: &Connection, inp: &str) -> Result<()> {
                self.clean(inp)?;
                conn.execute(&format!("SELECT * FROM t ORDER BY {}", inp), [])?;
                Ok(())
            }
        }
    ''')}),
    ("B-teste-integracao", "injecao", {"src/it/java/Safe.java": _SAFE_JAVA, "src/App.java": _APP_JAVA.format(
        imports="", chamada="Safe.clean(raw)")}),
    # 5. listas permitidas: string entre parênteses, cast `as`, rebind entre módulos
    ("5-py-string-parenteses", "injecao", {"src/caso.py": _PY_GUARDA.replace(
        'frozenset({"a", "b"})', '("id, name")') + _PY_SINK}),
    ("5-ts-as-push", "injecao", {"src/caso.ts": _D('''
        const ALLOWED = ["a", "b"] as const;

        export function abrir(extra: string) {
          (ALLOWED as unknown as string[]).push(extra);
        }

        export function listar(db: Db, name: string) {
          if (!ALLOWED.includes(name)) {
            throw new Error("x");
          }
          return db.query("SELECT * FROM t ORDER BY " + name);
        }
    ''')}),
    ("5-ts-as-any", "injecao", {"src/caso.ts": _D('''
        const ALLOWED = ["a", "b"] as const;
        const mut: string[] = ALLOWED as any;

        export function abrir(extra: string) {
          mut.push(extra);
        }

        export function listar(db: Db, name: string) {
          if (!ALLOWED.includes(name)) {
            throw new Error("x");
          }
          return db.query("SELECT * FROM t ORDER BY " + name);
        }
    ''')}),
    ("5-py-rebind-outro-modulo", "injecao", {"src/cols.py": _PY_GUARDA + _PY_SINK, "src/boot.py": _D('''
        import sys
        import cols

        cols.ALLOWED = frozenset(sys.argv)
    ''')}),
    # 6. regex segura apenas em docstring/template
    ("6-py-docstring", "caminho", {"src/caso.py": _D('''
        import os
        import re

        """
        NOME = re.compile(r"^[a-z]+$")
        """
        NOME = re.compile(r".*")


        def ler(nome):
            if not NOME.fullmatch(nome):
                raise ValueError(nome)
            return open(os.path.join(BASE, nome)).read()
    ''')}),
    ("6-ts-template", "caminho", {"src/caso.ts": _D('''
        const doc = `
        const NOME = /^[a-z]+$/;
        `;
        const NOME = /^.*$/;

        export function ler(nome: string) {
          if (!NOME.test(nome)) throw new Error("nome");
          return fs.readFileSync(path.join(RAIZ, nome));
        }
    ''')}),
    # 7/A. estrutura por chaves
    ("7-ts-mal-indentado", "injecao", {"src/caso.ts": _D('''
        const ALLOWED: ReadonlySet<string> = new Set(["a", "b"]);

        export function listar(db: Db, req: Req, m: boolean) {
          const name = String(req.query.a);
          if (m) {
          if (!ALLOWED.has(name)) {
            throw new Error("x");
          }
          }
          return db.query("SELECT * FROM t ORDER BY " + name);
        }
    ''')}),
    ("7-go-mal-indentado", "caminho", {"src/caso.go": _D('''
        var nomeValido = regexp.MustCompile(`^[a-z]+$`)

        func ler(nome string, m bool) ([]byte, error) {
        \tif m {
        \tif !nomeValido.MatchString(nome) {
        \t\treturn nil, errors.New("x")
        \t}
        \t}
        \treturn os.ReadFile(filepath.Join(base, nome))
        }
    ''').replace("\\t", "\t")}),
    ("A-java-if-plano", "injecao", _jv('''
        ResultSet q(Statement st, String col, boolean x) throws SQLException {
            if (x) {
            if (!ALLOWED.contains(col)) throw new IllegalArgumentException(col);
            }
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
    ''')),
    ("A-java-synchronized", "injecao", _jv('''
        ResultSet q(Statement st, String col) throws SQLException {
            synchronized (this) {
            if (!ALLOWED.contains(col)) throw new IllegalArgumentException(col);
            }
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
    ''')),
    ("A-java-lambda", "injecao", _jv('''
        ResultSet q(Statement st, String col) throws SQLException {
            Runnable r = () -> {
            if (!ALLOWED.contains(col)) throw new IllegalArgumentException(col);
            };
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
    ''')),
    ("A-java-if-sem-chaves", "injecao", _jv('''
        ResultSet q(Statement st, String col, boolean x) throws SQLException {
            if (x)
            if (!ALLOWED.contains(col)) throw new IllegalArgumentException(col);
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
    ''')),
    ("A-java-primeira-linha-if", "injecao", _jv('''
        ResultSet q(Statement st, String col, boolean x) throws SQLException {
                if (x) {
            if (!ALLOWED.contains(col)) throw new IllegalArgumentException(col);
                }
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
    ''')),
    ("A-rust-plano", "injecao", {"src/caso.rs": _RS_CAB + _D('''
        fn listar(conn: &Connection, col: &str, x: bool) -> Result<()> {
            if x {
            if !ALLOWED.contains(&col) {
                bail!("x");
            }
            }
            conn.execute(&format!("SELECT * FROM t ORDER BY {}", col), [])?;
            Ok(())
        }
    ''')}),
    ("A-rust-closure", "injecao", {"src/caso.rs": _RS_CAB + _D('''
        fn listar(conn: &Connection, col: &str) -> Result<()> {
            let chk = || {
            if !ALLOWED.contains(&col) {
                bail!("x");
            }
            Ok(())
            };
            conn.execute(&format!("SELECT * FROM t ORDER BY {}", col), [])?;
            Ok(())
        }
    ''')}),
    ("A-rust-braco-match", "injecao", {"src/caso.rs": _RS_CAB + _D('''
        fn listar(conn: &Connection, col: &str, k: u8) -> Result<()> {
            match k {
            1 => {}
            _ => {
            if !ALLOWED.contains(&col) {
                bail!("x");
            }
            }
            }
            conn.execute(&format!("SELECT * FROM t ORDER BY {}", col), [])?;
            Ok(())
        }
    ''')}),
    # 8. escape duplo em regex crua
    ("8-py-barra-literal", "caminho", {"src/caso.py": _D(r'''
        import os
        import re


        def ler(nome):
            if not re.fullmatch(r"\\w+", nome):
                raise ValueError(nome)
            return open(os.path.join(BASE, nome)).read()
    ''')}),
    # 9. controles JSON sem dominância/saída/vínculo
    ("9-ts-ramo-irmao", "caminho", {"src/caso.ts": _D('''
        const PERMITIDOS = ["a.txt", "b.txt"] as const;

        export function ler(nome: string, m: boolean) {
          if (m) {
            if (!PERMITIDOS.includes(nome)) throw new Error("x");
          } else {
            return fs.readFileSync(path.join(RAIZ, nome));
          }
        }
    ''')}),
    ("9-ts-push", "caminho", {"src/caso.ts": _D('''
        const PERMITIDOS = ["a.txt", "b.txt"];

        export function ler(nome: string, extra: string) {
          PERMITIDOS.push(extra);
          if (!PERMITIDOS.includes(nome)) throw new Error("x");
          return fs.readFileSync(path.join(RAIZ, nome));
        }
    ''')}),
    ("9-ts-so-loga", "caminho", {"src/caso.ts": _D('''
        const PERMITIDOS = ["a.txt", "b.txt"] as const;

        export function ler(nome: string) {
          if (!PERMITIDOS.includes(nome)) console.log("fora da lista");
          return fs.readFileSync(path.join(RAIZ, nome));
        }
    ''')}),
    ("9-ts-reatribui", "caminho", {"src/caso.ts": _D('''
        const PERMITIDOS = ["a.txt", "b.txt"] as const;

        export function ler(req: Req) {
          let nome = String(req.query.a);
          if (!PERMITIDOS.includes(nome)) throw new Error("x");
          nome = String(req.query.b);
          return fs.readFileSync(path.join(RAIZ, nome));
        }
    ''')}),
    ("9-go-ok-loga", "caminho", {"src/caso.go": _D('''
        var permitidos = map[string]bool{"a.txt": true}

        func ler(nome string) ([]byte, error) {
        \tif _, ok := permitidos[nome]; !ok {
        \t\tlog.Printf("fora: %s", nome)
        \t}
        \treturn os.ReadFile(filepath.Join(base, nome))
        }
    ''').replace("\\t", "\t")}),
    ("9-go-islocal-loga", "caminho", {"src/caso.go": _D('''
        func ler(nome string) ([]byte, error) {
        \tlog.Printf("%v", filepath.IsLocal(nome))
        \treturn os.ReadFile(filepath.Join(base, nome))
        }
    ''').replace("\\t", "\t")}),
    ("9-py-realpath-loga", "caminho", {"src/caso.py": _D('''
        import logging
        import os


        def ler(nome):
            p = os.path.realpath(os.path.join(BASE, nome))
            logging.info(p.startswith(BASE))
            return open(p).read()
    ''')}),
    ("9-py-hostname-loga", "ssrf_xxe_redirect", {"src/caso.py": _D('''
        import logging
        from urllib.parse import urlparse

        import requests


        def buscar(url):
            u = urlparse(url)
            logging.info(u.hostname == "api.example.test")
            return requests.get(url, timeout=5)
    ''')}),
    ("9-ts-hostname-loga", "ssrf_xxe_redirect", {"src/caso.ts": _D('''
        export async function buscar(raw: string) {
          const u = new URL(raw);
          console.log(u.hostname === "api.example.test");
          return fetch(u);
        }
    ''')}),
    ("9-go-host-loga", "ssrf_xxe_redirect", {"src/caso.go": _D('''
        func buscar(raw string) (*http.Response, error) {
        \tu, err := url.Parse(raw)
        \tif err != nil {
        \t\treturn nil, err
        \t}
        \tlog.Println(u.Host == "api.example.test")
        \treturn http.Get(u.String())
        }
    ''').replace("\\t", "\t")}),
    # E. prefixo de diretório sem separador
    ("E-java-prefixo-sem-separador", "caminho", {"src/Rel.java": _j('''
        public InputStream abrir(String nome) throws IOException {
            File f = new File(BASE_DIR, nome);
            if (!f.getCanonicalPath().startsWith(BASE_DIR)) {
                throw new SecurityException(nome);
            }
            return new FileInputStream(f);
        }
    ''', 'static final String BASE_DIR = "/srv/data";\n')}),
    # G. recall: espaços, cadeia em várias linhas, import estático, nomes qualificados
    ("G-java-espacos", "injecao", {"src/Rel.java": _j('''
        void rodar(String c) throws IOException {
            Runtime . getRuntime ( ) . exec ( c );
        }
    ''')}),
    ("G-java-cadeia", "injecao", {"src/Rel.java": _j('''
        void rodar(String c) throws IOException {
            Runtime
                .getRuntime()
                .exec(c);
        }
    ''')}),
    ("G-java-import-estatico", "injecao", {"src/Rel.java": "import static java.lang.Runtime.getRuntime;\n\n" + _j('''
        void rodar(String c) throws IOException {
            getRuntime().exec(c);
        }
    ''')}),
    ("G-java-qualificado", "caminho", {"src/Rel.java": _j('''
        java.io.InputStream abrir(String name) throws java.io.IOException {
            return new java.io.FileInputStream(new java.io.File(BASE, name));
        }
    ''')}),
]


@pytest.mark.parametrize("nome,lente,arquivos", CETICO_3F, ids=[c[0] for c in CETICO_3F])
def test_cetico_3f_mantem_lente(nome, lente, arquivos):
    assert lente in [l.id for l in lenses.selecionar(arquivos).lentes], nome


# Fail closed (3f): a deny-list check inside a loop that only `continue`s is not a top-level guard of the sink.
GUARDA_EM_LACO = [
        'export function mesclar(alvo: any, origem: any) {\n  for (const chave of Object.keys(origem)) {\n'
        '    if (chave === "__proto__" || chave === "constructor" || chave === "prototype") continue;\n'
        '    alvo[chave] = origem[chave];\n  }\n  return alvo;\n}\n',
]


@pytest.mark.parametrize("codigo", GUARDA_EM_LACO)
def test_guarda_em_laco_mantem_lente(codigo):
    assert "desserializacao" in _ids("typescript", codigo)


# Fail closed (3f, item 9): controls that are not a top-level guard nor a binding of the sink value no longer
# suppress: entry names checked after the archive is opened, a Go map (mutable) allowlist, and a check whose
# failure branch reassigns the value instead of exiting.
CONTROLE_SEM_PROVA = [
    ("ssrf_xxe_redirect", "go",
     'var permitidos = map[string]bool{"api.example.test": true}\n\n'
        'func buscar(bruto string) (*http.Response, error) {\n\tu, err := url.Parse(bruto)\n'
        '\tif err != nil || !permitidos[u.Hostname()] {\n\t\treturn nil, errors.New("host")\n\t}\n'
        '\treturn http.Get(u.String())\n}\n'),
    # integration (cycle 8): the failing branch reassigns from the request again, so the check proves nothing; the
    # canonical Django form (failing branch resets to a literal "/") is credited by P9, see test_lenses_ciclo8.py
    ("ssrf_xxe_redirect", "python",
     'def voltar(request):\n    proximo = request.GET.get("next", "/")\n'
        '    if not url_has_allowed_host_and_scheme(proximo, allowed_hosts={request.get_host()}):\n'
        '        proximo = request.GET.get("fallback", "/")\n    return redirect(proximo)\n'),
]


@pytest.mark.parametrize("familia,linguagem,codigo", CONTROLE_SEM_PROVA)
def test_controle_sem_prova_mantem_lente(familia, linguagem, codigo):
    assert familia in _ids(linguagem, codigo)


# --- Cético 3g: falsos negativos realistas (lente indevidamente descartada) ---

_G3_CHECK = 'ALLOWED = frozenset({"a", "b"})\n\n\ndef check(col):\n    if col not in ALLOWED:\n        raise ValueError(col)\n'
_G3_APP = lambda imp: _D(f'''
    {imp}


    def listar(cur, col):
        check(col)
        cur.execute("SELECT * FROM t ORDER BY " + col)
''')
_G3_TSG = _D('''
    const ALLOWED: ReadonlySet<string> = new Set(["a", "b"]);

    export function check(col: string) {
      if (!ALLOWED.has(col)) {
        throw new Error(col);
      }
    }
''')
_G3_TSAPP = lambda spec: _D(f'''
    import {{ check }} from "{spec}";

    export function listar(db: Db, col: string) {{
      check(col);
      return db.query("SELECT * FROM t ORDER BY " + col);
    }}
''')
_G3_SAFE = lambda pkg: (f"package {pkg};\n\n" if pkg else "") + _D('''
    class Safe {
        static final Set<String> ALLOWED = Set.of("a", "b");
        static String clean(String s) {
            if (!ALLOWED.contains(s)) {
                throw new IllegalArgumentException(s);
            }
            return s;
        }
    }
''')
_G3_JAPP = lambda cab: cab + _D('''

    class App {
        ResultSet q(Statement st, String raw) throws SQLException {
            String c = Safe.clean(raw);
            return st.executeQuery("SELECT * FROM t ORDER BY " + c);
        }
    }
''')
_G3_PYLOOP = lambda depois: _G3_CHECK.replace("def check(col):\n    if col not in ALLOWED:\n        raise ValueError(col)\n", "") + _D(f'''
    def listar(cur, req, rows):
        col = req.args["c"]
        if col not in ALLOWED:
            raise ValueError(col)
        for r in rows:
            cur.execute("SELECT * FROM t ORDER BY " + col)
            {depois}
''')
_G3_TSLOOP = lambda depois: _D(f'''
    const ALLOWED: ReadonlySet<string> = new Set(["a", "b"]);

    export function listar(db: Db, req: Req, rows: Row[]) {{
      let name = String(req.query.a);
      if (!ALLOWED.has(name)) {{
        throw new Error("x");
      }}
      for (const r of rows) {{
        db.query("SELECT * FROM t ORDER BY " + name);
        {depois}
      }}
    }}
''')
_G3_PYPATH = lambda junta: _D(f'''
    import os
    from werkzeug.utils import secure_filename


    def baixar(req):
        name = secure_filename(req.args["n"])
        folder = req.args["f"]
        return open(os.path.join({junta})).read()
''')
_G3_TSPATH = lambda junta: _D(f'''
    import * as fs from "fs";
    import * as path from "path";

    export function baixar(req: Req) {{
      const name = path.basename(String(req.query.n));
      const dir = String(req.query.d);
      return fs.readFileSync(path.join({junta}));
    }}
''')
_G3_GOPATH = lambda junta: _D(f'''
    package main

    import (
    \t"net/http"
    \t"os"
    \t"path/filepath"
    )

    func baixar(w http.ResponseWriter, r *http.Request) {{
    \tnome := filepath.Base(r.URL.Query().Get("n"))
    \tdir := r.URL.Query().Get("d")
    \tdados, _ := os.ReadFile(filepath.Join({junta}))
    \tw.Write(dados)
    }}
''')
_G3_RS = lambda meio: _D(f'''
    const ALLOWED: [&str; 2] = ["a", "b"];

    fn listar(conn: &Connection, c0: &str, raw: &str) -> Result<()> {{
        let mut col = String::from(c0);
        if !ALLOWED.contains(&col.as_str()) {{
            bail!("no");
        }}
        {meio}
        conn.execute(&format!("SELECT * FROM t ORDER BY {{}}", col), [])?;
        Ok(())
    }}
''')
_G3_CAB = 'ALLOWED = frozenset({"a", "b"})\n\n\n'
_G3_TSC = 'const ALLOWED: ReadonlySet<string> = new Set(["a", "b"]);\n\n'


def _G3_py(corpo: str) -> dict:
    return {"src/c.py": _G3_CAB + _D(corpo)}


def _G3_ts(corpo: str) -> dict:
    return {"src/c.ts": _G3_TSC + _D(corpo)}


CETICO_3G = [
    ("1-py-rel-outro", "injecao", {"other/validators.py": _G3_CHECK, "app/views.py": _G3_APP("from .validators import check")}),
    ("1-py-abs-outro", "injecao", {"lib_b/validators.py": _G3_CHECK, "app/views.py": _G3_APP("from lib_a.validators import check")}),
    ("1-ts-outro", "injecao", {"src/b/guards.ts": _G3_TSG, "src/a/app.ts": _G3_TSAPP("./guards")}),
    ("2-py-laco", "injecao", {"src/c.py": _G3_PYLOOP('col = r["next"]')}),
    ("2-ts-laco", "injecao", {"src/c.ts": _G3_TSLOOP("name = r.next;")}),
    ("3-py-pasta", "caminho", {"src/c.py": _G3_PYPATH('"/srv", folder, name')}),
    ("3-ts-pasta", "caminho", {"src/c.ts": _G3_TSPATH('"/srv", dir, name')}),
    ("3-go-pasta", "caminho", {"src/c.go": _G3_GOPATH('"/srv", dir, nome')}),
    ("4-rs-push", "injecao", {"src/c.rs": _G3_RS("col.push_str(raw);").replace("&col.as_str()", "&col")}),
    ("5-java-outro-pacote", "injecao", {"src/b/Safe.java": _G3_SAFE("b"), "src/c/App.java": _G3_JAPP("package c;\n")}),
    ("5-java-curinga", "injecao", {"src/b/Safe.java": _G3_SAFE("b"), "src/c/App.java": _G3_JAPP("package c;\n\nimport org.other.*;\n")}),
    # 3h. escrita no construtor de SQL depois do sink, dentro do laço
    ("1h-q-depois", "injecao", _G3_py('''
    def listar(cur, col, rows):
        if col not in ALLOWED:
            raise ValueError(col)
        q = "SELECT * FROM t ORDER BY " + col
        for r in rows:
            cur.execute(q)
            q += r
 ''')),
    ("1h-q-antes", "injecao", _G3_py('''
    def listar(cur, col, rows):
        if col not in ALLOWED:
            raise ValueError(col)
        q = "SELECT * FROM t ORDER BY " + col
        for r in rows:
            q += r
            cur.execute(q)
 ''')),
    ("1h-parts-depois", "injecao", _G3_py('''
    def listar(cur, col, rows):
        if col not in ALLOWED:
            raise ValueError(col)
        parts = [col]
        for r in rows:
            cur.execute(f"SELECT {', '.join(parts)} FROM t")
            parts.append(r)
 ''')),
    ("1h-parts-q-depois", "injecao", _G3_py('''
    def listar(cur, col, rows):
        if col not in ALLOWED:
            raise ValueError(col)
        parts = [col]
        for r in rows:
            q = "SELECT " + ", ".join(parts) + " FROM t"
            cur.execute(q)
            parts.append(r)
 ''')),
    ("1h-ts-push-depois", "injecao", _G3_ts('''
    export function listar(db: Db, col: string, rows: string[]) {
      if (!ALLOWED.has(col)) {
        throw new Error(col);
      }
      const parts: string[] = [col];
      for (const r of rows) {
        db.query("SELECT " + parts.join(", ") + " FROM t");
        parts.push(r);
      }
    }
 ''')),
]

# Contraprova: a forma correta continua neutralizada.
CETICO_3G_SEGUROS = [
    ("1-py-rel-ok", "injecao", {"app/validators.py": _G3_CHECK, "app/views.py": _G3_APP("from .validators import check")}),
    ("1-py-abs-ok", "injecao", {"src/lib_a/validators.py": _G3_CHECK, "app/views.py": _G3_APP("from lib_a.validators import check")}),
    ("1-ts-ok", "injecao", {"src/a/guards.ts": _G3_TSG, "src/a/app.ts": _G3_TSAPP("./guards")}),
    ("1-ts-ok-pai", "injecao", {"src/guards/index.ts": _G3_TSG, "src/a/app.ts": _G3_TSAPP("../guards")}),
    ("2-py-laco-ok", "injecao", {"src/c.py": _G3_PYLOOP('n = r["next"]')}),
    ("2-ts-laco-ok", "injecao", {"src/c.ts": _G3_TSLOOP("const n = r.next;")}),
    ("3-py-ok", "caminho", {"src/c.py": _G3_PYPATH('"/srv", name')}),
    ("3-ts-ok", "caminho", {"src/c.ts": _G3_TSPATH('"/srv", name')}),
    ("3-go-ok", "caminho", {"src/c.go": _G3_GOPATH('"/srv", nome')}),
    ("4-rs-ok", "injecao", {"src/c.rs": _G3_RS("let n = raw.len();").replace("&col.as_str()", "&col")}),
    ("5-java-mesmo-pacote", "injecao", {"src/b/Safe.java": _G3_SAFE("b"), "src/b/App.java": _G3_JAPP("package b;\n")}),
    ("5-java-import", "injecao", {"src/b/Safe.java": _G3_SAFE("b"), "src/c/App.java": _G3_JAPP("package c;\n\nimport b.Safe;\n")}),
    ("1h-q-ok", "injecao", _G3_py('''
    def listar(cur, col, rows):
        if col not in ALLOWED:
            raise ValueError(col)
        q = "SELECT * FROM t ORDER BY " + col
        for r in rows:
            cur.execute(q)
            n = r
 ''')),
    ("1h-parts-ok", "injecao", _G3_py('''
    def listar(cur, col, rows):
        if col not in ALLOWED:
            raise ValueError(col)
        parts = [col]
        for r in rows:
            cur.execute(f"SELECT {', '.join(parts)} FROM t")
 ''')),
    ("1h-ts-push-ok", "injecao", _G3_ts('''
    export function listar(db: Db, col: string, rows: string[]) {
      if (!ALLOWED.has(col)) {
        throw new Error(col);
      }
      const parts: string[] = [col];
      for (const r of rows) {
        db.query("SELECT " + parts.join(", ") + " FROM t");
      }
    }
 ''')),
]


@pytest.mark.parametrize("nome,lente,arquivos", CETICO_3G, ids=[c[0] for c in CETICO_3G])
def test_cetico_3g_mantem_lente(nome, lente, arquivos):
    assert lente in [l.id for l in lenses.selecionar(arquivos).lentes], nome


@pytest.mark.parametrize("nome,lente,arquivos", CETICO_3G_SEGUROS, ids=[c[0] for c in CETICO_3G_SEGUROS])
def test_cetico_3g_forma_correta_neutralizada(nome, lente, arquivos):
    assert lente not in [l.id for l in lenses.selecionar(arquivos).lentes], nome


# --- Ciclo 5 (lote 1): K1 papéis de argumento, K2 resumos com guardas da lente, K4 contenção de caminho,
# K9 chamada privada/ternário, (a) guarda dentro do laço, (b) controles combinados no join, (c) recall de join ---

def _casos_ciclo5() -> dict:
    D = textwrap.dedent
    C = {}

    # each case: (lens, files, expected_kept)
    def add(n, lente, arquivos, kept): C[n] = (lente, arquivos, kept)

    # ---- K4a python commonpath
    PY4 = lambda corpo: {"src/store.py": 'import os\n\nSTORE_DIR = "/srv/store"\nOTHER_DIR = "/srv/other"\n\n\ndef ler(name):\n' + textwrap.indent(D(corpo), "    ")}
    add("K4a+", "caminho", PY4('''
        p = os.path.realpath(os.path.join(STORE_DIR, name))
        if os.path.commonpath([STORE_DIR, p]) != STORE_DIR:
            raise PermissionError(name)
        return open(p, "rb")
    '''), False)
    add("K4a+ordem", "caminho", PY4('''
        p = os.path.abspath(os.path.join(STORE_DIR, name))
        if os.path.commonpath([p, STORE_DIR]) != STORE_DIR:
            raise PermissionError(name)
        return open(p, "rb")
    '''), False)
    add("K4a-nao-normalizado", "caminho", PY4('''
        p = os.path.join(STORE_DIR, name)
        if os.path.commonpath([STORE_DIR, p]) != STORE_DIR:
            raise PermissionError(name)
        return open(p, "rb")
    '''), True)
    add("K4a-outra-base", "caminho", PY4('''
        p = os.path.realpath(os.path.join(STORE_DIR, name))
        if os.path.commonpath([STORE_DIR, p]) != OTHER_DIR:
            raise PermissionError(name)
        return open(p, "rb")
    '''), True)
    add("K4a-commonprefix", "caminho", PY4('''
        p = os.path.realpath(os.path.join(STORE_DIR, name))
        if os.path.commonprefix([STORE_DIR, p]) != STORE_DIR:
            raise PermissionError(name)
        return open(p, "rb")
    '''), True)
    add("K4b+py-relpath", "caminho", PY4('''
        p = os.path.realpath(os.path.join(STORE_DIR, name))
        r = os.path.relpath(p, STORE_DIR)
        if r.startswith(".."):
            raise PermissionError(name)
        return open(p, "rb")
    '''), False)
    # ---- K4b TS relative
    TS4 = lambda imp, corpo, extra="": {"src/files.ts": imp + '\nimport * as fs from "node:fs";\n\nconst ROOT_DIR = "/srv/root";\n' + extra + '\nexport function abrir(name: string) {\n' + textwrap.indent(D(corpo), "  ") + "}\n"}
    IMP_REL = 'import { resolve, relative, isAbsolute } from "node:path";'
    add("K4b+ts", "caminho", TS4(IMP_REL, '''
        const full = resolve(ROOT_DIR, name);
        const rel = relative(ROOT_DIR, full);
        if (rel === "" || rel.startsWith("..") || isAbsolute(rel)) return null;
        return fs.readFileSync(full);
    '''), False)
    add("K4b-ts-sem-isAbsolute", "caminho", TS4(IMP_REL, '''
        const full = resolve(ROOT_DIR, name);
        const rel = relative(ROOT_DIR, full);
        if (rel.startsWith("..")) return null;
        return fs.readFileSync(full);
    '''), True)
    add("K4b-ts-sem-saida", "caminho", TS4(IMP_REL, '''
        const full = resolve(ROOT_DIR, name);
        const rel = relative(ROOT_DIR, full);
        if (rel.includes("..")) {
          console.log(rel);
        }
        return fs.readFileSync(full);
    '''), True)
    add("K4b-ts-sombra-local", "caminho", TS4('import { resolve, isAbsolute } from "node:path";', '''
        const full = resolve(ROOT_DIR, name);
        const rel = relative(ROOT_DIR, full);
        if (rel === "" || rel.startsWith("..") || isAbsolute(rel)) return null;
        return fs.readFileSync(full);
    ''', "\nfunction relative(a: string, b: string): string {\n  return b;\n}\n"), True)
    GO = lambda corpo, extra="": {"src/files.go": 'package files\n\nimport (\n\t"errors"\n\t"os"\n\t"path/filepath"\n\t"strings"\n)\n\nconst rootDir = "/srv/root"\n\nvar errDenied = errors.New("denied")\n' + extra + '\nfunc abrir(name string) ([]byte, error) {\n' + textwrap.indent(D(corpo), "\t") + "}\n"}
    add("K4b+go", "caminho", GO('''
        full := filepath.Join(rootDir, name)
        rel, err := filepath.Rel(rootDir, full)
        if err != nil || strings.HasPrefix(rel, "..") {
            return nil, errDenied
        }
        return os.ReadFile(full)
    '''.replace("    ", "\t")), False)
    add("K4b-go-erro-ignorado", "caminho", GO('''
        full := filepath.Join(rootDir, name)
        rel, _ := filepath.Rel(rootDir, full)
        if strings.HasPrefix(rel, "..") {
            return nil, errDenied
        }
        return os.ReadFile(full)
    '''.replace("    ", "\t")), True)
    # ---- K4c Rust
    RS4 = lambda corpo: {"src/files.rs": 'use std::fs;\nuse std::io;\nuse std::path::Path;\n\nconst DATA_ROOT: &str = "/srv/data";\n\nfn ler(req: &str) -> io::Result<Vec<u8>> {\n    let root = fs::canonicalize(DATA_ROOT)?;\n' + textwrap.indent(D(corpo), "    ") + "}\n"}
    add("K4c+", "caminho", RS4('''
        let full = fs::canonicalize(Path::new(DATA_ROOT).join(req))?;
        if !full.starts_with(&root) {
            return Err(denied());
        }
        fs::read(full)
    '''), False)
    add("K4c+metodo", "caminho", RS4('''
        let full = Path::new(DATA_ROOT).join(req).canonicalize()?;
        if !full.starts_with(&root) {
            return Err(denied());
        }
        fs::read(full)
    '''), False)
    add("K4c-unwrap_or_default", "caminho", RS4('''
        let full = fs::canonicalize(Path::new(DATA_ROOT).join(req)).unwrap_or_default();
        if !full.starts_with(&root) {
            return Err(denied());
        }
        fs::read(full)
    '''), True)
    add("K4c-sem-canonicalize", "caminho", RS4('''
        let full = Path::new(DATA_ROOT).join(req);
        if !full.starts_with(&root) {
            return Err(denied());
        }
        fs::read(full)
    '''), True)
    # ---- K4d TS root equality
    IMP_P = 'import * as path from "node:path";'
    add("K4d+", "caminho", TS4(IMP_P, '''
        const full = path.resolve(ROOT_DIR, name);
        if (full !== ROOT_DIR && !full.startsWith(ROOT_DIR + path.sep)) throw new Error("outside");
        return fs.readFileSync(full);
    '''), False)
    add("K4d-outra-constante", "caminho", TS4(IMP_P, '''
        const full = path.resolve(ROOT_DIR, name);
        if (full !== OTHER_FILE && !full.startsWith(ROOT_DIR + path.sep)) throw new Error("outside");
        return fs.readFileSync(full);
    ''', 'const OTHER_FILE = "/etc/passwd";\n'), True)
    add("K4d-conjuncao-arbitraria", "caminho", TS4(IMP_P, '''
        const full = path.resolve(ROOT_DIR, name);
        if (isAdmin && !full.startsWith(ROOT_DIR + path.sep)) throw new Error("outside");
        return fs.readFileSync(full);
    ''', 'let isAdmin = false;\n'), True)
    # ---- K4e Java disjunct
    JV = lambda corpo: {"src/Files2.java": 'import java.nio.file.*;\n\nclass Store {\n    private static final Path ROOT = Paths.get("/srv/root").toAbsolutePath().normalize();\n\n    byte[] ler(String name) throws Exception {\n' + textwrap.indent(D(corpo), "        ") + "    }\n}\n"}
    add("K4e+", "caminho", JV('''
        Path p = ROOT.resolve(name).normalize();
        if (!p.startsWith(ROOT) || p.equals(ROOT)) throw new SecurityException("x");
        return Files.readAllBytes(p);
    '''), False)
    add("K4e-atribuicao-disjunto", "caminho", JV('''
        Path p = ROOT.resolve(name).normalize();
        if (!p.startsWith(ROOT) || (p = other()) == null) throw new SecurityException("x");
        return Files.readAllBytes(p);
    '''), True)
    add("K4e-conjuncao", "caminho", JV('''
        Path p = ROOT.resolve(name).normalize();
        if (!p.startsWith(ROOT) && strict) throw new SecurityException("x");
        return Files.readAllBytes(p);
    '''), True)
    # ---- K4f Go rooted clean
    add("K4f+", "caminho", GO('''
        full := filepath.Join(rootDir, filepath.Clean("/"+name))
        return os.ReadFile(full)
    '''.replace("    ", "\t")), False)
    add("K4f-sem-separador", "caminho", GO('''
        full := filepath.Join(rootDir, filepath.Clean(name))
        return os.ReadFile(full)
    '''.replace("    ", "\t")), True)
    add("K4f-argumento-depois", "caminho", GO('''
        b := os.Getenv("B")
        full := filepath.Join(rootDir, filepath.Clean("/"+name), b)
        return os.ReadFile(full)
    '''.replace("    ", "\t")), True)
    # ---- K2 Go helper
    GOU = lambda corpo, helper: {"src/proxy.go": 'package proxy\n\nimport (\n\t"net/http"\n\t"net/url"\n)\n\nconst apiHost = "api.example.test"\n\n' + D(helper).replace("    ", "\t") + '\nfunc handle(client *http.Client, in string) {\n' + textwrap.indent(D(corpo).replace("    ", "\t"), "\t") + "}\n"}
    VET_GO = '''
    func vetted(raw string) (*url.URL, bool) {
        u, err := url.Parse(raw)
        if err != nil || u.Scheme != "https" {
            return nil, false
        }
        if u.Hostname() != apiHost {
            return nil, false
        }
        return u, true
    }
    '''
    add("K2+go", "ssrf_xxe_redirect", GOU('''
        t, ok := vetted(in)
        if !ok {
            return
        }
        client.Get(t.String())
    ''', VET_GO), False)
    add("K2-go-ok-ignorado", "ssrf_xxe_redirect", GOU('''
        t, _ := vetted(in)
        client.Get(t.String())
    ''', VET_GO), True)
    add("K2-go-sem-saida", "ssrf_xxe_redirect", GOU('''
        t, ok := vetted(in)
        if !ok {
            return
        }
        client.Get(t.String())
    ''', '''
    func vetted(raw string) (*url.URL, bool) {
        u, _ := url.Parse(raw)
        if u.Hostname() != apiHost {
            log(raw)
        }
        return u, true
    }
    '''), True)
    add("K2-go-outro-valor", "ssrf_xxe_redirect", GOU('''
        t := vetted(in)
        if t == nil {
            return
        }
        client.Get(t.String())
    ''', '''
    func vetted(raw string) *url.URL {
        u, _ := url.Parse(raw)
        v := other(u)
        if v.Hostname() != apiHost {
            return nil
        }
        return u
    }
    '''), True)
    TSU = lambda helper, extra="": {"src/proxy.ts": 'const PERMITTED: ReadonlySet<string> = new Set(["a.example.test"]);\nconst FALLBACK = "https://a.example.test/";\n\n' + D(helper) + '\nexport async function proxy(s: string) {\n  const t = vet(s);\n  if (!t) return;\n  return fetch(t);\n}\n'}
    add("K2+ts", "ssrf_xxe_redirect", TSU('''
        function vet(s: string): URL | null {
          try {
            const u = new URL(s);
            return PERMITTED.has(u.hostname) ? u : null;
          } catch {
            return null;
          }
        }
    '''), False)
    add("K2-ts-catch-dados", "ssrf_xxe_redirect", TSU('''
        function vet(s: string): URL | null {
          try {
            const u = new URL(s);
            return PERMITTED.has(u.hostname) ? u : null;
          } catch {
            return new URL(FALLBACK + s);
          }
        }
    '''), True)
    add("K2-ts-senao-dados", "ssrf_xxe_redirect", TSU('''
        function vet(s: string): URL | null {
          const u = new URL(s);
          return PERMITTED.has(u.hostname) ? u : new URL(s);
        }
    '''), True)
    RSU = lambda helper: {"src/place.rs": 'use std::fs;\nuse std::io;\nuse std::path::PathBuf;\n\n' + D(helper) + '\nfn servir(root: &PathBuf, req: &str) -> io::Result<Vec<u8>> {\n    let p = place_of(root, req)?;\n    fs::read(p)\n}\n'}
    add("K2+rs", "caminho", RSU('''
        fn place_of(root: &PathBuf, req: &str) -> io::Result<PathBuf> {
            let p = fs::canonicalize(root.join(req))?;
            if !p.starts_with(root) {
                return Err(denied());
            }
            Ok(p)
        }
    '''), False)
    add("K2-rs-ok-outro", "caminho", RSU('''
        fn place_of(root: &PathBuf, req: &str) -> io::Result<PathBuf> {
            let p = fs::canonicalize(root.join(req))?;
            if !p.starts_with(root) {
                return Err(denied());
            }
            Ok(p.join(EXTRA))
        }
    '''), True)
    # ---- K1
    add("K1+java-copy", "caminho", {"src/Up.java": D('''
        import java.io.InputStream;
        import java.nio.file.*;

        class Up {
            private static final Path ROOT = Paths.get("/srv/up");

            void salvar(InputStream inputStream, String name) throws Exception {
                Path checkedPath = ROOT.resolve(name).normalize();
                if (!checkedPath.startsWith(ROOT)) {
                    throw new SecurityException(name);
                }
                Files.copy(inputStream, checkedPath, StandardCopyOption.REPLACE_EXISTING);
            }
        }
    ''')}, False)
    add("K1-java-copy-dois-caminhos", "caminho", {"src/Up.java": D('''
        import java.nio.file.*;

        class Up {
            private static final Path ROOT = Paths.get("/srv/up");

            void copiar(Path srcPath, String name) throws Exception {
                Path dstPath = ROOT.resolve(name).normalize();
                if (!dstPath.startsWith(ROOT)) {
                    throw new SecurityException(name);
                }
                Files.copy(srcPath, dstPath);
            }
        }
    ''')}, True)
    GOH = lambda corpo: {"src/h.go": 'package h\n\nimport (\n\t"bytes"\n\t"database/sql"\n\t"net/http"\n\t"net/url"\n\t"strings"\n)\n\nconst apiHost = "api.example.test"\n\n' + 'func h(client *http.Client, db *sql.DB, in string, body []byte, userSQL string, args []any) {\n' + textwrap.indent(D(corpo).replace("    ", "\t"), "\t") + "}\n"}
    add("K1+go-post", "ssrf_xxe_redirect", GOH('''
        vetted, err := url.Parse(in)
        if err != nil || vetted.Hostname() != apiHost {
            return
        }
        client.Post(vetted.String(), "application/json", bytes.NewReader(body))
    '''), False)
    add("K1+go-query-args", "injecao", GOH('''
        fixedClauses := []string{"a = $1", "b = $2"}
        db.Query("SELECT id FROM t WHERE " + strings.Join(fixedClauses, " AND "), args...)
    '''), False)
    add("K1-go-query-user", "injecao", GOH('''
        db.Query(userSQL, args...)
    '''), True)
    add("K1-py-join-um-segmento", "caminho", {"src/j.py": D('''
        import os
        from werkzeug.utils import secure_filename

        BASE = "/srv"


        def ler(a, b):
            return open(os.path.join(BASE, secure_filename(a), b)).read()
    ''')}, True)
    # ---- K9
    JQ = lambda chamadas, mod="private": {"src/Rel.java": D('''
        import java.sql.*;
        import java.util.*;

        class Rel {
            private static final Map<String, String> SORTS = Map.of("nome", "nome", "id", "id");

            %s List<String> query(Statement st, String col) throws SQLException {
                st.executeQuery("SELECT * FROM t ORDER BY " + col);
                return List.of();
            }

        %s
        }
    ''') % (mod, textwrap.indent(D(chamadas), "    "))}
    SEGURO = '''
        List<String> listar(Statement st, String k) throws SQLException {
            String col = SORTS.getOrDefault(k, "id");
            return query(st, col);
        }
    '''
    add("K9+java-privado", "injecao", JQ(SEGURO), False)
    add("K9-java-publico", "injecao", JQ(SEGURO, "public"), True)
    add("K9-java-segundo-chamador", "injecao", JQ(SEGURO + '''
        List<String> cru(Statement st, String k) throws SQLException {
            return query(st, k);
        }
    '''), True)
    add("K9-java-referencia", "injecao", JQ(SEGURO + '''
        java.util.function.Function<String, Object> f = c -> null;
        Object g = (Object) (java.util.function.BiFunction<Statement, String, List<String>>) this::query;
    '''), True)
    add("K9b+ts-ternario", "ssrf_xxe_redirect", {"src/t.ts": D('''
        const PERMITTED: ReadonlySet<string> = new Set(["a.example.test"]);

        function vetHost(h: string): string | null {
          if (!PERMITTED.has(h)) {
            return null;
          }
          return h;
        }

        export async function f(useIt: boolean, a: string) {
          const x = useIt ? vetHost(a) : null;
          if (!x) return;
          return fetch(`https://${x}/estado`);
        }
    ''')}, False)
    add("K9b-ts-ternario-sem-exclusao", "ssrf_xxe_redirect", {"src/t.ts": D('''
        const PERMITTED: ReadonlySet<string> = new Set(["a.example.test"]);

        function vetHost(h: string): string | null {
          if (!PERMITTED.has(h)) {
            return null;
          }
          return h;
        }

        export async function f(useIt: boolean, a: string) {
          const x = useIt ? vetHost(a) : a;
          if (!x) return;
          return fetch(`https://${x}/estado`);
        }
    ''')}, True)
    # ---- (a) guard inside loop
    add("A+py-guarda-no-laco", "injecao", {"src/l.py": D('''
        ALLOWED = frozenset({"a", "b"})


        def listar(cur, rows):
            for r in rows:
                col = r["c"]
                if col not in ALLOWED:
                    raise ValueError(col)
                cur.execute("SELECT * FROM t ORDER BY " + col)
    ''')}, False)
    add("A-py-escrita-entre", "injecao", {"src/l.py": D('''
        ALLOWED = frozenset({"a", "b"})


        def listar(cur, rows):
            for r in rows:
                col = r["c"]
                if col not in ALLOWED:
                    raise ValueError(col)
                col += r["x"]
                cur.execute("SELECT * FROM t ORDER BY " + col)
    ''')}, True)
    add("A-py-escrita-depois", "injecao", {"src/l.py": D('''
        ALLOWED = frozenset({"a", "b"})


        def listar(cur, rows, col):
            for r in rows:
                if col not in ALLOWED:
                    raise ValueError(col)
                cur.execute("SELECT * FROM t ORDER BY " + col)
            col = rows[0]["c"]
    ''')}, False)
    add("A-py-guarda-antes-da-reatribuicao", "injecao", {"src/l.py": D('''
        ALLOWED = frozenset({"a", "b"})


        def listar(cur, rows, col):
            for r in rows:
                if col not in ALLOWED:
                    raise ValueError(col)
                cur.execute("SELECT * FROM t ORDER BY " + col)
                col = r["c"]
    ''')}, False)
    add("A-py-guarda-condicional", "injecao", {"src/l.py": D('''
        ALLOWED = frozenset({"a", "b"})


        def listar(cur, rows, strict):
            for r in rows:
                col = r["c"]
                if strict:
                    if col not in ALLOWED:
                        raise ValueError(col)
                cur.execute("SELECT * FROM t ORDER BY " + col)
    ''')}, True)
    add("A+ts-guarda-no-laco", "injecao", {"src/l.ts": D('''
        const ALLOWED: ReadonlySet<string> = new Set(["a", "b"]);

        export function listar(db: Db, rows: Row[]) {
          for (const r of rows) {
            const name = String(r.c);
            if (!ALLOWED.has(name)) {
              throw new Error("x");
            }
            db.query("SELECT * FROM t ORDER BY " + name);
          }
        }
    ''')}, False)
    # ---- (b) combining path-join controls
    add("B+py-transform-e-lista", "caminho", {"src/j.py": D('''
        import os
        from werkzeug.utils import secure_filename

        BASE = "/srv"
        PASTAS = frozenset({"a", "b"})


        def ler(req):
            name = secure_filename(req.args["n"])
            folder = req.args["f"]
            if folder not in PASTAS:
                raise ValueError(folder)
            return open(os.path.join(BASE, folder, name)).read()
    ''')}, False)
    add("B-py-lista-mutavel", "caminho", {"src/j.py": D('''
        import os
        from werkzeug.utils import secure_filename

        BASE = "/srv"
        PASTAS = {"a", "b"}


        def ler(req):
            name = secure_filename(req.args["n"])
            folder = req.args["f"]
            if folder not in PASTAS:
                raise ValueError(folder)
            return open(os.path.join(BASE, folder, name)).read()
    ''')}, True)
    add("B+ts-transform-e-lista", "caminho", {"src/j.ts": D('''
        import * as fs from "fs";
        import * as path from "path";

        const PASTAS: ReadonlySet<string> = new Set(["a", "b"]);

        export function ler(req: Req) {
          const name = path.basename(String(req.query.n));
          const dir = String(req.query.d);
          if (!PASTAS.has(dir)) {
            throw new Error("x");
          }
          return fs.readFileSync(path.join("/srv", dir, name));
        }
    ''')}, False)
    add("B+go-transform-e-lista", "caminho", {"src/j.go": 'package j\n\nimport (\n\t"errors"\n\t"os"\n\t"path/filepath"\n)\n\n' + D('''
        func ler(dir, nome string) ([]byte, error) {
            if !filepath.IsLocal(dir) {
                return nil, errors.New("dir")
            }
            nome = filepath.Base(nome)
            return os.ReadFile(filepath.Join("/srv", dir, nome))
        }
    ''').replace("    ", "\t")}, False)
    # ---- (c) recall: concatenation with join
    add("C-py-join-concat", "injecao", {"src/q.py": D('''
        def listar(cur, parts):
            cur.execute("SELECT " + ", ".join(parts) + " FROM t")
    ''')}, True)
    add("C-py-join-concat-fim", "injecao", {"src/q.py": D('''
        def listar(cur, parts):
            cur.execute("SELECT " + ", ".join(parts))
    ''')}, True)
    add("C-ts-join-concat", "injecao", {"src/q.ts": D('''
        export function listar(db: Db, parts: string[]) {
          return db.query("SELECT " + parts.join(", ") + " FROM t");
        }
    ''')}, True)
    add("C-java-join-concat", "injecao", {"src/Q.java": D('''
        import java.sql.*;
        import java.util.*;

        class Q {
            ResultSet listar(Statement st, List<String> parts) throws SQLException {
                return st.executeQuery("SELECT " + String.join(", ", parts) + " FROM t");
            }
        }
    ''')}, True)
    add("C+py-join-lista-permitida", "injecao", {"src/q.py": D('''
        COLS = ("a", "b")


        def listar(cur):
            cur.execute("SELECT " + ", ".join(COLS) + " FROM t")
    ''')}, False)

    add("K2-ts-ternario-negado", "ssrf_xxe_redirect", TSU("""
        function vet(s: string): URL | null {
          const u = new URL(s);
          return !PERMITTED.has(u.hostname) ? u : null;
        }
    """), True)
    PYU = lambda corpo: {"src/v.py": D("""
        import requests
        from urllib.parse import urlparse

        PERMITTED = frozenset({"a.example.test"})


        def vet(s):
            u = urlparse(s)
            return s if u.hostname in PERMITTED else None


    """) + D(corpo)}
    add("K2+py-ternario-sentinela", "ssrf_xxe_redirect", PYU("""
        def proxy(s):
            t = vet(s)
            if t is None:
                raise ValueError(s)
            return requests.get(t)
    """), False)
    add("K2-py-sem-exclusao", "ssrf_xxe_redirect", PYU("""
        def proxy(s):
            t = vet(s)
            return requests.get(t)
    """), True)
    add("A-ts-escrita-entre", "injecao", {"src/l.ts": D("""
        const ALLOWED: ReadonlySet<string> = new Set(["a", "b"]);

        export function listar(db: Db, rows: Row[]) {
          for (const r of rows) {
            let name = String(r.c);
            if (!ALLOWED.has(name)) {
              throw new Error("x");
            }
            name += r.x;
            db.query("SELECT * FROM t ORDER BY " + name);
          }
        }
    """)}, True)
    add("K1-go-query-slice-mutado", "injecao", GOH("""
        fixedClauses := []string{"a = $1"}
        fixedClauses = append(fixedClauses, userSQL)
        db.Query("SELECT id FROM t WHERE " + strings.Join(fixedClauses, " AND "), args...)
    """), True)
    add("K9-py-privado-decorado", "injecao", {"src/r.py": D("""
        ALLOWED = frozenset({"a", "b"})


        @app.get("/x")
        def _listar(cur, col):
            cur.execute("SELECT * FROM t ORDER BY " + col)


        def rota(cur, k):
            if k not in ALLOWED:
                raise ValueError(k)
            return _listar(cur, k)
    """)}, True)
    add("K9-py-privado-convencao", "injecao", {"src/r.py": D("""
        ALLOWED = frozenset({"a", "b"})


        def _listar(cur, col):
            cur.execute("SELECT * FROM t ORDER BY " + col)


        def rota(cur, k):
            if k not in ALLOWED:
                raise ValueError(k)
            return _listar(cur, k)
    """)}, True)
    add("K9-py-privado-passado", "injecao", {"src/r.py": D("""
        ALLOWED = frozenset({"a", "b"})


        def _listar(cur, col):
            cur.execute("SELECT * FROM t ORDER BY " + col)


        def rota(cur, k):
            if k not in ALLOWED:
                raise ValueError(k)
            return _listar(cur, k)


        HANDLERS = {"x": _listar}
    """)}, True)
    return C


def _casos_ciclo5b() -> dict:
    D = textwrap.dedent
    C = {}

    def add(n, lente, arquivos, kept): C[n] = (lente, arquivos, kept)

    # ---- K9 narrowed (skeptics L1/L2): credit only Java `private` without reflection/method refs and non-exported
    # top-level functions of TS/JS ES modules; Go, Python and Rust never (callers outside the analysed files)
    add("K9-go-nao-exportado", "injecao", {"src/r.go": D("""
        package db

        import "database/sql"

        func runQuery(db *sql.DB, col string) {
        \tdb.Query("SELECT * FROM t ORDER BY " + col)
        }

        func Entry(db *sql.DB) {
        \trunQuery(db, "id")
        }
    """)}, True)
    RS = lambda extra: {"src/r.rs": D("""
        use rusqlite::Connection;
        %s
        fn run_query(conn: &Connection, col: &str) {
            conn.execute(&format!("SELECT * FROM t ORDER BY {}", col), []).unwrap();
        }

        pub fn entry(conn: &Connection) {
            run_query(conn, "id");
        }
    """) % extra}
    add("K9-rust-sem-modulos", "injecao", RS(""), True)
    add("K9-rust-mod-filho", "injecao", RS("\nmod child;\n"), True)
    PYQ = lambda extra: {"src/db.py": D("""
        def _query(cur, col):
            cur.execute("SELECT * FROM t ORDER BY " + col)


        def listar(cur):
            return _query(cur, "id")
        %s
    """) % extra}
    add("K9-py-underscore", "injecao", PYQ(""), True)
    add("K9-py-importado", "injecao", {**PYQ(""), "src/outro.py": "from .db import _query\n\n\ndef f(cur, c):\n    return _query(cur, c)\n"}, True)
    add("K9-py-globals", "injecao", PYQ('\n\ndef despachar(cur, op, arg):\n    return globals()["_" + op](cur, arg)\n'), True)
    add("K9-py-getattr", "injecao", {"src/db.py": D("""
        class H:
            def _handle_sort(self, cur, col):
                cur.execute("SELECT * FROM t ORDER BY " + col)

            def run(self, cur):
                return self._handle_sort(cur, "id")

            def despachar(self, op, cur, arg):
                return getattr(self, "_handle_" + op)(cur, arg)
    """)}, True)
    JK9 = lambda extra: {"src/Rel.java": D("""
        import java.sql.*;

        class Rel {
            private void query(Statement st, String col) throws SQLException {
                st.executeQuery("SELECT * FROM t ORDER BY " + col);
            }

            void listar(Statement st) throws SQLException {
                query(st, "id");
            }
        %s
        }
    """) % textwrap.indent(D(extra), "    ")}
    add("K9+java-privado-literal", "injecao", JK9(""), False)
    add("K9-java-method-ref", "injecao", JK9("""
        java.util.function.BiConsumer<Statement, String> f() { return this::query; }
    """), True)
    add("K9-java-reflexao-outro-arquivo", "injecao", {**JK9(""), "src/Util.java": D("""
        class Util {
            static void chamar(Object o, String n) throws Exception {
                java.lang.reflect.Method m = o.getClass().getDeclaredMethod(n);
                m.setAccessible(true);
                m.invoke(o);
            }
        }
    """)}, True)
    add("K9-java-reflexao", "injecao", JK9("""
        void r(Object o, String n) throws Exception { o.getClass().getDeclaredMethod(n).invoke(o); }
    """), True)
    TQ = lambda cabeca, extra="": {"src/q.ts": cabeca + D("""
        function runQuery(db: any, col: string) {
          return db.query("SELECT * FROM t ORDER BY " + col);
        }

        export function listar(db: any) {
          return runQuery(db, "id");
        }
        """).replace("export function", "export function" if cabeca else "function") + extra}
    add("K9+ts-modulo", "injecao", TQ('import { Pool } from "pg";\n\n'), False)
    add("K9-ts-script", "injecao", TQ(""), True)
    add("K9-ts-module-exports", "injecao", TQ('import { Pool } from "pg";\n\n', "\nmodule.exports = { runQuery };\n"), True)
    add("K9-ts-exports-ponto", "injecao", TQ('import { Pool } from "pg";\n\n', "\nexports.runQuery = runQuery;\n"), True)
    add("K9-ts-export-alias", "injecao", TQ('import { Pool } from "pg";\n\n', "\nexport { runQuery as runQuery };\n"), True)
    add("K9-ts-em-objeto", "injecao", TQ('import { Pool } from "pg";\n\n', "\nconst HANDLERS = { sort: runQuery };\n"), True)
    add("K9-ts-passado", "injecao", TQ('import { Pool } from "pg";\n\n', "\nregister(runQuery);\n"), True)
    add("K9-ts-eval", "injecao", TQ('import { Pool } from "pg";\n\n', "\nexport function d(n: string) { return eval(n); }\n"), True)

    # ---- recall: requests.request / session.request (K1 role: argument 1 or url=)
    RQ = lambda corpo: {"src/c.py": "import requests\n\n\ndef chamar(session, method, target, url):\n    " + corpo + "\n"}
    add("R-requests-request", "ssrf_xxe_redirect", RQ('return requests.request("GET", url)'), True)
    add("R-session-request", "ssrf_xxe_redirect", RQ("return session.request(method, target)"), True)
    add("R-self-session-request-kw", "ssrf_xxe_redirect", RQ("return self.http_session.request(method=method, url=target)"), True)
    add("R-requests-request-literais", "ssrf_xxe_redirect", RQ('return requests.request("GET", "https://api.example.test/v1")'), False)

    # ---- L2: the checked URL (or the value it was parsed from) rebound between guard and sink loses the credit
    JU = lambda meio: {"src/F.java": D("""
        import java.net.*;
        import java.util.*;

        class F {
            private static final Set<String> HOSTS = Set.of("a.example.test");

            void f(String base, String path) throws Exception {
                URL u = new URL(base);
                if (!HOSTS.contains(u.getHost())) throw new SecurityException();
        %s
                new URL(base).openConnection();
            }
        }
    """) % textwrap.indent(D(meio), "        ")}
    add("L2+java-sem-religar", "ssrf_xxe_redirect", JU(""), False)
    add("L2-java-religado", "ssrf_xxe_redirect", JU("base = base + path;"), True)
    JF2 = lambda mod, meio: {"src/F.java": D("""
        import java.net.*;
        import java.util.*;

        class F {
            private static final Set<String> HOSTS = Set.of("a.example.test");
            private %sString base;

            F(String b) { this.base = b; }

            void trocar(String b) { this.base = b; }

            void f() throws Exception {
                URL u = new URL(this.base);
                if (!HOSTS.contains(u.getHost())) throw new SecurityException();
        %s
                new URL(this.base).openConnection();
            }
        }
    """) % (mod, textwrap.indent(D(meio), "        "))}
    add("L2+java-campo-sem-chamada", "ssrf_xxe_redirect", JF2("", ""), False)
    add("L2+java-campo-final-com-chamada", "ssrf_xxe_redirect", JF2("final ", "atualizar();"), False)
    add("L2-java-campo-com-chamada", "ssrf_xxe_redirect", JF2("", "atualizar();"), True)
    add("L2-java-concatenado", "ssrf_xxe_redirect", JU("base += path;"), True)
    RU = lambda meio: {"src/f.rs": D("""
        use url::Url;

        const HOSTS: [&str; 1] = ["a.example.test"];

        pub async fn f(base: String, path: String) -> Result<(), String> {
            let u = Url::parse(&base).map_err(|e| e.to_string())?;
            if !HOSTS.contains(&u.host_str().unwrap_or("")) {
                return Err("denied".into());
            }
        %s
            reqwest::get(&base).await.map_err(|e| e.to_string())?;
            Ok(())
        }
    """) % textwrap.indent(D(meio), "    ")}
    add("L2+rust-sem-religar", "ssrf_xxe_redirect", RU(""), False)
    add("L2-rust-sombra", "ssrf_xxe_redirect", RU('let base = format!("{}{}", base, path);'), True)
    add("L2-rust-religado", "ssrf_xxe_redirect", RU("let mut base = base;\nbase = path;"), True)

    PU = lambda meio: {"src/c.py": D("""
        import requests
        from urllib.parse import urlparse

        HOSTS = frozenset({"a.example.test"})


        def f(u, path):
            p = urlparse(u)
            if p.hostname not in HOSTS:
                raise ValueError(u)
        %s
            return requests.get(u, timeout=5)
    """) % textwrap.indent(D(meio), "    ")}
    add("L2+py-sem-religar", "ssrf_xxe_redirect", PU(""), False)
    add("L2-py-religado", "ssrf_xxe_redirect", PU("u = u + path"), True)
    add("L2-py-concatenado", "ssrf_xxe_redirect", PU("u += path"), True)
    TU = lambda meio: {"src/c.ts": D("""
        const HOSTS = new Set(["a.example.test"]);

        export async function f(base: string, path: string) {
          const u = new URL(base);
          if (!HOSTS.has(u.hostname)) throw new Error("denied");
        %s
          return fetch(base);
        }
    """) % textwrap.indent(D(meio), "  ")}
    add("L2+ts-sem-religar", "ssrf_xxe_redirect", TU(""), False)
    add("L2-ts-religado", "ssrf_xxe_redirect", TU("base = base + path;"), True)
    TU5 = lambda meio, sink="fetch(u)": {"src/c.ts": D("""
        const HOSTS = ["a.example.test"];

        export async function f(raw: string, other: string) {
          const u = new URL(raw);
          if (!HOSTS.includes(u.hostname)) throw new Error("denied");
        %s
          return %s;
        }
    """) % (textwrap.indent(D(meio), "  "), sink)}
    add("L1+ts-url-sem-mutacao", "ssrf_xxe_redirect", TU5(""), False)
    add("L1-ts-url-hostname-escrito", "ssrf_xxe_redirect", TU5("u.hostname = other;"), True)
    add("L1-ts-url-href-escrito", "ssrf_xxe_redirect", TU5("u.href = other;"), True)
    add("L1-ts-url-object-assign", "ssrf_xxe_redirect", TU5("Object.assign(u, { host: other });"), True)
    # mutating the parsed copy does not change the checked string itself
    add("L1+ts-url-copia-mutada-sink-no-texto", "ssrf_xxe_redirect", TU5("u.host = other;", "fetch(raw)"), False)

    # ---- K6 construction-then-check inside any block
    JO = lambda corpo: {"src/D.java": D("""
        import java.io.*;
        import java.util.Base64;

        class D {
            Object ler(String raw) throws Exception {
                Object obj = null;
        %s
                return obj;
            }
        }
    """) % textwrap.indent(D(corpo), "        ")}
    FILTRO = 'in.setObjectInputFilter(ObjectInputFilter.Config.createFilter("x.y.Order;!*"));'
    add("K6+java-try-recursos", "desserializacao", JO("""
        try (ObjectInputStream in = new ObjectInputStream(new ByteArrayInputStream(Base64.getDecoder().decode(raw)))) {
            %s
            obj = in.readObject();
        }
    """ % FILTRO), False)
    add("K6+java-dentro-if", "desserializacao", JO("""
        if (raw != null) {
            ObjectInputStream in = new ObjectInputStream(new ByteArrayInputStream(Base64.getDecoder().decode(raw)));
            %s
            obj = in.readObject();
        }
    """ % FILTRO), False)
    add("K6-java-try-nao-primeiro", "desserializacao", JO("""
        try (ObjectInputStream in = new ObjectInputStream(new ByteArrayInputStream(Base64.getDecoder().decode(raw)))) {
            System.out.println(in);
            %s
            obj = in.readObject();
        }
    """ % FILTRO), True)
    add("K6-java-try-aninhado", "desserializacao", JO("""
        try (ObjectInputStream in = new ObjectInputStream(new ByteArrayInputStream((byte[]) new ObjectInputStream(System.in).readObject()))) {
            %s
            obj = in.readObject();
        }
    """ % FILTRO), True)
    add("K6-java-try-curinga", "desserializacao", JO("""
        try (ObjectInputStream in = new ObjectInputStream(new ByteArrayInputStream(Base64.getDecoder().decode(raw)))) {
            in.setObjectInputFilter(ObjectInputFilter.Config.createFilter("x.y.*;*"));
            obj = in.readObject();
        }
    """), True)
    add("K6-java-try-outro-fluxo", "desserializacao", JO("""
        try (ObjectInputStream in = new ObjectInputStream(new ByteArrayInputStream(Base64.getDecoder().decode(raw)));
             ObjectInputStream in2 = new ObjectInputStream(System.in)) {
            %s
            obj = in2.readObject();
        }
    """ % FILTRO), True)
    RK6 = lambda meio: {"src/w.rs": D("""
        use std::fs;
        use std::path::PathBuf;

        const DEFAULT_PAGE: &str = "index.html";

        pub fn servir(base: &PathBuf, seg: &str) -> Result<Vec<u8>, String> {
            let mut p = fs::canonicalize(base.join(seg)).map_err(|e| e.to_string())?;
            if !p.starts_with(base) {
                return Err("denied".into());
            }
            if p.is_dir() {
        %s
            }
            fs::read(&p).map_err(|e| e.to_string())
        }
    """) % textwrap.indent(D(meio), "        ")}
    add("K6+rust-toda-definicao-guardada", "caminho", RK6("""
        p = fs::canonicalize(p.join(DEFAULT_PAGE)).map_err(|e| e.to_string())?;
        if !p.starts_with(base) {
            return Err("denied".into());
        }
    """), False)
    add("K6-rust-definicao-sem-guarda", "caminho", RK6("p = p.join(DEFAULT_PAGE);"), True)

    # ---- K7 constant folding of a static final createFilter over literal concatenation
    JK7 = lambda decl: {"src/D.java": D("""
        import java.io.*;

        class D {
            %s

            Object ler(InputStream src) throws Exception {
                ObjectInputStream in = new ObjectInputStream(src);
                in.setObjectInputFilter(F);
                return in.readObject();
            }
        }
    """) % decl}
    add("K7+static-final", "desserializacao", JK7('private static final ObjectInputFilter F = ObjectInputFilter.Config.createFilter("maxdepth=4;" + "x.y.Order;!*");'), False)
    add("K7-nao-final", "desserializacao", JK7('private static ObjectInputFilter F = ObjectInputFilter.Config.createFilter("maxdepth=4;" + "x.y.Order;!*");'), True)
    add("K7-curinga", "desserializacao", JK7('private static final ObjectInputFilter F = ObjectInputFilter.Config.createFilter("x.y.*;" + "*");'), True)
    add("K7-sem-negar-tudo", "desserializacao", JK7('private static final ObjectInputFilter F = ObjectInputFilter.Config.createFilter("x.y.Order;" + "maxdepth=4");'), True)
    add("K7-parte-nao-literal", "desserializacao", JK7('private static final ObjectInputFilter F = ObjectInputFilter.Config.createFilter(PREFIX + "!*");'), True)
    add("K7-sem-declaracao", "desserializacao", JK7(''), True)
    add("K7-parametro-sombreia", "desserializacao", {"src/D.java": JK7('private static final ObjectInputFilter F = ObjectInputFilter.Config.createFilter("x.y.Order;!*");')["src/D.java"].replace("Object ler(InputStream src)", "Object ler(InputStream src, ObjectInputFilter F)")}, True)

    # ---- K8 MAC-verified decode (+ import lines covered by their call sites)
    GK8 = lambda guarda, meio="": {"src/s.go": D("""
        package s

        import (
        \t"bytes"
        \t"crypto/hmac"
        \t"crypto/sha256"
        \t"encoding/gob"
        \t"log"
        )

        type C struct{ key []byte }

        type T struct{ N string }

        func sign(key, msg []byte) []byte {
        \tm := hmac.New(sha256.New, key)
        \tm.Write(msg)
        \treturn m.Sum(nil)
        }

        func (c *C) Load(sig, body, other []byte) (*T, bool) {
        %s
        %s
        \tvar v T
        \tgob.NewDecoder(bytes.NewReader(body)).Decode(&v)
        \tlog.Println(len(other))
        \treturn &v, true
        }
    """) % (guarda, meio)}
    G_OK = "\tif !hmac.Equal(sig, sign(c.key, body)) {\n\t\treturn nil, false\n\t}"
    add("K8+go-hmac", "desserializacao", GK8(G_OK), False)
    add("K8-go-outro-buffer", "desserializacao", GK8(G_OK.replace("c.key, body", "c.key, other")), True)
    add("K8-go-sem-saida", "desserializacao", GK8("\tif hmac.Equal(sig, sign(c.key, body)) {\n\t\tlog.Println(\"ok\")\n\t}"), True)
    add("K8-go-chave-literal", "desserializacao", GK8(G_OK.replace("c.key", '[]byte("SENTINELA_FALSA_K")')), True)
    add("K8-go-religado", "desserializacao", GK8(G_OK, "\tbody = other"), True)
    add("K8-go-sem-guarda", "desserializacao", GK8(""), True)
    PK8 = lambda guarda: {"src/s.py": D("""
        import hashlib
        import hmac
        import pickle


        def load(key, sig, body, other):
        %s
            return pickle.loads(body)
    """) % textwrap.indent(D(guarda), "    ")}
    add("K8+py-compare-digest", "desserializacao", PK8("""
        if not hmac.compare_digest(sig, hmac.new(key, body, hashlib.sha256).digest()):
            raise ValueError("sig")
    """), False)
    add("K8-py-outro-buffer", "desserializacao", PK8("""
        if not hmac.compare_digest(sig, hmac.new(key, other, hashlib.sha256).digest()):
            raise ValueError("sig")
    """), True)
    add("K8-py-chave-literal", "desserializacao", PK8("""
        if not hmac.compare_digest(sig, hmac.new(b"SENTINELA_FALSA_K", body, hashlib.sha256).digest()):
            raise ValueError("sig")
    """), True)
    add("K8-py-igualdade-simples", "desserializacao", PK8("""
        if sig != hmac.new(key, body, hashlib.sha256).digest():
            raise ValueError("sig")
    """), True)
    add("K8-py-mac-contra-mac", "desserializacao", PK8("""
        if not hmac.compare_digest(hmac.new(key, body, hashlib.sha256).digest(), hmac.new(key, body, hashlib.sha256).digest()):
            raise ValueError("sig")
    """), True)
    add("K8-py-mac-contra-nome-mac", "desserializacao", PK8("""
        esperado = hmac.new(key, body, hashlib.sha256).digest()
        if not hmac.compare_digest(esperado, hmac.new(key, body, hashlib.sha256).digest()):
            raise ValueError("sig")
    """), True)
    add("K8-go-mac-contra-mac", "desserializacao", GK8("\tif !hmac.Equal(sign(c.key, body), sign(c.key, body)) {\n\t\treturn nil, false\n\t}"), True)
    add("K8-go-import-sem-chamada", "desserializacao", {"src/i.go": 'package i\n\nimport (\n\t"encoding/gob"\n)\n\nvar _ = gob.Register\n'}, True)

    # ---- K12 body-proved masking helpers (segredos)
    PK12 = lambda corpo: {"src/m.py": D("""
        import logging

        logger = logging.getLogger(__name__)


        def _hide(v):
            %s


        def entrar(token):
            logger.info("token=%%s", _hide(token))
    """) % corpo}
    add("K12+py-fatia-curta", "segredos", PK12('return v[:2] + "***" if v else ""'), False)
    add("K12+py-literal", "segredos", PK12('return "***"'), False)
    add("K12-py-valor-inteiro", "segredos", PK12('return v + "***"'), True)
    add("K12-py-fatia-ilimitada", "segredos", PK12('return v[:n] + "***"'), True)
    add("K12-py-fatia-longa", "segredos", PK12('return v[:8] + "***"'), True)
    add("K12-py-ramo-devolve-valor", "segredos", PK12('return v[:2] + "***" if v else v'), True)
    add("K12-py-fatia-final-aberta", "segredos", PK12('return v[2:] + "***"'), True)
    TK12 = lambda corpo: {"src/m.ts": D("""
        function hide(v: string): string {
          %s
        }

        export function entrar(token: string) {
          console.log("token", hide(token));
        }
    """) % corpo}
    add("K12+ts-slice", "segredos", TK12('return v ? v.slice(0, 4) + "***" : "";'), False)
    add("K12-ts-slice-longo", "segredos", TK12('return v.slice(0, 12) + "***";'), True)
    add("K12-ts-substring-aberto", "segredos", TK12('return v.substring(4) + "***";'), True)

    # ---- K10 validated argv for non-shell exec (+ aliases)
    TK10 = lambda api, corpo: {"src/g.ts": D("""
        import { execFile, exec } from "node:child_process";
        import { promisify } from "node:util";

        const run = promisify(%s);
        const DIR = "/srv/repos";

        export async function historico(repo: string, d: string, userArg: string) {
        %s
        }
    """) % (api, textwrap.indent(D(corpo), "  "))}
    CHECA = 'if (!/^[a-z0-9-]{1,40}$/.test(repo)) return;\n'
    add("K10+ts-alias-execfile", "injecao", TK10("execFile", CHECA + 'await run("git", ["log", `${DIR}/${repo}`]);'), False)
    add("K10+ts-prefixo-literal", "injecao", TK10("execFile", 'if (!/^[0-9-]{1,10}$/.test(d)) return;\nawait run("git", ["log", "--since=" + d]);'), False)
    add("K10-ts-alias-shell", "injecao", TK10("exec", CHECA + "await run(`git log ${repo}`);"), True)
    add("K10-ts-sem-checagem", "injecao", TK10("execFile", 'await run("git", [userArg]);'), True)
    add("K10-ts-programa-dinamico", "injecao", TK10("execFile", CHECA + 'await run(repo, ["log"]);'), True)
    add("K10-ts-checagem-outro", "injecao", TK10("execFile", CHECA + 'await run("git", ["log", userArg]);'), True)
    add("K10-ts-traco-inicial", "injecao", TK10("execFile", 'await run("git", ["log", "-" + userArg]);'), True)
    K10D = lambda rx: {"src/g.ts": D("""
        import { execFile } from "node:child_process";

        export function historico(repo: string) {
          if (!/%s/.test(repo)) return;
          execFile("git", ["log", repo]);
        }
    """) % rx}
    add("K10+ts-direto", "injecao", K10D("^[a-z0-9][a-z0-9-]{0,39}$"), False)
    add("K10-ts-direto-traco-permitido", "injecao", K10D("^[a-z0-9-]{1,40}$"), True)
    add("K10-ts-shell-importado-usado", "injecao", {"src/g.ts": D("""
        import { execFile, exec } from "node:child_process";

        export function historico(repo: string) {
          if (!/^[a-z0-9][a-z0-9-]{0,39}$/.test(repo)) return;
          execFile("git", ["log", repo]);
          exec("git gc");
        }
    """)}, True)
    add("K10-ts-programa-shell", "injecao", {"src/g.ts": D("""
        import { execFile } from "node:child_process";

        export function historico(repo: string) {
          if (!/^[a-z0-9][a-z0-9-]{0,39}$/.test(repo)) return;
          execFile("sh", ["-c", repo]);
        }
    """)}, True)

    # ---- K11 composed SQL: inline literal ranges, numeric helpers, helper bodies
    GK11 = lambda lista: {"src/q.go": D("""
        package q

        import (
        \t"database/sql"
        \t"net/url"
        \t"strconv"
        \t"strings"
        )

        func Listar(db *sql.DB, q url.Values, keysFromRequest []string) {
        \twhere := []string{}
        \targs := []any{}
        \tfor _, k := range %s {
        \t\tif v := q.Get(k); v != "" {
        \t\t\targs = append(args, v)
        \t\t\twhere = append(where, k+" = $"+strconv.Itoa(len(args)))
        \t\t}
        \t}
        \tdb.Query("SELECT * FROM t WHERE "+strings.Join(where, " AND "), args...)
        }
    """) % lista}
    add("K11+go-range-literal", "injecao", GK11('[]string{"state", "kind"}'), False)
    add("K11-go-range-requisicao", "injecao", GK11("keysFromRequest"), True)
    PK11 = lambda lista: {"src/q.py": D("""
        def listar(cur, q, chaves):
            where, args = [], []
            for c in %s:
                if q.get(c):
                    args.append(q[c])
                    where.append(c + " = %%s")
            cur.execute("SELECT * FROM t WHERE " + " AND ".join(where), args)
    """) % lista}
    add("K11+py-for-tupla-literal", "injecao", PK11('("state", "kind")'), False)
    add("K11-py-for-parametro", "injecao", PK11("chaves"), True)
    add("K11-py-for-lista-mutavel-nomeada", "injecao", {"src/q.py": "COLS = [\"state\", \"kind\"]\n\n\n" + PK11("COLS")["src/q.py"]}, True)
    PK11n = lambda corpo: {"src/q.py": D("""
        def _num(n):
            %s


        def listar(cur, n, args):
            cur.execute("SELECT * FROM t LIMIT " + _num(n), args)
    """) % corpo}
    # C7-2: the receiver must be a proven handle (`cur = conn.cursor()`); a bare parameter receiver keeps the lens
    add("K11+py-ajudante-numerico", "injecao", {"src/q.py": PK11n("return str(int(n))")["src/q.py"].replace(
        "def listar(cur, n, args):\n", "def listar(conn, n, args):\n    cur = conn.cursor()\n")}, False)
    add("K11-py-ajudante-numerico-receptor-parametro", "injecao", PK11n("return str(int(n))"), True)
    add("K11-py-ajudante-texto", "injecao", PK11n("return str(n)"), True)

    PK11h = lambda lista: {"src/q.py": D("""
        def _where(filtros, chaves):
            partes = []
            for c in %s:
                if c in filtros:
                    partes.append(c + " = %%s")
            return " AND ".join(partes)


        def listar(cur, filtros, chaves, args):
            cur.execute("SELECT * FROM t WHERE " + _where(filtros, chaves), args)
    """) % lista}
    add("K11+py-ajudante-composto", "injecao", PK11h('("state", "kind")'), False)
    add("K11-py-ajudante-composto-parametro", "injecao", PK11h("chaves"), True)

    # ---- K13 redacting custom formatters (segredos, Rust Debug)
    RK13 = lambda derive, campo, uso='let config = Conf::from_env();\n    println!("{:?}", config);': {"src/c.rs": D("""
        use std::fmt;

        %sstruct Conf {
            host: String,
            api_key: String,
        }

        impl Conf {
            fn from_env() -> Conf {
                Conf { host: std::env::var("HOST").unwrap_or_default(), api_key: std::env::var("API_KEY").unwrap_or_default() }
            }
        }

        impl fmt::Debug for Conf {
            fn fmt(&self, f: &mut fmt::Formatter) -> fmt::Result {
                f.debug_struct("Conf").field("host", &self.host).field("api_key", %s).finish()
            }
        }

        pub fn run() {
            %s
        }
    """) % (derive, campo, uso)}
    add("K13+rust-debug-redigido", "segredos", RK13("", '&"<hidden>"'), False)
    add("K13-rust-debug-le-segredo", "segredos", RK13("", "&self.api_key"), True)
    add("K13-rust-derive", "segredos", RK13("#[derive(Clone)]\n#[derive(Debug)]\n", '&"<hidden>"'), True)
    add("K13-rust-tipo-desconhecido", "segredos", RK13("", '&"<hidden>"', 'let config = load();\n    println!("{:?}", config);'), True)

    # ---- K14 projection vs whole-record serialization (segredos)
    TK14 = lambda saida: {"src/u.ts": D("""
        import { ServerResponse } from "http";

        export function perfil(res: ServerResponse, user: { id: string; name: string; passwordHash: string }) {
          %s
        }
    """) % saida}
    add("K14+ts-projecao", "segredos", TK14("res.end(JSON.stringify({ id: user.id, name: user.name }));"), False)
    add("K14-ts-registro-inteiro", "segredos", TK14("res.end(JSON.stringify(user));"), True)
    add("K14-ts-espalhamento", "segredos", TK14("res.end(JSON.stringify({ ...user, extra: 1 }));"), True)
    add("K14-ts-json-espalhamento", "segredos", TK14("res.json({ ...user, extra: 1 });"), True)

    TK14b = lambda saida: {"src/m.ts": D("""
        interface Conta {
          id: string;
          apiKey: string;
        }

        export function mostrar(res: any, c: Conta) {
          %s
        }
    """) % saida}
    add("K14+ts-tipo-projecao", "segredos", TK14b("res.json({ id: c.id });"), False)
    add("K14-ts-tipo-inteiro", "segredos", TK14b("res.json(c);"), True)
    add("K14-ts-tipo-espalhado", "segredos", TK14b("res.json({ ...c, ok: true });"), True)

    # ---- K15 benign call statements before the guard exit
    GK15 = lambda corpo: {"src/h.go": D("""
        package h

        import (
        \t"net/http"
        \t"os"
        \t"path/filepath"
        \t"strings"
        )

        func Servir(w http.ResponseWriter, r *http.Request, name string, defaultName string) {
        \tif strings.Contains(name, "/") || strings.Contains(name, "..") {
        %s
        \t}
        \tos.ReadFile(filepath.Join("/srv/data", name))
        }
    """) % textwrap.indent(D(corpo), "\t\t")}
    add("K15+go-notfound-return", "caminho", GK15("http.NotFound(w, r)\nreturn"), False)
    add("K15-go-sem-saida", "caminho", GK15("http.NotFound(w, r)"), True)
    add("K15-go-atribuicao", "caminho", GK15("name = defaultName\nreturn"), True)
    add("K15-go-laco", "caminho", GK15("for i := 0; i < 1; i++ {\n\thttp.NotFound(w, r)\n}\nreturn"), True)
    TK15 = lambda corpo: {"src/h.ts": D("""
        import * as fs from "fs";
        import * as path from "path";

        export function servir(res: any, t: string) {
          if (!/^[a-z0-9]{1,20}$/.test(t)) { %s }
          return fs.readFileSync(path.join("/srv/data", t));
        }
    """) % corpo}
    add("K15+ts-writehead-end-return", "caminho", TK15('res.writeHead(400).end("denied"); return;'), False)
    add("K15-ts-sem-saida", "caminho", TK15('res.writeHead(400).end("denied");'), True)
    add("K15-ts-break", "caminho", TK15('res.writeHead(400).end("denied"); break;'), True)

    # ---- K16 same-file helpers in test-named files (never across files)
    AJ16 = 'def clean(name):\n    if "/" in name or ".." in name:\n        raise ValueError(name)\n    return name\n'
    USO16 = 'def ler(name):\n    n = clean(name)\n    return open(os.path.join("/srv/data", n), "rb")\n'
    add("K16+py-mesmo-arquivo-teste", "caminho", {"src/test_h.py": "import os\n\n\n" + AJ16 + "\n\n" + USO16}, False)
    add("K16-py-ajudante-so-no-teste", "caminho", {"src/h.py": "import os\nfrom test_h import clean\n\n\n" + USO16,
                                                   "src/test_h.py": "import os\n\n\n" + AJ16}, True)

    # ---- K17 borrow/view adapters in membership checks
    RK17 = lambda arg: {"src/k.rs": D("""
        use std::fs;

        const KNOWN: [&str; 2] = ["a.txt", "b.txt"];

        pub fn ler(name: String) -> Result<String, String> {
            if !KNOWN.contains(%s) {
                return Err("denied".into());
            }
            fs::read_to_string(format!("/srv/data/{}", name)).map_err(|e| e.to_string())
        }
    """) % arg}
    add("K17+rust-as-str", "caminho", RK17("&name.as_str()"), False)
    add("K17+rust-as-ref", "caminho", RK17("name.as_ref()"), False)
    add("K17+rust-deref", "caminho", RK17("&*name"), False)
    add("K17-rust-transformado", "caminho", RK17("&name.to_lowercase().as_str()"), True)
    add("K17-rust-outro-valor", "caminho", RK17("&other.as_str()"), True)

    # ---- L1: a sink inside the guard's own failure branch is not guarded (block end, K15 sink-free bodies)
    add("L1-py-sink-no-ramo", "injecao", {"src/r.py": D("""
        ALLOWED = frozenset({"a", "b"})


        def listar(cur, col):
            if col not in ALLOWED:
                cur.execute("SELECT * FROM t ORDER BY " + col)
                raise ValueError(col)
            return cur.fetchall()
    """)}, True)
    add("L1-ts-sink-no-ramo", "injecao", {"src/r.ts": D("""
        const ALLOWED = new Set(["a", "b"]);

        export function listar(db: any, col: string) {
          if (!ALLOWED.has(col)) {
            db.query("SELECT * FROM t ORDER BY " + col);
            throw new Error("bad");
          }
          return 1;
        }
    """)}, True)
    add("L1-java-sink-no-ramo", "injecao", {"src/R.java": D("""
        import java.sql.*;
        import java.util.*;

        class R {
            private static final Set<String> ALLOWED = Set.of("a", "b");

            void listar(Statement st, String col) throws SQLException {
                if (!ALLOWED.contains(col)) {
                    st.executeQuery("SELECT * FROM t ORDER BY " + col);
                    throw new IllegalArgumentException(col);
                }
            }
        }
    """)}, True)
    GL1 = lambda corpo: {"src/r.go": D("""
        package r

        import (
        \t"database/sql"
        \t"regexp"
        )

        var validCol = regexp.MustCompile(`^[a-z]{1,20}$`)

        func Listar(db *sql.DB, col string) error {
        \tif !validCol.MatchString(col) {
        %s
        \t\treturn nil
        \t}
        \tdb.Query("SELECT * FROM t ORDER BY " + col)
        \treturn nil
        }
    """) % corpo}
    add("L1-go-sink-no-ramo", "injecao", GL1('\t\tdb.Query("SELECT * FROM t ORDER BY " + col)'), True)
    add("L1+go-guarda-depois", "injecao", GL1('\t\tlog.Println("rejected")'), False)
    add("L1-ts-sink-no-ramo-mesma-linha", "injecao", {"src/r.ts": D("""
        const ALLOWED = new Set(["a", "b"]);

        export function listar(db: any, col: string) {
          if (!ALLOWED.has(col)) { db.query("SELECT * FROM t ORDER BY " + col); return; }
          return db.query("SELECT * FROM t ORDER BY " + col);
        }
    """)}, True)
    add("L1+ts-guarda-depois", "injecao", {"src/r.ts": D("""
        const ALLOWED = new Set(["a", "b"]);

        export function listar(db: any, col: string) {
          if (!ALLOWED.has(col)) {
            console.log("rejected");
            throw new Error("bad");
          }
          return db.query("SELECT * FROM t ORDER BY " + col);
        }
    """)}, False)

    # ---- recall: .request( on HTTP-client receivers (name part, or bound in the file to a client constructor)
    RQ2 = lambda corpo: {"src/c.py": "import requests\nimport httpx\nimport urllib3\n\n\n" + D(corpo)}
    add("R-sessao-ligada", "ssrf_xxe_redirect", RQ2("""
        def f(m, target):
            s = requests.Session()
            return s.request(m, target)
    """), True)
    add("R-httpx-client-with", "ssrf_xxe_redirect", RQ2("""
        def f(target):
            with httpx.Client() as c:
                return c.request("GET", target)
    """), True)
    add("R-urllib3-http", "ssrf_xxe_redirect", RQ2("""
        http = urllib3.PoolManager()


        def f(target):
            return http.request("GET", target)
    """), True)
    add("R-client-por-nome", "ssrf_xxe_redirect", RQ2("""
        def f(api_client, target):
            return api_client.request("GET", target)
    """), True)
    add("R-self-request-sem-ligacao", "ssrf_xxe_redirect", {"src/c.py": D("""
        class Handler:
            def f(self, m, target):
                return self.request(m, target)
    """)}, False)

    TK14c = lambda dest: {"src/u.ts": D("""
        export function perfil(res: any, row: any) {
          %s
          res.json({ ...user });
        }
    """) % dest}
    # L1 (OWASP API3): removing one secret field still leaks the others the record may hold: no rest credit
    add("K14-ts-resto-sem-senha", "segredos", TK14c("const { password, ...user } = row;"), True)
    add("K14-ts-resto-sem-hash", "segredos", TK14c("const { id, passwordHash, salt, ...user } = row;"), True)
    add("K14-ts-resto-com-reset-token", "segredos", {"src/u.ts": D("""
        interface Row { id: string; password: string; resetToken: string; }

        export function perfil(res: any, row: Row) {
          const { password, ...user } = row;
          res.json({ ...user });
        }
    """)}, True)
    add("K14-ts-resto-sem-campo-secreto", "segredos", TK14c("const { id, ...user } = row;"), True)
    add("K14-ts-espalhado-simples", "segredos", TK14c("const user = row;"), True)
    add("K14-ts-resto-religado", "segredos", TK14c("const { password, ...user } = row;\n  Object.assign(user, row);"), True)

    # ---- L2: Java failure-branch sink; OIS filters must be narrow
    add("L2-java-sink-no-ramo-update", "injecao", {"src/R.java": D("""
        import java.sql.*;
        import java.util.*;

        class R {
            private static final Set<String> ALLOWED = Set.of("a", "b");

            void gravar(Statement st, String col) throws SQLException {
                if (!ALLOWED.contains(col)) {
                    st.executeUpdate("INSERT INTO audit VALUES ('" + col + "')");
                    throw new IllegalArgumentException(col);
                }
            }
        }
    """)}, True)
    JF = lambda filtro: {"src/D.java": D("""
        import java.io.*;

        class D {
            Object ler(InputStream src) throws Exception {
                ObjectInputStream in = new ObjectInputStream(src);
                in.setObjectInputFilter(ObjectInputFilter.Config.createFilter("%s"));
                return in.readObject();
            }
        }
    """) % filtro}
    add("L2-ois-com-duplo", "desserializacao", JF("com.**;!*"), True)
    add("L2-ois-gadget", "desserializacao", JF("org.apache.commons.collections.**;!*"), True)
    add("L2-ois-java-tudo", "desserializacao", JF("java.**;!*"), True)
    add("L2-ois-dois-segmentos", "desserializacao", JF("com.example.*;!*"), True)
    add("L2+ois-estreito", "desserializacao", JF("com.example.dto.*;java.util.*;!*"), False)
    add("L2-ois-pojonode", "desserializacao", JF("com.fasterxml.jackson.databind.node.POJONode;!*"), True)
    add("L2-ois-url-dns", "desserializacao", JF("java.net.URL;!*"), True)
    add("L2+ois-duplo-estreito", "desserializacao", JF("com.example.dto.**;java.util.*;!*"), False)
    add("L2+ois-classe-e-limite", "desserializacao", JF("maxdepth=5;com.example.Order;java.lang.String;!*"), False)

    # ---- K3 conjunctive predicate helpers
    RK3 = lambda corpo: {"src/f.rs": D("""
        use std::fs;
        use std::path::Path;

        fn ok_name(s: &str) -> bool {
            %s
        }

        pub fn ler(tag: &str) -> Result<String, String> {
            if !ok_name(tag) {
                return Err("bad".to_string());
            }
            fs::read_to_string(Path::new("/srv/tags").join(tag)).map_err(|e| e.to_string())
        }
    """) % corpo}
    add("K3+rust-conjuncao", "caminho", RK3("!s.is_empty() && s.len() <= 40 && s.chars().all(|c| c.is_ascii_alphanumeric())"), False)
    add("K3-rust-disjuncao", "caminho", RK3("s.is_empty() || s.chars().all(|c| c.is_ascii_alphanumeric())"), True)
    add("K3-rust-negacao", "caminho", RK3("!(s.contains(\"..\"))"), True)
    add("K3-rust-negacao-conjunto", "caminho", RK3("!(s.len() <= 40 && s.chars().all(|c| c.is_ascii_alphanumeric()))"), True)
    add("K3-rust-sem-checagem", "caminho", RK3("!s.is_empty() && s.len() <= 40"), True)
    PK3 = lambda corpo, lista='frozenset({"a.example.test", "b.example.test"})': {"src/h.py": D("""
        import requests
        from urllib.parse import urlparse

        _PERMITTED = %s


        def _host_ok(u):
            p = urlparse(u)
            return %s


        def buscar(u):
            if not _host_ok(u):
                raise ValueError(u)
            return requests.get(u, timeout=5)
    """) % (lista, corpo)}
    add("K3+py-conjuncao", "ssrf_xxe_redirect", PK3('(p.scheme == "https" and p.hostname in _PERMITTED)'), False)
    add("K3-py-disjuncao", "ssrf_xxe_redirect", PK3('(p.scheme == "https" or p.hostname in _PERMITTED)'), True)
    add("K3-py-lista-mutavel", "ssrf_xxe_redirect", PK3('(p.scheme == "https" and p.hostname in _PERMITTED)', '{"a.example.test"}'), True)
    add("K3-py-ternario", "ssrf_xxe_redirect", PK3('p.hostname in _PERMITTED if p else True'), True)

    # ---- K5 TS non-exported const literal allowlist (Python/Go closed world NOT implemented: decision)
    TK5 = lambda decl, extra="": {"src/h.ts": D("""
        import axios from "axios";

        %s

        export async function buscar(raw: string) {
          const u = new URL(raw);
          if (!PERMITTED.has(u.hostname)) throw new Error("denied");
          %s
          return axios.get(u.toString());
        }
    """) % (decl, extra)}
    SET = 'const PERMITTED = new Set(["a.example.test", "b.example.test"]);'
    add("K5+ts-set", "ssrf_xxe_redirect", TK5(SET), False)
    add("K5+ts-array", "ssrf_xxe_redirect", {"src/h.ts": TK5('const PERMITTED = ["a.example.test", "b.example.test"];')["src/h.ts"].replace("PERMITTED.has(u.hostname)", "PERMITTED.includes(u.hostname)")}, False)
    add("K5-ts-exportado", "ssrf_xxe_redirect", TK5("export " + SET), True)
    add("K5-ts-export-lista", "ssrf_xxe_redirect", TK5(SET + "\nexport { PERMITTED };"), True)
    add("K5-ts-mutado", "ssrf_xxe_redirect", TK5(SET, "PERMITTED.add(raw);"), True)
    add("K5-ts-nao-literal", "ssrf_xxe_redirect", TK5("const PERMITTED = new Set(loadHosts());"), True)
    add("K5-ts-passado", "ssrf_xxe_redirect", TK5(SET, "register(PERMITTED);"), True)
    add("K5-ts-let", "ssrf_xxe_redirect", TK5(SET.replace("const", "let")), True)
    add("K5-ts-script", "ssrf_xxe_redirect", {"src/h.ts": TK5(SET)["src/h.ts"].replace('import axios from "axios";', "").replace("export async function", "async function")}, True)
    add("K5-py-set-mutavel", "ssrf_xxe_redirect", {"src/h.py": D("""
        import requests
        from urllib.parse import urlparse

        _PERMITTED = {"a.example.test", "b.example.test"}


        def buscar(u):
            p = urlparse(u)
            if p.hostname not in _PERMITTED:
                raise ValueError(u)
            return requests.get(u, timeout=5)
    """)}, True)
    add("K5-go-map-mutavel", "ssrf_xxe_redirect", {"src/h.go": D("""
        package h

        import (
        \t"net/http"
        \t"net/url"
        )

        var permitted = map[string]bool{"a.example.test": true}

        func Buscar(raw string) error {
        \tu, err := url.Parse(raw)
        \tif err != nil || !permitted[u.Hostname()] {
        \t\treturn err
        \t}
        \t_, err = http.Get(u.String())
        \treturn err
        }
    """)}, True)
    return C


def _casos_ciclo6() -> dict:
    D = textwrap.dedent
    C = {}

    def add(n, lente, arquivos, kept): C[n] = (lente, arquivos, kept)

    # ---- M1a/M1c: file-level facts inside helper summaries
    TM1 = lambda base="const ROOT = resolve(\"/srv/files\");", extra="": {"src/f.ts": D("""
        import { resolve, relative, isAbsolute } from "node:path";
        import { readFileSync } from "node:fs";

        %s
        %s
        function inside(n: string): string | null {
          const full = resolve(ROOT, n);
          const rel = relative(ROOT, full);
          if (rel === "" || rel.startsWith("..") || isAbsolute(rel)) return null;
          return full;
        }

        export function h(n: string) {
          const f = inside(n);
          if (!f) return;
          return readFileSync(f);
        }
    """) % (base, extra)}
    add("M1a+ts-ajudante-relative", "caminho", TM1(), False)
    add("M1a-ts-relative-sombreado", "caminho", {"src/f.ts": TM1()["src/f.ts"].replace(
        'import { resolve, relative, isAbsolute } from "node:path";',
        'import { resolve, isAbsolute } from "node:path";\n\nfunction relative(a: string, b: string) { return b; }')}, True)
    add("M1a-ts-base-let", "caminho", TM1('let ROOT = resolve("/srv/files");'), True)
    add("M1c+ts-base-var-no-texto", "caminho", TM1('const ROOT = resolve("/var/lib/app");'), False)
    add("M1c-ts-base-let-var-no-texto", "caminho", TM1('let ROOT = resolve("/var/lib/app");'), True)

    # ---- M1b: brace-less returns in helpers
    TM1b = lambda cedo="return null": {"src/v.ts": D("""
        const HOSTS = new Set(["a.example.test", "b.example.test"]);
        const FALLBACK = "https://a.example.test/";

        function vet(s: string | null): URL | null {
          if (!s) %s;
          try {
            const u = new URL(s);
            if (u.protocol !== "https:") return null;
            return HOSTS.has(u.hostname) ? u : null;
          } catch {
            return null;
          }
        }

        export async function buscar(raw: string | null) {
          const t = vet(raw);
          if (!t) return;
          return fetch(t);
        }
    """) % cedo}
    add("M1b+ts-retornos-sem-chaves", "ssrf_xxe_redirect", TM1b(), False)
    add("M1b-ts-retorno-cedo-de-dado", "ssrf_xxe_redirect", TM1b("return new URL(FALLBACK + s)"), True)

    # ---- M1d: extra disjuncts in JSON GUARD lines
    GM1 = lambda guarda: {"src/v.go": D("""
        package v

        import (
        \t"net/http"
        \t"net/url"
        )

        const apiHost = "api.example.test"

        func vet(raw string, strict bool, other *url.URL) (*url.URL, bool) {
        \tu, err := url.Parse(raw)
        \tif err != nil || u.Scheme != "https" {
        \t\treturn nil, false
        \t}
        \t%s {
        \t\treturn nil, false
        \t}
        \treturn u, true
        }

        func Buscar(raw string) {
        \tt, ok := vet(raw, true, nil)
        \tif !ok {
        \t\treturn
        \t}
        \thttp.Get(t.String())
        }
    """) % guarda}
    add("M1d+go-disjuncao", "ssrf_xxe_redirect", GM1('if u.Hostname() != apiHost || (u.Port() != "" && u.Port() != "443")'), False)
    add("M1d-go-conjuncao-topo", "ssrf_xxe_redirect", GM1("if u.Hostname() != apiHost && strict"), True)
    add("M1d-go-atribuicao", "ssrf_xxe_redirect", GM1("if u.Hostname() != apiHost || (u = other) == nil"), True)
    PM1 = lambda guarda: {"src/s.py": D("""
        import hashlib
        import hmac
        import pickle


        def _mac(key, body):
            return hmac.new(key, body, hashlib.sha256).digest()


        def load(key, sig, body, ok):
            if %s:
                raise PermissionError()
            return pickle.loads(body)
    """) % guarda}
    add("M1d+py-mac-disjuncao", "desserializacao", PM1("not ok or not hmac.compare_digest(sig, _mac(key, body))"), False)
    add("M1d-py-mac-conjuncao", "desserializacao", PM1("not ok and not hmac.compare_digest(sig, _mac(key, body))"), True)
    add("M1d-go-mac-sem-saida", "desserializacao", {"src/s.go": D("""
        package s

        import (
        \t"bytes"
        \t"crypto/hmac"
        \t"crypto/sha256"
        \t"encoding/gob"
        \t"log"
        )

        func mac(key, b []byte) []byte {
        \tm := hmac.New(sha256.New, key)
        \tm.Write(b)
        \treturn m.Sum(nil)
        }

        func Load(key, sig, body []byte, x bool) {
        \tif !hmac.Equal(sig, mac(key, body)) || x {
        \t\tlog.Print("bad")
        \t}
        \tvar v map[string]string
        \tgob.NewDecoder(bytes.NewReader(body)).Decode(&v)
        }
    """)}, True)
    # ---- M2a: immutable literal constants are protected data
    RM2 = lambda decl: {"src/d.rs": D("""
        use std::fs::File;

        %s
        const KNOWN: [&str; 2] = ["main", "audit"];

        pub fn dump(db: String) -> Result<(), String> {
            if !KNOWN.contains(&db.as_str()) {
                return Err("denied".into());
            }
            let target = format!("{}/{}.dump", OUT_DIR, db);
            File::create(&target).map_err(|e| e.to_string())?;
            Ok(())
        }
    """) % decl}
    add("M2a+rust-const", "caminho", RM2('const OUT_DIR: &str = "/var/out";'), False)
    add("M2a+rust-static", "caminho", RM2('static OUT_DIR: &str = "/var/out";'), False)
    add("M2a-rust-static-mut", "caminho", RM2('static mut OUT_DIR: &str = "/var/out";'), True)
    add("M2a-rust-nao-literal", "caminho", RM2('const OUT_DIR: &str = env!("X");'), True)
    GM2 = lambda decl: {"src/d.go": D("""
        package d

        import (
        \t"os"
        \t"strings"
        )

        %s

        func Ler(name string) ([]byte, error) {
        \tif strings.Contains(name, "/") || strings.Contains(name, "..") {
        \t\treturn nil, os.ErrPermission
        \t}
        \treturn os.ReadFile(outDir + "/" + name)
        }
    """) % decl}
    add("M2a+go-const", "caminho", GM2('const outDir = "/var/out"'), False)
    add("M2a+go-bloco-const", "caminho", GM2('const (\n\tmode = 1\n\toutDir = "/var/out"\n)'), False)
    add("M2a-go-var", "caminho", GM2('var outDir = "/var/out"'), True)

    # ---- M2a (L1): a binding between the top level and the sink shadows the constant
    GS = lambda corpo: {"src/s.go": "package s\n\nimport \"database/sql\"\n\nconst col = \"id\"\n\n" + corpo}
    add("M2a+go-const-sql", "injecao", GS('func handler(db *sql.DB) { db.Query("SELECT * FROM t ORDER BY " + col) }\n'), False)
    add("M2a-go-parametro-sombra", "injecao", GS('func handler(db *sql.DB, col string) { db.Query("SELECT * FROM t ORDER BY " + col) }\n'), True)
    TS = lambda assinatura, corpo='return db.query("SELECT * FROM t ORDER BY " + name);': {"src/s.ts": (
        'import { Pool } from "pg";\n\nconst name = "id";\n\nexport async function handler(' + assinatura + ') {\n  '
        + corpo + '\n}\n')}
    add("M2a+ts-const-sql", "injecao", TS("db: Pool"), False)
    add("M2a-ts-parametro-sombra", "injecao", TS("db: Pool, name: string"), True)
    add("M2a-ts-desestruturado-sombra", "injecao", TS("db: Pool, { name }: any"), True)
    add("M2a-ts-catch-sombra", "injecao", TS("db: Pool", 'try { await db.query("SELECT 1"); } catch (name) {\n    return db.query("SELECT * FROM t ORDER BY " + name);\n  }'), True)
    JS = lambda corpo, assinatura="Statement st": {"src/S.java": D("""
        import java.sql.*;
        import java.util.*;

        class S {
            private static final String col = "id";

            public ResultSet handle(%s) throws SQLException {
        %s
            }
        }
    """) % (assinatura, textwrap.indent(D(corpo), "        "))}
    SQLJ = 'return st.executeQuery("SELECT * FROM t ORDER BY " + col);'
    add("M2a+java-const-sql", "injecao", JS(SQLJ), False)
    add("M2a-java-parametro-sombra", "injecao", JS(SQLJ, "Statement st, String col"), True)
    JSQ = JS(SQLJ, "Statement st, List<String> xs")["src/S.java"]
    JV = lambda corpo: {"src/S.java": JSQ.replace(SQLJ, corpo)}
    add("M2a+java-local-outro-nome", "injecao", JV('String x = xs.get(0);\n        ' + SQLJ), False)
    add("M2a-java-local-sombra", "injecao", JV('String col = xs.get(0);\n        ' + SQLJ), True)
    LAMBDA = 'xs.forEach(%s -> { try { st.executeQuery("SELECT * FROM t ORDER BY " + col); } catch (SQLException e) { } });\n        return null;'
    add("M2a+java-lambda-outro-nome", "injecao", JV(LAMBDA % "x"), False)
    add("M2a-java-lambda-sombra", "injecao", JV(LAMBDA % "col"), True)
    CATCH = 'try { return st.executeQuery("SELECT 1"); } catch (%s) {\n            return st.executeQuery("SELECT * FROM t ORDER BY " + col);\n        }'
    add("M2a+java-catch-outro-nome", "injecao", JV(CATCH % "SQLException e"), False)
    add("M2a-java-catch-sombra", "injecao", JV(CATCH % "SQLException col"), True)

    JT = lambda params: {"src/Q.java": D("""
        import java.sql.*;

        class Q {
            private static final String table = "users";

            void query(%s) throws Exception { st.executeQuery("SELECT * FROM t ORDER BY " + table); }
        }
    """) % params}
    add("M2a+java-campo-minusculo", "injecao", JT("Statement st"), False)
    add("M2a-java-campo-minusculo-sombra", "injecao", JT("Statement st, String table"), True)
    add("M2a-go-parametro-table", "injecao", {"src/t.go": 'package t\n\nimport "database/sql"\n\nconst table = "users"\n\n'
        'func q(db *sql.DB, table string) { db.Query("SELECT * FROM " + table) }\n'}, True)
    # ---- M2a (L1 round 2): parameter lists spanning lines; whole-file binding scan
    TSN = lambda corpo: {"src/m.ts": 'import { Pool } from "pg";\n\nconst name = "id";\n\n' + D(corpo)}
    add("M2a-ts-assinatura-multilinha", "injecao", TSN("""
        export async function handler(
          db: Pool,
          name: string,
        ) {
          return db.query("SELECT * FROM t ORDER BY " + name);
        }
    """), True)
    add("M2a-ts-propriedade-function", "injecao", TSN("""
        export const api = {
          run: async function (
            db: Pool,
            name: string,
          ) {
            return db.query("SELECT * FROM t ORDER BY " + name);
          },
        };
    """), True)
    add("M2a-ts-arrow-padrao", "injecao", TSN("""
        export function handler(db: Pool, req: any) {
          const go = (name = req.q) => { return db.query("SELECT * FROM t ORDER BY " + name); };
          return go();
        }
    """), True)
    add("M2a+ts-leitura-simples", "injecao", TSN("""
        export function handler(db: Pool) {
          console.log(name);
          return db.query("SELECT * FROM t ORDER BY " + name);
        }
    """), False)
    add("M2a-go-func-literal-multilinha", "injecao", {"src/l.go": D("""
        package l

        import "database/sql"

        const col = "id"

        func apply(xs []string, f func(string)) {
        \tfor _, x := range xs {
        \t\tf(x)
        \t}
        }

        func Handler(db *sql.DB, xs []string) {
        \tapply(xs, func(
        \t\tcol string,
        \t) {
        \t\tdb.Query("SELECT * FROM t ORDER BY " + col)
        \t})
        }
    """)}, True)
    # ---- M2a (L2 round 2): long signatures and Java binding forms
    muitos = "".join("  a%d: string,\n" % k for k in range(11))
    add("M2a-ts-desestruturado-longo", "injecao", {"src/q.ts": 'import { Pool } from "pg";\n\nconst table = "users";\n\n'
        "interface Args { [k: string]: string }\n\nexport async function q(db: Pool, {\n"
        + "".join("  a%d,\n" % k for k in range(11)) + "  table,\n}: Args) {\n"
        '  return db.query("SELECT * FROM " + table);\n}\n'}, True)
    add("M2a-ts-arrow-longa", "injecao", {"src/q.ts": 'import { Pool } from "pg";\n\nconst table = "users";\n\n'
        "export const q = async (\n  db: Pool,\n" + muitos + "  table: string,\n) => {\n"
        '  return db.query("SELECT * FROM " + table);\n};\n'}, True)
    add("M2a-go-assinatura-longa", "injecao", {"src/q.go": 'package q\n\nimport "database/sql"\n\nconst table = "users"\n\n'
        "func Q(\n\tdb *sql.DB,\n" + "".join("\ta%d string,\n" % k for k in range(12)) + "\ttable string,\n) {\n"
        '\tdb.Query("SELECT * FROM " + table)\n}\n'}, True)
    GG = lambda func: {"src/g.go": 'package g\n\nimport "database/sql"\n\nconst table = "users"\n\ntype S[K comparable] struct{ m map[K]string }\n\n'
        + func + '\n'}
    add("M2a+go-generica-sem-sombra", "injecao", GG('func Q[T ~string](db *sql.DB, t T) { db.Query("SELECT * FROM " + table) }'), False)
    add("M2a-go-generica-parametro", "injecao", GG('func Q[T ~string](db *sql.DB, table T) { db.Query("SELECT * FROM " + string(table)) }'), True)
    add("M2a-go-generica-multilinha", "injecao", GG('func Q[T ~string](\n\tdb *sql.DB,\n\ttable T,\n) {\n\tdb.Query("SELECT * FROM " + string(table))\n}'), True)
    add("M2a-go-generica-colchetes-aninhados", "injecao", GG('func Q[E any, T ~[]E](\n\tdb *sql.DB,\n\ttable string,\n\t_ T,\n) {\n\tdb.Query("SELECT * FROM " + table)\n}'), True)
    add("M2a-go-metodo-receptor-generico", "injecao", GG('func (s *S[K]) Q(\n\tdb *sql.DB,\n\ttable string,\n) {\n\tdb.Query("SELECT * FROM " + table)\n}'), True)
    JB = lambda corpo: {"src/A.java": "import java.sql.*;\n\nclass A {\n    private static final String col = \"id\";\n\n" + D(corpo) + "}\n"}
    add("M2a-java-instanceof-padrao", "injecao", JB("""
        ResultSet q(Statement st, Object o) throws SQLException {
            if (o instanceof String col && !col.isEmpty()) {
                return st.executeQuery("SELECT * FROM t ORDER BY " + col);
            }
            return null;
        }
    """), True)
    add("M2a-java-construtor", "injecao", JB("""
        A(Statement st, String col) {
            try { st.executeQuery("SELECT * FROM t ORDER BY " + col); } catch (SQLException e) { }
        }
    """), True)
    add("M2a-java-classe-aninhada", "injecao", JB("""
        static class Inner {
            private String col;
            ResultSet q(Statement st) throws SQLException {
                return st.executeQuery("SELECT * FROM t ORDER BY " + col);
            }
        }
    """), True)
    add("M2a-java-segunda-classe", "injecao", {"src/A.java": JB("void nada() { }\n")["src/A.java"] + D("""

        class B {
            String col;
            ResultSet q(Statement st) throws SQLException {
                return st.executeQuery("SELECT * FROM t ORDER BY " + col);
            }
        }
    """)}, True)

    PS2 = lambda prog, uso: {"src/r2.py": "import subprocess\nfrom subprocess import PIPE, Popen\n\n\ndef rodar(user):\n    p = " + prog + "\n    p.wait\n    " + uso + "\n"}
    add("STDIN+py-popen-duas-etapas", "injecao", PS2('subprocess.Popen(["bash"], stdin=PIPE)', "p.communicate(user)"), True)
    add("STDIN+py-popen-stdin-write", "injecao", PS2('Popen(["sh", "-s"], stdin=PIPE)', "p.stdin.write(user)"), True)
    add("STDIN-py-popen-sort", "injecao", PS2('Popen(["sort"], stdin=PIPE)', "p.communicate(user)"), False)
    add("STDIN-py-popen-literal", "injecao", PS2('Popen(["bash"], stdin=PIPE)', 'p.communicate(b"echo ok")'), False)

    # ---- L1: a shell/interpreter fed data through stdin is code injection
    PS = lambda chamada: {"src/r.py": "import subprocess\nfrom subprocess import PIPE, Popen\n\n\ndef rodar(user, data):\n    " + chamada + "\n"}
    add("STDIN+py-sh-input", "injecao", PS('subprocess.run(["sh"], input=user)'), True)
    add("STDIN+py-bash-s-input", "injecao", PS('subprocess.run(["bash", "-s"], input=data)'), True)
    add("STDIN+py-popen-communicate", "injecao", PS('Popen(["bash"], stdin=PIPE).communicate(user)'), True)
    add("STDIN-py-sort", "injecao", PS('subprocess.run(["sort"], input=user)'), False)
    add("STDIN-py-bash-script", "injecao", PS('subprocess.run(["bash", "job.sh"], input=user)'), False)
    add("STDIN-py-sh-literal", "injecao", PS('subprocess.run(["sh"], input="echo ok")'), False)

    # ---- M2b: process-builder I/O redirection is not command text
    RM2b = lambda cadeia: {"src/p.rs": D("""
        use std::fs::File;
        use std::process::{Command, Stdio};

        const KNOWN: [&str; 2] = ["main", "audit"];

        pub fn dump(db: String, raw: String, cmd: String) -> std::io::Result<()> {
            if !KNOWN.contains(&db.as_str()) {
                return Ok(());
            }
            let file = File::create("/var/out/dump.sql")?;
            %s.status()?;
            Ok(())
        }
    """) % cadeia}
    add("M2b+rust-stdout", "injecao", RM2b('Command::new("pg_dump").arg("--no-owner").arg(&db).stdout(Stdio::from(file))'), False)
    add("M2b-rust-shell", "injecao", RM2b('Command::new("sh").arg("-c").arg(cmd).stdout(Stdio::piped())'), True)
    add("M2b-rust-arg-cru", "injecao", RM2b('Command::new("tool").arg(&raw).stdout(Stdio::from(file))'), True)
    # ---- M3: K6 for returned values
    RM3 = lambda ramo, ret="Ok(p)": {"src/w.rs": D("""
        use std::fs;
        use std::io;
        use std::path::PathBuf;

        const ROOT: &str = "/srv/www";

        fn denied() -> io::Error {
            io::Error::new(io::ErrorKind::PermissionDenied, "denied")
        }

        fn locate(req: &str, extra: &str) -> io::Result<PathBuf> {
            let root = fs::canonicalize(ROOT)?;
            let mut p = fs::canonicalize(root.join(req))?;
            if !p.starts_with(&root) {
                return Err(denied());
            }
            if p.is_dir() {
        %s
            }
            %s
        }

        pub fn servir(req: &str) -> io::Result<Vec<u8>> {
            let p = locate(req, "")?;
            fs::read(p)
        }
    """) % (textwrap.indent(D(ramo), "        "), ret)}
    GUARDADO = """
        p = fs::canonicalize(p.join("index.html"))?;
        if !p.starts_with(&root) {
            return Err(denied());
        }
    """
    add("M3+rust-toda-definicao", "caminho", RM3(GUARDADO), False)
    add("M3-rust-definicao-sem-guarda", "caminho", RM3('p = p.join("index.html");'), True)
    add("M3-rust-retorna-outra-expressao", "caminho", RM3(GUARDADO, "Ok(p.join(extra))"), True)

    # ---- M4a: tuple returns (only the first name is credited)
    PM4 = lambda ajudante, chamada: {"src/q.py": D("""
        ALLOWED_COLS = ("state", "kind")


        %s


        def listar(cur, filters):
            %s
    """) % (D(ajudante).strip().replace("\n", "\n"), chamada)}
    WHERE = """
        def _where(f):
            parts, params = [], []
            for col in ALLOWED_COLS:
                if f.get(col):
                    parts.append(f"{col} = ?")
                    params.append(f[col])
            sql = (" WHERE " + " AND ".join(parts)) if parts else ""
            return sql, params
    """
    add("M4a+py-tupla", "injecao", PM4(WHERE, 'where, params = _where(filters)\n    cur.execute("SELECT * FROM t" + where, params)'), False)
    add("M4a-py-tupla-segundo-nome", "injecao", PM4(WHERE, 'params, where = _where(filters)\n    cur.execute("SELECT * FROM t" + where, params)'), True)
    add("M4a-py-primeiro-cru", "injecao", PM4('def _where(f):\n    return f.get("x"), "a"', 'where, params = _where(filters)\n    cur.execute("SELECT * FROM t" + where, params)'), True)

    # ---- M4b: conditional expressions in composed SQL
    JM4 = lambda sufixo: {"src/Q.java": D("""
        import java.sql.*;
        import java.util.*;

        class Q {
            private static final Set<String> COLS = Set.of("name", "sku");

            ResultSet listar(Connection c, String column, boolean descending, String dir) throws SQLException {
                if (!COLS.contains(column)) throw new IllegalArgumentException(column);
                String sql = "SELECT * FROM t ORDER BY " + column + %s;
                return c.createStatement().executeQuery(sql);
            }
        }
    """) % sufixo}
    add("M4b+java-ternario-literais", "injecao", JM4('(descending ? " DESC" : " ASC")'), False)
    add("M4b-java-ternario-dado", "injecao", JM4('(descending ? dir : " ASC")'), True)
    # ---- M5: origins across continuation lines and through private callees; immutable map lookups
    JM5 = lambda chave, mod="private", extra="": {"src/S.java": D("""
        import java.sql.*;
        import java.util.*;

        class S {
            private static final Map<String, String> SORTS = Map.of("name", "name", "sku", "sku");
            private Connection c;

            public List<String> handle(Map<String, String> q) throws SQLException {
                return search(SORTS.getOrDefault(%s, "name"));
            }
        %s
            %s List<String> search(String col) throws SQLException {
                String sql = "SELECT id FROM t ORDER BY "
                        + col;
                c.prepareStatement(sql).executeQuery();
                return List.of();
            }
        }
    """) % (chave, textwrap.indent(D(extra), "    "), mod)}
    add("M5+java-privado-multilinha", "injecao", JM5('q.getOrDefault("s", "name")'), False)
    add("M5-java-publico", "injecao", JM5('q.getOrDefault("s", "name")', "public"), True)
    add("M5-java-segundo-chamador-cru", "injecao", JM5('q.getOrDefault("s", "name")', extra="""
        public List<String> outro(Map<String, String> q) throws SQLException {
            return search(q.get("s"));
        }
    """), True)
    add("M5-java-padrao-dado", "injecao", {"src/S.java": JM5('q.getOrDefault("s", "name")')["src/S.java"].replace(
        'SORTS.getOrDefault(q.getOrDefault("s", "name"), "name")', 'SORTS.getOrDefault(q.get("s"), q.get("d"))')}, True)
    JM5b = lambda rhs: {"src/S.java": D("""
        import java.sql.*;
        import java.util.*;

        class S {
            private static final Map<String, String> SORTS = Map.of("name", "name", "sku", "sku");

            public ResultSet handle(Statement st, Map<String, String> q) throws SQLException {
                String col = %s;
                return st.executeQuery("SELECT id FROM t ORDER BY " + col);
            }
        }
    """) % rhs}
    add("M5+java-mapa-chave-aninhada", "injecao", JM5b('SORTS.getOrDefault(q.getOrDefault("s", "name"), "name")'), False)
    add("M5-java-mapa-padrao-dado", "injecao", JM5b('SORTS.getOrDefault(q.get("s"), q.get("d"))'), True)
    JM = lambda params: {"src/S.java": JM5b('SORTS.getOrDefault(q.getOrDefault("s", "name"), "name")')["src/S.java"].replace(
        "Statement st, Map<String, String> q", params)}
    add("M5+java-mapa-nao-sombreado", "injecao", JM("Statement st, Map<String, String> q"), False)
    add("M5-java-mapa-sombreado-parametro", "injecao", JM("Statement st, Map<String, String> q, Map<String, String> SORTS"), True)

    # ---- M7: MAC verification completed (disjuncts, method on the same receiver, encode-only package uses)
    GM7 = lambda guarda, extra="": {"src/c.go": D("""
        package c

        import (
        \t"bytes"
        \t"crypto/hmac"
        \t"crypto/sha256"
        \t"encoding/gob"
        )

        type Codec struct{ Key []byte }

        type Other struct{ Key []byte }

        type T struct{ N string }

        func (c Codec) mac(p []byte) []byte {
        \tm := hmac.New(sha256.New, c.Key)
        \tm.Write(p)
        \treturn m.Sum(nil)
        }

        func (o Other) mac(p []byte) []byte {
        \tm := hmac.New(sha256.New, o.Key)
        \tm.Write(p)
        \treturn m.Sum(nil)
        }

        func (c Codec) Encode(v T) ([]byte, error) {
        \tvar b bytes.Buffer
        \terr := gob.NewEncoder(&b).Encode(v)
        \treturn b.Bytes(), err
        }

        func (c Codec) Decode(sig, body, other []byte, ok bool, err error, o Other) (*T, bool) {
        \t%s {
        \t\treturn nil, false
        \t}
        \tvar v T
        \tgob.NewDecoder(bytes.NewReader(body)).Decode(&v)
        \treturn &v, true
        }
        %s
    """) % (guarda, extra)}
    add("M7+go-metodo-receptor", "desserializacao", GM7("if !ok || err != nil || !hmac.Equal(sig, c.mac(body))"), False)
    add("M7-go-outro-buffer", "desserializacao", GM7("if !hmac.Equal(sig, c.mac(other))"), True)
    add("M7-go-outro-tipo-receptor", "desserializacao", GM7("if !hmac.Equal(sig, o.mac(body))"), True)
    add("M7+go-so-codificacao", "desserializacao", {"src/e.go": 'package e\n\nimport (\n\t"bytes"\n\t"encoding/gob"\n)\n\nfunc Enc(v any) []byte {\n\tvar b bytes.Buffer\n\tgob.NewEncoder(&b).Encode(v)\n\treturn b.Bytes()\n}\n'}, False)
    add("M7-go-pacote-como-valor", "desserializacao", GM7("if !hmac.Equal(sig, c.mac(body))", "\nvar _ = gob.Register\n"), True)
    # ---- M8a (K14b): projection helpers (M8b NOT implemented: decision)
    TM8 = lambda ajudante, uso="const body = toPublic(user, n);\n  res.end(JSON.stringify(body));": {"src/p.ts": D("""
        import { ServerResponse } from "http";

        interface UserRow {
          name: string;
          bio: string;
          passwordHash: string;
        }

        %s

        export function perfil(res: ServerResponse, user: UserRow, n: number) {
          %s
        }
    """) % (ajudante, uso)}
    PUB = "function toPublic(u: UserRow, n: number) { return { name: u.name, bio: u.bio, followers: n }; }"
    add("M8a+ts-projecao", "segredos", TM8(PUB), False)
    add("M8a+ts-projecao-await", "segredos", TM8(PUB.replace("function", "async function"), "const body = await toPublic(user, n);\n  res.end(JSON.stringify(body));"), False)
    add("M8a-ts-valor-secreto", "segredos", TM8("function toPublic(u: UserRow, n: number) { return { name: u.name, avatar: u.passwordHash }; }"), True)
    add("M8a-ts-exportado", "segredos", TM8("export " + PUB), True)
    add("M8a-ts-espalha", "segredos", TM8("function toPublic(u: UserRow, n: number) { return { ...u, extra: 1 }; }"), True)
    add("M8a-ts-outra-serializacao", "segredos", TM8(PUB, "const body = toPublic(user, n);\n  res.end(JSON.stringify(body));\n  res.end(JSON.stringify(user));"), True)
    add("M8a-ts-chave-secreta", "segredos", TM8("function toPublic(u: UserRow, n: number) { return { name: u.name, passwordHash: n }; }"), True)
    add("M8a-ts-sem-modulo", "segredos", {"src/p.ts": TM8(PUB)["src/p.ts"].replace('import { ServerResponse } from "http";', "").replace("export function", "function")}, True)
    # ---- M9: numeric helpers inside other calls; rune helper only with len(..) arguments
    GM9 = lambda ajudante, arg="len(args)": {"src/q.go": D("""
        package q

        import (
        \t"database/sql"
        \t"net/url"
        \t"strings"
        )

        %s

        func Listar(db *sql.DB, q url.Values, userInt int) {
        \twhere := []string{}
        \targs := []any{}
        \tfor _, k := range []string{"state", "kind"} {
        \t\tif v := q.Get(k); v != "" {
        \t\t\targs = append(args, v)
        \t\t\twhere = append(where, k+" = $"+h(%s))
        \t\t}
        \t}
        \tdb.Query("SELECT * FROM t WHERE "+strings.Join(where, " AND "), args...)
        }
    """) % (ajudante, arg)}
    RUNA = "func h(n int) string { return string(rune('0' + n)) }"
    add("M9+go-runa-len", "injecao", GM9(RUNA), False)
    add("M9-go-runa-inteiro-qualquer", "injecao", GM9(RUNA, "userInt"), True)
    add("M9-go-runa-sem-base", "injecao", GM9("func h(n int) string { return string(rune(n)) }"), True)
    add("M9+go-itoa-aninhado", "injecao", {"src/q.go": GM9("func h(n int) string { return strconv.Itoa(n) }", "userInt")["src/q.go"].replace('\t"strings"\n', '\t"strconv"\n\t"strings"\n')}, False)
    # ---- M10: TS argv held in a const array
    TM10 = lambda argv, extra="", api="execFile": {"src/g.ts": D("""
        import { execFile, exec } from "node:child_process";
        import { promisify } from "node:util";

        const run = promisify(%s);
        const BASE = "/srv/repos";
        const DATE = /^[0-9]{8}$/;

        export async function historico(res: any, q: any, extra: string) {
          const o = { repo: String(q.repo), since: String(q.since), limit: Math.min(Number(q.limit) || 20, 100) };
          if (!/^[a-z0-9_-]+$/i.test(o.repo) || !DATE.test(o.since)) { res.end(); return; }
          const argv = %s;
        %s
          await run("git", argv, { timeout: 1000 });
        }
    """) % (api, argv, textwrap.indent(D(extra), "  "))}
    ARGV = '["-C", `${BASE}/${o.repo}`, "log", `--since=${o.since}`, "-n", String(o.limit)]'
    add("M10+ts-argv-const", "injecao", TM10(ARGV), False)
    add("M10-ts-argv-mutado", "injecao", TM10(ARGV, "argv.push(extra);"), True)
    add("M10-ts-argv-sem-prefixo", "injecao", TM10('[o.repo, "log"]'), True)
    add("M10-ts-argv-alias-shell", "injecao", TM10(ARGV, api="exec"), True)
    add("M10-ts-argv-repassado", "injecao", TM10(ARGV, "console.log(argv);"), True)
    add("M10-ts-argv-sem-checagem", "injecao", TM10('["log", `--author=${extra}`]'), True)
    # ---- M10b: argv proof steps (options helper, numeric forms, disjunct guards, separated format regexes)
    def TB(corpo, ajudante=""):
        return {"src/b.ts": (
            'import { execFile } from "node:child_process";\nimport { promisify } from "node:util";\n\n'
            'const run = promisify(execFile);\nconst BASE = "/srv/data";\nconst MAX_N = 200;\n'
            'const DAY_RE = /^\\d{4}-\\d{2}-\\d{2}$/;\n\n' + ajudante + '\n\n'
            'export async function handler(res: any, url: URL, q: URLSearchParams, raw: string, strict: boolean) {\n'
            + textwrap.indent(D(corpo).strip(), "  ") + '\n}\n')}
    OPTS = ('function parseOpts(u: URL) { const tag = u.searchParams.get("t") ?? ""; '
            'const n = Math.min(Number(u.searchParams.get("n") ?? 10) || 10, MAX_N); return { tag, n }; }')
    USO1 = """
        const o = parseOpts(url);
        if (!/^[a-z0-9]+$/.test(o.tag)) return;
        %s
        const argv = ["show", `${BASE}/${o.tag}`, "-n", String(o.n)];
        await run("tool", argv);
    """
    add("M10b1+ts-ajudante-opcoes", "injecao", TB(USO1 % "", OPTS), False)
    add("M10b1-ts-ajudante-exportado", "injecao", TB(USO1 % "", "export " + OPTS), True)
    add("M10b1-ts-ajudante-espalha", "injecao", TB(USO1 % "", 'const defaults = { n: 1 };\nfunction parseOpts(u: URL) { const tag = u.searchParams.get("t") ?? ""; return { ...defaults, tag }; }'), True)
    add("M10b1-ts-campo-escrito", "injecao", TB(USO1 % "o.tag = raw;", OPTS), True)
    add("M10b1-ts-objeto-repassado", "injecao", TB(USO1 % "mutate(o);", OPTS + "\nfunction mutate(x: any) { x.tag = \"-x\"; }"), True)
    add("M10b1-ts-sem-guarda", "injecao", TB(USO1.replace("if (!/^[a-z0-9]+$/.test(o.tag)) return;", "") % "", OPTS), True)

    ARGV2 = lambda argv, antes="": TB(antes + "\nawait run(\"git\", " + argv + ");")
    NUM = 'String(Math.min(Number(q.get("n") ?? 5) || 5, MAX_N))'
    add("M10b2-ts-numero-posicional", "injecao", ARGV2('["log", ' + NUM + ']'), True)
    add("M10b2-ts-number-posicional", "injecao", ARGV2('["log", String(Number(raw))]'), True)
    add("M10b2-ts-numero-primeiro", "injecao", ARGV2('[String(Number(raw)), "file"]'), True)
    add("M10b2-ts-min-com-dado", "injecao", ARGV2('["log", "-n", String(Math.min(Number(raw), raw))]'), True)
    add("M10b2-ts-nao-numerico", "injecao", ARGV2('["log", "-n", String(q.get("n") || 5)]'), True)
    add("M10b2+ts-valor-de-opcao", "injecao", ARGV2('["log", "-n", ' + NUM + ']'), False)
    add("M10b2+ts-opcao-longa", "injecao", ARGV2('["log", `--max-count=${Math.min(Number(raw) || 5, MAX_N)}`]'), False)
    add("M10b2+ts-max-zero", "injecao", ARGV2('["log", String(Math.max(0, Number(raw) || 0))]'), False)
    add("M10b2+ts-guarda-nao-negativo", "injecao", ARGV2('["log", String(n)]', "const n = Number(raw);\nif (n < 1) return;"), False)
    add("M10b2-ts-sem-guarda-nao-negativo", "injecao", ARGV2('["log", String(n)]', "const n = Number(raw);"), True)

    G3 = lambda guarda: TB("""
        const o = { tag: String(q.get("t")), day: String(q.get("d")) };
        %s
        await run("git", ["log", `--tag=${o.tag}`, `--since=${o.day}`]);
    """ % guarda)
    add("M10b3+ts-disjuncao", "injecao", G3("if (!/^[a-z0-9]+$/.test(o.tag) || !DAY_RE.test(o.day)) { res.end(); return; }"), False)
    add("M10b3-ts-conjuncao", "injecao", G3("if (!/^[a-z0-9]+$/.test(o.tag) && strict) { return; }\nif (!DAY_RE.test(o.day)) return;"), True)
    add("M10b3-ts-atribuicao", "injecao", G3("if (!/^[a-z0-9]+$/.test(o.tag) || (o.day = raw)) { return; }\nif (!DAY_RE.test(o.day)) return;"), True)
    add("M10b3-ts-sem-saida", "injecao", G3("if (!/^[a-z0-9]+$/.test(o.tag) || strict) { res.end(); }\nif (!DAY_RE.test(o.day)) return;"), True)

    G4 = lambda guarda, pre="": TB(pre + """
        const d = String(q.get("d"));
        %s
        await run("git", ["log", d]);
    """ % guarda)
    add("M10b4+ts-regex-nomeada", "injecao", G4("if (!DAY_RE.test(d)) return;"), False)
    add("M10b4+ts-regex-pontos", "injecao", G4("if (!/^[0-9]{1,3}\\.[0-9]{1,3}$/.test(d)) return;"), False)
    add("M10b4-ts-sem-ancora-final", "injecao", G4("if (!/^\\d{4}-\\d{2}-\\d{2}/.test(d)) return;"), True)
    add("M10b4-ts-ponto-livre", "injecao", G4("if (!/^\\d{4}.\\d{2}$/.test(d)) return;"), True)
    add("M10b4-ts-separador-fora", "injecao", G4("if (!/^\\d{4};\\d{2}$/.test(d)) return;"), True)
    add("M10b4-ts-regex-let", "injecao", {"src/b.ts": G4("if (!DAY_RE.test(d)) return;")["src/b.ts"].replace("const DAY_RE", "let DAY_RE")}, True)
    # ---- M10b-5: nested object literals in benign exit-block calls; destructured exec results
    G5 = lambda guarda, extra="": TB("""
        const o = { tag: String(q.get("t")), day: String(q.get("d")) };
        %s
        %s
        await run("git", ["log", `--tag=${o.tag}`, `--since=${o.day}`]);
    """ % (guarda, extra))
    add("M10b5a+ts-resposta-encadeada", "injecao", G5('if (!/^[a-z]+$/.test(o.tag) || !DAY_RE.test(o.day)) { res.writeHead(400).end(JSON.stringify({ error: "bad" })); return; }'), False)
    add("M10b5a-ts-sem-saida", "injecao", G5('if (!/^[a-z]+$/.test(o.tag)) { res.end(JSON.stringify({ got: o.tag })); }', "if (!DAY_RE.test(o.day)) return;"), True)
    add("M10b5a-ts-atribuicao", "injecao", G5('if (!/^[a-z]+$/.test(o.tag)) { o.tag = "x"; res.end(JSON.stringify({})); return; }', "if (!DAY_RE.test(o.day)) return;"), True)
    D5 = lambda chamada, extra="": TB("""
        const o = { tag: String(q.get("t")) };
        if (!/^[a-z]+$/.test(o.tag)) return;
        const argv = ["show", `${BASE}/${o.tag}`];
        %s
        res.end(stdout);
    """ % chamada, extra)
    add("M10b5b+ts-desestruturado", "injecao", D5('const { stdout } = await run("tool", argv);'), False)
    add("M10b5b+ts-desestruturado-lista", "injecao", D5('const [stdout] = await run("tool", argv);'), False)
    add("M10b5b-ts-alias-shell", "injecao", {"src/b.ts": D5('const { stdout } = await sh(`tool ${raw}`);')["src/b.ts"].replace(
        "const run = promisify(execFile);", "const run = promisify(execFile);\nconst sh = promisify(exec);").replace(
        'import { execFile }', 'import { exec, execFile }').replace('const argv = ["show", `${BASE}/${o.tag}`];\n', "")}, True)
    return C


_CICLO5 = {**_casos_ciclo5(), **_casos_ciclo5b(), **_casos_ciclo6()}
CETICO_5 = [(n, l, a) for n, (l, a, mantida) in _CICLO5.items() if mantida]
CETICO_5_SEGUROS = [(n, l, a) for n, (l, a, mantida) in _CICLO5.items() if not mantida]


@pytest.mark.parametrize("nome,lente,arquivos", CETICO_5, ids=[c[0] for c in CETICO_5])
def test_ciclo5_mantem_lente(nome, lente, arquivos):
    assert lente in [l.id for l in lenses.selecionar(arquivos).lentes], nome


@pytest.mark.parametrize("nome,lente,arquivos", CETICO_5_SEGUROS, ids=[c[0] for c in CETICO_5_SEGUROS])
def test_ciclo5_controle_reconhecido(nome, lente, arquivos):
    assert lente not in [l.id for l in lenses.selecionar(arquivos).lentes], nome


# --- Orçamento global: varredura limitada que falha aberta ---

def _java_grande(n: int) -> str:
    corpo = [f"class C{n} {{", '    static final Set<String> ALLOWED = Set.of("a", "b");']
    k = 0
    while len(corpo) < 1995:
        corpo += [f"    ResultSet m{k}(Statement st, String col, String raw) throws SQLException {{",
                  "        String x = raw.trim();",
                  "        if (!ALLOWED.contains(col)) throw new IllegalArgumentException(col);",
                  '        log.info("consulta " + x);',
                  '        return st.executeQuery("SELECT * FROM t ORDER BY " + col);',
                  "    }"]
        k += 1
    return "\n".join(corpo + ["}"]) + "\n"


def _rust_grande(n: int) -> str:
    corpo = ['const ALLOWED: [&str; 2] = ["a", "b"];']
    k = 0
    while len(corpo) < 1995:
        corpo += [f"fn m{k}(conn: &Connection, col: &str) -> Result<()> {{", "    if !ALLOWED.contains(&col) {",
                  '        bail!("x");', "    }", '    conn.execute(&format!("SELECT * FROM t ORDER BY {}", col), [])?;',
                  "    Ok(())", "}"]
        k += 1
    return "\n".join(corpo) + "\n"


def _chaves_abertas(n: int) -> str:
    return "".join(f"void m{k}(String a) {{\n  if (a.isEmpty()) {{\n    Runtime.getRuntime().exec(a);\n" for k in range(667))


_PROJETOS_GRANDES = {
    "java": lambda: {f"src/C{i}.java": _java_grande(i) for i in range(10)},
    "rust": lambda: {f"src/m{i}.rs": _rust_grande(i) for i in range(10)},
    "chaves-abertas": lambda: {f"src/A{i}.java": _chaves_abertas(i) for i in range(10)},
    "indentacao-funda": lambda: {"src/a.py": "".join("    " * k + f"if x{k}:\n" for k in range(3000))
                                 + " " * 12000 + "os.system(x)\n"},
}


# deterministic work units measured per project (bounds ~1.4x, all below ORCAMENTO_TRABALHO)
_TRABALHO_GRANDES = {"chaves-abertas": (570_270, 800_000), "indentacao-funda": (268_147, 400_000),
                     "java": (444_940, 650_000), "rust": (324_190, 480_000)}


@pytest.mark.parametrize("nome", sorted(_PROJETOS_GRANDES))
def test_projeto_grande_termina_sem_esgotar_e_mantem_lentes(nome, monkeypatch):
    escolha, gasto = _medido(_PROJETOS_GRANDES[nome](), monkeypatch)
    assert not escolha.esgotado, nome
    assert gasto <= _TRABALHO_GRANDES[nome][1] < lenses.ORCAMENTO_TRABALHO, (nome, gasto)
    assert "injecao" in [l.id for l in escolha.lentes], nome


def _trabalho(arquivos, monkeypatch) -> int:
    escolha, gasto = _medido(arquivos, monkeypatch)
    assert not escolha.esgotado
    return gasto


def test_orcamento_calibrado_capacidade_de_20_arquivos_de_2000_linhas(monkeypatch):
    # Work units track regex calls (prefilter bytes, candidate lines x patterns), blanking, the constants and
    # definitions passes, brace walks and neutralization attempts. Calibrated on the (slow) reference machine
    # at ~65-95k units/s at scale (idle): ORCAMENTO_TRABALHO trips at ~10-15 s idle and stays below the 120 s
    # wall-clock cap even 4-5x slower under load. Expected capacity: >= 20 files x 2000 lines of
    # allowlist-guarded Java sinks; 60 such files exhaust it.
    por_arquivo = _trabalho({f"src/C{i}.java": _java_grande(i) for i in range(2)}, monkeypatch) / 2
    assert 20 * por_arquivo <= lenses.ORCAMENTO_TRABALHO < 60 * por_arquivo
    assert lenses.ORCAMENTO_SEGUNDOS >= 4 * lenses.ORCAMENTO_TRABALHO / 100_000
    assert _trabalho({f"src/C{i}.java": _java_grande(i) for i in range(2)}, monkeypatch) == 2 * por_arquivo


def test_orcamento_esgotado_falha_aberto_e_e_deterministico(monkeypatch):
    codigo = 'COLUNAS = frozenset({"nome"})\n\ndef soma(a, b):\n    return a + b\n'
    normal = lenses.selecionar({"src/a.py": codigo})
    assert normal.lentes == () and not normal.esgotado
    monkeypatch.setattr(lenses, "ORCAMENTO_TRABALHO", 3)
    escolhas = [lenses.selecionar({"src/a.py": codigo}) for _ in range(2)]
    assert escolhas[0] == escolhas[1]
    assert escolhas[0].esgotado
    assert [l.id for l in escolhas[0].lentes] == [l.id for l in lenses.carregar()]
    assert not lenses.selecionar({}).esgotado


# --- Esquema dos neutralizadores ---

def _dados():
    return json.loads(lenses.ARQUIVO.read_text(encoding="utf-8"))


def test_neutralizadores_presentes_e_carregados():
    for item in lenses.carregar():
        assert any(n for _, n in item.neutralizadores), item.id


@pytest.mark.parametrize("estragar", [
    lambda g: g.update(neutralizadores=[{"controle": ["x"]}]),
    lambda g: g.update(neutralizadores=[{"sink": "(sem fechar"}]),
    lambda g: g.update(neutralizadores=[{"sink": "x", "controle": "y"}]),
    lambda g: g.update(neutralizadores=[{"sink": "x", "controle": ["(sem"]}]),
    lambda g: g.update(neutralizadores=[{"sink": "x", "escopo": "mundo"}]),
    lambda g: g.update(neutralizadores=[{"sink": "x", "extra": 1}]),
    lambda g: g.update(neutralizadores=[{"sink": "x", "controle": ["@v@"]}]),
    lambda g: g.update(neutralizadores={"sink": "x"}),
])
def test_neutralizadores_validados(estragar):
    dados = copy.deepcopy(_dados())
    estragar(dados["lentes"][0]["sinais"]["python"])
    with pytest.raises(ValueError):
        lenses.validar(dados)


def test_config_so_aceita_sinks():
    dados = copy.deepcopy(_dados())
    dados["lentes"][0]["sinais"]["config"] = {"fontes": [], "sinks": ["x"]}
    with pytest.raises(ValueError):
        lenses.validar(dados)


# --- Segurança das regex: linhas adversariais longas terminam rápido ---

ADVERSARIAIS = [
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


@pytest.mark.parametrize("linguagem", sorted(SUFIXOS) + ["config"])
def test_linhas_adversariais_longas_terminam_rapido(linguagem, monkeypatch):
    caminho = "c.properties" if linguagem == "config" else f"c.{SUFIXOS[linguagem]}"
    texto = "\n".join(ADVERSARIAIS) + "\ndef f(x):\n    " + "\n    ".join(ADVERSARIAIS) + "\n"
    lenses.carregar()
    inicio = time.perf_counter()
    escolha, gasto = _medido({caminho: texto}, monkeypatch)
    assert not escolha.esgotado
    assert gasto <= 20_000  # measured 13.5k-14.2k units per language
    # Backstop only: regex backtracking inside one long line is invisible to the work counter (2-7 s measured).
    assert time.perf_counter() - inicio < 60.0


def test_regex_sem_quantificadores_aninhados_ilimitados():
    import re
    aninhado = re.compile(r"\((?:[^()\\]|\\.)*[+*]\)[+*]")
    texto = lenses.ARQUIVO.read_text(encoding="utf-8")
    for regex in re.findall(r'"((?:[^"\\]|\\.)*)"', texto):
        assert not aninhado.search(json.loads(f'"{regex}"')), regex


def test_muitos_sinks_no_mesmo_arquivo_terminam_rapido(monkeypatch):
    py = "".join(f"r{i} = requests.get(url{i}, timeout=5)\nlogger.info('x', mask(token{i}))\n" for i in range(3000))
    go = "func f() {\n" + "".join(f"\trows, _ := db.Query(q{i}, x)\n\tq{i} := \"SELECT 1 WHERE a = ?\"\n"
                                   for i in range(3000)) + "}\n"
    escolha, gasto = _medido({"a.py": py, "b.go": go}, monkeypatch)
    assert not escolha.esgotado
    assert gasto <= 320_000  # measured 211_634 deterministic units (12k lines, 6000 sinks)


def test_ciclo6_varredura_de_ligacoes_e_deterministica_em_arquivo_patologico():
    """L2: unbalanced `((((` lines plus many constant-concatenated sinks: the whole-file binding scan and the
    literal-constant check are cached and charged to the work budget, so two runs agree and finish fast."""
    import time
    linhas = ["import java.sql.*;", "class P {", '    private static final String col = "id";']
    linhas += ["((((((((((((((((((((" for _ in range(300)]
    linhas += ["    void q(Statement st) throws SQLException {"]
    linhas += ["        int x%d = ((((((((((1;" % k for k in range(300)]  # L2: unbalanced statements in the sink's method
    linhas += ['        st.executeQuery("SELECT * FROM t ORDER BY " + col);' for _ in range(200)]
    linhas += ["    }", "}"]
    arquivos = {"src/P%d.java" % k: "\n".join(linhas).replace("class P {", "class P%d {" % k) + "\n" for k in range(3)}
    inicio = time.monotonic()
    primeira, segunda = lenses.selecionar(arquivos), lenses.selecionar(arquivos)
    assert time.monotonic() - inicio < 60
    assert primeira.esgotado == segunda.esgotado
    assert [l.id for l in primeira.lentes] == [l.id for l in segunda.lentes]


def test_ciclo6_escala_com_constantes_nao_esgota_o_orcamento():
    """30 files x ~800 lines, 5 distinct literal constants per file used in 50 sinks plus ordinary code: the new
    whole-file scans are charged like the existing ones (1/8 unit per line), so the budget is not exhausted and
    every constant sink is credited."""
    arquivos = {}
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
        arquivos["src/R%d.java" % f] = "\n".join(ls + ["}"]) + "\n"
    selecao = lenses.selecionar(arquivos)
    assert not selecao.esgotado
    assert [l.id for l in selecao.lentes] == []


# --- C7-1: whole-file prefilter per (file, lens) before the per-line scan ---

def _java_sem_sink(f: int, n: int = 2000) -> str:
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


def _enchimento(linguagem: str, f: int, n: int = 2000) -> str:
    """Sink-free filler of about `n` lines in each language."""
    if linguagem == "java":
        return _java_sem_sink(f, n)
    corpos = {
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
    corpo, ls, _ = corpos[linguagem]
    ls, m = list(ls), 0
    while len(ls) < n:
        ls += [corpo[0] % m] + corpo[1:]
        m += 1
    return "\n".join(ls) + "\n"


_REPO_SQL = ('import java.sql.*;\nclass Repo {\n    ResultSet q(Statement st, String id) throws SQLException {\n'
             '        return st.executeQuery("SELECT * FROM t WHERE id=" + id);\n    }\n}\n')
_SINK_POR_LENTE = {
    "injecao": ("src/app/Repo.java", _REPO_SQL),
    "caminho": ("app/baixar.py", 'import os\nfrom flask import request\n\n\ndef baixar():\n    nome = request.args["f"]\n'
                '    with open(os.path.join("/srv/dados", nome)) as f:\n        return f.read()\n'),
    "desserializacao": ("web/carga.ts", RECALL[("desserializacao", "typescript")][0]),
    "ssrf_xxe_redirect": ("svc/proxy.go", 'package svc\n\nimport "net/http"\n\n'
                          'func Proxy(w http.ResponseWriter, r *http.Request) {\n'
                          '\tresp, _ := http.Get(r.URL.Query().Get("url"))\n\tdefer resp.Body.Close()\n}\n'),
    "segredos": ("cfg/src/chave.rs", RECALL[("segredos", "rust")][0]),
}


@pytest.mark.parametrize("lente", sorted(_SINK_POR_LENTE))
def test_ciclo7_sink_de_escala_seleciona_sozinho_a_sua_lente(lente):
    caminho, codigo = _SINK_POR_LENTE[lente]
    assert [l.id for l in lenses.selecionar({caminho: codigo}).lentes] == [lente]


def test_ciclo7_200_arquivos_java_sem_sink_nao_esgotam():
    """200 sink-free Java files x 2000 lines: every (file, lens) is skipped by the whole-file prefilter, so the
    budget is not exhausted (it was at b9fa7ef: fail-open with all five lenses) and no lens is selected."""
    arquivos = {"src/app/Calc%d.java" % f: _java_sem_sink(f) for f in range(200)}
    selecao = lenses.selecionar(arquivos)
    assert not selecao.esgotado
    assert [l.id for l in selecao.lentes] == []
    arquivos["src/app/Repo.java"] = _REPO_SQL  # one real SQL concatenation sink: injection only
    selecao = lenses.selecionar(arquivos)
    assert not selecao.esgotado
    assert [l.id for l in selecao.lentes] == ["injecao"]


def test_ciclo7_repositorio_misto_grande_seleciona_exatamente_as_lentes_dos_sinks():
    """Python/TS/Go/Rust/Java filler (200 files x 2000 lines) plus one sink per lens, each in a different file."""
    sufixos = {"python": "py", "typescript": "ts", "go": "go", "rust": "rs", "java": "java"}
    arquivos = {f"src/{ling}/m{f}.{suf}": _enchimento(ling, f) for ling, suf in sufixos.items() for f in range(40)}
    arquivos.update(_SINK_POR_LENTE.values())
    selecao = lenses.selecionar(arquivos)
    assert not selecao.esgotado
    assert sorted(l.id for l in selecao.lentes) == sorted(_SINK_POR_LENTE)
    for lente, (caminho, _) in _SINK_POR_LENTE.items():
        assert {s.caminho for s in selecao.sinais_por_lente[lente] if s.papel == "sink"} == {caminho}, lente


def test_ciclo7_prefiltro_nao_muda_nenhuma_selecao(monkeypatch):
    """The prefilter is a strict over-approximation: forcing it to 'may match' gives the same lenses and the same
    signals on a representative probe set (controls, ambiguous, recall, cycle-5/6 probes, the mixed repo sinks)."""
    entradas = [{f"src/caso.{SUFIXOS[l]}": c} for grupo in (NEGATIVOS_COM_CONTROLE, AMBIGUOS, RECALL)
                for (_, l), lista in sorted(grupo.items()) for c in lista]
    entradas += [arquivos for _, (_, arquivos, _) in sorted(_CICLO5.items())]
    entradas += [dict(_SINK_POR_LENTE.values())]
    entradas += [a for _, a in MAIUSCULAS_COM_DADO.values()] + list(MAIUSCULAS_CONSTANTES.values())
    entradas += [{"app/r.py": c} for c, _ in POPEN_C7.values()] + [{"q/q.go": c} for c, _ in GO_TIPOS_C7.values()]
    entradas += [a for _, a, _ in globals().get("SONDAS_7B", {}).values()]
    # CI runs pytest with --import-mode=importlib, where test modules cannot import each other: load by path.
    spec = importlib.util.spec_from_file_location("_lenses_recall_7b_sondas",
                                                  Path(__file__).with_name("test_lenses_recall_7b.py"))
    recall_7b = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(recall_7b)
    entradas += recall_7b.sondas_7b()  # cycle 7b recall probes (code-defined sinks too)

    def resumo(arquivos):
        s = lenses.selecionar(arquivos)
        return ([l.id for l in s.lentes], {k: sorted(map(repr, v)) for k, v in s.sinais_por_lente.items()},
                s.esgotado)
    com = [resumo(a) for a in entradas]
    monkeypatch.setattr(lenses, "_pode_casar", lambda *a, **k: True)
    assert [resumo(a) for a in entradas] == com


def test_ciclo7_prefiltro_cobre_cada_padrao_das_lentes():
    """Every sink/source/composite pattern of every lens yields a requirement, and a pattern match on a probe line
    always passes the prefilter (sampled on all probe lines)."""
    linhas = {ln for grupo in (NEGATIVOS_COM_CONTROLE, AMBIGUOS, RECALL) for lista in grupo.values() for c in lista
              for ln in c.splitlines()}
    for lente_ in lenses.carregar():
        for ling, padroes in lente_.sinks:
            todos = tuple(padroes) + dict(lente_.fontes).get(ling, ()) + tuple(
                p for p, _ in dict(lente_.compostos).get(ling, ()))
            assert lenses._prefiltro(todos) is not None, (lente_.id, ling)
            for p in todos:
                for ln in linhas:
                    if p.search(ln.lstrip()):
                        assert lenses._pode_casar((p,), ln), (lente_.id, ling, p.pattern[:60], ln)



# --- C7-2: ALL-UPPERCASE names are data unless proven literal constants ---

_JH = 'import java.sql.*;\nimport javax.servlet.http.*;\nclass R {\n'
MAIUSCULAS_COM_DADO = {  # tainted uppercase locals/params: each was suppressed at b9fa7ef (realistic false negatives)
    "java-local": ("injecao", {"src/R.java": _JH + '    private static final String BASE = "SELECT * FROM t WHERE id=";\n'
                   '    void q(HttpServletRequest request, Statement st) throws Exception {\n'
                   '        String SQL = BASE + request.getParameter("id");\n        st.executeQuery(SQL);\n    }\n}\n'}),
    "go-local": ("injecao", {"svc/r.go": 'package svc\n\nimport (\n\t"database/sql"\n\t"net/http"\n)\n\n'
                 'const base = "SELECT * FROM t WHERE id="\n\nfunc H(db *sql.DB, w http.ResponseWriter, r *http.Request) {\n'
                 '\tQ := base + r.URL.Query().Get("id")\n\tdb.Query(Q)\n}\n'}),
    "py-execute": ("injecao", {"app/r.py": 'from flask import request\n\nPREFIXO = "SELECT * FROM t WHERE n="\n\n\n'
                   'def q(conn):\n    QUERY = PREFIXO + request.args["n"]\n    cur = conn.cursor()\n    cur.execute(QUERY)\n'}),
    "py-open": ("caminho", {"app/f.py": 'from flask import request\n\n\ndef ler():\n'
                '    ARQ = "/srv/dados/" + request.args["f"]\n    return open(ARQ).read()\n'}),
    "go-http": ("ssrf_xxe_redirect", {"svc/h.go": 'package svc\n\nimport "net/http"\n\n'
                'func P(w http.ResponseWriter, r *http.Request) {\n\tURL := r.URL.Query().Get("u")\n\thttp.Get(URL)\n}\n'}),
    # the coordinator's five probes (kept at b9fa7ef too: the build line is itself a sink there)
    "java-sonda": ("injecao", {"src/R.java": _JH + '    void q(HttpServletRequest request, Statement st) throws Exception {\n'
                   '        String SQL = "SELECT * FROM t WHERE id=" + request.getParameter("id");\n'
                   '        st.executeQuery(SQL);\n    }\n}\n'}),
    "ts-sonda": ("injecao", {"src/r.ts": 'import { exec } from "child_process";\nimport express from "express";\n'
                 'const app = express();\napp.get("/ls", (req, res) => {\n  const CMD = "ls " + req.query.dir;\n'
                 '  exec(CMD);\n  res.send("ok");\n});\n'}),
    "py-sonda": ("injecao", {"app/r.py": 'import os\nfrom flask import request\n\n\ndef ls():\n'
                 '    CMD = "ls " + request.args["d"]\n    os.system(CMD)\n'}),
    "go-sonda": ("injecao", {"svc/r.go": 'package svc\n\nimport (\n\t"database/sql"\n\t"net/http"\n)\n\n'
                 'func H(db *sql.DB, w http.ResponseWriter, r *http.Request) {\n'
                 '\tQ := "SELECT * FROM t WHERE id=" + r.URL.Query().Get("id")\n\tdb.Query(Q)\n}\n'}),
    "rs-sonda": ("injecao", {"src/r.rs": 'use std::process::Command;\nuse actix_web::{web, HttpResponse};\n\n'
                 'async fn h(q: web::Query<Params>) -> HttpResponse {\n    let CMD = format!("ls {}", q.dir);\n'
                 '    Command::new("sh").arg("-c").arg(&CMD).output().unwrap();\n    HttpResponse::Ok().finish()\n}\n'}),
    # evasions of the constant credit: each keeps its lens
    "java-nao-final": ("injecao", {"src/R.java": _JH + '    static String SQL = "SELECT * FROM t";\n'
                       '    void q(Statement st) throws Exception {\n        st.executeQuery(SQL);\n    }\n}\n'}),
    "java-parametro-sombra": ("injecao", {"src/R.java": _JH + '    private static final String SQL = "SELECT * FROM t";\n'
                              '    void q(Statement st, String SQL) throws Exception {\n        st.executeQuery(SQL);\n    }\n}\n'}),
    "java-cadeia": ("injecao", {"src/R.java": _JH + '    private static final String SQL = "SELECT * FROM t";\n'
                    '    void q(HttpServletRequest request, Fab f) throws Exception {\n'
                    '        f.para(request.getParameter("q")).executeQuery(SQL);\n    }\n}\n'}),
    "java-prepare-com-dado": ("injecao", {"src/R.java": _JH + '    private static final String BASE = "SELECT * FROM t WHERE id=";\n'
                              '    void q(HttpServletRequest request, Connection c) throws Exception {\n'
                              '        PreparedStatement ps = c.prepareStatement(BASE + request.getParameter("id"));\n'
                              '        ps.executeQuery();\n    }\n}\n'}),
    "java-prepare-minuscula": ("injecao", {"src/R.java": _JH + '    private static final String base = "SELECT * FROM t WHERE id=";\n'
                               '    void q(HttpServletRequest request, Connection c) throws Exception {\n'
                               '        PreparedStatement ps = c.prepareStatement(base + request.getParameter("id"));\n'
                               '        ps.executeQuery();\n    }\n}\n'}),
    "ts-cadeia": ("injecao", {"src/r.ts": 'import Database from "better-sqlite3";\nconst db = new Database("x.db");\n'
                  'export function h(req: any) {\n  db.prepare("SELECT * FROM t WHERE id=" + req.query.id).run();\n}\n'}),
    "py-global": ("injecao", {"app/r.py": 'from flask import request\n\nQUERY = "SELECT * FROM t"\n\n\ndef mudar():\n'
                  '    global QUERY\n    QUERY = request.args["q"]\n\n\ndef q(conn):\n    cur = conn.cursor()\n'
                  '    cur.execute(QUERY)\n'}),
    "py-atributo-de-modulo": ("injecao", {
        "app/r.py": 'QUERY = "SELECT * FROM t"\n\n\ndef q(conn):\n    cur = conn.cursor()\n    cur.execute(QUERY)\n',
        "app/m.py": 'from flask import request\nfrom app import r\n\n\ndef mudar():\n    r.QUERY = request.args["q"]\n'}),
    "py-setattr": ("injecao", {
        "app/r.py": 'QUERY = "SELECT * FROM t"\n\n\ndef q(conn):\n    cur = conn.cursor()\n    cur.execute(QUERY)\n',
        "app/m.py": 'from flask import request\nfrom app import r\n\n\ndef mudar():\n'
                    '    setattr(r, "QUERY", request.args["q"])\n'}),
    "py-cursor-parametro": ("injecao", {"app/r.py": 'QUERY = "SELECT * FROM t"\n\n\ndef q(cur, f):\n'
                            '    f.cursor_de(cur).execute(QUERY)\n'}),
    "go-var": ("injecao", {"svc/r.go": 'package svc\n\nimport "database/sql"\n\nvar Q = "SELECT * FROM t"\n\n'
               'func Set(x string) { Q = x }\n\nfunc H(db *sql.DB) {\n\tdb.Query(Q)\n}\n'}),
    "go-receptor-nao-handle": ("injecao", {"svc/r.go": 'package svc\n\nconst Q = "SELECT * FROM t"\n\n'
                               'func H(r *http.Request, f Fab) {\n\tf.Para(r.FormValue("db")).Query(Q)\n}\n'}),
    "ts-let": ("injecao", {"src/r.ts": 'import { exec } from "child_process";\nlet CMD = "ls -la";\n'
               'export function set(x: string) { CMD = x; }\nexport function h() {\n  exec(CMD);\n}\n'}),
    "py-url-nao-constante": ("ssrf_xxe_redirect", {"app/u.py": 'import requests\nfrom flask import request\n\n\n'
                             'def f():\n    API_URL = request.args["u"]\n    return requests.get(API_URL, timeout=5)\n'}),
}
MAIUSCULAS_CONSTANTES = {  # literal constants: credited exactly like lowercase ones
    "java": {"src/R.java": _JH + '    private static final String SQL = "SELECT * FROM t";\n'
             '    void q(Statement st) throws Exception {\n        st.executeQuery(SQL);\n    }\n}\n'},
    "java-handle-maiusculo": {"src/R.java": _JH + '    private static final String SQL = "SELECT * FROM t";\n'
                              '    void q(Statement ST) throws Exception {\n        ST.executeQuery(SQL);\n    }\n}\n'},
    "java-jdbc-campo": {"src/R.java": _JH + '    private static final String SQL = "SELECT * FROM t";\n'
                        '    private final JdbcTemplate jdbc;\n    R(JdbcTemplate jdbc) { this.jdbc = jdbc; }\n'
                        '    void q() {\n        jdbc.queryForList(SQL);\n        jdbc.execute(SQL);\n    }\n}\n'},
    "go": {"svc/r.go": 'package svc\n\nimport "database/sql"\n\nconst Q = "SELECT * FROM t"\n\n'
           'func H(db *sql.DB) {\n\tdb.Query(Q)\n}\n'},
    "python": {"app/r.py": 'import sqlite3\n\nQUERY = "SELECT * FROM t"\n\n\ndef q(conn):\n    cur = conn.cursor()\n'
               '    cur.execute(QUERY)\n'},
    "python-with": {"app/r.py": 'import sqlite3\n\nQUERY = "SELECT * FROM t"\n\n\ndef q():\n'
                    '    with sqlite3.connect("x.db") as con:\n        con.execute(QUERY)\n'},
    "rust": {"src/r.rs": 'use std::process::Command;\nconst CMD: &str = "ls";\npub fn h() {\n'
             '    Command::new(CMD).output().unwrap();\n}\n'},
    "python-url": {"app/u.py": 'import requests\n\nAPI_URL = "https://api.example.test/v1/itens"\n\n\n'
                   'def f():\n    return requests.get(API_URL, timeout=5)\n'},
    "go-url": {"svc/h.go": 'package svc\n\nimport "net/http"\n\nconst URL = "https://api.example.test/v1"\n\n'
               'func P() {\n\thttp.Get(URL)\n}\n'},
}


@pytest.mark.parametrize("nome", sorted(MAIUSCULAS_COM_DADO))
def test_ciclo7_maiuscula_com_dado_mantem_a_lente(nome):
    lente, arquivos = MAIUSCULAS_COM_DADO[nome]
    assert lente in [l.id for l in lenses.selecionar(arquivos).lentes], nome


@pytest.mark.parametrize("nome", sorted(MAIUSCULAS_CONSTANTES))
def test_ciclo7_maiuscula_constante_literal_e_creditada(nome):
    assert [l.id for l in lenses.selecionar(MAIUSCULAS_CONSTANTES[nome]).lentes] == [], nome


# --- C7-3: Popen of an interpreter reading stdin, Black-formatted and `with ... as p:` ---

_POPEN_H = 'import subprocess\nfrom flask import request\n\n\ndef run():\n    user = request.args["c"]\n'
POPEN_C7 = {  # name: (code, lens kept?)
    "black": (_POPEN_H + '    p = subprocess.Popen(\n        ["bash"],\n        stdin=subprocess.PIPE,\n    )\n'
              '    p.communicate(user)\n', True),
    "with": (_POPEN_H + '    with subprocess.Popen(["bash"], stdin=subprocess.PIPE) as p:\n'
             '        p.communicate(user.encode())\n', True),
    "with-cabecalho-quebrado": (_POPEN_H + '    with subprocess.Popen(\n        ["bash"], stdin=subprocess.PIPE\n'
                                '    ) as p:\n        p.stdin.write(user)\n', True),
    "with-literal": (_POPEN_H + '    with subprocess.Popen(["bash"], stdin=subprocess.PIPE) as p:\n'
                     '        p.communicate(b"ls -la\\n")\n', False),
    "with-programa-fixo": (_POPEN_H + '    with subprocess.Popen(["ls", "-l"], stdin=subprocess.PIPE) as p:\n'
                           '        p.communicate(user)\n', False),
    "black-literal": (_POPEN_H + '    p = subprocess.Popen(\n        ["bash"],\n        stdin=subprocess.PIPE,\n    )\n'
                      '    p.communicate("ls")\n', False),
}


@pytest.mark.parametrize("nome", sorted(POPEN_C7))
def test_ciclo7_popen_de_interpretador_em_varias_linhas(nome):
    codigo, mantida = POPEN_C7[nome]
    assert (_ids("python", codigo) == ["injecao"]) == mantida, nome


# --- C7-4 (adversarial): a Go type-parameter list split across lines still declares the parameters ---

_GO_TIPOS = 'package q\n\nimport "database/sql"\n\nconst table = "itens"\n\n'
GO_TIPOS_C7 = {  # name: (code, lens kept?)
    "quebrado": (_GO_TIPOS + 'func Q[\n\tT ~string,\n](db *sql.DB, table T) {\n'
                 '\tdb.Query("SELECT * FROM " + string(table))\n}\n', True),
    "quebrado-dois": (_GO_TIPOS + 'func Q[\n\tT ~string,\n\tU any,\n](\n\tdb *sql.DB,\n\ttable T,\n) {\n'
                      '\tdb.Query("SELECT * FROM " + string(table))\n}\n', True),
    "uma-linha": (_GO_TIPOS + 'func Q[T ~string](db *sql.DB, table T) {\n'
                  '\tdb.Query("SELECT * FROM " + string(table))\n}\n', True),
    "sem-sombra": (_GO_TIPOS + 'func Q[\n\tT ~string,\n](db *sql.DB, x T) {\n\tdb.Query("SELECT * FROM " + table)\n}\n',
                   False),
}


@pytest.mark.parametrize("nome", sorted(GO_TIPOS_C7))
def test_ciclo7_parametros_de_tipo_go_em_varias_linhas(nome):
    codigo, mantida = GO_TIPOS_C7[nome]
    assert (_ids("go", codigo) == ["injecao"]) == mantida, nome


# --- Cycle 7b precision classes: P1 (whole statement), P7 (auth header), P6 (fixed origin), P2e/P2f ---

SONDAS_7B = {  # name: (lens, files, lens kept?)
    'P1+java-concat-continuacao': ('injecao', {'src/R.java': 'import java.sql.*;\nimport java.util.*;\n\nclass R {\n    private static final Map<String, String> SORTS = Map.of("a", "a", "b", "b");\n    ResultSet q(Connection conn, String k) throws SQLException {\n        String sql = "SELECT a FROM t "\n                + "WHERE b LIKE ? AND (? IS NULL OR c = ?) "\n                + "ORDER BY " + SORTS.getOrDefault(k, "a");\n        PreparedStatement ps = conn.prepareStatement(sql);\n        return ps.executeQuery();\n    }\n}\n'}, False),
    'P1+java-literal-proxima-linha': ('injecao', {'src/R.java': 'import java.sql.*;\nimport java.util.*;\n\nclass R {\n    void q(Connection conn, String a, String b) throws SQLException {\n        PreparedStatement ps = conn.prepareStatement(\n                "INSERT INTO t (a, b) VALUES (?, ?)");\n        ps.setString(1, a);\n        ps.setString(2, b);\n        ps.executeUpdate();\n    }\n}\n'}, False),
    'P1-java-dado-na-continuacao': ('injecao', {'src/R.java': 'import java.sql.*;\nimport java.util.*;\n\nclass R {\n    ResultSet q(Connection conn, String name) throws SQLException {\n        String sql = "SELECT a FROM t "\n                + "WHERE b = \'" + name + "\'";\n        return conn.createStatement().executeQuery(sql);\n    }\n}\n'}, True),
    'P1-java-primeiro-argumento-nao-literal': ('injecao', {'src/R.java': 'import java.sql.*;\nimport java.util.*;\n\nclass R {\n    void q(Connection conn, String base, String suffix) throws SQLException {\n        PreparedStatement ps = conn.prepareStatement(\n                base + suffix);\n        ps.executeUpdate();\n    }\n}\n'}, True),
    'P1+py-continuacao': ('injecao', {'app/q.py': 'def q(cur, a):\n    cur.execute(\n        "SELECT a FROM t "\n        "WHERE b = %s",\n        (a,),\n    )\n'}, False),
    'P1-py-continuacao-com-dado': ('injecao', {'app/q.py': 'def q(cur, a):\n    cur.execute(\n        "SELECT a FROM t "\n        "WHERE b = \'" + a + "\'"\n    )\n'}, True),
    'P1+ts-literal-proxima-linha': ('injecao', {'src/q.ts': 'import { Pool } from "pg";\nexport async function q(pool: Pool, a: string) {\n  return pool.query(\n    "SELECT a FROM t WHERE b = $1",\n    [a],\n  );\n}\n'}, False),
    'P7+java-defaultHeader': ('segredos', {'src/C.java': 'import org.springframework.web.client.RestClient;\n\nclass C {\n    RestClient make(String base, String apiKey) {\n        return RestClient.builder().baseUrl(base).defaultHeader("Authorization", "Bearer " + apiKey).build();\n    }\n}\n'}, False),
    'P7+py-headers-dict': ('segredos', {'app/c.py': 'import os\nimport requests\n\nAPI_KEY = os.environ["API_KEY"]\n\n\ndef enviar(url, dados):\n    return requests.post(url, json=dados, headers={"Authorization": f"Bearer {API_KEY}"}, timeout=10)\n'}, False),
    'P7+rs-bearer': ('segredos', {'src/c.rs': 'pub async fn f(client: &reqwest::Client, cfg: &Cfg, url: &str) -> reqwest::Result<()> {\n    client.get(url).bearer_auth(&cfg.key).send().await?;\n    Ok(())\n}\n'}, False),
    'P7+ts-headers-objeto': ('segredos', {'src/c.ts': 'export async function f(url: string, apiKey: string) {\n  return fetch(url, { headers: { Authorization: `Bearer ${apiKey}` } });\n}\n'}, False),
    'P7+go-header-set': ('segredos', {'svc/c.go': 'package svc\n\nimport "net/http"\n\nfunc F(req *http.Request, apiKey string) {\n\treq.Header.Set("Authorization", "Bearer "+apiKey)\n}\n'}, False),
    'P7+java-x-api-key': ('segredos', {'src/C.java': 'class C {\n    void f(HttpRequest.Builder b, String apiKey) {\n        b.header("X-Api-Key", apiKey);\n    }\n}\n'}, False),
    'P7-java-log': ('segredos', {'src/C.java': 'class C {\n    void f(String apiKey) {\n        log.info("calling with Bearer " + apiKey);\n    }\n}\n'}, True),
    'P7-java-header-nao-auth': ('segredos', {'src/C.java': 'import org.springframework.web.client.RestClient;\n\nclass C {\n    RestClient make(String apiKey) {\n        return RestClient.builder().defaultHeader("X-Debug", "key=" + apiKey).build();\n    }\n}\n'}, True),
    'P7-java-na-url': ('segredos', {'src/C.java': 'class C {\n    void f(RestClient client, String apiKey) {\n        client.get().uri("/x?token=" + apiKey).retrieve();\n    }\n}\n'}, True),
    'P7-java-literal': ('segredos', {'src/C.java': 'class C {\n    String API_KEY = "sk_live_abcdef123456";\n    void f(HttpRequest.Builder b) {\n        b.header("Authorization", "Bearer " + API_KEY);\n    }\n}\n'}, True),
    'P7-py-log-e-header': ('segredos', {'app/c.py': 'import os\nimport logging\nimport requests\n\nAPI_KEY = os.environ["API_KEY"]\n\n\ndef enviar(url):\n    logging.info("key %s", API_KEY)\n    return requests.get(url, headers={"Authorization": f"Bearer {API_KEY}"}, timeout=10)\n'}, True),
    'P7+ts-concat': ('segredos', {'src/c.ts': 'export async function f(url: string, apiKey: string) {\n  return fetch(url, { headers: { Authorization: "Bearer " + apiKey } });\n}\n'}, False),
    'P7+py-concat': ('segredos', {'app/c.py': 'import requests\n\n\ndef enviar(url, api_key):\n    return requests.get(url, headers={"Authorization": "Bearer " + api_key}, timeout=10)\n'}, False),
    'P7+java-setBearerAuth': ('segredos', {'src/C.java': 'class C {\n    void f(HttpHeaders h, String apiToken) {\n        h.setBearerAuth(apiToken);\n    }\n}\n'}, False),
    'P7+java-header-concat': ('segredos', {'src/C.java': 'class C {\n    void f(HttpRequest.Builder b, String apiKey) {\n        b.header("Authorization", "Bearer " + apiKey);\n    }\n}\n'}, False),
    'P7-java-header-e-log': ('segredos', {'src/C.java': 'class C {\n    void f(HttpRequest.Builder b, String apiKey) {\n        b.header("Authorization", "Bearer " + apiKey); log.info("k=" + apiKey);\n    }\n}\n'}, True),
    'P6+py-fstring': ('ssrf_xxe_redirect', {'app/p.py': 'import requests\n\nPAY_BASE = "https://pay.example.test/v2"\n\n\ndef reembolso(charge_id):\n    return requests.post(f"{PAY_BASE}/charges/{charge_id}/refunds", timeout=10)\n'}, False),
    'P6+py-concat': ('ssrf_xxe_redirect', {'app/p.py': 'import requests\n\nPAY_BASE = "https://pay.example.test/v2"\n\n\ndef ver(cid):\n    return requests.get(PAY_BASE + "/charges/" + cid, timeout=10)\n'}, False),
    'P6+java-uri-builder': ('ssrf_xxe_redirect', {'src/C.java': 'import org.springframework.web.client.RestClient;\n\nclass C {\n    private final RestClient client = RestClient.builder().baseUrl("https://api.example.test").build();\n    String q(String dest) {\n        return client.get().uri(b -> b.path("/quotes").queryParam("dest", dest).build()).retrieve().body(String.class);\n    }\n}\n'}, False),
    'P6+java-uri-template': ('ssrf_xxe_redirect', {'src/C.java': 'import org.springframework.web.client.RestClient;\n\nclass C {\n    private final RestClient client = RestClient.builder().baseUrl("https://api.example.test").build();\n    String q(String id) {\n        return client.get().uri("/orders/{id}", id).retrieve().body(String.class);\n    }\n}\n'}, False),
    'P6+ts-template': ('ssrf_xxe_redirect', {'src/p.ts': 'const BASE = "https://api.example.test/v1";\n\nexport async function f(id: string) {\n  return fetch(`${BASE}/itens/${encodeURIComponent(id)}`);\n}\n'}, False),
    'P6+go-concat': ('ssrf_xxe_redirect', {'svc/p.go': 'package svc\n\nimport "net/http"\n\nconst base = "https://api.example.test/v1"\n\nfunc F(id string) (*http.Response, error) {\n\treturn http.Get(base + "/itens/" + id)\n}\n'}, False),
    'P6+go-sprintf': ('ssrf_xxe_redirect', {'svc/p.go': 'package svc\n\nimport (\n\t"fmt"\n\t"net/http"\n)\n\nconst base = "https://api.example.test/v1"\n\nfunc F(id string) (*http.Response, error) {\n\treturn http.Get(fmt.Sprintf("%s/itens/%s", base, id))\n}\n'}, False),
    'P6+rs-format-inline': ('ssrf_xxe_redirect', {'src/p.rs': 'const BASE: &str = "https://api.example.test/v1";\n\npub async fn f(client: &reqwest::Client, id: &str) -> reqwest::Result<String> {\n    client.get(format!("{BASE}/itens/{id}")).send().await?.text().await\n}\n'}, False),
    'P6+rs-format-pos': ('ssrf_xxe_redirect', {'src/p.rs': 'const BASE: &str = "https://api.example.test/v1";\n\npub async fn f(client: &reqwest::Client, id: &str) -> reqwest::Result<String> {\n    client.get(format!("{}/itens/{}", BASE, id)).send().await?.text().await\n}\n'}, False),
    'P6-py-sem-barra': ('ssrf_xxe_redirect', {'app/p.py': 'import requests\n\nPAY_BASE = "https://pay.example.test/v2"\n\n\ndef ver(path):\n    return requests.get(f"{PAY_BASE}{path}", timeout=10)\n'}, True),
    'P6-py-host-dado': ('ssrf_xxe_redirect', {'app/p.py': 'import requests\n\n\ndef ver(host):\n    return requests.get(f"https://{host}/x", timeout=10)\n'}, True),
    'P6-py-url-absoluta': ('ssrf_xxe_redirect', {'app/p.py': 'import requests\n\n\ndef ver(user_url):\n    return requests.get(user_url, timeout=10)\n'}, True),
    'P6-py-base-religada': ('ssrf_xxe_redirect', {'app/p.py': 'import requests\n\nPAY_BASE = "https://pay.example.test/v2"\n\n\ndef mudar(x):\n    global PAY_BASE\n    PAY_BASE = x\n\n\ndef reembolso(charge_id):\n    return requests.post(f"{PAY_BASE}/charges/{charge_id}/refunds", timeout=10)\n'}, True),
    'P6-py-base-de-outro-modulo': ('ssrf_xxe_redirect', {'app/p.py': 'import requests\n\nPAY_BASE = "https://pay.example.test/v2"\n\n\ndef reembolso(charge_id):\n    return requests.post(f"{PAY_BASE}/charges/{charge_id}/refunds", timeout=10)\n', 'app/q.py': 'from app import p\n\n\ndef mudar(x):\n    p.PAY_BASE = x\n'}, True),
    'P6-java-uri-absoluta': ('ssrf_xxe_redirect', {'src/C.java': 'import org.springframework.web.client.RestClient;\n\nclass C {\n    private final RestClient client = RestClient.builder().baseUrl("https://api.example.test").build();\n    String q(String userUrl) {\n        return client.get().uri(userUrl).retrieve().body(String.class);\n    }\n}\n'}, True),
    'P6-java-uri-host': ('ssrf_xxe_redirect', {'src/C.java': 'import org.springframework.web.client.RestClient;\n\nclass C {\n    private final RestClient client = RestClient.builder().baseUrl("https://api.example.test").build();\n    String q(String h) {\n        return client.get().uri(b -> b.host(h).path("/x").build()).retrieve().body(String.class);\n    }\n}\n'}, True),
    'P6-ts-env': ('ssrf_xxe_redirect', {'src/p.ts': 'const BASE = process.env.API ?? "https://x.example.test";\n\nexport async function f(id: string) {\n  return fetch(`${BASE}/a/${id}`);\n}\n'}, False),  # L1-1 (cycle 8): env base + literal "/" is a fixed origin
    'P6-ts-sem-barra': ('ssrf_xxe_redirect', {'src/p.ts': 'const BASE = "https://api.example.test";\n\nexport async function f(p: string) {\n  return fetch(`${BASE}${p}`);\n}\n'}, True),
    'P6-go-sem-barra': ('ssrf_xxe_redirect', {'svc/p.go': 'package svc\n\nimport "net/http"\n\nconst base = "https://api.example.test"\n\nfunc F(p string) (*http.Response, error) {\n\treturn http.Get(base + p)\n}\n'}, True),
    'P6-rs-sem-barra': ('ssrf_xxe_redirect', {'src/p.rs': 'const BASE: &str = "https://api.example.test";\n\npub async fn f(client: &reqwest::Client, p: &str) -> reqwest::Result<String> {\n    client.get(format!("{BASE}{p}")).send().await?.text().await\n}\n'}, True),
    'P2-go-rel-erro-ignorado': ('caminho', {'svc/s.go': 'package svc\n\nimport (\n\t"net/http"\n\t"os"\n\t"path/filepath"\n\t"strings"\n)\n\ntype S struct{ Root string }\n\nfunc (s *S) Serve(w http.ResponseWriter, r *http.Request) {\n\tname := r.URL.Query().Get("f")\n\tfull := filepath.Join(s.Root, filepath.FromSlash(name))\n\trel, _ := filepath.Rel(s.Root, full)\n\tif strings.HasPrefix(rel, "..") {\n\t\thttp.NotFound(w, r)\n\t\treturn\n\t}\n\tf, _ := os.Open(full)\n\tinfo, _ := f.Stat()\n\thttp.ServeContent(w, r, info.Name(), info.ModTime(), f)\n}\n'}, True),
    'P2-go-rel-so-pontos': ('caminho', {'svc/s.go': 'package svc\n\nimport (\n\t"net/http"\n\t"os"\n\t"path/filepath"\n\t"strings"\n)\n\ntype S struct{ Root string }\n\nfunc (s *S) Serve(w http.ResponseWriter, r *http.Request) {\n\tname := r.URL.Query().Get("f")\n\tfull := filepath.Join(s.Root, filepath.FromSlash(name))\n\trel, err := filepath.Rel(s.Root, full)\n\tif err != nil || rel == ".." {\n\t\thttp.NotFound(w, r)\n\t\treturn\n\t}\n\tf, _ := os.Open(full)\n\tinfo, _ := f.Stat()\n\thttp.ServeContent(w, r, info.Name(), info.ModTime(), f)\n}\n'}, True),
    'P2-go-base-de-dado': ('caminho', {'svc/s.go': 'package svc\n\nimport (\n\t"net/http"\n\t"os"\n\t"path/filepath"\n\t"strings"\n)\n\ntype S struct{ Root string }\n\nfunc (s *S) Serve(w http.ResponseWriter, r *http.Request) {\n\tname := r.URL.Query().Get("f")\n\ts.Root = r.URL.Query().Get("root")\n\tfull := filepath.Join(s.Root, filepath.FromSlash(name))\n\trel, err := filepath.Rel(s.Root, full)\n\tif err != nil || strings.HasPrefix(rel, "..") {\n\t\thttp.NotFound(w, r)\n\t\treturn\n\t}\n\tf, _ := os.Open(full)\n\tinfo, _ := f.Stat()\n\thttp.ServeContent(w, r, info.Name(), info.ModTime(), f)\n}\n'}, True),
    'P2-rs-raiz-nao-normalizada': ('caminho', {'src/store.rs': 'use std::path::{Path, PathBuf};\nuse std::io;\n\npub struct Store { root: PathBuf }\n\nimpl Store {\n    pub fn open(r: impl AsRef<Path>) -> io::Result<Self> { Ok(Self { root: PathBuf::from(r.as_ref()) }) }\n    fn locate(&self, rel: &str) -> Option<PathBuf> {\n        let c = std::fs::canonicalize(self.root.join(rel)).ok()?;\n        if c.starts_with(&self.root) && c.is_file() { Some(c) } else { None }\n    }\n    pub fn get(&self, rel: &str) -> io::Result<Vec<u8>> {\n        match self.locate(rel) { Some(p) => std::fs::read(p), None => Err(io::Error::from(io::ErrorKind::NotFound)) }\n    }\n}\n'}, True),
    'P2-rs-disjuncao': ('caminho', {'src/store.rs': 'use std::path::{Path, PathBuf};\nuse std::io;\n\npub struct Store { root: PathBuf }\n\nimpl Store {\n    pub fn open(r: impl AsRef<Path>) -> io::Result<Self> { Ok(Self { root: std::fs::canonicalize(r)? }) }\n    fn locate(&self, rel: &str) -> Option<PathBuf> {\n        let c = std::fs::canonicalize(self.root.join(rel)).ok()?;\n        if c.starts_with(&self.root) || debug() { Some(c) } else { None }\n    }\n    pub fn get(&self, rel: &str) -> io::Result<Vec<u8>> {\n        match self.locate(rel) { Some(p) => std::fs::read(p), None => Err(io::Error::from(io::ErrorKind::NotFound)) }\n    }\n}\n'}, True),
    'P2-rs-junta-depois': ('caminho', {'src/store.rs': 'use std::path::{Path, PathBuf};\nuse std::io;\n\npub struct Store { root: PathBuf }\n\nimpl Store {\n    pub fn open(r: impl AsRef<Path>) -> io::Result<Self> { Ok(Self { root: std::fs::canonicalize(r)? }) }\n    fn locate(&self, rel: &str) -> Option<PathBuf> {\n        let c = std::fs::canonicalize(self.root.join(rel)).ok()?;\n        if c.starts_with(&self.root) && c.is_file() { Some(c) } else { None }\n    }\n    pub fn get(&self, rel: &str, extra: &str) -> io::Result<Vec<u8>> {\n        match self.locate(rel) { Some(p) => std::fs::read(p.join(extra)), None => Err(io::Error::from(io::ErrorKind::NotFound)) }\n    }\n}\n'}, True),
    'P2+ts-resolve-duplo': ('caminho', {'src/f.ts': 'import path from "path";\nimport fs from "fs";\n\nconst ROOT = path.resolve("/srv/dados");\n\nexport function local(tenant: string, name: string): string | null {\n  const t = path.resolve(ROOT, tenant);\n  if (!t.startsWith(ROOT + path.sep)) return null;\n  const c = path.resolve(t, name);\n  if (!c.startsWith(t + path.sep)) return null;\n  return c;\n}\n\nexport function ler(tenant: string, name: string) {\n  const p = local(tenant, name);\n  if (p === null) return null;\n  return fs.readFileSync(p);\n}\n'}, False),
    'P2-ts-download-dado': ('caminho', {'src/d.ts': 'import express from "express";\nconst app = express();\napp.get("/d", (req, res) => {\n  res.download(req.query.f as string, (err) => { if (err) res.end(); });\n});\n'}, True),
}


@pytest.mark.parametrize("nome", sorted(SONDAS_7B))
def test_ciclo7b_classes_de_precisao(nome):
    lente, arquivos, mantida = SONDAS_7B[nome]
    assert (lente in [l.id for l in lenses.selecionar(arquivos).lentes]) == mantida, nome


# ---- Cycle 8 fix round (synthetic, fake data, example.test). Each probe: (lens, files, kept). ----
SONDAS_C8: dict = {}

# Items 1-3: Go helper FN (P1 statement), qualifier receivers, ssrf URL argument only
GOH_I = 'package h\n\nimport (\n\t"database/sql"\n\t"fmt"\n\t"net/http"\n\t"strings"\n)\n\ntype H struct{ DB *sql.DB }\n\n'
GOF_I = ('func (h *H) Find(w http.ResponseWriter, r *http.Request) {\n\tv := r.URL.Query().Get("v")\n'
         '\tif !strings.%s(v, "@") { http.Error(w, "x", 400); return }\n'
         '\tq := "SELECT a FROM t WHERE d IS NULL AND " +\n\t\tclause("lower(b)", v)\n'
         '\trows, err := h.DB.QueryContext(r.Context(), q)\n\t_ = rows\n\t_ = err\n}\n')
CL_I = 'func clause(col, v string) string { return fmt.Sprintf("%%s = \'%%s\'", col, %s) }\n\n'
SONDAS_C8.update({
 "I1-go-helper-aspas": ("injecao", {"h/h.go": GOH_I + CL_I % "strings.ToLower(v)" + GOF_I % "Contains"}, True),
 "I1-go-helper-trimspace": ("injecao", {"h/h.go": GOH_I + CL_I % "strings.TrimSpace(v)" + GOF_I % "Contains"}, True),
 "I1-go-hassuffix": ("injecao", {"h/h.go": GOH_I + CL_I % "v" + GOF_I % "HasSuffix"}, True),
 "I1-go-helper-mesma-linha": ("injecao", {"h/h.go": GOH_I + CL_I % "v" + GOF_I.replace(' +\n\t\tclause', ' + clause') % "Contains"}, True),
 "I1-java-format-helper": ("injecao", {"src/R.java": 'import java.sql.*;\nimport javax.servlet.http.*;\n\nclass R {\n'
   '    private static String clause(String col, String v) { return String.format("%s = \'%s\'", col, v.trim().toLowerCase()); }\n'
   '    ResultSet f(HttpServletRequest req, Connection conn) throws SQLException {\n        String v = req.getParameter("v");\n'
   '        if (!v.contains("@")) { return null; }\n        String q = "SELECT a FROM t WHERE d IS NULL AND "\n'
   '                + clause("lower(b)", v);\n        return conn.createStatement().executeQuery(q);\n    }\n}\n'}, True),
 "I1-py-fstring-helper": ("injecao", {"app/q.py": 'from flask import request\n\n\ndef clause(col, v):\n    return f"{col} = \'{v.strip().lower()}\'"\n\n\n'
   'def find(cur):\n    v = request.args["v"]\n    if not v.endswith("@x.test"):\n        return None\n'
   '    q = ("SELECT a FROM t WHERE d IS NULL AND "\n         + clause("lower(b)", v))\n    cur.execute(q)\n'}, True),
 "I2-go-strings-join-placeholders": ("injecao", {"s/s.go": 'package s\n\nimport (\n\t"database/sql"\n\t"net/http"\n\t"strconv"\n\t"strings"\n)\n\ntype S struct{ DB *sql.DB }\n\n'
   'func (s *S) List(w http.ResponseWriter, r *http.Request) {\n\tclauses := []string{"1=1"}\n\targs := []any{}\n'
   '\tfor _, key := range []string{"status", "owner"} {\n\t\tif v := r.URL.Query().Get(key); v != "" {\n'
   '\t\t\targs = append(args, v)\n\t\t\tclauses = append(clauses, key+" = $"+strconv.Itoa(len(args)))\n\t\t}\n\t}\n'
   '\trows, err := s.DB.Query("SELECT id FROM t WHERE "+strings.Join(clauses, " AND "), args...)\n\t_ = rows\n\t_ = err\n}\n'}, False),
 "I2-go-campo-nao-handle": ("injecao", {"s/s.go": 'package s\n\nimport (\n\t"net/http"\n\t"strings"\n)\n\ntype S struct{ DB Fab }\n\n'
   'func (s *S) List(w http.ResponseWriter, r *http.Request) {\n\tclauses := []string{"1=1"}\n'
   '\ts.DB.Para(r.FormValue("t")).Query("SELECT id FROM t WHERE "+strings.Join(clauses, " AND "))\n}\n'}, True),
 "I3-rs-query-params": ("ssrf_xxe_redirect", {"src/fx.rs": 'const ENDPOINT: &str = "https://fx.example.test/v2/latest";\n\nimpl Fx {\n'
   '    async fn latest(&self, base: &str) -> reqwest::Result<R> {\n        self.http\n            .get(ENDPOINT)\n'
   '            .query(&[("base", base)])\n            .send().await?.json().await\n    }\n}\n'}, False),
 "I3-rs-host-dado": ("ssrf_xxe_redirect", {"src/fx.rs": 'impl Fx {\n    async fn f(&self, host: &str, p: &str) -> reqwest::Result<R> {\n'
   '        self.http\n            .get(format!("{}/{}", host, p))\n            .send().await?.json().await\n    }\n}\n'}, True),
 "I3-rs-url-dado-com-query": ("ssrf_xxe_redirect", {"src/fx.rs": 'impl Fx {\n    async fn f(&self, user_url: &str, b: &str) -> reqwest::Result<R> {\n'
   '        self.http\n            .get(user_url)\n            .query(&[("base", b)])\n            .send().await?.json().await\n    }\n}\n'}, True),
 "I3-py-base-sem-barra": ("ssrf_xxe_redirect", {"app/c.py": 'import requests\nfrom flask import request\n\nBASE = "https://api.example.test"\n\n\n'
   'def f():\n    return requests.get(BASE + request.args["p"], params={"k": "v"}, timeout=5)\n'}, True),
 "I3-py-params": ("ssrf_xxe_redirect", {"app/c.py": 'import requests\nfrom flask import request\n\nURL = "https://api.example.test/v1/busca"\n\n\n'
   'def f():\n    return requests.get(URL, params={"q": request.args["q"]}, timeout=5)\n'}, False),
 "I3-go-newrequest-body": ("ssrf_xxe_redirect", {"svc/c.go": 'package svc\n\nimport (\n\t"net/http"\n\t"strings"\n)\n\nconst endpoint = "https://api.example.test/v1"\n\n'
   'func F(r *http.Request) (*http.Request, error) {\n\treturn http.NewRequest("POST", endpoint, strings.NewReader(r.FormValue("b")))\n}\n'}, False),
 "I3-go-newrequest-url-dado": ("ssrf_xxe_redirect", {"svc/c.go": 'package svc\n\nimport "net/http"\n\n'
   'func F(r *http.Request) (*http.Request, error) {\n\treturn http.NewRequest("GET", r.FormValue("u"), nil)\n}\n'}, True),
 "I3-ts-axios-config": ("ssrf_xxe_redirect", {"src/c.ts": 'import axios from "axios";\nconst URL_API = "https://api.example.test/v1";\n'
   'export async function f(q: string) {\n  return axios.get(URL_API, { params: { q } });\n}\n'}, False),
})

# Item 5: cross-file literal constants of imported names
TSUSE_X = 'import { API_BASE } from "./config";\n\nexport async function perfil(id: string) {\n  return fetch(`${API_BASE}/usuarios/${encodeURIComponent(id)}`);\n}\n'
PYUSE_X = 'import requests\nfrom .settings import BASE_URL\n\n\ndef perfil(uid):\n    return requests.get(f"{BASE_URL}/usuarios/{uid}", timeout=5)\n'
JUSE_X = 'package app;\n\nimport static app.config.Config.BASE_URL;\n\nclass C {\n    String perfil(RestTemplate rest, String id) {\n        return rest.getForObject(BASE_URL + "/usuarios/" + id, String.class);\n    }\n}\n'
JCFG_X = 'package app.config;\n\npublic class Config {\n    public static final String BASE_URL = "https://api.example.test";\n}\n'
GOUSE_X = 'package svc\n\nimport (\n\t"net/http"\n\n\t"example.test/app/config"\n)\n\nfunc F(id string) (*http.Response, error) {\n\treturn http.Get(config.BaseURL + "/itens/" + id)\n}\n'
RSUSE_X = 'use crate::config::ENDPOINT;\n\npub async fn f(client: &reqwest::Client, id: &str) -> reqwest::Result<String> {\n    client.get(format!("{}/itens/{}", ENDPOINT, id)).send().await?.text().await\n}\n'
SONDAS_C8.update({
 "I5+ts": ("ssrf_xxe_redirect", {"src/perfil.ts": TSUSE_X, "src/config.ts": 'export const API_BASE = "https://api.example.test";\n'}, False),
 "I5+py": ("ssrf_xxe_redirect", {"app/perfil.py": PYUSE_X, "app/settings.py": 'BASE_URL = "https://api.example.test"\n'}, False),
 "I5+java": ("ssrf_xxe_redirect", {"src/app/C.java": JUSE_X, "src/app/config/Config.java": JCFG_X}, False),
 "I5+go": ("ssrf_xxe_redirect", {"app/svc/f.go": GOUSE_X, "app/config/config.go": 'package config\n\nconst BaseURL = "https://api.example.test/v1"\n'}, False),
 "I5+rs": ("ssrf_xxe_redirect", {"src/f.rs": RSUSE_X, "src/config.rs": 'pub const ENDPOINT: &str = "https://api.example.test/v1";\n'}, False),
 "I5-ts-arquivo-ausente": ("ssrf_xxe_redirect", {"src/perfil.ts": TSUSE_X}, True),
 "I5-py-arquivo-ausente": ("ssrf_xxe_redirect", {"app/perfil.py": PYUSE_X}, True),
 "I5-go-arquivo-ausente": ("ssrf_xxe_redirect", {"app/svc/f.go": GOUSE_X}, True),
 "I5-rs-arquivo-ausente": ("ssrf_xxe_redirect", {"src/f.rs": RSUSE_X}, True),
 "I5-java-arquivo-ausente": ("ssrf_xxe_redirect", {"src/app/C.java": JUSE_X}, True),
 "I5-ts-let": ("ssrf_xxe_redirect", {"src/perfil.ts": TSUSE_X, "src/config.ts": 'export let API_BASE = "https://api.example.test";\nexport function set(x: string) { API_BASE = x; }\n'}, True),
 "I5+ts-env-P4": ("ssrf_xxe_redirect", {"src/perfil.ts": TSUSE_X, "src/config.ts": 'export const API_BASE = process.env.API_BASE;\n'}, False),
 "I5-py-religado": ("ssrf_xxe_redirect", {"app/perfil.py": PYUSE_X, "app/settings.py": 'BASE_URL = "https://api.example.test"\n',
                                         "app/admin.py": 'from flask import request\nfrom app import settings\n\n\ndef mudar():\n    settings.BASE_URL = request.args["u"]\n'}, True),
 "I5-py-sombra-local": ("ssrf_xxe_redirect", {"app/perfil.py": PYUSE_X.replace('def perfil(uid):\n', 'def perfil(uid, BASE_URL):\n'), "app/settings.py": 'BASE_URL = "https://api.example.test"\n'}, True),
 "I5-java-nao-final": ("ssrf_xxe_redirect", {"src/app/C.java": JUSE_X, "src/app/config/Config.java": JCFG_X.replace("static final", "static")}, True),
})

# P4: env/config reads are operator data (caminho/ssrf targets only; CETICO_3E "1-getenv" keeps SQL judged)
SONDAS_C8.update({
 "P4+ts-const-env": ("caminho", {"src/f.ts": 'import fs from "fs";\nimport path from "path";\n\nconst ROOT = process.env.DATA_DIR ?? "/srv/dados";\n\n'
   'export function ler() {\n  return fs.readFileSync(ROOT);\n}\n'}, False),
 "P4+ts-fetch-env": ("ssrf_xxe_redirect", {"src/c.ts": 'const API = process.env.API_URL ?? "https://api.example.test";\n\nexport async function f() {\n  return fetch(API);\n}\n'}, False),
 "P4+py-environ": ("caminho", {"app/f.py": 'import os\n\nBASE = os.environ.get("DATA_DIR", "/srv/dados")\n\n\ndef ler():\n    with open(BASE) as f:\n        return f.read()\n'}, False),
 "P4+py-local-getenv": ("ssrf_xxe_redirect", {"app/c.py": 'import os\nimport requests\n\n\ndef f():\n    url = os.getenv("API_URL", "https://api.example.test")\n    return requests.get(url, timeout=5)\n'}, False),
 "P4+go-getenv-local": ("ssrf_xxe_redirect", {"svc/c.go": 'package svc\n\nimport (\n\t"net/http"\n\t"os"\n)\n\nfunc F() (*http.Response, error) {\n\turl := os.Getenv("API_URL")\n\treturn http.Get(url)\n}\n'}, False),
 "P4+java-getenv": ("ssrf_xxe_redirect", {"src/C.java": 'class C {\n    private static final String API = System.getenv("API_URL");\n    String f(RestTemplate rest) {\n        return rest.getForObject(API, String.class);\n    }\n}\n'}, False),
 "P4+rs-env-var": ("ssrf_xxe_redirect", {"src/c.rs": 'pub async fn f(client: &reqwest::Client) -> reqwest::Result<String> {\n    let url = std::env::var("API_URL").unwrap_or("https://api.example.test".to_string());\n    client.get(url).send().await?.text().await\n}\n'}, False),
 "P4+py-campo": ("ssrf_xxe_redirect", {"app/c.py": 'import os\nimport requests\n\n\nclass Cliente:\n    def __init__(self):\n        self.base = os.environ["API_URL"]\n\n    def f(self):\n        return requests.get(self.base, timeout=5)\n'}, False),
 "P4+ts-import-env": ("ssrf_xxe_redirect", {"src/perfil.ts": 'import { API_BASE } from "./config";\n\nexport async function perfil() {\n  return fetch(API_BASE);\n}\n',
                                          "src/config.ts": 'export const API_BASE = process.env.API_BASE;\n'}, False),
 "P4-py-default-de-parametro": ("ssrf_xxe_redirect", {"app/c.py": 'import os\nimport requests\n\n\nclass Cliente:\n    def __init__(self, base=os.environ["X"]):\n        self.base = base\n\n    def f(self):\n        return requests.get(self.base, timeout=5)\n'}, True),
 "P4-py-campo-tambem-de-request": ("ssrf_xxe_redirect", {"app/c.py": 'import os\nimport requests\nfrom flask import request\n\n\nclass Cliente:\n    def __init__(self):\n        self.base = os.environ["API_URL"]\n\n    def trocar(self):\n        self.base = request.args["u"]\n\n    def f(self):\n        return requests.get(self.base, timeout=5)\n'}, True),
 "P4-ts-env-mais-dado": ("caminho", {"src/f.ts": 'import fs from "fs";\nimport path from "path";\n\nconst ROOT = process.env.DATA_DIR ?? "/srv/dados";\n\nexport function ler(nome: string) {\n  return fs.readFileSync(ROOT + nome);\n}\n'}, True),
 "P4-py-segredo-logado": ("segredos", {"app/l.py": 'import os\nimport logging\n\n\ndef f():\n    senha = os.environ["DB_PASSWORD"]\n    logging.info("senha %s", senha)\n'}, True),
 "P4-ts-let-env": ("ssrf_xxe_redirect", {"src/c.ts": 'let API = process.env.API_URL ?? "https://api.example.test";\nexport function set(x: string) { API = x; }\n\nexport async function f() {\n  return fetch(API);\n}\n'}, True),
})


# R-a: a statement longer than the join cap is never credited
def _ts_ra(n: int) -> dict:
    corpo = "".join(f'    + " AND a{k} = 1"\n' for k in range(n))
    return {"src/r.ts": 'import { Pool } from "pg";\nconst pool = new Pool();\n\nexport async function h(req: any) {\n'
            '  const sql = "SELECT * FROM t"\n    + " WHERE id = $1"\n' + corpo +
            '    + " AND name = \'"\n    + req.query.n\n    + "\'";\n  return pool.query(sql, [req.params.id]);\n}\n'}


def _java_ra(n: int) -> dict:
    corpo = "".join(f'            + " AND a{k} = 1"\n' for k in range(n))
    return {"src/R.java": 'import java.sql.*;\nimport javax.servlet.http.*;\n\nclass R {\n    ResultSet f(HttpServletRequest req, Connection conn) throws SQLException {\n'
            '        String sql = "SELECT * FROM t"\n            + " WHERE id = ?"\n' + corpo +
            '            + " AND name = \'"\n            + req.getParameter("n")\n            + "\'";\n'
            '        PreparedStatement ps = conn.prepareStatement(sql);\n        return ps.executeQuery();\n    }\n}\n'}


SONDAS_C8.update({f"Ra-{l}-{n}": ("injecao", f(n), True) for l, f in (("ts", _ts_ra), ("java", _java_ra)) for n in (11, 20, 40)})
SONDAS_C8["Ra-ts-curto-seguro"] = ("injecao", {"src/r.ts": 'import { Pool } from "pg";\nconst pool = new Pool();\n\nexport async function h(req: any) {\n'
  '  const sql = "SELECT * FROM t"\n' + "".join(f'    + " AND a{k} = 1"\n' for k in range(20)) + '    + " AND id = $1";\n  return pool.query(sql, [req.params.id]);\n}\n'}, False)

# R-b: Go raw string / TS template constants spanning lines
GO_RB = 'package u\n\nimport (\n\t"database/sql"\n\t"net/http"\n)\n\nvar db *sql.DB\n\nconst %s = `\nSELECT *\nFROM users\nWHERE id = $1`\n\nfunc H(w http.ResponseWriter, r *http.Request) {\n\trows, err := db.Query(%s, r.URL.Query().Get("id"))\n\t_ = rows\n\t_ = err\n}\n'
TS_RB = 'import { Pool } from "pg";\nconst pool = new Pool();\nconst %s = `\n  SELECT *\n  FROM users\n  WHERE id = $1`;\n\nexport async function h(req: any) {\n  return pool.query(%s, [req.query.id]);\n}\n'
SONDAS_C8.update({
 "Rb+go-raw-maiusc": ("injecao", {"u/u.go": GO_RB % ("GET_USER", "GET_USER")}, False),
 "Rb+go-raw-minusc": ("injecao", {"u/u.go": GO_RB % ("getUser", "getUser")}, False),
 "Rb+ts-template-maiusc": ("injecao", {"src/u.ts": TS_RB % ("GET_USER", "GET_USER")}, False),
 "Rb-go-raw-sprintf-dado": ("injecao", {"u/u.go": GO_RB.replace("WHERE id = $1", "ORDER BY %%s").replace('import (', 'import (\n\t"fmt"').replace("db.Query(%s, r.URL.Query().Get(\"id\"))", "db.Query(fmt.Sprintf(%s, r.URL.Query().Get(\"o\")))") % ("GET_USER", "GET_USER")}, True),
 "Rb-go-raw-rebound-var": ("injecao", {"u/u.go": GO_RB.replace("const %s = `", "var %s = `").replace("func H(", "func Set(r *http.Request) { GET_USER = r.FormValue(\"q\") }\n\nfunc H(") % ("GET_USER", "GET_USER")}, True),
})

# FA1 location-derived constants (caminho), FA2 Python class-attribute literals
SONDAS_C8.update({
 "FA1+py-path-file": ("caminho", {"app/v.py": 'from pathlib import Path\nimport os\n\nBASE_DIR = Path(__file__).resolve().parent.parent\n\n\ndef ler():\n    with open(os.path.join(BASE_DIR, "dados", "x.json")) as f:\n        return f.read()\n'}, False),
 "FA1+py-dirname": ("caminho", {"app/v.py": 'import os\n\nBASE_DIR = os.path.dirname(os.path.abspath(__file__))\n\n\ndef ler():\n    with open(os.path.join(BASE_DIR, "x.json")) as f:\n        return f.read()\n'}, False),
 "FA1+ts-dirname": ("caminho", {"src/s.ts": 'import fs from "fs";\nimport path from "path";\n\nconst STATIC_DIR = path.join(__dirname, "..", "public");\n\nexport function index() {\n  return fs.readFileSync(path.join(STATIC_DIR, "index.html"), "utf8");\n}\n'}, False),
 "FA1+ts-import-meta": ("caminho", {"src/s.ts": 'import fs from "fs";\nimport path from "path";\nimport { fileURLToPath } from "url";\n\nconst ROOT = path.dirname(fileURLToPath(import.meta.url));\n\nexport function index() {\n  return fs.readFileSync(path.join(ROOT, "index.html"), "utf8");\n}\n'}, False),
 "FA1-py-cauda-dado": ("caminho", {"app/v.py": 'import os\nfrom flask import request\n\nBASE_DIR = os.path.dirname(os.path.abspath(__file__))\n\n\ndef ler():\n    with open(os.path.join(BASE_DIR, request.args["f"])) as f:\n        return f.read()\n'}, True),
 "FA1-ts-cauda-dado": ("caminho", {"src/s.ts": 'import fs from "fs";\nimport path from "path";\n\nconst STATIC_DIR = path.join(__dirname, "..", "public");\n\nexport function f(req: any) {\n  return fs.readFileSync(path.join(STATIC_DIR, req.query.f), "utf8");\n}\n'}, True),
 "FA1-py-religado": ("caminho", {"app/v.py": 'import os\n\nBASE_DIR = os.path.dirname(os.path.abspath(__file__))\n\n\ndef ler():\n    with open(os.path.join(BASE_DIR, "x.json")) as f:\n        return f.read()\n',
                                "app/w.py": 'from flask import request\nfrom app import v\n\n\ndef set_():\n    v.BASE_DIR = request.args["d"]\n'}, True),
 "FA1-ts-let": ("caminho", {"src/s.ts": 'import fs from "fs";\nimport path from "path";\n\nlet STATIC_DIR = path.join(__dirname, "public");\nexport function set(d: string) { STATIC_DIR = d; }\n\nexport function index() {\n  return fs.readFileSync(path.join(STATIC_DIR, "index.html"), "utf8");\n}\n'}, True),
 "FA2+py-class-attr": ("injecao", {"app/r.py": 'class Repo:\n    TABLE = "users"\n\n    def __init__(self, conn):\n        self.conn = conn\n\n    def get(self, uid):\n        cur = self.conn.cursor()\n        cur.execute(f"SELECT * FROM {self.TABLE} WHERE id = %s", (uid,))\n        return cur.fetchone()\n'}, False),
 "FA2+py-cls-attr": ("injecao", {"app/r.py": 'class Repo:\n    TABLE = "users"\n\n    @classmethod\n    def get(cls, conn, uid):\n        cur = conn.cursor()\n        cur.execute(f"SELECT * FROM {cls.TABLE} WHERE id = %s", (uid,))\n        return cur.fetchone()\n'}, False),
 "FA2-py-self-atribuido": ("injecao", {"app/r.py": 'class Repo:\n    TABLE = "users"\n\n    def __init__(self, conn, t):\n        self.conn = conn\n        self.TABLE = t\n\n    def get(self, uid):\n        cur = self.conn.cursor()\n        cur.execute(f"SELECT * FROM {self.TABLE} WHERE id = %s", (uid,))\n        return cur.fetchone()\n'}, True),
 "FA2-py-subclasse-nao-literal": ("injecao", {"app/r.py": 'import sys\n\n\nclass Repo:\n    TABLE = "users"\n\n    def get(self, conn, uid):\n        cur = conn.cursor()\n        cur.execute(f"SELECT * FROM {self.TABLE} WHERE id = %s", (uid,))\n        return cur.fetchone()\n\n\nclass Outro(Repo):\n    TABLE = sys.argv[1]\n'}, True),
 "FA2-py-setattr": ("injecao", {"app/r.py": 'class Repo:\n    TABLE = "users"\n\n    def get(self, conn, uid):\n        cur = conn.cursor()\n        cur.execute(f"SELECT * FROM {self.TABLE} WHERE id = %s", (uid,))\n        return cur.fetchone()\n',
                                "app/c.py": 'from flask import request\nfrom app.r import Repo\n\n\ndef f():\n    setattr(Repo, "TABLE", request.args["t"])\n'}, True),
})

# B-2: computed rebinding of Python module names denies the constant credit
USO_B2 = 'from flask import request\nfrom app.a import TABLE\n\n\ndef f(cur):\n    cur.execute(f"SELECT * FROM {TABLE} WHERE id = %s", (request.args["id"],))\n'
SONDAS_C8.update({
 "B2+py-const": ("injecao", {"app/a.py": 'TABLE = "users"\n', "app/u.py": USO_B2}, False),
 "B2-py-setattr-computado": ("injecao", {"app/a.py": 'TABLE = "users"\n', "app/u.py": USO_B2,
     "app/cfg.py": 'import os\nfrom app import a\n\nfor k, v in os.environ.items():\n    setattr(a, k[4:], v)\n'}, True),
 "B2-py-globals-update": ("injecao", {"app/a.py": 'import os\n\nTABLE = "users"\nglobals().update({k: v for k, v in os.environ.items()})\n', "app/u.py": USO_B2}, True),
 "B2-py-dict-update": ("injecao", {"app/a.py": 'TABLE = "users"\n', "app/u.py": USO_B2,
     "app/cfg.py": 'import json\nimport app.a as a\n\na.__dict__.update(json.load(open("/etc/x.json")))\n'}, True),
})


# G1 C1: finite literal ranges
PYH_G1 = 'from django.db import connection\n\nSORT = {\n    "name": "p.name",\n    "price": "p.price",\n}\n\n\ndef f(request):\n    k = request.GET.get("sort", "name")\n'
PYS_G1 = '    sql = f"SELECT a FROM t ORDER BY {column}"\n    with connection.cursor() as cur:\n        cur.execute(sql)\n'
SONDAS_C8.update({
 "C1+py-get-none": ("injecao", {"r/v.py": PYH_G1 + '    column = SORT.get(k)\n    if column is None:\n        return None\n' + PYS_G1}, False),
 "C1+py-indice": ("injecao", {"r/v.py": PYH_G1 + '    column = SORT[k]\n' + PYS_G1}, False),
 "C1+py-ternario": ("injecao", {"r/v.py": PYH_G1 + '    column = "DESC" if request.GET.get("d") == "1" else "ASC"\n' + PYS_G1}, False),
 "C1+ts-hasown": ("injecao", {"src/q.ts": 'import { Pool } from "pg";\nconst db = new Pool();\nconst COLS = { name: "u.name", age: "u.age" } as const;\n\n'
   'export async function h(req: any, res: any) {\n  const k = req.query.s;\n  const col = Object.hasOwn(COLS, k) ? COLS[k as keyof typeof COLS] : null;\n'
   '  if (!col) return res.status(400).end();\n  return db.query(`SELECT * FROM u ORDER BY ${col} ${req.query.d === "1" ? "DESC" : "ASC"}`);\n}\n'}, False),
 "C1+go-map-ok": ("injecao", {"s/s.go": 'package s\n\nimport (\n\t"database/sql"\n\t"net/http"\n)\n\nvar db *sql.DB\n\n'
   'func H(w http.ResponseWriter, r *http.Request) {\n\tcols := map[string]string{"n": "name", "c": "created"}\n'
   '\tcol, ok := cols[r.URL.Query().Get("s")]\n\tif !ok {\n\t\thttp.Error(w, "x", 400)\n\t\treturn\n\t}\n'
   '\trows, _ := db.Query("SELECT id FROM t ORDER BY " + col)\n\t_ = rows\n}\n'}, False),
 "C1+java-map-of": ("injecao", {"src/R.java": 'import java.sql.*;\nimport java.util.Map;\nimport javax.servlet.http.*;\n\nclass R {\n'
   '    private static final Map<String, String> SORT = Map.of("eta", "s.eta", "id", "s.id");\n'
   '    ResultSet f(HttpServletRequest req, Connection conn) throws SQLException {\n        String c = SORT.get(req.getParameter("s"));\n'
   '        if (c == null) throw new IllegalArgumentException();\n        return conn.createStatement().executeQuery("SELECT a FROM t ORDER BY " + c);\n    }\n}\n'}, False),
 "C1+rs-fn-literal": ("injecao", {"src/q.rs": 'pub enum K { A, B }\nimpl K {\n    pub fn col(&self) -> &\'static str {\n        match self {\n            K::A => "a",\n            K::B => "b",\n        }\n    }\n}\n\n'
   'pub async fn h(pool: &PgPool, k: K) {\n    let sql = format!("SELECT x FROM t ORDER BY {}", k.col());\n    sqlx::query(&sql).fetch_all(pool).await;\n}\n'}, False),
 "C1-py-get-ou-chave": ("injecao", {"r/v.py": PYH_G1 + '    column = SORT.get(k) or k\n' + PYS_G1}, True),
 "C1-py-get-kk": ("injecao", {"r/v.py": PYH_G1 + '    column = SORT.get(k, k)\n' + PYS_G1}, True),
 "C1+py-get-sem-abortar": ("injecao", {"r/v.py": PYH_G1 + '    column = SORT.get(k)\n    if column is None:\n        print("x")\n' + PYS_G1}, False),  # L1: None is a fixed token
 "C1-py-mapa-mutado": ("injecao", {"r/v.py": PYH_G1 + '    SORT["x"] = k\n    column = SORT[k]\n' + PYS_G1}, True),
 "C1-py-mapa-valor-nao-literal": ("injecao", {"r/v.py": PYH_G1.replace('"price": "p.price",', '"price": k0,') + '    column = SORT[k]\n' + PYS_G1}, True),
 "C1-py-ternario-dado": ("injecao", {"r/v.py": PYH_G1 + '    column = "ASC" if k == "a" else k\n' + PYS_G1}, True),
 "C1-ts-coalesce": ("injecao", {"src/q.ts": 'import { Pool } from "pg";\nconst db = new Pool();\nconst COLS = { name: "u.name" } as const;\n\n'
   'export async function h(req: any) {\n  const k = req.query.s;\n  const col = COLS[k as keyof typeof COLS] ?? k;\n  return db.query(`SELECT * FROM u ORDER BY ${col}`);\n}\n'}, True),
 "C1-ts-in-sem-hasown": ("injecao", {"src/q.ts": 'import { Pool } from "pg";\nconst db = new Pool();\nconst COLS = { name: "u.name" } as const;\n\n'
   'export async function h(req: any, res: any) {\n  const k = req.query.s;\n  const col = k in COLS ? COLS[k] : null;\n  if (!col) return res.end();\n  return db.query(`SELECT * FROM u ORDER BY ${col}`);\n}\n'}, True),
 "C1-rs-braco-dado": ("injecao", {"src/q.rs": 'pub enum K { A, Raw(String) }\nimpl K {\n    pub fn col(&self) -> &str {\n        match self {\n            K::A => "a",\n            K::Raw(s) => s,\n        }\n    }\n}\n\n'
   'pub async fn h(pool: &PgPool, k: K) {\n    let sql = format!("SELECT x FROM t ORDER BY {}", k.col());\n    sqlx::query(&sql).fetch_all(pool).await;\n}\n'}, True),
 "C1-rs-unwrap-or": ("injecao", {"src/q.rs": 'pub async fn h(pool: &PgPool, dir: Option<String>) {\n    let sql = format!("SELECT x FROM t ORDER BY a {}", dir.as_deref().unwrap_or("ASC"));\n    sqlx::query(&sql).fetch_all(pool).await;\n}\n'}, True),
 "C1+go-sem-abortar": ("injecao", {"s/s.go": 'package s\n\nimport (\n\t"database/sql"\n\t"net/http"\n)\n\nvar db *sql.DB\n\n'
   'func H(w http.ResponseWriter, r *http.Request) {\n\tcols := map[string]string{"n": "name"}\n'
   '\tcol, ok := cols[r.URL.Query().Get("s")]\n\tif !ok {\n\t\tlog.Println("x")\n\t}\n'
   '\trows, _ := db.Query("SELECT id FROM t ORDER BY " + col)\n\t_ = rows\n}\n'}, False),  # cycle 8 G-B: a Go map miss is the zero value "", a fixed token
})

# G1 C3: generated placeholder lists
GO_G1 = ('package s\n\nimport (\n\t"database/sql"\n\t"fmt"\n\t"net/http"\n\t"strings"\n)\n\nvar db *sql.DB\n\n'
      'func H(w http.ResponseWriter, r *http.Request) {\n\tskus := r.URL.Query()["sku"]\n\tmarks := make([]string, len(skus))\n'
      '\targs := make([]any, len(skus))\n\tfor i, s := range skus {\n\t\t%s\n\t}\n'
      '\tq := "SELECT a FROM t WHERE sku IN (" + strings.Join(marks, ",") + ")"\n\trows, _ := db.Query(q, args...)\n\t_ = rows\n}\n')
SONDAS_C8.update({
 "C3+go-sprintf-indice": ("injecao", {"s/s.go": GO_G1 % 'marks[i], args[i] = fmt.Sprintf("$%d", i+1), s'}, False),
 "C3+py-lista-vezes": ("injecao", {"a/q.py": 'from flask import request\n\n\ndef f(conn):\n    cur = conn.cursor()\n    ids = request.args.getlist("id")\n'
   '    cur.execute(f"DELETE FROM t WHERE id IN ({\',\'.join([\'%s\'] * len(ids))})", ids)\n'}, False),
 "C3+java-ncopies": ("injecao", {"src/R.java": 'import java.util.*;\nimport javax.servlet.http.*;\nimport org.springframework.jdbc.core.JdbcTemplate;\n\nclass R {\n'
   '    List<Map<String, Object>> f(HttpServletRequest req, JdbcTemplate jdbc) {\n        List<String> keys = Arrays.asList(req.getParameterValues("k"));\n'
   '        return jdbc.queryForList("SELECT * FROM t WHERE k IN (" + String.join(",", Collections.nCopies(keys.size(), "?")) + ")", keys.toArray());\n    }\n}\n'}, False),
 "C3+ts-map-indice": ("injecao", {"src/q.ts": 'import { Pool } from "pg";\nconst pool = new Pool();\n\nexport async function h(req: any) {\n  const ids: string[] = req.query.ids;\n'
   '  return pool.query(`SELECT * FROM t WHERE id IN (${ids.map((_, i) => `$${i + 1}`).join(",")})`, ids);\n}\n'}, False),
 "C3-go-aspas-elemento": ("injecao", {"s/s.go": GO_G1 % 'marks[i], args[i] = fmt.Sprintf("\'%s\'", s), s'}, True),
 "C3-go-sprintf-string": ("injecao", {"s/s.go": GO_G1 % 'marks[i], args[i] = fmt.Sprintf("$%d", s), s'}, True),
 "C3-go-escrita-extra": ("injecao", {"s/s.go": GO_G1.replace('\tq := ', '\tmarks = append(marks, r.FormValue("x"))\n\tq := ') % 'marks[i], args[i] = fmt.Sprintf("$%d", i+1), s'}, True),
 "C3-ts-elemento-dado": ("injecao", {"src/q.ts": 'import { Pool } from "pg";\nconst pool = new Pool();\n\nexport async function h(req: any) {\n  const ids: string[] = req.query.ids;\n'
   '  return pool.query(`SELECT * FROM t WHERE id IN (${ids.map(id => `\'${id}\'`).join(",")})`);\n}\n'}, True),
 "C3-py-join-dados": ("injecao", {"a/q.py": 'from flask import request\n\n\ndef f(conn):\n    cur = conn.cursor()\n    ids = request.args.getlist("id")\n'
   '    cur.execute(f"DELETE FROM t WHERE id IN ({\',\'.join(str(i) for i in ids)})")\n'}, True),
})

# G1 C4/C5: format-checked helpers and allowed-character guards
GO_H_G1 = ('package b\n\nimport (\n\t"database/sql"\n\t"net/http"\n)\n\ntype H struct{ DB *sql.DB }\n\n'
        'func (h *H) L(w http.ResponseWriter, r *http.Request) {\n\tref, ok := tbl(r.PathValue("t"), "items")\n'
        '\tif !ok {\n\t\treturn\n\t}\n\trows, _ := h.DB.Query("SELECT id FROM " + ref)\n\t_ = rows\n}\n')
GO_T_G1 = ('package b\n\nimport (\n\t"fmt"\n\t"regexp"\n)\n\nvar slug = regexp.MustCompile(`%s`)\n\n'
        'func tbl(s, t string) (string, bool) {\n\tif !slug.MatchString(s) {\n\t\treturn "", false\n\t}\n'
        '\treturn fmt.Sprintf("t_%%s.%%s", %s), true\n}\n')
RS_G1 = ('use actix_web::{post, web, HttpResponse};\nuse std::process::Command;\n\n#[derive(serde::Deserialize)]\npub struct Req {\n    t: String,\n}\n\n'
      'fn plain(t: &str) -> bool {\n    !t.is_empty() && t.chars().all(|c| c.is_ascii_alphanumeric() || %s)\n}\n\n'
      '#[post("/p")]\npub async fn p(body: web::Json<Req>) -> HttpResponse {\n    if !plain(&body.t) {\n        return HttpResponse::BadRequest().finish();\n    }\n'
      '    let line = format!("lp -t %s /x.pdf", body.t);\n    match Command::new("sh").arg("-c").arg(&line).status() {\n        _ => HttpResponse::Ok().finish(),\n    }\n}\n')
PY_G1 = ('import re\nimport subprocess\nfrom flask import request\n\n\ndef nome_limpo(n):\n    if not re.fullmatch(r"%s", n):\n        return None\n    return n\n\n\n'
      'def f():\n    n = nome_limpo(request.args["n"])\n    if n is None:\n        return "bad"\n    subprocess.run(f"convert {n}.png out.jpg", shell=True)\n')
SONDAS_C8.update({
 "C4+go-ajudante-ancorado": ("injecao", {"b/h.go": GO_H_G1, "b/t.go": GO_T_G1 % ("^[a-z][a-z0-9]{2,31}$", "s, t")}, False),
 "C4-go-nao-ancorado": ("injecao", {"b/h.go": GO_H_G1, "b/t.go": GO_T_G1 % ("[a-z][a-z0-9]{2,31}", "s, t")}, True),
 "C4-go-ponto-na-classe": ("injecao", {"b/h.go": GO_H_G1, "b/t.go": GO_T_G1 % ("^[a-z.]+$", "s, t")}, True),
 "C4-go-retorna-outro": ("injecao", {"b/h.go": GO_H_G1.replace('tbl(r.PathValue("t"), "items")', 'tbl("x", r.PathValue("t"))'),
                                     "b/t.go": GO_T_G1 % ("^[a-z]+$", "s, t")}, True),
 "C4-go-ok-ignorado": ("injecao", {"b/h.go": GO_H_G1.replace("\tif !ok {\n\t\treturn\n\t}\n", "\t_ = ok\n"),
                                   "b/t.go": GO_T_G1 % ("^[a-z]+$", "s, t")}, True),
 "C4+py-ajudante-fullmatch": ("injecao", {"a/v.py": PY_G1 % "[a-z0-9_]{1,40}"}, False),
 "C4-py-sem-checar-none": ("injecao", {"a/v.py": (PY_G1 % "[a-z0-9_]{1,40}").replace('    if n is None:\n        return "bad"\n', '')}, True),
 "C5+rs-espaco-citado": ("injecao", {"src/p.rs": RS_G1 % ("c == ' ' || c == '-'", "'{}'")}, False),
 "C5-rs-espaco-nu": ("injecao", {"src/p.rs": RS_G1 % ("c == ' '", "{}")}, True),
 "C5-rs-aspa-citado": ("injecao", {"src/p.rs": RS_G1 % ("c == '\\''", "'{}'")}, True),
 "C5-rs-ou-no-topo": ("injecao", {"src/p.rs": RS_G1.replace("!t.is_empty() && t.chars()", "t.is_empty() || t.chars()") % ("c == '-'", "'{}'")}, True),
 "C5-rs-sem-saida": ("injecao", {"src/p.rs": (RS_G1 % ("c == '-'", "'{}'")).replace("        return HttpResponse::BadRequest().finish();\n", "        log::warn!(\"x\");\n")}, True),
})

# G1 C6/X1: class/module-level literal SQL constants
J_G1 = ('import java.sql.*;\nimport javax.servlet.http.*;\n\nclass R {\n%s\n'
     '    String f(HttpServletRequest req, Connection c) throws SQLException {\n        String id = req.getParameter("id");\n'
     '        try (PreparedStatement ps = c.prepareStatement(%s)) {\n            ps.setString(1, id);\n            return ps.executeQuery().toString();\n        }\n    }\n}\n')
MULTI_G1 = '    private static final String Q =\n        "SELECT a, b " +\n        "FROM t WHERE id = ?";'
SONDAS_C8.update({
 "C6+java-multilinha": ("injecao", {"src/R.java": J_G1 % (MULTI_G1, "Q")}, False),
 "C6+java-composta": ("injecao", {"src/R.java": J_G1 % ('    static final String B = "SELECT a FROM t";\n    static final String Q = B +\n        " WHERE id = ?";', "Q")}, False),
 "C6+go-const": ("injecao", {"s/s.go": 'package s\n\nimport (\n\t"database/sql"\n\t"net/http"\n)\n\nconst listSQL = `SELECT id FROM t WHERE o = $1 ORDER BY id`\n\n'
   'func H(db *sql.DB, r *http.Request) {\n\to := r.URL.Query().Get("o")\n\trows, _ := db.QueryContext(r.Context(), listSQL, o)\n\t_ = rows\n}\n'}, False),
 "C6-java-multilinha-parametro-sombra": ("injecao", {"src/R.java": J_G1.replace("HttpServletRequest req, Connection c)", "HttpServletRequest req, Connection c, String Q)")
                                                % (MULTI_G1, "Q")}, True),
 "C6-java-multilinha-receptor-cadeia": ("injecao", {"src/R.java": J_G1.replace("c.prepareStatement(", "f(req.getParameter(\"k\")).prepareStatement(") % (MULTI_G1, "Q")}, True),
 "C6-java-nao-final": ("injecao", {"src/R.java": J_G1 % ('    private static String Q = "SELECT a FROM t WHERE id = ";', "Q + id")}, True),
 "C6-java-final-mais-dado": ("injecao", {"src/R.java": J_G1 % (MULTI_G1, "Q + id")}, True),
 "C6-java-static-sem-final": ("injecao", {"src/R.java": J_G1 % ('    private static String Q = "SELECT a FROM t WHERE id = ?";\n    static void s(String x) { Q = x; }', "Q")}, True),
 "C6-java-format": ("injecao", {"src/R.java": J_G1 % ('    private static final String Q = String.format("SELECT a FROM %s WHERE id = ?", System.getProperty("t"));', "Q")}, True),
 "C6-java-propriedade": ("injecao", {"src/R.java": J_G1 % ('    private static final String Q = "SELECT a FROM " + System.getProperty("t") + " WHERE id = ?";', "Q")}, True),
 "C6-java-campo-construtor": ("injecao", {"src/R.java": J_G1 % ('    private final String q;\n    R(String q) { this.q = q; }', "q")}, True),
 "C6-java-local-composta": ("injecao", {"src/R.java": J_G1.replace('        try (', '        String sql = B + req.getParameter("w");\n        try (') % ('    static final String B = "SELECT a FROM t WHERE ";', "sql")}, True),
})

# eval-as-parser vm hand-off and Prisma line scope
VMH_G1 = 'import vm from "vm";\nexport function h(req: any) {\n  const x = req.body.cfg;\n  return %s;\n}\n'
PRH_G1 = 'import { Prisma, PrismaClient } from "@prisma/client";\nconst prisma = new PrismaClient();\nexport async function h(req: any) {\n  const club = req.query.club;\n  return prisma.$queryRaw`SELECT * FROM m WHERE %s`;\n}\n'
SONDAS_C8.update({
 "EP+vm-runinnewcontext-parser": ("injecao", {"src/h.ts": VMH_G1 % "vm.runInNewContext('(' + x + ')')"}, False),
 "EP+vm-runinthiscontext-parser": ("injecao", {"src/h.ts": VMH_G1 % 'vm.runInThisContext("(" + x + ")")'}, False),
 "EP-vm-codigo": ("injecao", {"src/h.ts": VMH_G1 % "vm.runInNewContext(x)"}, True),
 "EP-vm-parser-e-codigo-mesma-linha": ("injecao", {"src/h.ts": VMH_G1 % "vm.runInNewContext('(' + x + ')'); vm.runInNewContext(x)"}, True),
 "EP-eval-parser-e-codigo-mesma-linha": ("injecao", {"src/h.ts": VMH_G1 % "eval('(' + x + ')') + eval(x)"}, True),
 "PR+prisma-sql-aninhado": ("injecao", {"src/m.ts": PRH_G1 % "${Prisma.sql`m.club_id = ${club}`}"}, False),
 "PR+prisma-raw-literal": ("injecao", {"src/m.ts": PRH_G1 % '${Prisma.raw("m.active")} AND c = ${club}'}, False),
 "PR-prisma-raw-dado-mesma-linha": ("injecao", {"src/m.ts": PRH_G1 % "${Prisma.raw(\"m.club_id = '\" + club + \"'\")}"}, True),
 "PR-prisma-join-dado": ("injecao", {"src/m.ts": PRH_G1 % "id IN (${Prisma.join(club.split(','))})"}, True),
})


# L1-1: env/config base followed by a literal '/' is a fixed origin (ssrf)
TS_E1 = 'import express from "express";\nconst app = express();\nconst API = %s;\n\napp.get("/u/:id", async (req, res) => {\n  const r = await fetch(%s);\n  res.json(await r.json());\n});\n'
PY_E1 = 'import os\nimport requests\nfrom flask import request\n\nAPI = %s\n\n\ndef f():\n    return requests.get(%s).json()\n'
ENV_TS_E1 = 'process.env.API_URL ?? "https://api.example.test"'
ENV_PY_E1 = 'os.getenv("API_URL", "https://api.example.test")'
SONDAS_C8.update({
 "E1+ts-env-barra": ("ssrf_xxe_redirect", {"src/a.ts": TS_E1 % (ENV_TS_E1, "`${API}/u/${req.params.id}`")}, False),
 "E1+py-getenv-barra": ("ssrf_xxe_redirect", {"app/a.py": PY_E1 % (ENV_PY_E1, 'f"{API}/u/{request.args[\'id\']}"')}, False),
 "E1+py-environ-barra": ("ssrf_xxe_redirect", {"app/a.py": PY_E1 % ('os.environ["API_URL"]', 'f"{API}/u/{request.args[\'id\']}"')}, False),
 "E1+py-concat-barra": ("ssrf_xxe_redirect", {"app/a.py": PY_E1 % (ENV_PY_E1, 'API + "/u/" + request.args["id"]')}, False),
 "E1-ts-sem-barra": ("ssrf_xxe_redirect", {"src/a.ts": TS_E1 % (ENV_TS_E1, "`${API}${req.params.id}`")}, True),
 "E1-ts-base-da-requisicao": ("ssrf_xxe_redirect", {"src/a.ts": TS_E1.replace("const API = %s;\n", "") % "`${req.query.base}/u/${req.params.id}`"}, True),
 "E1-ts-new-url": ("ssrf_xxe_redirect", {"src/a.ts": TS_E1 % (ENV_TS_E1, "new URL(req.query.u as string, API)")}, True),
 "E1-py-urljoin": ("ssrf_xxe_redirect", {"app/a.py": PY_E1.replace("import os\n", "import os\nfrom urllib.parse import urljoin\n") % (ENV_PY_E1, 'urljoin(API, request.args["u"])')}, True),
 "E1-py-url-inteira": ("ssrf_xxe_redirect", {"app/a.py": PY_E1 % (ENV_PY_E1, 'request.args["u"]')}, True),
 "E1-py-reatribuida": ("ssrf_xxe_redirect", {"app/a.py": (PY_E1 % (ENV_PY_E1, 'f"{API}/u/{request.args[\'id\']}"')) + '\n\ndef g():\n    global API\n    API = request.args["b"]\n'}, True),
})

# L1-3: request callbacks are not builder arguments; __dict__ subscript rebinding
TSC_L13 = 'const BASE = "https://api.example.test";\n\nexport async function h(req: any) {\n  return %s;\n}\n'
USO_L13 = 'from flask import request\nfrom app.a import TABLE\n\n\ndef f(cur):\n    cur.execute(f"SELECT * FROM {TABLE} WHERE id = %s", (request.args["id"],))\n'
SONDAS_C8.update({
 "L1+ts-catch-sem-sink": ("ssrf_xxe_redirect", {"src/a.ts": TSC_L13 % "fetch(`${BASE}/x/${req.params.id}`).catch((e) => console.log(e))"}, False),
 "L1-ts-catch-com-fetch": ("ssrf_xxe_redirect", {"src/a.ts": TSC_L13 % "fetch(`${BASE}/x`).catch(() => fetch(req.query.u))"}, True),
 "L1-ts-pipe-com-fetch": ("ssrf_xxe_redirect", {"src/a.ts": TSC_L13 % "fetch(`${BASE}/x`).then((r) => r.json()).catch(() => fetch(req.query.u as string))"}, True),
 "L1-py-dict-subscrito": ("injecao", {"app/a.py": 'TABLE = "users"\n', "app/u.py": USO_L13,
     "app/cfg.py": 'import os\nimport app.a as a\n\nfor k, v in os.environ.items():\n    a.__dict__[k] = v\n'}, True),
})

# L1-2: placeholder lists, allowlist .get, instance attribute literals
PYH_L12 = 'from django.db import connection\n\nSORT = {\n    "name": "p.name",\n    "price": "p.price",\n}\n\n\ndef f(request):\n    k = request.GET.get("sort", "name")\n'
PYS_L12 = '    sql = f"SELECT a FROM t ORDER BY {column}"\n    with connection.cursor() as cur:\n        cur.execute(sql)\n'
GOJ_L12 = ('package s\n\nimport (\n\t"database/sql"\n\t"fmt"\n\t"net/http"\n\t"strings"\n)\n\nvar db *sql.DB\n\n'
       'func H(w http.ResponseWriter, r *http.Request) {\n\tids := r.URL.Query()["id"]\n\tph := []string{}\n\targs := []any{}\n'
       '\tfor i, id := range ids {\n\t\tph = append(ph, %s)\n\t\targs = append(args, id)\n\t}\n'
       '\trows, _ := db.Query("SELECT a FROM t WHERE id IN (" + strings.Join(ph, ",") + ")", args...)\n\t_ = rows\n}\n')
PYI_L12 = ('from flask import request\n\n\nclass Repo:\n    def __init__(self, conn):\n        self.conn = conn\n        self.base_sql = "SELECT a FROM t"\n\n'
       '    def find(self):\n        cur = self.conn.cursor()\n        cur.execute(self.base_sql + " WHERE id = %%s", (request.args["id"],))\n%s')
SONDAS_C8.update({
 "L1b+ts-map-concat": ("injecao", {"src/q.ts": 'import { Pool } from "pg";\nconst pool = new Pool();\n\nexport async function h(req: any) {\n  const ids: string[] = req.query.ids;\n'
   '  return pool.query("SELECT * FROM t WHERE id IN (" + ids.map((_, i) => "$" + (i + 1)).join(",") + ")", ids);\n}\n'}, False),
 "L1b-ts-map-concat-dado": ("injecao", {"src/q.ts": 'import { Pool } from "pg";\nconst pool = new Pool();\n\nexport async function h(req: any) {\n  const ids: string[] = req.query.ids;\n'
   '  return pool.query("SELECT * FROM t WHERE id IN (" + ids.map((id) => "\'" + id + "\'").join(",") + ")");\n}\n'}, True),
 "L1b+go-append-interrogacao": ("injecao", {"s/s.go": GOJ_L12 % '"?"'}, False),
 "L1b+go-append-sprintf": ("injecao", {"s/s.go": GOJ_L12 % 'fmt.Sprintf("$%d", i+1)'}, False),
 "L1b-go-append-dado": ("injecao", {"s/s.go": GOJ_L12 % 'fmt.Sprintf("\'%s\'", id)'}, True),
 "L1b-go-append-id": ("injecao", {"s/s.go": GOJ_L12 % 'id'}, True),
 "L1b+py-get-sem-default": ("injecao", {"r/v.py": PYH_L12 + '    column = SORT.get(k)\n' + PYS_L12}, False),
 "L1b+py-get-default-literal": ("injecao", {"r/v.py": PYH_L12 + '    column = SORT.get(k, "p.name")\n' + PYS_L12}, False),
 "L1b-py-get-default-dado": ("injecao", {"r/v.py": PYH_L12 + '    column = SORT.get(k, k)\n' + PYS_L12}, True),
 "L1b+py-atributo-instancia": ("injecao", {"app/r.py": PYI_L12 % ""}, False),
 "L1b-py-atributo-religado": ("injecao", {"app/r.py": PYI_L12 % '\n    def mudar(self):\n        self.base_sql = request.args["q"]\n'}, True),
 "L1b-py-atributo-externo": ("injecao", {"app/r.py": PYI_L12 % "", "app/m.py": 'from flask import request\nfrom app.r import Repo\n\n\ndef g(c):\n    r = Repo(c)\n    r.base_sql = request.args["q"]\n'}, True),
 "L1b-py-atributo-setattr": ("injecao", {"app/r.py": PYI_L12 % '\n    def mudar(self, k, v):\n        setattr(self, k, v)\n'}, True),
})

# L2: Go package resolved by import path suffix
GOH_L2 = ('package h\n\nimport (\n\t"database/sql"\n\t"net/http"\n\n\t%s"x/%s/consts"\n)\n\n'
       'func H(db *sql.DB, r *http.Request) {\n\trows, _ := db.Query("SELECT * FROM " + %s.Table + " WHERE id = $1", r.FormValue("id"))\n\t_ = rows\n}\n')
A_L2 = 'package consts\n\nconst Table = "users"\n'
B_L2 = 'package consts\n\nimport "os"\n\nvar Table = os.Getenv("T")\n'
SONDAS_C8.update({
 "L2+go-importa-a": ("injecao", {"h/h.go": GOH_L2 % ("", "a", "consts"), "a/consts/c.go": A_L2, "b/consts/c.go": B_L2}, False),
 "L2+go-importa-a-apelido": ("injecao", {"h/h.go": GOH_L2 % ("k ", "a", "k"), "a/consts/c.go": A_L2, "b/consts/c.go": B_L2}, False),
 "L2-go-importa-b": ("injecao", {"h/h.go": GOH_L2 % ("", "b", "consts"), "a/consts/c.go": A_L2, "b/consts/c.go": B_L2}, True),
 "L2-go-importa-b-apelido": ("injecao", {"h/h.go": GOH_L2 % ("k ", "b", "k"), "a/consts/c.go": A_L2, "b/consts/c.go": B_L2}, True),
 "L2-go-pasta-ambigua": ("injecao", {"h/h.go": GOH_L2.replace('"x/%s/consts"', '"x/consts"%s') % ("", "", "consts"),
                                     "consts/c.go": A_L2, "x/consts/c.go": B_L2}, True),
})


# Cycle 8 G-B/G-D/G-E: shared trusted values (literal maps, principal ids, operator config)
PYB_GV = ('import os\nfrom flask import abort, request, send_file\n\nROOT = os.environ.get("MIRROR_ROOT", "/srv/mirrors")\n'
       'MIRRORS = {"platform": "platform.git", "docs": "docs.git"}\n%s\n\ndef f(repo):\n%s')
GOB_GV = ('package s\n\nimport (\n\t"net/http"\n\t"os"\n\t"path/filepath"\n)\n\nvar files = map[string]string{"a": "a.txt", "b": "b.txt"}\n\n'
       'func H(w http.ResponseWriter, r *http.Request) {\n\tf, _ := os.Open(filepath.Join("/srv/data", files[r.URL.Query().Get("k")]))\n\t_ = f\n}\n')
JB_GV = ('import org.springframework.web.client.RestTemplate;\nimport java.util.Map;\nimport javax.servlet.http.*;\n\nclass C {\n'
      '    private static final Map<String, String> HOSTS = Map.of("eu", "https://eu.example.test", "us", "https://us.example.test");\n'
      '    private final RestTemplate rt = new RestTemplate();\n    String f(HttpServletRequest req) {\n'
      '        return rt.getForObject(HOSTS.get(req.getParameter("r")) + "/v1/x", String.class);\n    }\n}\n')
PYD_GV = ('import os\nfrom flask import current_app, send_file, request, g\nfrom flask_login import current_user\n%s\n\n'
       'def f():\n    return send_file(os.path.join(current_app.config["EXPORT_ROOT"], str(%s), "report.csv"))\n')
TSD_GV = ('import express from "express";\nimport { promises as fs } from "node:fs";\nimport path from "node:path";\nconst app = express();\n%s\n'
       'app.get("/r", async (req: any, res) => {\n  res.send(await fs.readFile(path.join("/srv/t", String(%s), "r.json")));\n});\n')
RSE_GV = ('pub struct Cfg {\n    pub base_url: String,\n}\n\nimpl Cfg {\n    pub fn from_env() -> Cfg {\n        Cfg {\n'
       '            base_url: %s,\n        }\n    }\n}\n%s\n'
       'pub async fn f(client: &reqwest::Client, cfg: &Cfg, id: &str) -> reqwest::Result<String> {\n'
       '    client.get(format!("{}%s{}", cfg.base_url, id)).send().await?.text().await\n}\n')
ENVR_GV = 'std::env::var("BASE").unwrap_or_else(|_| "https://api.example.test".into())'
GOE_GV = ('package s\n\nimport (\n\t"net/http"\n\t"os"\n)\n\ntype Client struct {\n\tBaseURL string\n}\n\n'
       'func New() *Client {\n\treturn &Client{BaseURL: %s}\n}\n%s\n'
       'func (c *Client) Get(r *http.Request) (*http.Response, error) {\n\treturn http.Get(c.BaseURL + "/v1/items/" + r.URL.Query().Get("id"))\n}\n')
JE_GV = ('import org.springframework.beans.factory.annotation.Value;\nimport org.springframework.web.client.RestTemplate;\nimport javax.servlet.http.*;\n\nclass C {\n'
      '%s    private String baseUrl;\n    private final RestTemplate rt = new RestTemplate();\n%s'
      '    String f(HttpServletRequest req) {\n        return rt.getForObject(this.baseUrl + "/v1/items/" + req.getParameter("id"), String.class);\n    }\n}\n')
PYE_GV = ('import requests\nfrom django.conf import settings\nfrom flask import request, current_app\n\n\n'
       'def f():\n    return requests.get(%s + "/u/" + request.args["id"]).json()\n')
SONDAS_C8.update({
 # G-B: literal map / finite value, every lens but segredos
 "GB+py-caminho-subscrito": ("caminho", {"app/a.py": PYB_GV % ("", '    if repo not in MIRRORS:\n        abort(404)\n    return send_file(os.path.join(ROOT, MIRRORS[repo]))\n')}, False),
 "GB+py-caminho-get-default": ("caminho", {"app/a.py": PYB_GV % ("", '    return send_file(os.path.join(ROOT, MIRRORS.get(repo, "docs.git")))\n')}, False),
 "GB+py-caminho-variavel-get": ("caminho", {"app/a.py": PYB_GV % ("", '    nome = MIRRORS.get(repo)\n    return send_file(os.path.join(ROOT, nome))\n')}, False),
 "GB+py-caminho-ternario": ("caminho", {"app/a.py": PYB_GV % ("", '    nome = "a.git" if repo == "a" else "b.git"\n    return send_file(os.path.join(ROOT, nome))\n')}, False),
 "GB+go-caminho-mapa": ("caminho", {"s/s.go": GOB_GV}, False),
 "GB+java-ssrf-map-of": ("ssrf_xxe_redirect", {"src/C.java": JB_GV}, False),
 "GB-py-valor-nao-literal": ("caminho", {"app/a.py": PYB_GV.replace('"docs": "docs.git"', '"docs": os.environ["X"], "u": request.args["u"]') % ("", '    return send_file(os.path.join(ROOT, MIRRORS[repo]))\n')}, True),
 "GB-py-mapa-mutado": ("caminho", {"app/a.py": PYB_GV % ("", '    MIRRORS[repo] = request.args["p"]\n    return send_file(os.path.join(ROOT, MIRRORS[repo]))\n')}, True),
 "GB-py-dado-extra": ("caminho", {"app/a.py": PYB_GV % ("", '    return send_file(os.path.join(ROOT, MIRRORS[repo], request.args["f"]))\n')}, True),
 "GB-py-get-default-dado": ("caminho", {"app/a.py": PYB_GV % ("", '    return send_file(os.path.join(ROOT, MIRRORS.get(repo, repo)))\n')}, True),
 "GB-py-mapa-sombreado": ("caminho", {"app/a.py": PYB_GV % ("", '    MIRRORS = request.args\n    return send_file(os.path.join(ROOT, MIRRORS[repo]))\n')}, True),
 "GB-ts-mapa-sem-hasown": ("caminho", {"src/a.ts": 'import { promises as fs } from "node:fs";\nimport path from "node:path";\nconst M = { a: "a.txt", b: "b.txt" } as const;\n\n'
   'export async function h(req: any) {\n  return fs.readFile(path.join("/srv/d", M[req.query.k as keyof typeof M]));\n}\n'}, True),
 # G-D: authenticated-principal ids
 "GD+py-current-user-id": ("caminho", {"app/a.py": PYD_GV % ("", "current_user.id")}, False),
 "GD+py-g-user-id-sessao": ("caminho", {"app/a.py": PYD_GV % ('\n\ndef carregar(session, db):\n    g.user = db.load(session["uid"])\n', "g.user.id")}, False),
 "GD+ts-req-user-tenant": ("caminho", {"src/a.ts": TSD_GV % ("", "req.user!.tenantId")}, False),
 "GD-py-username": ("caminho", {"app/a.py": PYD_GV % ("", "current_user.username")}, True),
 "GD-py-email": ("caminho", {"app/a.py": PYD_GV % ("", "current_user.email")}, True),
 "GD-ts-body-user-id": ("caminho", {"src/a.ts": TSD_GV % ("", "req.body.user.id")}, True),
 "GD-ts-req-user-da-requisicao": ("caminho", {"src/a.ts": TSD_GV % ('app.use((req: any, _res, next) => { req.user = req.body.user; next(); });\n', "req.user.id")}, True),
 "GD-py-g-user-da-requisicao": ("caminho", {"app/a.py": PYD_GV % ('\n\ndef carregar():\n    g.user = request.get_json()\n', "g.user.id")}, True),
 "GD-py-current-user-religado": ("caminho", {"app/a.py": PYD_GV % ('\n\ndef x():\n    global current_user\n    current_user = request.args\n', "current_user.id")}, True),
 # G-E: broader operator config (P4 lenses only)
 "GE+rs-campo-from-env": ("ssrf_xxe_redirect", {"src/p.rs": RSE_GV % (ENVR_GV, "", "/v2/shipments/")}, False),
 "GE+go-campo-getenv": ("ssrf_xxe_redirect", {"s/c.go": GOE_GV % ('os.Getenv("API_BASE")', "")}, False),
 "GE+java-value": ("ssrf_xxe_redirect", {"src/C.java": JE_GV % ('    @Value("${partner.base-url}")\n', "")}, False),
 "GE+py-current-app-config": ("ssrf_xxe_redirect", {"app/a.py": PYE_GV % 'current_app.config["API_BASE"]'}, False),
 "GE+py-django-settings": ("ssrf_xxe_redirect", {"app/a.py": PYE_GV % "settings.API_BASE"}, False),
 "GE+py-caminho-config-inline": ("caminho", {"app/a.py": 'import os\nfrom flask import current_app, send_file\n\n\ndef f():\n    return send_file(os.path.join(current_app.config["ROOT"], "a.txt"))\n'}, False),
 "GE-rs-sem-barra": ("ssrf_xxe_redirect", {"src/p.rs": RSE_GV % (ENVR_GV, "", "")}, True),
 "GE-rs-outro-init-dado": ("ssrf_xxe_redirect", {"src/p.rs": RSE_GV % (ENVR_GV, '\npub fn de(u: String) -> Cfg {\n    Cfg { base_url: u }\n}\n', "/v2/")}, True),
 "GE-rs-init-abreviado": ("ssrf_xxe_redirect", {"src/p.rs": RSE_GV % (ENVR_GV, '\npub fn de(base_url: String) -> Cfg {\n    Cfg { base_url }\n}\n', "/v2/")}, True),
 "GE-rs-atribuido-depois": ("ssrf_xxe_redirect", {"src/p.rs": RSE_GV % (ENVR_GV, '\npub fn trocar(c: &mut Cfg, u: String) {\n    c.base_url = u;\n}\n', "/v2/")}, True),
 "GE-go-atribuido-da-requisicao": ("ssrf_xxe_redirect", {"s/c.go": GOE_GV % ('os.Getenv("API_BASE")', '\nfunc (c *Client) Set(r *http.Request) {\n\tc.BaseURL = r.FormValue("b")\n}\n')}, True),
 "GE-java-sem-value": ("ssrf_xxe_redirect", {"src/C.java": JE_GV % ("", "")}, True),
 "GE-java-value-e-setter": ("ssrf_xxe_redirect", {"src/C.java": JE_GV % ('    @Value("${partner.base-url}")\n', '    void set(String u) { this.baseUrl = u; }\n')}, True),
 "GE-py-config-sem-barra": ("ssrf_xxe_redirect", {"app/a.py": PYE_GV.replace('%s + "/u/" + request.args["id"]', 'current_app.config["API_BASE"] + request.args["p"]')}, True),
 "GE-py-config-urljoin": ("ssrf_xxe_redirect", {"app/a.py": PYE_GV.replace("import requests\n", "import requests\nfrom urllib.parse import urljoin\n").replace('%s + "/u/" + request.args["id"]', 'urljoin(settings.API_BASE, request.args["u"])')}, True),
 "GE-py-config-sql": ("injecao", {"app/a.py": 'from flask import current_app, request\n\n\ndef f(cur):\n    cur.execute("SELECT * FROM t ORDER BY " + current_app.config["SORT"] + " " + request.args["d"])\n'}, True),
})

# Cycle 8 dev residuals: host allowlist guard, integer-typed values, ORM entity ids, cross-file baseUrl
PYH_GR = ('import urllib.request\nfrom urllib.parse import urlparse\nfrom flask import request\n\nALLOWED = frozenset({"docs.example.test", "blog.example.test"})\n\n\n'
       'def _ok(url):\n    parsed = urlparse(url)\n    return (\n        parsed.scheme == "https"\n        %s parsed.hostname in ALLOWED\n    )\n\n\n'
       'def f():\n    url = request.args["u"]\n    if not _ok(url):\n        raise ValueError("x")\n    return urllib.request.urlopen(url).read()\n')
PYI_GR = ('import urllib.request\nfrom urllib.parse import urlparse\nfrom flask import request\n\nALLOWED = ("docs.example.test", "blog.example.test")\n\n\n'
       'def f():\n    url = request.args["u"]\n    %s\n        raise ValueError("x")\n    return urllib.request.urlopen(url).read()\n')
GOH_GR = ('package web\n\nimport (\n\t"net/http"\n\t"net/url"\n)\n\nvar allowed = map[string]bool{"a.example.test": true}\n%s\n'
       'func P(w http.ResponseWriter, r *http.Request) {\n\tu, err := url.Parse(r.FormValue("t"))\n\tif %s {\n\t\thttp.Error(w, "x", 400)\n\t\treturn\n\t}\n'
       '\tresp, _ := http.Get(u.String())\n\t_ = resp\n}\n')
TSH_GR = ('const HOSTS = new Set(["a.example.test", "b.example.test"]);\n\nexport async function h(req: any) {\n  const u = req.query.u as string;\n'
       '  if (!HOSTS.has(new URL(u).hostname)) throw new Error("x");\n  return fetch(u);\n}\n')
JI_GR = ('import java.nio.file.*;\nimport javax.servlet.http.*;\n\nclass S {\n    private final Path dir = Paths.get("/srv/a");\n'
      '    void f(HttpServletRequest req, %s id) throws Exception {\n        Files.readAllBytes(dir.resolve(id + ".img"));\n    }\n}\n')
PYO_GR = ('import os\nfrom flask import request, send_file\nfrom .models import Report\n\nROOT = os.environ.get("R", "/srv/r")\n\n\n'
       'def f(report_id):\n    report = %s\n    target = os.path.join(ROOT, f"{report.id}.pdf")\n    return send_file(target)\n')
JCFG_GR = ('import org.springframework.web.client.RestClient;\n\nclass Cfg {\n    RestClient c() {\n        return RestClient.builder().baseUrl("https://api.example.test").build();\n    }\n}\n')
JUSO_GR = ('import org.springframework.web.client.RestClient;\nimport org.springframework.web.bind.annotation.*;\n\nclass Q {\n    private final RestClient carrier;\n'
        '    Q(RestClient c) { this.carrier = c; }\n    String q(@RequestParam String p) {\n'
        '        return carrier.get().uri(b -> b.%s.build()).retrieve().body(String.class);\n    }\n}\n')
SONDAS_C8.update({
 # host allowlist guard (ssrf)
 "H+py-ajudante-conjuncao": ("ssrf_xxe_redirect", {"a/p.py": PYH_GR % "and"}, False),
 "H+py-inline-not-in": ("ssrf_xxe_redirect", {"a/p.py": PYI_GR % "if urlparse(url).hostname not in ALLOWED:"}, False),
 "H+go-disjuncao-negada": ("ssrf_xxe_redirect", {"w/p.go": GOH_GR.replace('"net/url"', '"net/url"\n\t"slices"') % ("", 'err != nil || u.Scheme != "https" || !slices.Contains([]string{"a.example.test"}, u.Hostname())')}, False),
 "H-go-mapa-var": ("ssrf_xxe_redirect", {"w/p.go": GOH_GR % ("", 'err != nil || !allowed[u.Hostname()]')}, True),  # K5: Go has no immutable map
 "H-py-set-mutavel": ("ssrf_xxe_redirect", {"a/p.py": (PYH_GR % "and").replace('frozenset({"docs.example.test", "blog.example.test"})', '{"docs.example.test", "blog.example.test"}')}, True),
 "H+ts-set-has": ("ssrf_xxe_redirect", {"src/a.ts": TSH_GR}, False),
 "H-py-ajudante-ou": ("ssrf_xxe_redirect", {"a/p.py": PYH_GR % "or"}, True),
 "H-py-so-esquema": ("ssrf_xxe_redirect", {"a/p.py": PYI_GR % 'if urlparse(url).scheme not in ("http", "https"):'}, True),
 "H-py-endswith": ("ssrf_xxe_redirect", {"a/p.py": PYI_GR % 'if not urlparse(url).hostname.endswith("example.test"):'}, True),
 "H-py-lista-mutavel": ("ssrf_xxe_redirect", {"a/p.py": (PYI_GR % "if urlparse(url).hostname not in ALLOWED:") + '\n\ndef add():\n    ALLOWED.add(request.args["h"])\n'}, True),
 "H-go-sem-negacao": ("ssrf_xxe_redirect", {"w/p.go": GOH_GR % ("", 'err != nil || allowed[u.Hostname()]')}, True),
 "H-go-mapa-mutado": ("ssrf_xxe_redirect", {"w/p.go": GOH_GR % ('\nfunc Add(h string) { allowed[h] = true }\n', 'err != nil || !allowed[u.Hostname()]')}, True),
 "H-ts-outra-url": ("ssrf_xxe_redirect", {"src/a.ts": TSH_GR.replace("return fetch(u);", "return fetch(req.query.v as string);")}, True),
 # statically integer-typed values (caminho/ssrf)
 "I+java-long": ("caminho", {"src/S.java": JI_GR % "long"}, False),
 "I+java-integer": ("caminho", {"src/S.java": JI_GR % "Integer"}, False),
 "I-java-string": ("caminho", {"src/S.java": JI_GR % "String"}, True),
 "I-java-segunda-declaracao-string": ("caminho", {"src/S.java": (JI_GR % "long").replace("    }\n}\n", "    }\n    void g(String id) throws Exception {\n        Files.readAllBytes(dir.resolve(id + \".img\"));\n    }\n}\n")}, True),
 # ORM entity id + join propagation (caminho)
 "O+py-query-first": ("caminho", {"a/v.py": PYO_GR % "Report.query.filter_by(id=report_id).first()"}, False),
 "O+py-get-or-404": ("caminho", {"a/v.py": PYO_GR % "get_object_or_404(Report, pk=report_id)"}, False),
 "O-py-objeto-da-requisicao": ("caminho", {"a/v.py": PYO_GR % "request.get_json()"}, True),
 "O-py-nome-da-entidade": ("caminho", {"a/v.py": (PYO_GR % "Report.query.filter_by(id=report_id).first()").replace("{report.id}", "{report.name}")}, True),
 "O-py-join-com-dado": ("caminho", {"a/v.py": (PYO_GR % "Report.query.filter_by(id=report_id).first()").replace('f"{report.id}.pdf"', 'f"{report.id}.pdf", request.args["x"]')}, True),
 # P6b URI builder with the base URL configured in another analysed file
 "U+java-baseurl-outro-arquivo": ("ssrf_xxe_redirect", {"src/Q.java": JUSO_GR % 'path("/q").queryParam("p", p)', "src/Cfg.java": JCFG_GR}, False),
 "U-java-host-outro-arquivo": ("ssrf_xxe_redirect", {"src/Q.java": JUSO_GR % 'host(p).path("/q")', "src/Cfg.java": JCFG_GR}, True),
 "U-java-sem-baseurl": ("ssrf_xxe_redirect", {"src/Q.java": JUSO_GR % 'path("/q").queryParam("p", p)'}, True),
})

# Cycle 8 whole-argument / trusted-helper return: a sink argument built only from trusted parts (literals,
# constants, operator config, principal ids, finite-map values, path helpers, trusted locals, and analysed helpers
# whose returns are trusted given THIS call's trusted arguments). Injection: literal/constant/map parts only.
PYT_WA = ('import os\nfrom flask import current_app, request\nfrom flask_login import current_user\n\nBASE = "/srv/data"\n\n\n%s\n\n\n'
       'def view():\n%s')
TST_WA = ('import { promises as fs } from "node:fs";\nimport path from "node:path";\nconst ROOT = process.env.ROOT ?? "/srv/r";\n\n%s\n\n'
       'export async function h(req: any) {\n%s}\n')
GOT_WA = ('package s\n\nimport (\n\t"net/http"\n\t"os"\n\t"path/filepath"\n)\n\nconst base = "/srv/data"\n\n%s\n\n'
       'func H(w http.ResponseWriter, r *http.Request) {\n%s}\n')
SONDAS_C8.update({
 "T+py-ajudante-sem-args": ("caminho", {"a/v.py": PYT_WA % ('def pasta():\n    return os.path.join(current_app.config["ROOT"], str(current_user.id))',
                                                       '    d = pasta()\n    return os.listdir(d)\n')}, False),
 "T+py-ajudante-arg-literal": ("caminho", {"a/v.py": PYT_WA % ('def pasta(p):\n    return BASE + "/" + p', '    return os.listdir(pasta("logs"))\n')}, False),
 "T+py-local-encadeado": ("caminho", {"a/v.py": PYT_WA % ('X = 1', '    a = os.path.join(BASE, "x")\n    b = os.path.join(a, str(current_user.id))\n    return os.listdir(b)\n')}, False),
 "T+ts-ajudante-env": ("caminho", {"src/a.ts": TST_WA % ('function dir(): string {\n  return path.join(ROOT, "cache");\n}',
                                                    '  return fs.readdir(dir());\n')}, False),
 "T+go-ajudante-const": ("caminho", {"s/s.go": GOT_WA % ('func dir() string {\n\treturn filepath.Join(base, "cache")\n}',
                                                     '\tentries, _ := os.ReadDir(dir())\n\t_ = entries\n')}, False),
 "T-py-ajudante-retorna-requisicao": ("caminho", {"a/v.py": PYT_WA % ('def d():\n    return os.path.join(BASE, request.args["x"])', '    return os.listdir(d())\n')}, True),
 "T-py-ajudante-arg-requisicao": ("caminho", {"a/v.py": PYT_WA % ('def h(p):\n    return os.path.join(BASE, p)', '    return os.listdir(h(request.args["x"]))\n')}, True),
 "T-py-local-reatribuido": ("caminho", {"a/v.py": PYT_WA % ('X = 1', '    d = os.path.join(BASE, "x")\n    if request.args.get("o"):\n        d = request.args["o"]\n    return os.listdir(d)\n')}, True),
 "T-py-username": ("caminho", {"a/v.py": PYT_WA % ('def pasta():\n    return os.path.join(BASE, current_user.username)', '    return os.listdir(pasta())\n')}, True),
 "T-py-ajudante-um-ramo-dado": ("caminho", {"a/v.py": PYT_WA % ('def pasta(x):\n    if x:\n        return os.path.join(BASE, request.args["p"])\n    return BASE',
                                                           '    return os.listdir(pasta(1))\n')}, True),
 "T-py-ajudante-aninhado-dado": ("caminho", {"a/v.py": PYT_WA % ('def dado():\n    return request.args["p"]\n\n\ndef pasta():\n    return os.path.join(BASE, dado())',
                                                            '    return os.listdir(pasta())\n')}, True),
 "T-ts-ajudante-dado": ("caminho", {"src/a.ts": TST_WA % ('function dir(req: any): string {\n  return path.join(ROOT, req.query.d);\n}',
                                                     '  return fs.readdir(dir(req));\n')}, True),
 "T-py-injecao-config": ("injecao", {"a/v.py": 'from flask import current_app\n\n\ndef q(conn):\n    cur = conn.cursor()\n'
                                     '    cur.execute("SELECT * FROM t ORDER BY " + current_app.config["SORT"])\n'}, True),
})


@pytest.mark.parametrize("nome", sorted(SONDAS_C8))
def test_ciclo8_sondas(nome):
    lente, arquivos, mantida = SONDAS_C8[nome]
    assert (lente in [l.id for l in lenses.selecionar(arquivos).lentes]) == mantida, nome


def _java_identificadores(f: int, n: int = 2000) -> str:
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


def test_ciclo8_b1_identificadores_decididos_pelo_contador(monkeypatch):
    """B-1: 200 identifier-heavy files x 2000 lines. With the wall clock frozen only the deterministic counter can
    end the scan; two runs give the same selection, and it is a real one (no sink: no lens, not exhausted)."""
    arquivos = {"src/app/Ident%d.java" % f: _java_identificadores(f) for f in range(200)}
    monkeypatch.setattr(lenses.time, "monotonic", lambda: 0.0)
    resultados = []
    for _ in range(2):
        s = lenses.selecionar(arquivos)
        resultados.append(([l.id for l in s.lentes], s.esgotado,
                           {k: sorted(map(repr, v)) for k, v in s.sinais_por_lente.items()}))
    assert resultados[0] == resultados[1]
    assert resultados[0][:2] == ([], False)


def test_ciclo8_b1_trie_equivale_a_alternancia():
    """B-1: the prefix-factored presence regex finds a literal exactly when the flat alternation does."""
    palavras = ["exec", "executequery", "execute", "readobject", "getruntime", "processbuilder", "a.b(", "x|y"]
    trie = re.compile(lenses._trie(palavras))
    plano = re.compile("|".join(map(re.escape, palavras)))
    for texto in ["", "exe", "execu", "readobjec", "int readobject", "a.b", "a.b(", "x|", "x|y", "zz getruntime"]:
        assert (trie.search(texto) is None) == (plano.search(texto) is None), texto
