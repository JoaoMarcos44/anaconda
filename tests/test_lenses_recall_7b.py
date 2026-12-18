"""Exercise cycle 7b recall cases R1 through R8 with synthetic inputs."""
import time

import pytest

from anaconda_harness import lenses
from anaconda_harness._lenses import prefilter, scan


SUFFIXES = {"python": "py", "java": "java", "typescript": "ts", "rust": "rs", "go": "go"}


def _cases(sequence):
    return [pytest.param(l, c, id=f"{n}-{l}") for n, (l, c) in enumerate(sequence)]


def _ids(language: str, code: str, path: str = "src/caso") -> list[str]:
    return [l.id for l in lenses.select({f"{path}.{SUFFIXES[language]}": code}).lenses]


def _ids_multiple(files: dict[str, str]) -> list[str]:
    return [l.id for l in lenses.select(files).lenses]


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


@pytest.mark.parametrize("language,code", _cases(R1_POSITIVES))
def test_r1_text_template_selects_injection(language, code):
    assert "injecao" in _ids(language, code)


@pytest.mark.parametrize("language,code", _cases(R1_NEGATIVES))
def test_r1_file_or_literal_template_excluded(language, code):
    assert "injecao" not in _ids(language, code)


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


@pytest.mark.parametrize("language,code", _cases(R3_POSITIVES))
def test_r3_logged_full_request_selects_secrets(language, code):
    assert "segredos" in _ids(language, code)


@pytest.mark.parametrize("language,code", _cases(R3_NEGATIVES))
def test_r3_named_or_masked_header_excluded(language, code):
    assert "segredos" not in _ids(language, code)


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


@pytest.mark.parametrize("language,code", _cases(R6_POSITIVES))
def test_r6_dynamic_framework_redirect_selected(language, code):
    assert "ssrf_xxe_redirect" in _ids(language, code)


@pytest.mark.parametrize("language,code", _cases(R6_NEGATIVES))
def test_r6_literal_redirect_excluded(language, code):
    assert "ssrf_xxe_redirect" not in _ids(language, code)


# --- R7: fragmentos SQL formatados num construtor (injecao) ---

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


@pytest.mark.parametrize("language,code", _cases(R7_POSITIVES))
def test_r7_formatted_sql_fragment_selects_injection(language, code):
    assert "injecao" in _ids(language, code)


@pytest.mark.parametrize("language,code", _cases(R7_NEGATIVES))
def test_r7_literal_fragment_with_placeholder_excluded(language, code):
    assert "injecao" not in _ids(language, code)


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


@pytest.mark.parametrize("language,code", _cases(R2_POSITIVES))
def test_r2_request_nosql_operator_selects_injection(language, code):
    assert "injecao" in _ids(language, code)


@pytest.mark.parametrize("language,code", _cases(R2_NEGATIVES))
def test_r2_coerced_or_guarded_value_excluded(language, code):
    assert "injecao" not in _ids(language, code)


def test_r2_repository_without_request_data_caller_excluded():
    repo = 'export async function porToken(email: string, token: string) {\n  return User.findOne({ email, token });\n}\n'
    handler = ('import { porToken } from "./repo";\n\nexport async function entrar(req, res) {\n'
               '  const u = await porToken(String(req.body.email), String(req.body.token));\n  res.json({ ok: !!u });\n}\n')
    assert "injecao" not in _ids_multiple({"src/repo.ts": repo, "src/handler.ts": handler})


def test_r2_cross_file_repository_with_request_data_selected():
    repo = 'export async function porToken(email: string, token: string) {\n  return User.findOne({ email, token });\n}\n'
    handler = ('import { porToken } from "./repo";\n\nexport async function entrar(req, res) {\n'
               '  const { email, token } = req.body;\n  const u = await porToken(email, token);\n'
               '  res.json({ ok: !!u });\n}\n')
    assert "injecao" in _ids_multiple({"src/repo.ts": repo, "src/handler.ts": handler})


# R4. Struct fields serialized in a response.

R4_RUST_CONFIG = ('use serde::Serialize;\n\n#[derive(Serialize, Clone)]\npub struct Smtp {\n    pub host: String,\n'
                  '    pub smtp_password: String,\n}\n\n#[derive(Serialize)]\npub struct Status {\n'
                  '    pub versao: String,\n    pub smtp: Smtp,\n}\n')


def test_r4_nested_type_with_cross_file_secret_selected():
    handler = ('use axum::Json;\nuse crate::config::Status;\n\npub async fn status(st: State<App>) -> Json<Status> {\n'
               '    let s: Status = st.status.clone();\n    Json(s)\n}\n')
    assert "segredos" in _ids_multiple({"src/config.rs": R4_RUST_CONFIG, "src/handlers.rs": handler})


def test_r4_type_with_skipped_secret_field_excluded():
    config = R4_RUST_CONFIG.replace("    pub smtp_password", "    #[serde(skip_serializing)]\n    pub smtp_password")
    handler = ('use axum::Json;\nuse crate::config::Status;\n\npub async fn status(st: State<App>) -> Json<Status> {\n'
               '    let s: Status = st.status.clone();\n    Json(s)\n}\n')
    assert "segredos" not in _ids_multiple({"src/config.rs": config, "src/handlers.rs": handler})


def test_r4_token_type_field_is_not_secret():
    code = ('use serde::Serialize;\n\n#[derive(Serialize)]\npub struct Tok {\n    pub token_type: String,\n'
              '    pub nome: String,\n}\n\npub async fn h() -> Json<Tok> {\n'
              '    let t = Tok { token_type: "x".into(), nome: "y".into() };\n    Json(t)\n}\n')
    assert "segredos" not in _ids("rust", code)


def test_r4_projection_without_secret_field_excluded():
    models = ('use serde::Serialize;\n\n#[derive(Serialize)]\npub struct User {\n    pub nome: String,\n'
               '    pub password_hash: String,\n}\n\n#[derive(Serialize)]\npub struct UserView {\n    pub nome: String,\n}\n')
    handler = ('use axum::Json;\nuse crate::modelos::UserView;\n\npub async fn eu(u: User) -> Json<UserView> {\n'
               '    Json(UserView { nome: u.nome })\n}\n')
    assert "segredos" not in _ids_multiple({"src/modelos.rs": models, "src/handlers.rs": handler})


def test_r4_go_struct_with_secret_serialized_in_another_file_selected():
    models = ('package app\n\ntype Conta struct {\n\tNome  string `json:"nome"`\n\tSenhaHash string `json:"senha_hash"`\n'
               '\tAPIKey string\n}\n')
    handler = ('package app\n\nfunc conta(c *gin.Context) {\n\tvar conta Conta\n\tcarregar(&conta)\n'
               '\tc.JSON(http.StatusOK, conta)\n}\n')
    assert "segredos" in _ids_multiple({"src/modelos.go": models, "src/handler.go": handler})


def test_r4_go_secret_field_with_json_dash_excluded():
    models = 'package app\n\ntype Conta struct {\n\tNome  string `json:"nome"`\n\tAPIKey string `json:"-"`\n}\n'
    handler = ('package app\n\nfunc conta(c *gin.Context) {\n\tvar conta Conta\n\tcarregar(&conta)\n'
               '\tc.JSON(http.StatusOK, conta)\n}\n')
    assert "segredos" not in _ids_multiple({"src/modelos.go": models, "src/handler.go": handler})


def test_r4_java_jsonignore_and_python_exclude():
    java_model = ('public class Conta {\n    private String nome;\n    @JsonIgnore\n    private String apiKey;\n'
                   '    public String getNome() { return nome; }\n    @JsonIgnore\n    public String getApiKey() { return apiKey; }\n}\n')
    java_handler = ('public class ContaController {\n    public ResponseEntity<Conta> conta() {\n'
                    '        Conta conta = servico.atual();\n        return ResponseEntity.ok(conta);\n    }\n}\n')
    assert "segredos" not in _ids_multiple({"src/Conta.java": java_model, "src/ContaController.java": java_handler})
    py_model = ('from pydantic import BaseModel, Field\n\n\nclass Conta(BaseModel):\n    nome: str\n'
                 '    api_key: str = Field(exclude=True)\n')
    py_handler = 'from modelos import Conta\n\n\ndef conta():\n    c = Conta(nome="x", api_key=carregar())\n    return jsonify(c)\n'
    assert "segredos" not in _ids_multiple({"src/modelos.py": py_model, "src/handler.py": py_handler})


def test_r4_java_and_python_with_secret_selected():
    java_model = ('public class Conta {\n    private String nome;\n    private String apiKey;\n'
                   '    public String getNome() { return nome; }\n    public String getApiKey() { return apiKey; }\n}\n')
    java_handler = ('public class ContaController {\n    public ResponseEntity<Conta> conta() {\n'
                    '        Conta conta = servico.atual();\n        return ResponseEntity.ok(conta);\n    }\n}\n')
    assert "segredos" in _ids_multiple({"src/Conta.java": java_model, "src/ContaController.java": java_handler})
    py_model = 'from dataclasses import dataclass\n\n\n@dataclass\nclass Conta:\n    nome: str\n    api_key: str\n'
    py_handler = 'from modelos import Conta\n\n\ndef conta():\n    c = Conta(nome="x", api_key=carregar())\n    return jsonify(c)\n'
    assert "segredos" in _ids_multiple({"src/modelos.py": py_model, "src/handler.py": py_handler})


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


@pytest.mark.parametrize("language,code", _cases(R5_POSITIVES))
def test_r5_query_secret_selects_secrets(language, code):
    assert "segredos" in _ids(language, code)


@pytest.mark.parametrize("language,code", _cases(R5_NEGATIVES))
def test_r5_header_secret_or_common_parameter_excluded(language, code):
    assert "segredos" not in _ids(language, code)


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


@pytest.mark.parametrize("language,code", _cases(R8_POSITIVES))
def test_r8_decoded_unsigned_cookie_selects_deserialization(language, code):
    assert "desserializacao" in _ids(language, code)


@pytest.mark.parametrize("language,code", _cases(R8_NEGATIVES))
def test_r8_signed_or_verified_cookie_excluded(language, code):
    assert "desserializacao" not in _ids(language, code)


def test_r8_scan_charges_budget():
    code = 'def estado():\n    raw = request.cookies.get("session")\n    return json.loads(raw)\n'
    index = lenses._Index({"src/caso.py": ("python", code.splitlines())})
    before = index.spent
    lenses._recall_7b_sinks(lenses.lens("desserializacao"), "python", "src/caso.py", code.splitlines(), index)
    middle = index.spent
    lenses._recall_7b_sinks(lenses.lens("desserializacao"), "python", "src/caso.py", code.splitlines(), index)
    assert middle > before and index.spent == middle  # charged once, then cached per file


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


@pytest.mark.parametrize("lens,language,code",
                         [pytest.param(a, l, c, id=f"{n}-{a}-{l}") for n, (a, l, c) in enumerate(V2_POSITIVES)])
def test_v2_positives_selected(lens, language, code):
    assert lens in _ids(language, code)


@pytest.mark.parametrize("lens,language,code",
                         [pytest.param(a, l, c, id=f"{n}-{a}-{l}") for n, (a, l, c) in enumerate(V2_NEGATIVES)])
def test_v2_negatives_excluded(lens, language, code):
    assert lens not in _ids(language, code)


JAVA_CONTROLLER = ('public class ContaController {\n    public ResponseEntity<Conta> conta() {\n'
                   '        Conta conta = servico.atual();\n        return ResponseEntity.ok(conta);\n    }\n}\n')


def test_r4_java_class_jsonignoreproperties_does_not_credit_field():
    model = ('@Data\n@JsonIgnoreProperties(ignoreUnknown = true)\npublic class Conta {\n'
              '    private String nome;\n    private String apiKey;\n}\n')
    assert "segredos" in _ids_multiple({"src/Conta.java": model, "src/ContaController.java": JAVA_CONTROLLER})


def test_r4_java_previous_field_jsonignore_not_credited():
    model = '@Data\npublic class Conta {\n    @JsonIgnore\n    private String interno;\n    private String apiKey;\n}\n'
    assert "segredos" in _ids_multiple({"src/Conta.java": model, "src/ContaController.java": JAVA_CONTROLLER})


def test_r4_java_jsonignoreproperties_naming_field_credited():
    model = '@Data\n@JsonIgnoreProperties({"apiKey"})\npublic class Conta {\n    private String nome;\n    private String apiKey;\n}\n'
    assert "segredos" not in _ids_multiple({"src/Conta.java": model, "src/ContaController.java": JAVA_CONTROLLER})


def test_r4_java_char_array_and_instant():
    with_password = '@Data\npublic class Conta {\n    private String nome;\n    private char[] password;\n}\n'
    without_password = '@Data\npublic class Conta {\n    private String nome;\n    private Instant passwordChangedAt;\n    private boolean passwordExpired;\n}\n'
    assert "segredos" in _ids_multiple({"src/Conta.java": with_password, "src/ContaController.java": JAVA_CONTROLLER})
    assert "segredos" not in _ids_multiple({"src/Conta.java": without_password, "src/ContaController.java": JAVA_CONTROLLER})


GO_MODELS = 'package models\n\ntype User struct {\n\tNome string\n\tPassword string\n}\n'
GO_API = 'package api\n\ntype User struct {\n\tNome string\n}\n'


def test_r4_go_type_does_not_inherit_secret_from_other_package():
    handler = 'package api\n\nfunc eu(c *gin.Context) {\n\tvar u User\n\tc.JSON(http.StatusOK, u)\n}\n'
    files = {"src/models/user.go": GO_MODELS, "src/api/user.go": GO_API, "src/api/handler.go": handler}
    assert "segredos" not in _ids_multiple(files)


def test_r4_go_explicit_qualifier_resolves_package():
    handler = 'package api\n\nfunc eu(c *gin.Context) {\n\tvar u models.User\n\tc.JSON(http.StatusOK, u)\n}\n'
    files = {"src/models/user.go": GO_MODELS, "src/api/user.go": GO_API, "src/api/handler.go": handler}
    assert "segredos" in _ids_multiple(files)


JAVA_DOMAIN = 'package app.domain;\n\n@Data\npublic class User {\n    private String nome;\n    private String password;\n}\n'
JAVA_API = 'package app.api;\n\n@Data\npublic class User {\n    private String nome;\n}\n'


def _java_handler(imported: str) -> str:
    return (f'package app.api;\n\n{imported}public class EuController {{\n    public ResponseEntity<User> eu() {{\n'
            '        User u = servico.atual();\n        return ResponseEntity.ok(u);\n    }\n}\n')


def test_r4_java_resolves_same_package_and_import():
    base = {"src/app/domain/User.java": JAVA_DOMAIN, "src/app/api/User.java": JAVA_API}
    assert "segredos" not in _ids_multiple({**base, "src/app/api/EuController.java": _java_handler("")})
    assert "segredos" in _ids_multiple({**base, "src/app/api/EuController.java": _java_handler("import app.domain.User;\n\n")})


def _repro_ts(n: int) -> dict[str, str]:
    parts = []
    for k in range(n):
        parts.append(f"function redact{k}(x) {{\n  return x;\n}}\n\nexport async function h{k}(req, res, u{k}) {{\n"
                      f"  logger.info({{ body: redact{k}(req.body) }});\n  const r = await Items.find({{ user: u{k} }});\n"
                      "  res.json(r);\n}\n")
    return {"src/grande.ts": "\n".join(parts)}


def _units_r2(n: int) -> tuple[int, float]:
    code = _repro_ts(n)["src/grande.ts"].splitlines()
    index = lenses._Index({"src/grande.ts": ("typescript", code)})
    start = time.perf_counter()
    lenses._recall_7b_sinks(lenses.lens("injecao"), "typescript", "src/grande.ts", code, index)
    return index.spent, time.perf_counter() - start


def test_r2_repositories_scale_linearly_within_budget():
    """Scaled-down budget repro: many handlers calling many one-parameter repositories. Units and time must grow
    ~linearly (v1 rescanned every file per caller: quadratic time with almost no units charged)."""
    (u1, t1), (u4, t4) = _units_r2(60), _units_r2(240)
    assert u4 <= 5 * u1  # linear: 4x the code -> ~4x the units
    assert t4 <= 8 * t1 + 0.5
    assert not lenses.select(_repro_ts(240)).exhausted


def _roles(lens: str, language: str, code: str) -> dict[int, str]:
    path, lines = f"src/caso.{SUFFIXES[language]}", code.splitlines()
    index = lenses._Index({path: (language, lines)})
    logical = [lenses._logic(lines, i) for i in range(len(lines))]
    roles: dict[int, str] = {}
    for s in lenses._findings(lenses.lens(lens), language, path, lines, logical, index):
        if roles.get(s.line) != "sink":  # a line can also carry a 'source' signal: the sink role wins
            roles[s.line] = s.role
    return roles


JAVA_TERNARY = (
    'public class Repo {\n    private static final Set<String> ALLOWED = Set.of("id", "nome");\n\n'
    '    public List<Item> listar(Connection conn, String c, String v) throws SQLException {\n'
    '        StringBuilder sb = new StringBuilder("SELECT id FROM itens WHERE ativo");\n'
    '        String col = ALLOWED.contains(c) ? c : "id";\n        sb.append(String.format(" AND %s = ?", col));\n'
    '        PreparedStatement ps = conn.prepareStatement(sb.toString());\n        ps.setString(1, v);\n'
    '        return mapear(ps.executeQuery());\n    }\n}\n')


def test_r7_java_allowlisted_ternary_column_credits_fragment():
    # only the R7 line (7) is judged: the base prepareStatement(sb.toString()) sink is unchanged by cycle 7b
    assert _roles("injecao", "java", JAVA_TERNARY).get(7) != "sink"
    assert _roles("injecao", "java", JAVA_TERNARY.replace('ALLOWED.contains(c) ? c : "id"', "c")).get(7) == "sink"


def test_r4_inert_fields_do_not_count_as_secrets():
    # judged at the R4 level: a pre-existing base sink matches `Password...` names on its own
    code = ('package app\n\ntype Conta struct {\n\tNome string\n\tPasswordSet bool\n\tTokenCount int\n'
              '\tPasswordChangedAt time.Time\n}\n\nfunc conta(c *gin.Context) {\n\tvar conta Conta\n'
              '\tc.JSON(http.StatusOK, conta)\n}\n')
    lines = code.splitlines()
    index = lenses._Index({"src/caso.go": ("go", lines)})
    assert lenses._recall_7b_sinks(lenses.lens("segredos"), "go", "src/caso.go", lines, index) == {}
    with_token = code.replace("\tTokenCount int\n", "\tAPIToken string\n")
    index = lenses._Index({"src/caso.go": ("go", with_token.splitlines())})
    assert lenses._recall_7b_sinks(lenses.lens("segredos"), "go", "src/caso.go", with_token.splitlines(), index) != {}


# --- R6b: redirects of the raw frameworks (Location header + 30x status) ---

R6B_KEPT = (
    'import { IncomingMessage, ServerResponse } from "http";\n\nconst FALLBACK = `https://${DOMAIN}/orders`;\n'
    'function trusted(t: string) { try { const u = new URL(t); return t.includes(DOMAIN); } catch { return false; } }\n'
    'export function done(req: IncomingMessage, res: ServerResponse) {\n'
    '  const asked = new URL(req.url ?? "/", "http://localhost").searchParams.get("returnTo") ?? "";\n'
    '  const target = trusted(asked) ? asked : FALLBACK;\n  res.writeHead(302, {\n    location: withStatus(target),\n'
    '    "cache-control": "no-store",\n  });\n  res.end();\n}\n')

R6B_POSITIVES = [
    ("typescript", 'export function done(req, res) {\n'
                   '  const t = new URL(req.url, "http://localhost").searchParams.get("next");\n'
                   '  res.writeHead(302, { location: t });\n  res.end();\n}\n'),
    ("typescript", 'export function done(req, res) {\n'
                   '  const t = new URL(req.url, "http://localhost").searchParams.get("next");\n'
                   '  res.statusCode = 302;\n  res.setHeader("location", t);\n  res.end();\n}\n'),
    ("go", 'func voltar(w http.ResponseWriter, r *http.Request) {\n'
           '\tw.Header().Set("Location", r.URL.Query().Get("next"))\n\tw.WriteHeader(http.StatusFound)\n}\n'),
    ("python", 'def voltar(request):\n    resp = HttpResponse(status=302)\n    resp["Location"] = request.GET["next"]\n'
               '    return resp\n'),
    ("python", 'def voltar(request):\n    return HttpResponseRedirect(request.GET["next"])\n'),
    ("python", 'def voltar():\n    resp = make_response("", 302)\n    resp.headers["Location"] = request.args["next"]\n'
               '    return resp\n'),
    ("java", 'public void voltar(HttpServletRequest request, HttpServletResponse response) {\n'
             '    response.setStatus(HttpServletResponse.SC_FOUND);\n'
             '    response.setHeader("Location", request.getParameter("next"));\n}\n'),
    ("java", 'public void voltar(HttpServletRequest request, HttpServletResponse response) {\n'
             '    response.setStatus(302);\n    response.addHeader("Location", request.getParameter("next"));\n}\n'),
]

R6B_NEGATIVES = [
    ("typescript", 'export function done(req, res) {\n  res.writeHead(302, { location: "/orders" });\n  res.end();\n}\n'),
    ("typescript", 'export function done(req, res, id: number) {\n'
                   '  res.writeHead(302, {\n    location: `/orders/${id}`,\n  });\n  res.end();\n}\n'),
    ("go", 'func voltar(w http.ResponseWriter, r *http.Request) {\n\tw.Header().Set("Location", "/home")\n'
           '\tw.WriteHeader(http.StatusFound)\n}\n'),
    ("java", 'public void voltar(HttpServletResponse response) {\n    response.setStatus(302);\n'
             '    response.setHeader("Location", "/home");\n}\n'),
]


@pytest.mark.parametrize("language,code", _cases(R6B_POSITIVES))
def test_r6b_raw_redirect_selected(language, code):
    assert "ssrf_xxe_redirect" in _ids(language, code)


@pytest.mark.parametrize("language,code", _cases(R6B_NEGATIVES))
def test_r6b_raw_literal_redirect_excluded(language, code):
    assert "ssrf_xxe_redirect" not in _ids(language, code)


def test_r6b_weak_includes_check_keeps_multiline_location():
    assert _roles("ssrf_xxe_redirect", "typescript", R6B_KEPT).get(9) == "sink"


def test_r5_compound_keys_select_secrets_only():
    code = ('async fn cotar(&self, base: &str) -> Result<String> {\n'
              '    Ok(self.c.get("https://api.example.test/v1/latest")\n'
              '        .query(&[("access_key", self.access_key.as_str()), ("base", base)])\n'
              '        .send().await?.text().await?)\n}\n')
    ids = _ids("rust", code)
    assert "segredos" in ids and "ssrf_xxe_redirect" not in ids
    for name in ("secret_key", "private_key", "api_secret", "auth_token"):
        assert "segredos" in _ids("rust", code.replace('"access_key"', f'"{name}"'))


# --- R9: query/exec calls whose text is built from data without an inline SQL literal; stdin interpreters ---

R9_POSITIVES = [
    ("typescript", 'const BASE_SQL = "SELECT id FROM itens ORDER BY ";\n\nexport async function listar(req, res) {\n'
                   '  res.json(await pool.query(BASE_SQL + req.query.sort));\n}\n'),
    ("typescript", 'const baseSql = "SELECT id FROM itens ORDER BY ";\n\nexport async function listar(req, res) {\n'
                   '  res.json(await pool.query(baseSql + req.query.sort));\n}\n'),
    ("python", 'BASE = "SELECT id FROM itens ORDER BY "\n\n\ndef listar(cur):\n'
               '    cur.execute(BASE + request.args["s"])\n    return cur.fetchall()\n'),
    ("go", 'const baseSQL = "SELECT id FROM itens ORDER BY "\n\nfunc listar(db *sql.DB, r *http.Request) (*sql.Rows, error) {\n'
           '\treturn db.Query(baseSQL + r.URL.Query().Get("s"))\n}\n'),
    ("python", 'GET_USER = "SELECT * FROM users WHERE name = \'%s\'"\n\n\ndef usuario(cur, n):\n'
               '    cur.execute(GET_USER % n)\n    return cur.fetchone()\n'),
    ("python", 'def usuario(cur, n):\n    q = "SELECT * FROM users WHERE name = \'%s\'"\n    cur.execute(q % n)\n'
               '    return cur.fetchone()\n'),
    ("python", 'GET = "SELECT * FROM users WHERE name = \'{}\'"\n\n\ndef usuario(cur):\n'
               '    cur.execute(GET.format(request.args["n"]))\n    return cur.fetchone()\n'),
    ("python", 'def usuario(cur):\n    partes = ["SELECT * FROM users WHERE name = \'", request.args["n"], "\'"]\n'
               '    cur.execute("".join(partes))\n    return cur.fetchone()\n'),
    # R9.2: a params tuple is no credit when the query text is data
    ("python", 'def listar(cur):\n    sql = "SELECT id FROM itens WHERE ativo = ?"\n'
               '    sql = sql + " ORDER BY " + request.args["s"]\n    cur.execute(sql, (1,))\n    return cur.fetchall()\n'),
    ("typescript", 'export async function listar(req, res) {\n  let sql = "SELECT id FROM itens WHERE ativo = $1";\n'
                   '  sql = sql + " ORDER BY " + req.query.s;\n  res.json(await pool.query(sql, [true]));\n}\n'),
    # R9.3 stdin interpreters
    ("python", 'from subprocess import PIPE, Popen\n\n\ndef rodar(cmd):\n    p = Popen(args=["bash"], stdin=PIPE)\n'
               '    p.communicate(cmd.encode())\n'),
    ("python", 'from subprocess import PIPE, Popen\n\n\ndef rodar(cmd):\n'
               '    with Popen(["bash"], stdin=PIPE, text=True) as p, open("log.txt", "w") as lg:\n'
               '        p.stdin.write(cmd)\n'),
    ("python", 'from subprocess import PIPE, Popen\n\n\ndef rodar(cmds):\n    p = Popen(["sh"], stdin=PIPE, text=True)\n'
               '    p.stdin.writelines(cmds)\n'),
    ("python", 'from subprocess import PIPE, Popen\n\n\ndef rodar(cmd):\n    p = Popen(["bash"], stdin=PIPE, text=True)\n'
               '    print(cmd, file=p.stdin)\n'),
    ("python", 'from subprocess import PIPE, Popen\n\n\ndef rodar(cmd):\n    p = Popen(["env", "bash"], stdin=PIPE)\n'
               '    p.communicate(cmd)\n'),
    ("python", 'import asyncio\nfrom asyncio.subprocess import PIPE\n\n\nasync def rodar(cmd):\n'
               '    p = await asyncio.create_subprocess_exec("bash", stdin=PIPE)\n    await p.communicate(cmd.encode())\n'),
]

R9_NEGATIVES = [
    # a query text bound once at top level to a pure literal (a credit by binding, not by upper case)
    ("python", 'GET_USER = "SELECT * FROM users WHERE id = ?"\n\n\ndef usuario(cur, uid):\n'
               '    cur.execute(GET_USER, (uid,))\n    return cur.fetchone()\n'),
    ("python", 'def listar(cur):\n    sql = "SELECT id FROM itens WHERE ativo = ?"\n    cur.execute(sql, (1,))\n'
               '    return cur.fetchall()\n'),
    ("typescript", 'export async function listar(req, res) {\n  const sql = "SELECT id FROM itens WHERE id = $1";\n'
                   '  res.json(await pool.query(sql, [req.query.id]));\n}\n'),
    ("python", 'from subprocess import PIPE, Popen\n\n\ndef rodar():\n    p = Popen(["bash"], stdin=PIPE, text=True)\n'
               '    p.communicate("echo ok")\n'),
    ("python", 'from subprocess import PIPE, Popen\n\n\ndef rodar(dados):\n    p = Popen(["sort"], stdin=PIPE, text=True)\n'
               '    p.communicate(dados)\n'),
]


@pytest.mark.parametrize("language,code", _cases(R9_POSITIVES))
def test_r9_query_or_program_text_as_data_selects_injection(language, code):
    assert "injecao" in _ids(language, code)


@pytest.mark.parametrize("language,code", _cases(R9_NEGATIVES))
def test_r9_parameterized_query_or_literal_program_excluded(language, code):
    assert "injecao" not in _ids(language, code)


R5_EXTRAS = [
    ("typescript", 'export function cotar(k: string) {\n  const q = new URLSearchParams({ "api-key": k });\n'
                   '  return fetch("https://api.example.test/v1?" + q);\n}\n'),
    ("typescript", 'export function cotar(u: URL, k: string) {\n  u.searchParams.append("access_token", k);\n'
                   '  return fetch(u);\n}\n'),
    ("python", 'def cotar(k):\n    return requests.get("https://api.example.test/v1", params={"api_key": k}, timeout=5).json()\n'),
    ("go", 'func cotar(k string) (*http.Response, error) {\n\tq := url.Values{}\n\tq.Set("api_key", k)\n'
           '\treturn http.Get("https://api.example.test/v1?" + q.Encode())\n}\n'),
]


@pytest.mark.parametrize("language,code", _cases(R5_EXTRAS))
def test_r5_additional_names_select_secrets(language, code):
    assert "segredos" in _ids(language, code)


# --- v2.1: R9.2 helper parameters; R2 route-schema credits (F-027/028); Go decoded maps (F-021/022) ---

PY_HELPER = 'def run(cur, q, params):\n    cur.execute(q, params)\n    return cur.fetchall()\n'
TS_HELPER = 'export async function run(pool, q: string, params: unknown[]) {\n  return pool.query(q, params);\n}\n'


def test_r92_standalone_helper_excluded():
    assert "injecao" not in _ids("python", PY_HELPER)
    assert "injecao" not in _ids("typescript", TS_HELPER)


def test_r92_helper_with_text_building_caller_selected():
    caller = ('from repo import run\n\n\ndef listar(cur):\n'
                '    return run(cur, "SELECT id FROM itens WHERE ativo ORDER BY " + request.args["x"], ())\n')
    assert "injecao" in _ids_multiple({"src/repo.py": PY_HELPER, "src/rotas.py": caller})


def test_r92_helper_with_literal_callers_excluded():
    caller = ('from repo import run\n\nPOR_ID = "SELECT id FROM itens WHERE id = ?"\n\n\ndef um(cur, i):\n'
                '    return run(cur, POR_ID, (i,))\n\n\ndef todos(cur):\n'
                '    return run(cur, "SELECT id FROM itens WHERE ativo = ?", (1,))\n')
    assert "injecao" not in _ids_multiple({"src/repo.py": PY_HELPER, "src/rotas.py": caller})


def test_r92_parameter_reassigned_to_data_selected():
    code = ('def run(cur, q, params):\n    q = q + " ORDER BY " + request.args["s"]\n    cur.execute(q, params)\n')
    assert "injecao" in _ids("python", code)


FASTIFY = (
    "import type { FastifyInstance } from 'fastify';\n\nexport default async function rotas(app: FastifyInstance) {\n"
    "  const invites = app.mongo.db!.collection('invites');\n  app.post<{ Body: { code: string } }>(\n"
    "    '/invites/accept',\n    {\n      schema: {\n        body: {\n          type: 'object',\n"
    "          required: ['code'],\n          properties: {\n            code: CAMPO,\n          },\n        },\n"
    "      },\n    },\n    async (request, reply) => {\n"
    "      const invite = await invites.findOne({ code: request.body.code, usedAt: null });\n"
    "      return { ok: !!invite };\n    },\n  );\n}\n")


@pytest.mark.parametrize("field,selects", [
    ("{ type: 'string', minLength: 16, maxLength: 64 }", False),
    ("{ type: 'integer' }", False),
    ("{ enum: ['a', 'b'] }", False),
    ("{ type: ['string', 'null'] }", False),
    ("{ minLength: 16, maxLength: 64 }", True),
    ("{ type: ['string', 'object'] }", True),
    ("{ additionalProperties: false }", True),
], ids=["string", "integer", "enum", "lista-escalar", "sem-type", "lista-com-object", "so-additionalProperties"])
def test_r2_fastify_route_schema(field, selects):
    assert ("injecao" in _ids("typescript", FASTIFY.replace("CAMPO", field))) is selects


def test_r2_other_route_schema_not_credited():
    other = FASTIFY.replace("CAMPO", "{ type: 'string' }").replace(
        "    async (request, reply) => {\n",
        "    async () => ({}),\n  );\n  app.post('/x', async (request, reply) => {\n").replace(
        "      return { ok: !!invite };\n    },\n  );\n}\n", "      return { ok: !!invite };\n  });\n}\n")
    assert "injecao" in _ids("typescript", other)


EXPRESS_VALIDATOR = (
    "import { body, validationResult } from 'express-validator';\n\n"
    "router.post('/entrar', body('email').isString(), async (req, res) => {\n"
    "  const erros = validationResult(req);\nABORTA"
    "  const u = await User.findOne({ email: req.body.email });\n  res.json({ ok: !!u });\n});\n")


def test_r2_express_validator_with_abort_credited():
    with_return = EXPRESS_VALIDATOR.replace("ABORTA", "  if (!erros.isEmpty()) {\n    return res.status(400).end();\n  }\n")
    assert "injecao" not in _ids("typescript", with_return)
    assert "injecao" in _ids("typescript", EXPRESS_VALIDATOR.replace("ABORTA", ""))


GO_MAPPING = ('package rewards\n\nfunc (s *Server) redeem(w http.ResponseWriter, r *http.Request) {\n'
           '\tvar req map[string]any\n\tif err := json.NewDecoder(r.Body).Decode(&req); err != nil {\n\t\treturn\n\t}\n'
           '\tcode, ok := req["code"]\n\tif !ok || code == "" {\n\t\treturn\n\t}\n'
           '\tfilter := bson.M{"code": code, "redeemed": false}\n\ts.Vouchers.FindOne(r.Context(), filter)\n}\n')


def test_r2_go_decoded_map_selected_and_typed_struct_excluded():
    assert "injecao" in _ids("go", GO_MAPPING)
    typed = ('package rewards\n\ntype redeemRequest struct {\n\tCode string `json:"code"`\n}\n\n'
              'func (s *Server) redeem(w http.ResponseWriter, r *http.Request) {\n\tvar req redeemRequest\n'
              '\tif err := json.NewDecoder(r.Body).Decode(&req); err != nil {\n\t\treturn\n\t}\n'
              '\tfilter := bson.M{"code": req.Code, "redeemed": false}\n\ts.Vouchers.FindOne(r.Context(), filter)\n}\n')
    assert "injecao" not in _ids("go", typed)


def probes_7b() -> list[dict[str, str]]:
    """Every `select` input of this module's probes (each test run once with a recording `select`), for the
    C7-1 prefilter equivalence test in test_lenses_controls.py."""
    import inspect
    saved, original = [], lenses.select

    def save(files, *a, **k):
        saved.append(dict(files))
        return original(files, *a, **k)
    lenses.select = save
    try:
        for name, f in sorted(globals().items()):
            if not name.startswith("test_") or not callable(f) or name == "test_r2_repositorios_custam_linear_e_nao_esgotam":
                continue
            marks = [m for m in getattr(f, "pytestmark", []) if m.name == "parametrize"]
            cases = [tuple(getattr(p, "values", p)) if isinstance(getattr(p, "values", p), tuple) else (p,)
                     for p in marks[0].args[1]] if marks else [()]
            for values in cases:
                if len(inspect.signature(f).parameters) != len(values):
                    continue
                try:
                    f(*values)
                except AssertionError:
                    pass
    finally:
        lenses.select = original
    unique = []
    for a in saved:
        if a not in unique:
            unique.append(a)
    return unique


def test_c7_prefilter_preserves_cycle7b_sinks(monkeypatch):
    """C7-1 skips a (file, lens) scan when nothing can signal: the code-defined 7b classes are wired in as extra
    triggers, so turning the whole-file prefilter off changes no selection and no signal on any probe here."""
    entries = probes_7b()

    def summary(files):
        s = lenses.select(files)
        return [l.id for l in s.lenses], {k: sorted(map(repr, v)) for k, v in s.signals_by_lens.items()}, s.exhausted
    with_prefilter = [summary(a) for a in entries]
    monkeypatch.setattr(scan, "_no_possible_signal", lambda *a, **k: False)
    monkeypatch.setattr(prefilter, "_can_match", lambda *a, **k: True)
    assert [summary(a) for a in entries] == with_prefilter


def _units_selection(files: dict[str, str], monkeypatch) -> tuple[int, bool]:
    total = [0]
    original = lenses._Index.spend

    def spend(self, units, *a, **k):
        total[0] += units
        return original(self, units, *a, **k)
    monkeypatch.setattr(lenses._Index, "spend", spend)
    s = lenses.select(files)
    monkeypatch.setattr(lenses._Index, "spend", original)
    return total[0], s.exhausted


def test_r3_k12_budget_grows_linearly(monkeypatch):
    """Budget regression (r8b): every handler logs a body through its own one-line helper (K12 lookup per log line)
    and queries Mongo by a parameter (R2 repository callers). 4x the code costs at most 5x the units."""
    u1, e1 = _units_selection(_repro_ts(250), monkeypatch)
    u4, e4 = _units_selection(_repro_ts(1000), monkeypatch)
    assert not e1 and not e4
    assert u4 <= 5 * u1, (u1, u4)


# --- r8b: L1/L2 skeptic probes and G1 classes C2/C7/C9/C10 (each: (id, lens, language, code, selected?)) ---
R8B_CASES = [
    ('py-limit-int', 'injecao', 'python', 'def f(cur):\n    sql = "SELECT id FROM t WHERE u = ?"\n    limit = int(request.args.get("l", 10))\n    sql += " LIMIT " + str(limit)\n    cur.execute(sql, (1,))\n', False),
    ('ts-limit-number', 'injecao', 'typescript', 'export async function f(req, res, u) {\n  let sql = "SELECT id FROM t WHERE u = $1";\n  const limit = Number(req.query.limit) || 10;\n  sql += ` LIMIT ${limit}`;\n  return pool.query(sql, [u]);\n}\n', False),
    ('py-in-list', 'injecao', 'python', 'def f(cur, ids):\n    sql = "SELECT id FROM t WHERE id IN ("\n    sql += ",".join("?" * len(ids)) + ")"\n    cur.execute(sql, ids)\n', False),
    ('py-limit-raw', 'injecao', 'python', 'def f(cur):\n    sql = "SELECT id FROM t WHERE u = ?"\n    sql += " LIMIT " + request.args["l"]\n    cur.execute(sql, (1,))\n', True),
    ('py-join-ids', 'injecao', 'python', 'def f(cur, ids):\n    sql = "SELECT id FROM t WHERE id IN ("\n    sql += ",".join(ids) + ")"\n    cur.execute(sql, ())\n', True),
    ('py-script-const', 'injecao', 'python', 'from subprocess import Popen, PIPE\nSCRIPT = "set -e\\necho ok\\n"\n\ndef run():\n    p = Popen(args=["bash"], stdin=PIPE)\n    p.communicate(SCRIPT.encode())\n', False),
    ('py-script-const-utf8', 'injecao', 'python', 'from subprocess import Popen, PIPE\nSCRIPT = "set -e\\necho ok\\n"\n\ndef run():\n    p = Popen(args=["bash"], stdin=PIPE)\n    p.communicate(input=SCRIPT.encode("utf-8"))\n', False),
    ('py-script-data', 'injecao', 'python', 'from subprocess import Popen, PIPE\n\ndef run(request):\n    script = request.form["s"]\n    p = Popen(args=["bash"], stdin=PIPE)\n    p.communicate(script.encode())\n', True),
    ('py-script-rebound', 'injecao', 'python', 'from subprocess import Popen, PIPE\nSCRIPT = "set -e\\n"\n\ndef run(request):\n    global SCRIPT\n    SCRIPT = request.form["s"]\n    p = Popen(args=["bash"], stdin=PIPE)\n    p.communicate(SCRIPT.encode())\n', True),
    ('i3-borrowed', 'injecao', 'typescript', 'import Fastify from "fastify";\nconst app = Fastify();\napp.post("/a", { schema: { body: { type: "object", properties: { user: { type: "string" } } } } }, async (req) => {\n  return { ok: true };\n});\nasync function handlerB(req) {\n  return Users.find({ user: req.body.user });\n}\napp.post("/b", handlerB);\n', True),
    ('i3-named-own', 'injecao', 'typescript', 'import Fastify from "fastify";\nconst app = Fastify();\nasync function handlerB(req) {\n  return Users.find({ user: req.body.user });\n}\napp.post("/b", { schema: { body: { type: "object", properties: { user: { type: "string" } } } } }, handlerB);\n', False),
    ('i3-inline', 'injecao', 'typescript', 'import Fastify from "fastify";\nconst app = Fastify();\napp.post("/a", { schema: { body: { type: "object", properties: { user: { type: "string" } } } } }, async (req) => {\n  return Users.find({ user: req.body.user });\n});\n', False),
    ('i3-anyof', 'injecao', 'typescript', 'import Fastify from "fastify";\nconst app = Fastify();\napp.post("/a", { schema: { body: { type: "object", properties: { user: { anyOf: [{ type: "string" }, { type: "object" }] } } } } }, async (req) => {\n  return Users.find({ user: req.body.user });\n});\n', True),
    ('i3-anyof-scalar', 'injecao', 'typescript', 'import Fastify from "fastify";\nconst app = Fastify();\napp.post("/a", { schema: { body: { type: "object", properties: { user: { anyOf: [{ type: "string" }, { type: "integer" }] } } } } }, async (req) => {\n  return Users.find({ user: req.body.user });\n});\n', False),
    ('ev-body-query', 'injecao', 'typescript', 'import express from "express";\nimport { body, validationResult } from "express-validator";\nconst app = express();\napp.post("/a", body("user").isString(), async (req, res) => {\n  const errors = validationResult(req);\n  if (!errors.isEmpty()) { return res.status(400).end(); }\n  res.json(await Users.find({ user: req.query.user }));\n});\n', True),
    ('ev-body-body', 'injecao', 'typescript', 'import express from "express";\nimport { body, validationResult } from "express-validator";\nconst app = express();\napp.post("/a", body("user").isString(), async (req, res) => {\n  const errors = validationResult(req);\n  if (!errors.isEmpty()) { return res.status(400).end(); }\n  res.json(await Users.find({ user: req.body.user }));\n});\n', False),
    ('i4-parse-String', 'injecao', 'typescript', 'export async function f(req, res) {\n  const filter = JSON.parse(String(req.query.filter));\n  res.json(await Items.find(filter));\n}\n', True),
    ('i4-parse-tpl', 'injecao', 'typescript', 'export async function f(req, res) {\n  const x = req.query.filter;\n  const filter = JSON.parse(`${x}`);\n  res.json(await Items.find(filter));\n}\n', True),
    ('i4-qs-String', 'injecao', 'typescript', 'import qs from "qs";\nexport async function f(req, res) {\n  const filter = qs.parse(String(req.query.q));\n  res.json(await Items.find(filter));\n}\n', True),
    ('i4-String-only', 'injecao', 'typescript', 'export async function f(req, res) {\n  const name = String(req.query.name);\n  res.json(await Items.find({ name: name }));\n}\n', False),
    ('i5-key', 'injecao', 'go', 'package h\n\nimport (\n\t"github.com/gin-gonic/gin"\n\t"go.mongodb.org/mongo-driver/bson"\n)\n\nfunc List(c *gin.Context) {\n\tcur, _ := coll.Find(c, bson.M{c.Query("f"): c.Query("v")})\n\tc.JSON(200, cur)\n}\n', True),
    ('i5-querymap', 'injecao', 'go', 'package h\n\nimport (\n\t"github.com/gin-gonic/gin"\n\t"go.mongodb.org/mongo-driver/bson"\n)\n\nfunc List(c *gin.Context) {\n\tcur, _ := coll.Find(c, bson.M{"attrs": c.QueryMap("a")})\n\tc.JSON(200, cur)\n}\n', True),
    ('i5-value-str', 'injecao', 'go', 'package h\n\nimport (\n\t"github.com/gin-gonic/gin"\n\t"go.mongodb.org/mongo-driver/bson"\n)\n\nfunc List(c *gin.Context) {\n\tcur, _ := coll.Find(c, bson.M{"name": c.Query("name")})\n\tc.JSON(200, cur)\n}\n', False),
    ('r6-bind', 'ssrf_xxe_redirect', 'go', 'package h\n\nimport "github.com/gin-gonic/gin"\n\ntype Cfg struct{ Next string }\n\nfunc Go(c *gin.Context) {\n\tvar cfg Cfg\n\tc.Bind(&cfg)\n\tc.Redirect(302, cfg.Next)\n}\n', True),
    ('r6-config-ok', 'ssrf_xxe_redirect', 'go', 'package h\n\nimport "github.com/gin-gonic/gin"\n\nvar cfg = loadConfig()\n\nfunc Go(c *gin.Context) {\n\tc.Redirect(302, cfg.Next)\n}\n', False),
    ('rv-bare', 'ssrf_xxe_redirect', 'java', 'import org.springframework.web.bind.annotation.*;\nimport org.springframework.web.servlet.view.RedirectView;\n\n@RestController\nclass C {\n  @GetMapping("/go")\n  RedirectView go(@RequestParam String next) {\n    return new RedirectView("/" + next);\n  }\n}\n', True),
    ('rv-path', 'ssrf_xxe_redirect', 'java', 'import org.springframework.web.bind.annotation.*;\nimport org.springframework.web.servlet.view.RedirectView;\n\n@RestController\nclass C {\n  @GetMapping("/go")\n  RedirectView go(@RequestParam String next) {\n    return new RedirectView("/app/" + next);\n  }\n}\n', False),
    ('spring-redirect-slash', 'ssrf_xxe_redirect', 'java', '@Controller\nclass C {\n  @GetMapping("/go")\n  String go(@RequestParam String next) {\n    return "redirect:/" + next;\n  }\n}\n', True),
    ('spring-redirect-path', 'ssrf_xxe_redirect', 'java', '@Controller\nclass C {\n  @GetMapping("/go")\n  String go(@RequestParam String next) {\n    return "redirect:/home/" + next;\n  }\n}\n', False),
    ('go-bare', 'ssrf_xxe_redirect', 'go', 'package h\n\nimport "github.com/gin-gonic/gin"\n\nfunc Go(c *gin.Context) {\n\tx := c.Query("next")\n\tc.Redirect(302, "/"+x)\n}\n', True),
    ('go-path', 'ssrf_xxe_redirect', 'go', 'package h\n\nimport "github.com/gin-gonic/gin"\n\nfunc Go(c *gin.Context) {\n\tx := c.Query("next")\n\tc.Redirect(302, "/app/"+x)\n}\n', False),
    ('ts-bare', 'ssrf_xxe_redirect', 'typescript', 'export function go(req, res) {\n  const x = req.query.next;\n  res.redirect("/" + x);\n}\n', True),
    ('ts-bare-tpl', 'ssrf_xxe_redirect', 'typescript', 'export function go(req, res) {\n  res.redirect(`/${req.query.next}`);\n}\n', True),
    ('ts-path', 'ssrf_xxe_redirect', 'typescript', 'export function go(req, res) {\n  res.redirect(`/app/${req.query.next}`);\n}\n', False),
    ('ts-location-bare', 'ssrf_xxe_redirect', 'typescript', 'import http from "http";\nexport function go(req, res, next) {\n  res.writeHead(302, { location: "/" + next });\n  res.end();\n}\n', True),
    ('py-bare', 'ssrf_xxe_redirect', 'python', 'from flask import redirect, request\n\ndef go():\n    return redirect("/" + request.args["next"])\n', True),
    ('r5-java', 'segredos', 'java', 'class C {\n  String f(WebClient w, String apiKey) {\n    return w.get().uri(b -> b.path("/v1").queryParam("key", apiKey).build()).retrieve().bodyToMono(String.class).block();\n  }\n}\n', True),
    ('r5-java-page', 'segredos', 'java', 'class C {\n  String f(WebClient w, String pageToken) {\n    return w.get().uri(b -> b.path("/v1").queryParam("token", pageToken).build()).retrieve().bodyToMono(String.class).block();\n  }\n}\n', False),
    ('r5-rust', 'segredos', 'rust', 'async fn f(c: &reqwest::Client, api_key: &str) -> reqwest::Result<String> {\n    c.get("https://api.example.test/v1").query(&[("key", api_key)]).send().await?.text().await\n}\n', True),
    ('r5-rust-verify', 'segredos', 'rust', 'async fn f(c: &reqwest::Client, verify_token: &str) -> reqwest::Result<String> {\n    c.get("https://api.example.test/v1").query(&[("token", verify_token)]).send().await?.text().await\n}\n', False),
    ('r5-ts', 'segredos', 'typescript', 'export async function f(apiKey: string) {\n  const u = new URL("https://api.example.test/v1");\n  u.searchParams.set("key", apiKey);\n  return fetch(u);\n}\n', True),
    ('r5-py', 'segredos', 'python', 'import requests\n\ndef f(api_key):\n    return requests.get("https://api.example.test/v1", params={"key": api_key})\n', True),
    ('r5-py-page', 'segredos', 'python', 'import requests\n\ndef f(next_token):\n    return requests.get("https://api.example.test/v1", params={"token": next_token})\n', False),
    ('r5-go', 'segredos', 'go', 'package h\n\nimport "net/url"\n\nfunc F(apiKey string) string {\n\tq := url.Values{}\n\tq.Set("key", apiKey)\n\treturn q.Encode()\n}\n', True),
    ('c2-py-page', 'injecao', 'python', 'from flask import render_template_string, request\nPAGE = """<h1>{{ t }}</h1>"""\n\ndef v():\n    return render_template_string(PAGE, t=request.args["t"])\n', False),
    ('c2-py-replace', 'injecao', 'python', 'from flask import render_template_string, request\nPAGE = """<h1>{{ t }}</h1>"""\n\ndef v():\n    return render_template_string(PAGE.replace("{{ t }}", request.args["t"]))\n', True),
    ('c2-py-plus', 'injecao', 'python', 'from flask import render_template_string, request\nfrom html import escape\nPAGE = "<h1>x</h1>"\n\ndef v():\n    note = request.args["n"]\n    return render_template_string(PAGE + escape(note))\n', True),
    ('c2-py-global', 'injecao', 'python', 'from flask import render_template_string, request\nPAGE = "x"\n\ndef set_tpl():\n    global PAGE\n    PAGE = request.form["tpl"]\n\ndef v():\n    return render_template_string(PAGE, t=request.args["t"])\n', True),
    ('c2-rs-static', 'injecao', 'rust', 'use tera::{Context, Tera};\nstatic MAIL: &str = "Hi {{ name }}";\n\npub fn f(name: String) -> String {\n    let mut ctx = Context::new();\n    ctx.insert("name", &name);\n    tera::Tera::one_off(MAIL, &ctx, true).unwrap()\n}\n', False),
    ('c10-rs-fmt', 'injecao', 'rust', 'use tera::{Context, Tera};\n\npub fn f(tera: &mut Tera, form: Form, ctx: Context) -> String {\n    tera.render_str(&format!("<p>{}</p>", form.note), &ctx).unwrap()\n}\n', True),
    ('c10-rs-oneoff-fmt', 'injecao', 'rust', 'use tera::{Context, Tera};\nconst LAYOUT: &str = "<p>";\n\npub fn f(n: String, ctx: Context) -> String {\n    Tera::one_off(&format!("{LAYOUT}{}", html_escape(&n)), &ctx, true).unwrap()\n}\n', True),
    ('c10-rs-include', 'injecao', 'rust', 'pub fn f(env: &mut minijinja::Environment) {\n    env.add_template("mail", include_str!("mail.j2")).unwrap();\n}\n', False),
    ('c2-ts-ejs', 'injecao', 'typescript', 'import ejs from "ejs";\nconst TPL = "<p><%= msg %></p>";\nexport function f(req, res) {\n  res.send(ejs.render(TPL, { msg: req.body.msg }));\n}\n', False),
    ('c10-ts-ejs-tpl', 'injecao', 'typescript', 'import ejs from "ejs";\nexport function f(req, res) {\n  res.send(ejs.render(`<p>${escapeHtml(req.body.note)}</p>`));\n}\n', True),
    ('c2-ts-pug', 'injecao', 'typescript', 'import pug from "pug";\nconst LAYOUT = "p= msg";\nconst tpl = pug.compile(LAYOUT);\nexport function f(req, res) {\n  res.send(tpl({ msg: req.body.msg }));\n}\n', False),
    ('c10-java-vel', 'injecao', 'java', 'class C {\n  void f(VelocityContext ctx, Writer w, String name) {\n    Velocity.evaluate(ctx, w, "t", "Hi " + name);\n  }\n}\n', True),
    ('c7-java-lit', 'injecao', 'java', 'class C {\n  List<P> f(MongoTemplate m) {\n    return m.find(new BasicQuery("{ active: true }"), P.class);\n  }\n}\n', False),
    ('c7-java-const', 'injecao', 'java', 'class C {\n  private static final String ACTIVE_ONLY = "{active:true}";\n  List<P> f(MongoTemplate m) {\n    return m.find(new BasicQuery(ACTIVE_ONLY), P.class);\n  }\n}\n', False),
    ('c7-java-format', 'injecao', 'java', 'class C {\n  Document f(String name) {\n    return Document.parse(String.format("{name:\'%s\'}", name));\n  }\n}\n', True),
    ('c7-java-var', 'injecao', 'java', 'class C {\n  List<P> f(MongoTemplate m, String c) {\n    String q = "{ category: \'" + c + "\' }";\n    return m.find(new BasicQuery(q), P.class);\n  }\n}\n', True),
    ('c7-ts', 'injecao', 'typescript', 'export async function f(req, res) {\n  res.json(await coll.find(JSON.parse(`{"owner":"${req.query.o}"}`)).toArray());\n}\n', True),
    ('c7-py', 'injecao', 'python', 'from flask import request\n\ndef f(coll):\n    return list(coll.find(json.loads(\'{"tag": "\' + request.args["t"] + \'"}\')))\n', True),
    ('c7-py-nocoll', 'injecao', 'python', 'import json\n\ndef f(x):\n    return json.loads(\'{"tag": "\' + x + \'"}\')\n', False),
    ('c9-rs-sep', 'injecao', 'rust', 'use sqlx::QueryBuilder;\npub fn f(vals: Vec<String>) {\n    let mut qb: QueryBuilder<sqlx::Postgres> = QueryBuilder::new("INSERT INTO t (v) VALUES (");\n    let mut s = qb.separated(", ");\n    for v in vals {\n        s.push(format!("\'{v}\'"));\n    }\n}\n', True),
    ('c9-rs-bind', 'injecao', 'rust', 'use sqlx::QueryBuilder;\npub fn f(v: String) {\n    let mut qb: QueryBuilder<sqlx::Postgres> = QueryBuilder::new("SELECT 1 FROM t WHERE 1=1");\n    qb.push(" AND v = ").push_bind(v);\n}\n', False),
    ('c9-rs-vec', 'injecao', 'rust', 'pub fn f(v: String) -> Vec<String> {\n    let mut out = Vec::new();\n    out.push(format!("x{v}"));\n    out\n}\n', False),
    ('c9-ts-knex', 'injecao', 'typescript', 'export async function f(req) {\n  return knex("t").orderByRaw(`${req.query.sort} DESC`);\n}\n', True),
    ('c9-ts-knex-bind', 'injecao', 'typescript', 'export async function f(req) {\n  const q = req.query.q;\n  return knex("t").whereRaw("name ILIKE ?", [`%${q}%`]);\n}\n', False),
    ('c9-py-text', 'injecao', 'python', 'from sqlalchemy import text\n\ndef f(session, name):\n    return session.execute(text(f"SELECT * FROM t WHERE n = \'{name}\'"))\n', True),
    ('c9-rs-diesel', 'injecao', 'rust', 'pub fn f(conn: &mut PgConnection, n: String) {\n    diesel::sql_query(format!("DELETE FROM t WHERE n = \'{n}\'")).execute(conn).unwrap();\n}\n', True),
]
R8B_MULTIPLE = [  # segredos R4 across files: (id, files, selected?)
    ('go-alias', {'models/user.go': 'package models\n\ntype User struct {\n\tName string `json:"name"`\n\tPassword string `json:"password"`\n}\n', 'api/h.go': 'package api\n\nimport (\n\t"net/http"\n\t"encoding/json"\n\tm "example.test/app/models"\n)\n\nfunc Get(w http.ResponseWriter, r *http.Request) {\n\tu := m.User{Name: "a"}\n\tjson.NewEncoder(w).Encode(u)\n}\n'}, True),
    ('go-param', {'models/user.go': 'package models\n\ntype User struct {\n\tName string `json:"name"`\n\tPassword string `json:"password"`\n}\n', 'api/h.go': 'package api\n\nimport (\n\t"net/http"\n\t"encoding/json"\n\tdbm "example.test/app/models"\n)\n\nfunc Get(w http.ResponseWriter, u dbm.User) {\n\tjson.NewEncoder(w).Encode(u)\n}\n'}, True),
    ('go-v2', {'models/v2/user.go': 'package models\n\ntype User struct {\n\tName string `json:"name"`\n\tPassword string `json:"password"`\n}\n', 'api/h.go': 'package api\n\nimport (\n\t"net/http"\n\t"encoding/json"\n\t"example.test/app/models/v2"\n)\n\nfunc Get(w http.ResponseWriter, r *http.Request) {\n\tu := models.User{Name: "a"}\n\tjson.NewEncoder(w).Encode(u)\n}\n'}, True),
    ('go-nested', {'models/creds.go': 'package models\n\ntype Creds struct {\n\tSecret string `json:"secret"`\n}\n', 'api/view.go': 'package api\n\nimport dbm "example.test/app/models"\n\ntype View struct {\n\tName string `json:"name"`\n\tC dbm.Creds `json:"c"`\n}\n', 'api/h.go': 'package api\n\nimport (\n\t"net/http"\n\t"encoding/json"\n\t"example.test/app/x"\n)\n\nfunc Get(w http.ResponseWriter, r *http.Request) {\n\tv := View{Name: "a"}\n\tjson.NewEncoder(w).Encode(v)\n}\n'}, True),
    ('go-other-pkg', {'models/user.go': 'package models\n\ntype User struct {\n\tName string `json:"name"`\n\tPassword string `json:"password"`\n}\n', 'other/user.go': 'package other\n\ntype User struct {\n\tName string `json:"name"`\n}\n', 'api/h.go': 'package api\n\nimport (\n\t"net/http"\n\t"encoding/json"\n\to "example.test/app/other"\n)\n\nfunc Get(w http.ResponseWriter, r *http.Request) {\n\tu := o.User{Name: "a"}\n\tjson.NewEncoder(w).Encode(u)\n}\n'}, False),
    ('java-nested', {'src/app/Users.java': 'package app;\n\npublic class Users {\n  public static class Full {\n    public String name;\n    public String password;\n  }\n}\n', 'src/app/Ctl.java': 'package app;\n\n@RestController\nclass Ctl {\n  @GetMapping("/u")\n  public Users.Full get() {\n    Users.Full u = new Users.Full();\n    return ResponseEntity.ok(u);\n  }\n}\n'}, True),
    ('java-allowGetters', {'src/app/U.java': 'package app;\n\n@JsonIgnoreProperties(value = {"password"}, allowGetters = true)\npublic class U {\n  public String name;\n  public String password;\n}\n', 'src/app/Ctl.java': 'package app;\n\n@RestController\nclass Ctl {\n  @GetMapping("/u")\n  public U get() {\n    U u = new U();\n    return ResponseEntity.ok(u);\n  }\n}\n'}, True),
    ('java-ignore-props', {'src/app/U.java': 'package app;\n\n@JsonIgnoreProperties({"password"})\npublic class U {\n  public String name;\n  public String password;\n}\n', 'src/app/Ctl.java': 'package app;\n\n@RestController\nclass Ctl {\n  @GetMapping("/u")\n  public U get() {\n    U u = new U();\n    return ResponseEntity.ok(u);\n  }\n}\n'}, False),
    ('java-ignore-javadoc', {'src/app/U.java': 'package app;\n\npublic class U {\n  public String name;\n  @JsonIgnore\n  /** the hash; never sent */\n  public String password;\n}\n', 'src/app/Ctl.java': 'package app;\n\n@RestController\nclass Ctl {\n  @GetMapping("/u")\n  public U get() {\n    U u = new U();\n    return ResponseEntity.ok(u);\n  }\n}\n'}, False),
]


@pytest.mark.parametrize("ident,lens,language,code,expected", R8B_CASES, ids=[c[0] for c in R8B_CASES])
def test_r8b_probes(ident, lens, language, code, expected):
    assert (lens in _ids(language, code)) is expected


@pytest.mark.parametrize("ident,files,expected", R8B_MULTIPLE, ids=[c[0] for c in R8B_MULTIPLE])
def test_r8b_r4_cases(ident, files, expected):
    assert ("segredos" in _ids_multiple(files)) is expected
