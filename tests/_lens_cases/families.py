"""Positive, ambiguous and negative controls grouped by family and language."""


# Similar negative cases with controls in place.
NEGATIVES_WITH_CONTROL = {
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


# Partial or ambiguous controls keep the lens selected.

AMBIGUOUS = {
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


# Recall cases that previously fell back to the index or selected the wrong family.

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
