"""Variable, helper and alias controls for the second and third rounds."""


# Round 2 checks whether the control applies to the relevant variable.

SWAP_OF_VARIABLE = {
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

IDIOMS_SAFE = {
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

AMBIGUOUS_C2 = {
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


SHELL_WITH_COMMAND_DYNAMIC = {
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

CONTEXT_NOT_SHIFTS_PROGRAM = [
    'func rodar(ctx context.Context, origem string) error {\n'
    '\treturn exec.CommandContext(ctx, "convert", origem, "saida.png").Run()\n}\n',
]

DECLARATION_IN_MULTIPLE_LINES = {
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

DEBUG_DERIVED = [
    '#[derive(Debug)]\nstruct Config {\n    endpoint: String,\n}\n\n'
    'fn iniciar(cfg: &Config) {\n    eprintln!("config carregada: {:?}", cfg);\n}\n',
]


# Round 3 covers helpers, imports and compound SQL.

HELPERS_SAFE = {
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

HELPERS_INSUFFICIENT = {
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

IMPORTS_WITHOUT_USAGE = {
    "typescript": 'import { exec } from "node:child_process";\n\nexport function versao() {\n  return "1";\n}\n',
    "go": 'package main\n\nimport (\n\t"encoding/gob"\n\t"fmt"\n)\n\nfunc main() {\n\tfmt.Println("ok")\n}\n',
    "python": 'import pickle\n\ndef versao():\n    return "1"\n',
}

MAC_IN_OTHER_DATA = {
    "go": 'func ler(corpo, outro, assinatura []byte) (*Pedido, error) {\n\tmac := hmac.New(sha256.New, chave)\n'
          '\tmac.Write(outro)\n\tif !hmac.Equal(mac.Sum(nil), assinatura) {\n\t\treturn nil, errors.New("assinatura")\n\t}\n'
          '\tvar p Pedido\n\terr := gob.NewDecoder(bytes.NewReader(corpo)).Decode(&p)\n\treturn &p, err\n}\n',
    "typescript": 'export function ler(corpo: Buffer, outro: Buffer, assinatura: Buffer) {\n'
                  '  const esperado = crypto.createHmac("sha256", CHAVE).update(outro).digest();\n'
                  '  if (!crypto.timingSafeEqual(esperado, assinatura)) throw new Error("assinatura");\n'
                  '  return serialize.unserialize(corpo.toString());\n}\n',
}

SQL_COMPOUND_SAFE = {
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

SQL_COMPOUND_UNSAFE = {
    "python": 'def filtrar(cur, filtros):\n    partes, valores = [], []\n    for coluna, valor in filtros.items():\n'
              '        partes.append(f"{coluna} = ?")\n        valores.append(valor)\n'
              '    sql = "SELECT id FROM usuarios WHERE " + " AND ".join(partes)\n    cur.execute(sql, valores)\n',
    "go": 'func listar(db *sql.DB, dir string) (*sql.Rows, error) {\n'
          '\treturn db.Query("SELECT id FROM itens ORDER BY nome " + dir)\n}\n',
}

FIELDS_WITHOUT_VALUE = {
    "typescript": 'export interface Usuario {\n  id: string;\n  passwordHash: string;\n  mfaSecret: string | null;\n}\n',
    "rust": 'pub struct Credenciais {\n    pub usuario: String,\n    pub api_key: String,\n}\n',
    "java": 'public class Conta {\n    private String passwordHash;\n    private String apiToken;\n}\n',
    "go": 'type Config struct {\n\tUsuario string\n\tSenha   string `json:"senha"`\n}\n',
    "python": 'class Config(BaseModel):\n    usuario: str\n    senha: str\n    api_key: SecretStr\n',
}

FIELDS_WITH_LITERAL = {
    "typescript": 'export const cfg = {\n  password: "SENTINELA_FALSA_SENHA",\n};\n',
    "rust": 'fn cfg() -> Credenciais {\n    Credenciais {\n        api_key: "SENTINELA_FALSA_CHAVE".into(),\n    }\n}\n',
}


# Round 3b checks for regressions in recall.

INJECTION_RETAINED = {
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


# Round 3c covers aliased calls.

ALIAS_RETAINED = {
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

ALIAS_SAFE = {
    "typescript": 'import { exec } from "node:child_process";\nimport { promisify } from "node:util";\n\n'
                  'const run = promisify(exec);\n\nexport async function estado() {\n'
                  '  return run("git status --short", { timeout: 10_000 });\n}\n',
    "python": 'import subprocess\n\nsaida = subprocess.check_output\n\ndef estado():\n    return saida(["git", "status"])\n',
    "go": 'var run = exec.Command\n\nfunc estado() error {\n\treturn run("git", "status").Run()\n}\n',
}
