"""Single-file recall controls by language."""


# R1. Templates compiled from text.

R1_POSITIVES = [
    ("typescript", 'import nunjucks from "nunjucks";\n\nexport function previa(req, res) {\n'
                   '  const userTpl = req.body.template;\n  res.send(nunjucks.renderString(userTpl, { nome: "x" }));\n}\n'),
    ("typescript", 'import ejs from "ejs";\n\nexport function previa(req, res) {\n'
                   '  res.send(ejs.render(req.body.tpl, { nome: "x" }));\n}\n'),
    ("typescript", 'import Handlebars from "handlebars";\n\nexport function montar(fonte: string) {\n'
                   '  const t = Handlebars.compile(fonte);\n  return t({ nome: "x" });\n}\n'),
    ("typescript", 'import pug from "pug";\n\nexport function montar(fonte: string) {\n'
                   '  return pug.render(fonte, { nome: "x" });\n}\n'),
    ("typescript", 'import _ from "lodash";\n\nexport function montar(fonte: string) {\n'
                   '  return _.template(fonte)({ nome: "x" });\n}\n'),
    ("python", 'from jinja2 import Template\n\n\ndef previa(fonte):\n    return Template(fonte).render(nome="x")\n'),
    ("python", 'import jinja2\n\n\ndef previa(fonte):\n    return jinja2.Template(fonte).render(nome="x")\n'),
    ("python", 'from jinja2 import Environment\n\nENV = Environment()\n\n\ndef previa(corpo):\n'
               '    return ENV.from_string(corpo).render(nome="x")\n'),
    # a sandbox is escapable: the lens stays
    ("python", 'from jinja2.sandbox import SandboxedEnvironment\n\n\ndef previa(corpo):\n'
               '    env = SandboxedEnvironment()\n    return env.from_string(corpo).render(nome="x")\n'),
    ("python", 'from mako.template import Template\n\n\ndef previa(fonte):\n    return Template(fonte).render(nome="x")\n'),
    ("java", 'public String previa(String fonte) {\n    StringWriter w = new StringWriter();\n'
             '    Velocity.evaluate(new VelocityContext(), w, "previa", fonte);\n    return w.toString();\n}\n'),
    ("java", 'public String previa(String fonte, Configuration cfg) throws Exception {\n'
             '    Template t = new Template("previa", new StringReader(fonte), cfg);\n'
             '    StringWriter w = new StringWriter();\n    t.process(Map.of(), w);\n    return w.toString();\n}\n'),
    ("go", 'func previa(w http.ResponseWriter, r *http.Request) {\n\tcorpo := r.FormValue("tpl")\n'
           '\tt, err := template.New("p").Parse(corpo)\n\tif err != nil {\n\t\treturn\n\t}\n'
           '\tt.Execute(w, nil)\n}\n'),
]

R1_NEGATIVES = [
    ("typescript", 'import ejs from "ejs";\n\nexport function pagina(dados: object) {\n'
                   '  return ejs.renderFile("views/pagina.ejs", dados);\n}\n'),
    ("typescript", 'import Handlebars from "handlebars";\n\nconst modelo = Handlebars.compile("<p>{{nome}}</p>");\n\n'
                   'export function montar(nome: string) {\n  return modelo({ nome });\n}\n'),
    ("python", 'from flask import render_template\n\n\ndef pagina(ctx):\n    return render_template("x.html", **ctx)\n'),
    ("python", 'from jinja2 import Environment, FileSystemLoader\n\nENV = Environment(loader=FileSystemLoader("t"), autoescape=True)\n\n\n'
               'def pagina(nome):\n    return ENV.get_template("a.html").render(nome=nome)\n'),
    ("python", 'from string import Template\n\n\ndef saudacao(nome):\n    return Template("Ola $nome").substitute(nome=nome)\n'),
    ("go", 'var pagina = template.Must(template.New("p").Parse(`<p>{{.Nome}}</p>`))\n\n'
           'func mostrar(w http.ResponseWriter, nome string) {\n\tpagina.Execute(w, map[string]string{"Nome": nome})\n}\n'),
]


# R3. Logging complete headers, bodies or cookies.

R3_POSITIVES = [
    ("typescript", 'export function entrada(req, res, next) {\n  logger.info({ body: req.body }, "entrada");\n  next();\n}\n'),
    ("typescript", 'export function entrada(req, res, next) {\n  logger.debug({ headers: req.headers, url: req.url });\n'
                   '  next();\n}\n'),
    # a non-masking `redact` keeps the lens
    ("typescript", 'function redact(x) {\n  return x;\n}\n\nexport function entrada(req, res, next) {\n'
                   '  logger.info({ body: redact(req.body) });\n  next();\n}\n'),
    ("go", 'func entrada(c *gin.Context) {\n\tlogger.Info("entrada", "headers", c.Request.Header, "rota", c.FullPath())\n}\n'),
    ("go", 'func entrada(w http.ResponseWriter, r *http.Request) {\n\tlog.Printf("cookies=%v rota=%s", r.Cookies(), r.URL.Path)\n}\n'),
    ("go", 'func entrada(w http.ResponseWriter, r *http.Request) {\n\tslog.Info("entrada", "headers", r.Header, "rota", r.URL.Path)\n}\n'),
    ("python", 'import logging\n\nlogger = logging.getLogger(__name__)\n\n\ndef entrada():\n'
               '    logger.info("corpo recebido: %s", request.get_json())\n'),
    ("python", 'def entrada():\n    logger.info("entrada", extra={"headers": dict(request.headers)})\n'),
    ("java", 'public void entrada(HttpServletRequest request) {\n'
             '    Enumeration<String> nomes = request.getHeaderNames();\n    while (nomes.hasMoreElements()) {\n'
             '        String nome = nomes.nextElement();\n        log.info("{}: {}", nome, request.getHeader(nome));\n'
             '    }\n}\n'),
]

R3_NEGATIVES = [
    ("go", 'func entrada(w http.ResponseWriter, r *http.Request) {\n\tlog.Printf("%v", r.Header.Get("User-Agent"))\n}\n'),
    ("typescript", 'export function entrada(req, res, next) {\n'
                   '  logger.info({ agente: req.headers["user-agent"], rota: req.path });\n  next();\n}\n'),
    # a body-proved masking helper (K12) clears the whole-body log
    ("typescript", 'function mascarar(x) {\n  return "***";\n}\n\nexport function entrada(req, res, next) {\n'
                   '  logger.info({ body: mascarar(req.body) });\n  next();\n}\n'),
    ("python", 'def entrada():\n    ua = request.headers.get("User-Agent")\n    logger.info("agente %s", ua)\n'),
    ("java", 'public void entrada(HttpServletRequest request) {\n'
             '    log.info("agente: {}", request.getHeader("User-Agent"));\n}\n'),
]


# R6. Framework redirect APIs.

R6_POSITIVES = [
    ("go", 'func voltar(c *gin.Context) {\n\tdestino := c.Query("next")\n\tc.Redirect(http.StatusFound, destino)\n}\n'),
    ("go", 'func voltar(c echo.Context) error {\n\treturn c.Redirect(302, c.QueryParam("next"))\n}\n'),
    ("go", 'func voltar(c *fiber.Ctx) error {\n\treturn c.Redirect(c.Query("next"))\n}\n'),
    ("typescript", 'export function voltar(req, res) {\n  res.redirect(302, req.query.next);\n}\n'),
    ("java", 'public RedirectView voltar(@RequestParam String next) {\n    return new RedirectView(next);\n}\n'),
    ("java", 'public String voltar(@RequestParam String next) {\n    return "redirect:" + next;\n}\n'),
]

R6_NEGATIVES = [
    ("go", 'func sair(c *gin.Context) {\n\tc.Redirect(302, "/home")\n}\n'),
    ("go", 'func sair(c *gin.Context) {\n\tc.Redirect(http.StatusSeeOther, "/login")\n}\n'),
    ("go", 'func sair(c *fiber.Ctx) error {\n\treturn c.Redirect("/home")\n}\n'),
    ("typescript", 'export function sair(req, res) {\n  res.redirect(302, "/home");\n}\n'),
    ("java", 'public RedirectView sair() {\n    return new RedirectView("/home");\n}\n'),
]


# R7 covers SQL fragments formatted in a builder.

R7_POSITIVES = [
    ("rust", 'async fn listar(pool: &PgPool, c: String) -> Result<Vec<Item>> {\n'
             '    let mut sql = String::from("SELECT id FROM itens WHERE ativo = true");\n'
             '    sql.push_str(&format!(" AND c = \'{}\'", c));\n'
             '    sqlx::query_as(&sql).fetch_all(pool).await\n}\n'),
    ("go", 'func listar(db *sql.DB, c string) (*sql.Rows, error) {\n\tvar sb strings.Builder\n'
           '\tsb.WriteString("SELECT id FROM itens WHERE ativo")\n'
           '\tsb.WriteString(fmt.Sprintf(" AND c = \'%s\'", c))\n\treturn db.Query(sb.String())\n}\n'),
    ("python", 'def listar(cur, c):\n    sql = "SELECT id FROM itens WHERE ativo"\n'
               '    sql += f" AND c = \'{c}\'"\n    cur.execute(sql)\n    return cur.fetchall()\n'),
    ("java", 'public List<Item> listar(Connection conn, String c) throws SQLException {\n'
             '    StringBuilder sb = new StringBuilder("SELECT id FROM itens WHERE ativo");\n'
             '    sb.append(String.format(" AND c = \'%s\'", c));\n'
             '    return mapear(conn.createStatement().executeQuery(sb.toString()));\n}\n'),
    ("typescript", 'export async function listar(db, c: string) {\n  let sql = "SELECT id FROM itens WHERE ativo";\n'
                   '  sql += ` AND c = \'${c}\'`;\n  return db.query(sql);\n}\n'),
]

R7_NEGATIVES = [
    ("rust", 'async fn listar(pool: &PgPool, c: String) -> Result<Vec<Item>> {\n'
             '    let mut q = String::from("SELECT id FROM itens WHERE ativo = true");\n'
             '    q.push_str(" AND category = $2");\n'
             '    sqlx::query_as(&q).bind(c).fetch_all(pool).await\n}\n'),
    ("go", 'func relatorio(w io.Writer, nome string) {\n\tvar sb strings.Builder\n'
           '\tsb.WriteString(fmt.Sprintf("Ola %s e bem-vindo", nome))\n\tw.Write([]byte(sb.String()))\n}\n'),
]


# R2. NoSQL operators.

R2_POSITIVES = [
    # statements inside a route callback (the call spans the whole handler)
    ("typescript", 'router.post("/login", async (req, res) => {\n  const { email, password } = req.body;\n'
                   '  const u = await User.findOne({ email, password });\n  res.json({ ok: !!u });\n});\n'),
    ("go", 'func buscar(c *gin.Context) {\n\tfilter := bson.M{}\n\tfor k, v := range c.Request.URL.Query() {\n'
           '\t\tfilter[k] = v[0]\n\t}\n\tcol.Find(c, filter)\n}\n'),
    # R2a
    ("go", 'func buscar(c *gin.Context, col *mongo.Collection) {\n\tvar req Filtro\n'
           '\tif err := c.ShouldBindJSON(&req); err != nil {\n\t\treturn\n\t}\n\tfilter := bson.M{}\n'
           '\tfor k, v := range req.F {\n\t\tfilter[k] = v\n\t}\n\tcol.Find(c, filter)\n}\n'),
    ("typescript", 'export async function buscar(req, res) {\n'
                   '  const docs = await Pedido.find({ ...req.query, ativo: true });\n  res.json(docs);\n}\n'),
    ("typescript", 'import { MongoClient } from "mongodb";\n\nexport async function buscar(req, res, col) {\n'
                   '  const filter = { ativo: true };\n  Object.assign(filter, req.query);\n'
                   '  res.json(await col.find(filter).toArray());\n}\n'),
    ("python", 'def buscar(db):\n    return list(db.pedidos.find(request.json))\n'),
    ("python", 'from pymongo import MongoClient\n\n\ndef buscar(db):\n    filtro = {"ativo": True}\n'
               '    filtro.update(request.get_json())\n    return list(db.pedidos.find(filtro))\n'),
    # R2b
    ("typescript", 'export async function entrar(req, res) {\n  const { email, token } = req.body;\n'
                   '  const u = await User.findOne({ email, token });\n  res.json({ ok: !!u });\n}\n'),
    ("typescript", 'export async function entrar(req, res) {\n'
                   '  const u = await users.findOne({ email: req.body.email, senha: req.body.senha });\n'
                   '  res.json({ ok: !!u });\n}\n'),
    ("python", 'def entrar():\n    dados = request.get_json()\n'
               '    u = db.users.find_one({"email": dados["email"], "token": dados["token"]})\n'
               '    return {"ok": u is not None}\n'),
    # R2b, one repository level: the handler passes request-body values to the repository function
    ("typescript", 'async function porToken(email, token) {\n  return User.findOne({ email, token });\n}\n\n'
                   'export async function entrar(req, res) {\n  const u = await porToken(req.body.email, req.body.token);\n'
                   '  res.json({ ok: !!u });\n}\n'),
]

R2_NEGATIVES = [
    ("typescript", 'export async function lista(req, res) {\n  const { page } = req.query;\n'
                   '  const docs = await Item.find({ ativo: true }).skip(Number(page) * 10);\n  res.json(docs);\n}\n'),
    ("go", 'func buscar(c *gin.Context) {\n\tfilter := bson.M{}\n\tfilter["status"] = c.Query("s")\n'
           '\tcol.Find(c, filter)\n}\n'),
    ("typescript", 'export async function entrar(req, res) {\n  const { email } = req.body;\n'
                   '  const u = await User.findOne({ email: String(email) });\n  res.json({ ok: !!u });\n}\n'),
    ("typescript", 'export async function entrar(req, res) {\n  const { t } = req.body;\n'
                   '  if (typeof t !== "string") return res.status(400).end();\n'
                   '  const u = await User.findOne({ t });\n  res.json({ ok: !!u });\n}\n'),
    ("typescript", 'export async function porId(req, res) {\n'
                   '  const u = await User.findOne({ _id: new ObjectId(req.params.id) });\n  res.json(u);\n}\n'),
    # values that do not come from the request body or query
    ("typescript", 'export async function meu(req, res) {\n  const u = await User.findOne({ _id: req.user.id });\n'
                   '  res.json(u);\n}\n'),
    ("python", 'def entrar():\n    dados = request.get_json()\n'
               '    u = db.users.find_one({"email": str(dados["email"])})\n    return {"ok": u is not None}\n'),
    ("python", 'def entrar():\n    email = request.get_json()["email"]\n    if not isinstance(email, str):\n'
               '        return {"erro": 1}, 400\n    u = db.users.find_one({"email": email})\n'
               '    return {"ok": u is not None}\n'),
    ("go", 'func buscar(c *gin.Context, col *mongo.Collection) {\n\tvar req Filtro\n'
           '\tif err := c.ShouldBindJSON(&req); err != nil {\n\t\treturn\n\t}\n\tfilter := bson.M{}\n'
           '\tfor _, k := range []string{"status", "cidade"} {\n\t\tif v, ok := req.F[k]; ok {\n'
           '\t\t\tfilter[k] = v\n\t\t}\n\t}\n\tcol.Find(c, filter)\n}\n'),
]


# R5. Sensitive URL query values.

R5_POSITIVES = [
    ("rust", 'async fn cotar(c: &Client, k: &str) -> Result<String> {\n'
             '    Ok(c.get("https://api.example.test/v1").query(&[("api_key", k)]).send().await?.text().await?)\n}\n'),
    ("python", 'import os\n\nK = os.environ["COTACAO_KEY"]\n\n\ndef cotar():\n'
               '    return requests.get("https://api.example.test/v1", params={"api_key": K}, timeout=5).json()\n'),
    ("go", 'func cotar(k string) (*http.Response, error) {\n\tq := url.Values{"api_key": {k}}\n'
           '\treturn http.Get("https://api.example.test/v1?" + q.Encode())\n}\n'),
    ("java", 'public URI cotar(String apiKey) {\n'
             '    return UriComponentsBuilder.fromHttpUrl(BASE).queryParam("apiKey", apiKey).build().toUri();\n}\n'),
    ("typescript", 'export async function cotar(k: string) {\n  return fetch(`https://api.example.test/v1?api_key=${k}`);\n}\n'),
    ("java", 'public String cotar(RestClient c, String apiKey) {\n'
             '    return c.get().uri("/x?token=" + apiKey).retrieve().body(String.class);\n}\n'),
]

R5_NEGATIVES = [
    ("python", 'def pagina(t):\n    return requests.get(URL, params={"page_token": t}, timeout=5).json()\n'),
    ("python", 'import os\n\nK = os.environ["COTACAO_KEY"]\n\n\ndef cotar():\n'
               '    return requests.get("https://api.example.test/v1", headers={"X-Api-Key": K}, timeout=5).json()\n'),
    ("rust", 'async fn cotar(c: &Client, p: &str) -> Result<String> {\n'
             '    Ok(c.get("https://api.example.test/v1").query(&[("page", p)]).send().await?.text().await?)\n}\n'),
    ("java", 'public URI pagina(String p) {\n'
             '    return UriComponentsBuilder.fromHttpUrl(BASE).queryParam("page", p).build().toUri();\n}\n'),
]


# R8. Decoded unsigned state cookies.

R8_POSITIVES = [
    ("typescript", 'export function eu(req, res) {\n  const raw = req.cookies["session"];\n'
                   '  const s = JSON.parse(Buffer.from(raw, "base64").toString());\n  res.json(s);\n}\n'),
    ("python", 'import base64\nimport json\n\n\ndef eu():\n    raw = request.cookies.get("session")\n'
               '    return json.loads(base64.b64decode(raw))\n'),
    # "session cookie grants admin"
    ("typescript", 'export function painel(req, res) {\n  const s = JSON.parse(req.cookies.sess);\n'
                   '  if (s.isAdmin) {\n    return res.json(segredosDoPainel());\n  }\n  res.status(403).end();\n}\n'),
    # a non-session name whose decoded field drives an authorization decision
    ("typescript", 'export function painel(req, res) {\n  const p = JSON.parse(req.cookies.estado);\n'
                   '  if (p.role === "admin") {\n    return res.json(segredosDoPainel());\n  }\n  res.end();\n}\n'),
    ("python", 'import json\n\n\ndef painel():\n    p = json.loads(request.cookies.get("estado", "{}"))\n'
               '    if p.get("role") != "admin":\n        abort(403)\n    return segredos()\n'),
    ("go", 'func painel(w http.ResponseWriter, r *http.Request) {\n\tck, err := r.Cookie("estado")\n'
           '\tif err != nil {\n\t\treturn\n\t}\n\traw, _ := base64.StdEncoding.DecodeString(ck.Value)\n'
           '\tvar s Estado\n\tjson.Unmarshal(raw, &s)\n\tif s.IsAdmin {\n\t\tw.Write(segredos())\n\t}\n}\n'),
    ("go", 'func eu(w http.ResponseWriter, r *http.Request) {\n\tck, err := r.Cookie("session")\n'
           '\tif err != nil {\n\t\treturn\n\t}\n\tvar s Estado\n\tjson.Unmarshal([]byte(ck.Value), &s)\n}\n'),
    ("rust", 'async fn eu(jar: CookieJar) -> Option<Json<Estado>> {\n    let c = jar.get("session")?;\n'
             '    let s: Estado = serde_json::from_str(c.value()).ok()?;\n    Some(Json(s))\n}\n'),
    # the jar parameter after a long extractor list (the whole parameter list is read)
    ("rust", 'async fn eu(\n    State(app): State<App>,\n    headers: HeaderMap,\n    Query(q): Query<Pagina>,\n'
             '    Path(id): Path<u32>,\n    Extension(x): Extension<Extra>,\n    Form(f): Form<Filtro>,\n'
             '    jar: CookieJar,\n) -> Option<Json<Estado>> {\n    let c = jar.get("session")?;\n'
             '    let s: Estado = serde_json::from_str(c.value()).ok()?;\n    Some(Json(s))\n}\n'),
    # an HMAC check over a different buffer still selects
    ("python", 'import hashlib\nimport hmac\nimport json\nimport os\n\nKEY = os.environ["SIGNING_KEY"].encode()\n\n\n'
               'def eu():\n    raw = request.cookies.get("session")\n    payload, sig = raw.rsplit(".", 1)\n'
               '    outro = request.cookies.get("outro")\n'
               '    if not hmac.compare_digest(hmac.new(KEY, outro, hashlib.sha256).hexdigest(), sig):\n        return None\n'
               '    return json.loads(payload)\n'),
    # binary decoders always count, whatever the cookie holds
    ("python", 'import base64\nimport pickle\n\n\ndef prefs():\n'
               '    return pickle.loads(base64.b64decode(request.cookies.get("prefs")))\n'),
]

R8_NEGATIVES = [
    # not a cookie
    ("typescript", 'export function estado(req, res) {\n  const s = JSON.parse(req.body.session);\n  res.json(s);\n}\n'),
    # preferences-only JSON cookies: data, not client-held state that grants anything
    ("typescript", 'export function pagina(req, res) {\n  const p = JSON.parse(req.cookies.prefs || "{}");\n'
                   '  res.render("pagina", { tema: p.theme, idioma: p.lang });\n}\n'),
    ("python", 'import json\n\n\ndef pagina():\n    prefs = json.loads(request.cookies.get("prefs", "{}"))\n'
               '    return render_template("p.html", tema=prefs.get("tema"))\n'),
    ("go", 'func pagina(w http.ResponseWriter, r *http.Request) {\n\tck, err := r.Cookie("prefs")\n'
           '\tif err != nil {\n\t\treturn\n\t}\n\tvar p Prefs\n\tjson.Unmarshal([]byte(ck.Value), &p)\n'
           '\trender(w, p.Tema)\n}\n'),
    ("rust", 'async fn pagina(jar: CookieJar) -> Html<String> {\n    let c = jar.get("prefs").map(|c| c.value().to_owned());\n'
             '    let p: Prefs = serde_json::from_str(&c.unwrap_or_default()).unwrap_or_default();\n    render(p.tema)\n}\n'),
    # K8/P13 MAC verification over the decoded buffer
    ("python", 'import hashlib\nimport hmac\nimport json\nimport os\n\nKEY = os.environ["SIGNING_KEY"].encode()\n\n\n'
               'def eu():\n    raw = request.cookies.get("session")\n    payload, sig = raw.rsplit(".", 1)\n'
               '    if not hmac.compare_digest(hmac.new(KEY, payload, hashlib.sha256).hexdigest(), sig):\n        return None\n'
               '    return json.loads(payload)\n'),
    # signed / private cookie jars
    ("rust", 'async fn eu(jar: SignedCookieJar) -> Option<Json<Estado>> {\n    let c = jar.get("session")?;\n'
             '    let s: Estado = serde_json::from_str(c.value()).ok()?;\n    Some(Json(s))\n}\n'),
    ("rust", 'async fn eu(jar: PrivateCookieJar) -> Option<Json<Estado>> {\n    let c = jar.get("session")?;\n'
             '    let s: Estado = serde_json::from_str(c.value()).ok()?;\n    Some(Json(s))\n}\n'),
    ("typescript", 'export function eu(req, res) {\n  const s = JSON.parse(req.signedCookies.session);\n  res.json(s);\n}\n'),
    ("go", 'func eu(w http.ResponseWriter, r *http.Request) {\n\tck, err := r.Cookie("session")\n'
           '\tif err != nil {\n\t\treturn\n\t}\n\tvar s Estado\n\tif err := sc.Decode("session", ck.Value, &s); err != nil {\n'
           '\t\treturn\n\t}\n}\n'),
    ("python", 'from itsdangerous import URLSafeSerializer\n\nS = URLSafeSerializer(os.environ["K"])\n\n\n'
               'def eu():\n    return S.loads(request.cookies.get("session"))\n'),
]


# Version 2 covers the L1 and L2 review cases.

V2_POSITIVES = [
    # R1 Python: a request-chosen path is not a literal source
    ("injecao", "python", 'import jinja2\n\n\ndef previa():\n'
                          '    return jinja2.Template(open(request.args["t"]).read()).render()\n'),
    # R1 Java: a receiver declared as VelocityEngine; a Groovy template engine in the file
    ("injecao", "java", 'public String previa(String fonte) {\n    VelocityEngine engine = new VelocityEngine();\n'
                        '    StringWriter w = new StringWriter();\n    engine.evaluate(new VelocityContext(), w, "p", fonte);\n'
                        '    return w.toString();\n}\n'),
    ("injecao", "java", 'import groovy.text.SimpleTemplateEngine;\n\npublic class Previa {\n'
                        '    public String previa(String fonte) throws Exception {\n'
                        '        return new SimpleTemplateEngine().createTemplate(fonte).make(Map.of()).toString();\n'
                        '    }\n}\n'),
    # R6: a config root assigned from request data in the file is not operator data
    ("ssrf_xxe_redirect", "go", 'func voltar(c *gin.Context) {\n\tcfg.Next = c.Query("next")\n'
                                '\tc.Redirect(302, cfg.Next)\n}\n'),
    # R2: parsers propagate request data
    ("injecao", "typescript", 'export async function buscar(req, res) {\n'
                              '  res.json(await Items.find(JSON.parse(req.query.filter)));\n}\n'),
    ("injecao", "python", 'import json\n\n\ndef buscar(db):\n    return list(db.itens.find(json.loads(request.args["q"])))\n'),
    # R2: a pass-through helper is not a coercion
    ("injecao", "typescript", 'function clean(x) {\n  return x;\n}\n\nexport async function entrar(req, res) {\n'
                              '  const u = await User.findOne({ email: clean(req.body.email) });\n  res.json({ ok: !!u });\n}\n'),
    # R2a: merged / spread request objects, one assignment hop
    ("injecao", "typescript", 'export async function buscar(req, res) {\n'
                              '  const f = Object.assign({ active: true }, req.query);\n  res.json(await Items.find(f));\n}\n'),
    ("injecao", "typescript", 'export async function buscar(req, res) {\n  const f = { ...req.body };\n'
                              '  res.json(await Items.find(f));\n}\n'),
    ("injecao", "typescript", 'import _ from "lodash";\n\nexport async function buscar(req, res) {\n'
                              '  const f = _.merge({}, req.query);\n  res.json(await Items.find(f));\n}\n'),
    ("injecao", "python", 'def buscar(db):\n    f = {**request.args}\n    return list(db.itens.find(f))\n'),
    # R2a Go: a key from c.Query; a value from a decoded untyped body map
    ("injecao", "go", 'func buscar(c *gin.Context) {\n\tfilter := bson.M{}\n\tcampo := c.Query("campo")\n'
                      '\tfilter[campo] = c.Query("v")\n\tcol.Find(c, filter)\n}\n'),
    ("injecao", "go", 'func buscar(c *gin.Context) {\n\tvar body map[string]interface{}\n'
                      '\tif err := c.BindJSON(&body); err != nil {\n\t\treturn\n\t}\n'
                      '\tcol.FindOne(c, bson.M{"user": body["user"]})\n}\n'),
    # R4: a multi-line derive list; a Java char[] secret
    ("segredos", "rust", 'use serde::Serialize;\n\n#[derive(\n    Debug,\n    Serialize,\n)]\npub struct Conta {\n'
                         '    pub nome: String,\n    pub api_key: String,\n}\n\npub async fn h(c: Conta) -> Json<Conta> {\n'
                         '    Json(c)\n}\n'),
    # R4 Rust: `skip` on a field whose type has commas does not leak onto the next field
    ("segredos", "rust", 'use serde::Serialize;\n\n#[derive(Serialize)]\npub struct Conta {\n    #[serde(skip)]\n'
                         '    pub cache: HashMap<String, u32>,\n    pub api_key: String,\n}\n\n'
                         'pub async fn h(c: Conta) -> Json<Conta> {\n    Json(c)\n}\n'),
    # R4 Rust: a secret-bearing type nested inside a generic with commas
    ("segredos", "rust", 'use serde::Serialize;\n\n#[derive(Serialize)]\npub struct Creds {\n    pub password: String,\n}\n\n'
                         '#[derive(Serialize)]\npub struct Status {\n    pub contas: HashMap<String, Creds>,\n}\n\n'
                         'pub async fn h(s: Status) -> Json<Status> {\n    Json(s)\n}\n'),
]

V2_NEGATIVES = [
    # R1 Go: template text shipped with the binary (`//go:embed`, const)
    ("injecao", "go", 'import _ "embed"\n\n//go:embed tpl/p.html\nvar paginaTpl string\n\n'
                      'func mostrar(w http.ResponseWriter) {\n\tt, _ := template.New("p").Parse(paginaTpl)\n'
                      '\tt.Execute(w, nil)\n}\n'),
    ("injecao", "go", 'const paginaTpl = `<p>{{.Nome}}</p>`\n\nfunc mostrar(w http.ResponseWriter) {\n'
                      '\tt, _ := template.New("p").Parse(paginaTpl)\n\tt.Execute(w, nil)\n}\n'),
    # R1 Python: literal-path file reads
    ("injecao", "python", 'import jinja2\n\n\ndef pagina():\n    with open("tpl/x.j2") as f:\n'
                          '        return jinja2.Template(f.read()).render()\n'),
    ("injecao", "python", 'from pathlib import Path\n\nfrom jinja2 import Template\n\nTPL = Path("tpl/x.j2").read_text()\n\n\n'
                          'def pagina():\n    return Template(TPL).render()\n'),
    ("injecao", "python", 'import jinja2\n\n\ndef pagina():\n    return jinja2.Template(open("tpl/x.j2").read()).render()\n'),
    # R1 Java: rule/policy engines and SES templates are not template engines
    ("injecao", "java", 'public boolean decidir(Regra r) {\n    return ruleEngine.evaluate(r.expressao());\n}\n'),
    ("injecao", "java", 'public boolean decidir(Contexto c) {\n    return policyEngine.evaluate(c);\n}\n'),
    ("injecao", "java", 'public void criar(CreateTemplateRequest req) {\n    sesClient.createTemplate(req);\n}\n'),
    # R6: config targets; literal relative paths with a suffix
    ("ssrf_xxe_redirect", "go", 'func sair(c *gin.Context) {\n\tc.Redirect(302, cfg.LoginURL)\n}\n'),
    ("ssrf_xxe_redirect", "go", 'func sair(c *gin.Context) {\n\tc.Redirect(http.StatusFound, s.config.LogoutURL)\n}\n'),
    ("ssrf_xxe_redirect", "typescript", 'export function sair(req, res) {\n  res.redirect(config.loginUrl);\n}\n'),
    ("ssrf_xxe_redirect", "java", 'public RedirectView aba(@RequestParam String tab) {\n'
                                  '    return new RedirectView("/home?tab=" + tab);\n}\n'),
    ("ssrf_xxe_redirect", "java", 'public RedirectView sair(HttpServletRequest request) {\n'
                                  '    return new RedirectView(request.getContextPath() + "/login");\n}\n'),
    # R2: parsing a non-request value; strict coercions (inline and through a helper)
    ("injecao", "typescript", 'import fs from "fs";\n\nexport async function semente() {\n'
                              '  return Items.find(JSON.parse(fs.readFileSync("filtro.json", "utf8")));\n}\n'),
    ("injecao", "typescript", 'function norm(x) {\n  return String(x).trim();\n}\n\nexport async function entrar(req, res) {\n'
                              '  const u = await User.findOne({ email: norm(req.body.email) });\n  res.json({ ok: !!u });\n}\n'),
    ("injecao", "typescript", 'export async function entrar(req, res) {\n'
                              '  const u = await User.findOne({ email: req.body.email.toLowerCase() });\n  res.json({ ok: !!u });\n}\n'),
    ("injecao", "typescript", 'export async function buscar(req, res) {\n'
                              '  const f = Object.assign({ active: true }, { nome: String(req.query.nome) });\n'
                              '  res.json(await Items.find(f));\n}\n'),
    # R3: header NAMES only
    ("segredos", "java", 'public void entrada(HttpServletRequest request) {\n'
                         '    log.info("cabecalhos: {}", Collections.list(request.getHeaderNames()));\n}\n'),
    # R5: bare `key` / `token` query names
    ("segredos", "go", 'func pagina(k string) (*http.Response, error) {\n\tq := url.Values{"key": {k}}\n'
                       '\treturn http.Get("https://api.example.test/v1?" + q.Encode())\n}\n'),
    ("segredos", "typescript", 'export function pagina(u: URL, t: string) {\n  u.searchParams.set("token", t);\n  return fetch(u);\n}\n'),
    ("segredos", "python", 'def pagina(t):\n    return requests.get(URL, params={"key": t}, timeout=5).json()\n'),
    # R7: numeric positional placeholders; an allowlist ternary on the column
    ("injecao", "rust", 'async fn listar(pool: &PgPool, s: String) -> Result<Vec<Item>> {\n'
                        '    let mut sql = String::from("SELECT id FROM itens WHERE ativo = true");\n    let idx = 2;\n'
                        '    write!(sql, " AND status = ${}", idx).unwrap();\n'
                        '    sqlx::query_as(&sql).bind(s).fetch_all(pool).await\n}\n'),
]
