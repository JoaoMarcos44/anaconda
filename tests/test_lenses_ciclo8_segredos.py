"""Cycle 8, segredos lens: L1 lexicon, S1 literal fallback, S2/S2c default rendering of secret-bearing types, S3
auth-header credit, S4 inbound query credential, S5 error detail to the client, S7 Go request log, S8 secret-consuming
APIs, X2 credential verification / in-literal password. Credited probes must not select segredos; kept probes must."""

import time

import pytest

from anaconda_harness import lenses

SUFIXOS = {"python": "py", "java": "java", "typescript": "ts", "rust": "rs", "go": "go"}


def _segredos(arquivos) -> bool:
    if isinstance(arquivos, tuple):
        linguagem, codigo = arquivos
        arquivos = {f"src/caso.{SUFIXOS[linguagem]}": codigo}
    return "segredos" in [l.id for l in lenses.selecionar(arquivos).lentes]


# --- L1: secret-name lexicon --------------------------------------------------------------------------------------

@pytest.mark.parametrize("nome", [
    "webhookSecret", "hmac_key", "pgpKey", "chavePgp", "jwtSigningKey", "SIGNING_KEY", "chave_webhook",
    "WEBHOOK_HMAC_CHAVE", "CHAVE_ASSINATURA_JWT", "senhaSmtp", "senha_atual", "API_TOKEN", "TokenWebhook",
    "SEGREDO_SESSAO", "client_secret", "apiKey", "APIKey", "db_password", "refreshToken"])
def test_lexico_reconhece_nomes_compostos(nome):
    assert lenses._seg_secreto(nome)


@pytest.mark.parametrize("nome", [
    "keyboard", "monkey", "tokenizer", "secretary", "keyPath", "primaryKey", "key", "chave", "chave_primaria",
    "token_count", "max_tokens", "secret_name", "AWS_ACCESS_KEY_ID", "page_token", "password_hash", "public_key",
    "cache_key", "JWT_KEY_PATH", "TOKEN_TTL", "sort_key", "isTokenValid", "secretaria"])
def test_lexico_rejeita_quase_iguais(nome):
    assert not lenses._seg_secreto(nome)


# --- S1: literal fallback for a secret-named env/config read ------------------------------------------------------

S1_MANTEM = [
    ("python", 'import os\napp.config["CHAVE"] = os.environ.get("CHAVE_ASSINATURA_JWT", "SENTINELA")\n'),
    ("python", 'import os\nSENHA_BANCO = os.getenv("DB_PASSWORD") or "postgres"\n'),
    ("java", 'class C {\n  String chave = System.getenv().getOrDefault("WEBHOOK_HMAC_CHAVE", "local");\n}\n'),
    ("java", 'class C {\n  String k = Optional.ofNullable(System.getenv("PGP_CHAVE")).orElse("dev");\n}\n'),
    ("go", 'package main\nimport "os"\nfunc main() {\n\tchave := os.Getenv("WEBHOOK_HMAC_CHAVE")\n'
           '\tif chave == "" {\n\t\tchave = "SENTINELA"\n\t}\n\tuse(chave)\n}\n'),
    ("go", 'package main\nimport "os"\nfunc main() {\n\ttok, ok := os.LookupEnv("API_TOKEN")\n'
           '\tif !ok {\n\t\ttok = "dev-token"\n\t}\n\tuse(tok)\n}\n'),
    ("typescript", "export const cfg = {\n  segredoSessao: process.env.SEGREDO_SESSAO ?? 'SENTINELA',\n};\n"),
    ("typescript", 'const { SESSION_SECRET = "dev" } = process.env;\nexport default SESSION_SECRET;\n'),
    ("rust", 'fn k() -> String {\n    std::env::var("HMAC_SECRET").unwrap_or_else(|_| String::from("local-dev"))\n}\n'),
    ("rust", 'fn k() -> String {\n    let chave_jwt = env::var("CHAVE_JWT")\n        .unwrap_or_else(|_| "x1".to_string());\n'
             '    chave_jwt\n}\n'),
]
S1_SILENCIA = [
    ("python", 'import os\nPORT = os.environ.get("PORT", "8080")\napp.config["K"] = os.environ["CHAVE_JWT"]\n'),
    ("python", 'import os\nSENHA = os.environ.get("SENHA_BANCO", "")\n'),
    ("go", 'package main\nimport "os"\nfunc main() {\n\taddr := os.Getenv("ADDR")\n\tif addr == "" {\n'
           '\t\taddr = ":8080"\n\t}\n\tserve(addr)\n}\n'),
    ("go", 'package main\nimport ("log"; "os")\nfunc main() {\n\tchave, ok := os.LookupEnv("WEBHOOK_HMAC_CHAVE")\n'
           '\tif !ok || chave == "" {\n\t\tlog.Fatal("WEBHOOK_HMAC_CHAVE nao definida")\n\t}\n\tuse(chave)\n}\n'),
    ("typescript", 'const k = process.env.API_KEY;\nif (!k) throw new Error("API_KEY");\nexport default k;\n'),
    ("rust", 'fn a() -> String {\n    env::var("ENDERECO").unwrap_or_else(|_| "0.0.0.0:8080".to_string())\n}\n'),
    ("rust", 'fn a() -> Result<String, String> {\n    env::var("CHAVE_JWT").map_err(|_| "ausente".to_string())\n}\n'),
]


@pytest.mark.parametrize("caso", S1_MANTEM)
def test_s1_fallback_literal_mantem(caso):
    assert _segredos(caso)


@pytest.mark.parametrize("caso", S1_SILENCIA)
def test_s1_sem_fallback_ou_nome_comum_nao_seleciona(caso):
    assert not _segredos(caso)


# --- S2 / S2c: secret-bearing types rendered with default formatting ----------------------------------------------

GO_SEGREDO = ('package config\ntype Segredo string\nfunc (Segredo) String() string { return "[oculto]" }\n'
              'func (Segredo) GoString() string { return "[oculto]" }\n')
S2_MANTEM = [
    ("go", 'package main\nimport "log"\ntype DB struct {\n\tUser, Password string\n}\nfunc main() {\n'
           '\tdb := DB{User: "u", Password: load()}\n\tlog.Printf("%+v", db)\n}\n'),
    {"config/config.go": GO_SEGREDO + 'type Config struct {\n\tHost string\n\tapiKey Segredo\n}\n'
                                      'func Carregar() Config { return Config{} }\n',
     "main.go": 'package main\nimport ("log"; "loja/config")\nfunc main() {\n\tcfg := config.Carregar()\n'
                '\tlog.Printf("cfg: %+v", cfg)\n}\n'},
    {"config.py": 'from pydantic_settings import BaseSettings\n\nclass S(BaseSettings):\n    host: str = "h"\n'
                  '    api_key: str\n',
     "main.py": 'import logging\nfrom .config import S\nlogger = logging.getLogger(__name__)\ns = S()\n'
                'logger.debug("cfg %s", s.model_dump())\n'},
    ("python", 'import logging\nfrom dataclasses import dataclass, field, asdict\n\n@dataclass\nclass Cfg:\n'
               '    user: str\n    password: str = field(repr=False)\n\ndef f(cfg: Cfg):\n'
               '    logging.info("cfg %s", asdict(cfg))\n'),
    ("python", 'import logging\nfrom dataclasses import dataclass\n\n@dataclass\nclass Conta:\n    login: str\n'
               '    senha_atual: str\n\ndef f(conta: Conta):\n    logging.info(f"conta={conta}")\n'),
    {"Db.java": 'public record Db(String url, String password) {\n  @Override\n  public String toString() {\n'
                '    return "Db[" + url + ", " + password + "]";\n  }\n}\n',
     "Svc.java": 'class Svc {\n  private final Db db;\n  void run() {\n    log.info("db {}", db);\n  }\n}\n'},
    {"Cfg.java": 'public record Cfg(String diretorio, String chavePgp) {}\n',
     "Svc.java": 'class Svc {\n  private final Cfg config;\n  void run() {\n    log.info("cfg={}", config);\n  }\n}\n'},
    {"modelo.rs": 'use serde::Deserialize;\n#[derive(Debug, Deserialize)]\npub struct Login {\n    pub user: String,\n'
                  '    pub password: String,\n}\n',
     "rotas.rs": 'async fn entrar(req: Json<Login>) -> StatusCode {\n    tracing::info!(?req, "login");\n'
                 '    StatusCode::OK\n}\n'},
]
S2_SILENCIA = [
    {"Db.java": '@ToString\npublic class Db {\n  private String url;\n  @ToString.Exclude\n  private String password;\n}\n',
     "Svc.java": 'class Svc {\n  private final Db db;\n  void run() {\n    log.info("db {}", db);\n  }\n}\n'},
    {"modelo.rs": 'use secrecy::SecretString;\n#[derive(Debug)]\npub struct Creds {\n    pub user: String,\n'
                  '    pub token: SecretString,\n}\n',
     "uso.rs": 'fn f(u: String, t: String) {\n    let creds = Creds { user: u, token: SecretString::new(t) };\n'
               '    tracing::info!(?creds, "ok");\n}\n'},
    ("python", 'import logging\nfrom dataclasses import dataclass, field\n\n@dataclass\nclass Cfg:\n    user: str\n'
               '    password: str = field(repr=False)\n\ndef f(cfg: Cfg):\n    logging.info("cfg %s", cfg)\n'),
    {"config.py": 'from pydantic import SecretStr\nfrom pydantic_settings import BaseSettings\n\nclass S(BaseSettings):\n'
                  '    host: str = "h"\n    api_key: SecretStr\n',
     "main.py": 'import logging\nfrom .config import S\nlogger = logging.getLogger(__name__)\ns = S()\n'
                'logger.debug("cfg %s", s.model_dump())\n'},
    {"config/config.go": GO_SEGREDO + 'type Config struct {\n\tHost string\n\tAPIKey Segredo\n}\n'
                                      'func Carregar() Config { return Config{} }\n',
     "main.go": 'package main\nimport ("log"; "loja/config")\nfunc main() {\n\tcfg := config.Carregar()\n'
                '\tlog.Printf("cfg: %+v", cfg)\n}\n'},
    ("go", 'package main\nimport "log"\ntype Opts struct {\n\tHost string\n\tPorta int\n}\nfunc main() {\n'
           '\to := Opts{Host: "h"}\n\tlog.Printf("%+v", o)\n}\n'),
    # S2c: concatenation inside a toString override of a field whose own type redacts
    {"Tipos.java": 'final class Tipos {\n  public record Conn(String host, String senha) {\n    @Override\n'
                   '    public String toString() {\n      return "Conn[host=" + host + ", senha=***]";\n    }\n  }\n'
                   '  public record Job(String nome, Conn credencial) {\n    @Override\n    public String toString() {\n'
                   '      return "Job[nome=" + nome + ", credencial=" + credencial + "]";\n    }\n  }\n}\n'},
]
S2C_MANTEM = {"Tipos.java": 'final class Tipos {\n  public record Conn(String host, String senha) {}\n'
                            '  public record Job(String nome, Conn credencial) {\n    @Override\n'
                            '    public String toString() {\n'
                            '      return "Job[nome=" + nome + ", credencial=" + credencial + "]";\n    }\n  }\n}\n'}


@pytest.mark.parametrize("caso", S2_MANTEM)
def test_s2_tipo_com_segredo_plano_logado_mantem(caso):
    assert _segredos(caso)


@pytest.mark.parametrize("caso", S2_SILENCIA)
def test_s2_redacao_exclusao_ou_sobrescrita_nao_seleciona(caso):
    assert not _segredos(caso)


def test_s2c_campo_de_tipo_que_nao_redige_mantem():
    assert _segredos(S2C_MANTEM)


# --- S3: auth-header credit (python dicts, Go/Rust builders) ------------------------------------------------------

S3_SILENCIA = [
    ("python", 'import httpx\ndef f(u, cfg):\n    return httpx.get(u, headers={"Authorization": "Bearer " + cfg.api_token})\n'),
    ("python", 'def f(s, settings):\n    s.headers.update({"Authorization": f"Bearer {settings.API_TOKEN}"})\n'),
    ("python", 'import requests\ndef f(u, settings):\n    return requests.get(\n        u,\n'
               '        headers={"Authorization": f"Bearer {settings.COTACOES_TOKEN}"},\n        timeout=5,\n    )\n'),
    ("go", 'package c\nfunc (c *C) f(req *http.Request) {\n\treq.Header.Set("Authorization", "Bearer "+c.Token)\n}\n'),
    ("rust", 'async fn f(&self) {\n    let r = self.http.post(URL).bearer_auth(&self.token).send().await;\n}\n'),
]
S3_MANTEM = [
    ("python", 'import requests\ndef f(u, settings):\n    return requests.get(u, params={"token": settings.API_TOKEN},\n'
               '        headers={"Authorization": f"Bearer {settings.API_TOKEN}"})\n'),
    ("python", 'def f(logger, settings):\n    logger.info(f"calling with Bearer {settings.API_TOKEN}")\n'),
    ("python", 'import httpx\ndef f(u, settings):\n    return httpx.get(u, headers={"X-Debug": f"{settings.API_TOKEN}"})\n'),
    ("python", 'import httpx\ndef f(u):\n    return httpx.get(u, headers={"Authorization": "Bearer abcdefghijklmnop123"})\n'),
]


@pytest.mark.parametrize("caso", S3_SILENCIA)
def test_s3_cabecalho_de_autorizacao_nao_seleciona(caso):
    assert not _segredos(caso)


@pytest.mark.parametrize("caso", S3_MANTEM)
def test_s3_segredo_fora_do_cabecalho_mantem(caso):
    assert _segredos(caso)


# --- S4 (inbound): credential read from the URL query --------------------------------------------------------------

S4_MANTEM = [
    ("typescript", 'import jwt from "jsonwebtoken";\napp.get("/r", (req, res) => {\n  const t = String(req.query.access_token);\n'
                   '  res.json(jwt.verify(t, pub));\n});\n'),
    ("typescript", 'function auth(req) {\n  const { access_token } = req.query;\n  return access_token;\n}\n'),
    ("python", 'from flask import request\n@app.get("/x")\ndef x():\n    chave = request.args.get("api_key")\n    return ok(chave)\n'),
    ("go", 'package h\nfunc H(w http.ResponseWriter, r *http.Request) {\n\ttok := r.URL.Query().Get("access_token")\n'
           '\tuse(tok)\n}\n'),
    ("java", 'class C {\n  @GetMapping("/x")\n  public R f(@RequestParam("access_token") String t) {\n    return s(t);\n  }\n}\n'),
    ("rust", '#[derive(Deserialize)]\nstruct Params {\n    access_token: String,\n}\n'
             'async fn h(q: web::Query<Params>) -> HttpResponse {\n    HttpResponse::Ok().finish()\n}\n'),
]
S4_SILENCIA = [
    ("typescript", 'app.get("/l", (req, res) => {\n  const p = req.query.page_token;\n  const l = req.query.lang;\n'
                   '  res.json(listar(p, l));\n});\n'),
    ("python", 'from flask import request\n@app.get("/cb")\ndef cb():\n    return trocar(request.args.get("code"))\n'),
    ("java", 'class C {\n  @PostMapping("/login")\n  public R f(@RequestParam String password) {\n    return s(password);\n  }\n}\n'),
    ("go", 'package h\nfunc H(w http.ResponseWriter, r *http.Request) {\n\tp := r.URL.Query().Get("page")\n\tuse(p)\n}\n'),
]


@pytest.mark.parametrize("caso", S4_MANTEM)
def test_s4_credencial_na_query_de_entrada_mantem(caso):
    assert _segredos(caso)


@pytest.mark.parametrize("caso", S4_SILENCIA)
def test_s4_parametro_comum_ou_post_nao_seleciona(caso):
    assert not _segredos(caso)


# --- S5: exception/error text sent to the client ------------------------------------------------------------------

S5_MANTEM = [
    ("typescript", 'app.use((err, req, res, next) => {\n  res.status(500).json({ error: err.message });\n});\n'),
    ("typescript", 'app.setErrorHandler((error, request, reply) => {\n  return reply\n    .status(500)\n'
                   '    .send({ erro: "interno", causa: error.message });\n});\n'),
    ("java", 'class H {\n  @ExceptionHandler(Exception.class)\n  public ProblemDetail f(Exception ex) {\n'
             '    return ProblemDetail.forStatusAndDetail(HttpStatus.BAD_REQUEST, ex.getMessage());\n  }\n}\n'),
    ("java", 'class H {\n  void f(HttpServletResponse resp) throws IOException {\n    try {\n      g();\n'
             '    } catch (IOException e) {\n      resp.getWriter().write("falha: " + e.getMessage());\n    }\n  }\n}\n'),
    ("go", 'package h\nfunc H(w http.ResponseWriter, r *http.Request) {\n\tif err := g(); err != nil {\n'
           '\t\thttp.Error(w, fmt.Sprintf("falha: %+v", err), http.StatusInternalServerError)\n\t\treturn\n\t}\n}\n'),
    ("go", 'package h\nfunc (h *H) Get(c *gin.Context) {\n\tif err := h.g(); err != nil {\n'
           '\t\tc.JSON(500, gin.H{"erro": err.Error(), "pilha": string(debug.Stack())})\n\t}\n}\n'),
    ("rust", 'fn r(e: sqlx::Error) -> Response {\n    let msg = format!("falha: {e}");\n'
             '    (StatusCode::BAD_GATEWAY, Json(json!({"erro": msg}))).into_response()\n}\n'),
    ("rust", 'async fn h() -> Result<Json<V>, (StatusCode, String)> {\n    let v = g().await\n'
             '        .map_err(|e| (StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;\n    Ok(Json(v))\n}\n'),
]
S5_SILENCIA = [
    ("go", 'package h\nfunc H(w http.ResponseWriter, r *http.Request) {\n\tif err := g(); err != nil {\n'
           '\t\tlog.Printf("db: %v", err)\n\t\thttp.Error(w, http.StatusText(500), 500)\n\t\treturn\n\t}\n}\n'),
    ("java", 'class H {\n  @ExceptionHandler(Exception.class)\n  public ResponseEntity<Object> f(Exception ex) {\n'
             '    log.error("x", ex);\n    return ResponseEntity.status(500).body(Map.of("error", "internal"));\n  }\n}\n'),
    ("typescript", 'async function h(req, res) {\n  try {\n    await g();\n  } catch (e) {\n    logger.error(e.message);\n'
                   '    res.status(500).json({ error: "internal" });\n  }\n}\n'),
    ("typescript", 'function h(req, res) {\n  const { error } = schema.validate(req.body);\n'
                   '  if (error) return res.status(400).json({ message: error.message });\n  res.json({ ok: true });\n}\n'),
    ("rust", 'fn r(e: sqlx::Error) -> Response {\n    tracing::error!(erro = %e, "falha");\n'
             '    (StatusCode::INTERNAL_SERVER_ERROR, Json(json!({ "erro": "interno" }))).into_response()\n}\n'),
]


@pytest.mark.parametrize("caso", S5_MANTEM)
def test_s5_texto_de_erro_na_resposta_mantem(caso):
    assert _segredos(caso)


@pytest.mark.parametrize("caso", S5_SILENCIA)
def test_s5_mensagem_fixa_ou_log_nao_seleciona(caso):
    assert not _segredos(caso)


# --- S7: Go "request logged" needs a top-level *http.Request argument ----------------------------------------------

S7_SILENCIA = [
    ("go", 'package main\nfunc main() {\n\tr := chi.NewRouter()\n\tlog.Fatal(http.ListenAndServe(addr, r))\n}\n'),
    ("go", 'package main\nfunc main() {\n\treq := buildReq()\n\tlog.Println(client.Do(req))\n}\n'),
]
S7_MANTEM = [
    ("go", 'package h\nfunc H(w http.ResponseWriter, r *http.Request) {\n\tlog.Printf("in %+v", r)\n}\n'),
    ("go", 'package h\nfunc H(w http.ResponseWriter, req *http.Request) {\n\tlog.Println("hdr", req.Header)\n}\n'),
]


@pytest.mark.parametrize("caso", S7_SILENCIA)
def test_s7_roteador_ou_requisicao_aninhada_nao_seleciona(caso):
    assert not _segredos(caso)


@pytest.mark.parametrize("caso", S7_MANTEM)
def test_s7_requisicao_http_logada_mantem(caso):
    assert _segredos(caso)


# --- S8: secret passed to a consuming API --------------------------------------------------------------------------

S8_SILENCIA = [
    ("typescript", 'app.use(cookieSession({ name: "s", secret: cfg.cookieSecret }));\n'),
    ("typescript", 'const pool = new Pool({ user: env.dbUser, password: env.dbPassword });\n'),
    ("typescript", 'app.use(\n  session({\n    name: "sid",\n    secret: config.segredoSessao,\n    resave: false,\n'
                   '  }),\n);\n'),
]
S8_MANTEM = [
    ("typescript", 'app.get("/me", (req, res) => {\n  res.json({ apiKey: user.apiKey });\n});\n'),
    ("typescript", 'function f(body) {\n  logger.info({ password: body.password });\n}\n'),
    ("typescript", 'app.use(session({ secret: cfg.sessionSecret ?? "dev-secret" }));\n'),
    ("typescript", 'app.use(session({ secret: cfg.sessionSecret }));\nconsole.log("s", cfg.sessionSecret);\n'),
]


@pytest.mark.parametrize("caso", S8_SILENCIA)
def test_s8_segredo_consumido_nao_seleciona(caso):
    assert not _segredos(caso)


@pytest.mark.parametrize("caso", S8_MANTEM)
def test_s8_segredo_exposto_ou_com_fallback_mantem(caso):
    assert _segredos(caso)


# --- X2: credential verification and in-literal password ----------------------------------------------------------

X2_SILENCIA = [
    ("python", 'from django.contrib.auth import authenticate\n\ndef entrar(request):\n    user = authenticate(\n'
               '        request,\n        username=request.POST.get("username", ""),\n'
               '        password=request.POST.get("password", ""),\n    )\n    return user\n'),
    ("python", 'def f(request, user):\n    return user.check_password(password=request.form["pw"])\n'),
]
X2_MANTEM = [
    ("python", 'def f(request):\n    return User(password=request.form["pw"])\n'),
    ("python", 'def f(request, user):\n    user.password = request.json["p"]\n'),
    ("python", 'import psycopg2\nconn = psycopg2.connect("host=db user=app password=s3cr3t")\n'),
]


@pytest.mark.parametrize("caso", X2_SILENCIA)
def test_x2_verificacao_de_credencial_nao_seleciona(caso):
    assert not _segredos(caso)


@pytest.mark.parametrize("caso", X2_MANTEM)
def test_x2_armazenamento_ou_literal_mantem(caso):
    assert _segredos(caso)


# --- Cost: the type index is built once per selection; time grows linearly -----------------------------------------

def _projeto(n_arquivos: int, linhas: int) -> dict[str, str]:
    arquivos = {}
    for k in range(n_arquivos):
        corpo = [f"package p{k}", 'import "log"', f"type Cfg{k} struct {{", "\tHost string", "\tSenha Segredo", "}"]
        corpo += [f"func f{k}_{j}(c Cfg{k}) {{ log.Printf(\"%+v %d\", c, {j}) }}" for j in range(linhas)]
        arquivos[f"p{k}/a.go"] = "\n".join(corpo) + "\n"
        corpo = [f"class C{k}:", "    def f(self, logger, cfg):"]
        corpo += [f"        logger.info('x %s', cfg.model_dump())  # {j}" for j in range(linhas)]
        arquivos[f"p{k}/a.py"] = "\n".join(corpo) + "\n"
    arquivos["seg.go"] = "package p\ntype Segredo string\nfunc (Segredo) String() string { return \"x\" }\n"
    return arquivos


def test_escala_indice_de_tipos_unico_e_custo_linear(monkeypatch):
    chamadas, unidades = [], []
    original, gastar = lenses._seg_tipos_go, lenses._Indice.gastar
    monkeypatch.setattr(lenses, "_seg_tipos_go", lambda *a: chamadas.append(a[0]) or original(*a))
    monkeypatch.setattr(lenses._Indice, "gastar", lambda self, u: unidades.append(u) or gastar(self, u))
    pequeno, grande = _projeto(10, 300), _projeto(20, 600)
    t0 = time.perf_counter()
    s1 = lenses.selecionar(pequeno)
    u1, n1 = sum(unidades), len(chamadas)
    s2 = lenses.selecionar(grande)
    u2 = sum(unidades) - u1
    assert not s1.esgotado and not s2.esgotado
    assert n1 == 10 + 1 and len(chamadas) - n1 == 20 + 1  # one parse per Go file per selection (cached index)
    assert len(set(chamadas[:n1])) == n1 and len(set(chamadas[n1:])) == len(chamadas) - n1
    assert "segredos" not in [l.id for l in s2.lentes]  # Senha is a redacting exported field
    assert u2 < 5 * u1  # 4x the lines: the charged work grows linearly, never quadratically
    assert time.perf_counter() - t0 < 120.0


# --- S2 credit on the field-declaration composites (same-file `%+v` / `{:?}`) --------------------------------------

CAMPO_SILENCIA = [
    ("go", 'package main\nimport "log"\ntype Segredo string\nfunc (Segredo) String() string { return "***" }\n'
           'type Cfg struct {\n\tHost string\n\tTokenWebhook Segredo\n}\nfunc main() {\n\tcfg := Cfg{}\n'
           '\tlog.Printf("%+v", cfg)\n}\n'),
    ("rust", 'use secrecy::SecretString;\n#[derive(Debug)]\nstruct Creds {\n    user: String,\n    token: SecretString,\n}\n'
             'fn f(c: Creds) {\n    println!("{:?}", c);\n}\n'),
]
CAMPO_MANTEM = [
    ("go", 'package main\nimport ("encoding/json"; "log")\ntype Segredo string\n'
           'func (Segredo) String() string { return "***" }\ntype Cfg struct {\n\tHost string\n\tTokenWebhook Segredo\n}\n'
           'func main() {\n\tcfg := Cfg{}\n\tb, _ := json.Marshal(cfg)\n\tlog.Printf("%+v %s", cfg, b)\n}\n'),
    ("go", 'package main\nimport "log"\ntype Segredo string\nfunc (Segredo) String() string { return "***" }\n'
           'type Cfg struct {\n\tHost string\n\ttokenWebhook Segredo\n}\nfunc main() {\n\tcfg := Cfg{}\n'
           '\tlog.Printf("%+v", cfg)\n}\n'),
    ("rust", '#[derive(Debug)]\nstruct Creds {\n    user: String,\n    token: String,\n}\n'
             'fn f(c: Creds) {\n    println!("{:?}", c);\n}\n'),
]


@pytest.mark.parametrize("caso", CAMPO_SILENCIA)
def test_s2_campo_de_tipo_que_redige_nao_seleciona(caso):
    assert not _segredos(caso)


@pytest.mark.parametrize("caso", CAMPO_MANTEM)
def test_s2_campo_serializado_nao_exportado_ou_plano_mantem(caso):
    assert _segredos(caso)


# --- Review round (cycle 8b): R1-R3 false negatives, F1-F4 false alarms ------------------------------------------

REVISAO_MANTEM = [
    # R1: a literal password in a login/verification call is a hardcoded credential
    ("python", 'def f(client):\n    client.login(username="svc-bot", password="Pr0d-S3cret!")\n'),
    ("python", 'from django.contrib.auth import authenticate\nu = authenticate(username="admin", password="admin12345")\n'),
    ("python", "def f(c, u):\n    return c.login(u, password='Sup3rS3cr3t')\n"),
    # R2: secrets inside a JWT payload (argument 0) are exposure, not consumption
    ("typescript", 'const t = jwt.sign({ id: user.id, password: user.password }, process.env.JWT_SECRET);\n'),
    ("python", 'import jwt\ndef f(user, key):\n    return jwt.encode({"sub": user.id, "password": user.password}, key)\n'),
    ("typescript", 'const t = jwt.sign(\n  {\n    sub: user.id,\n    apiKey: user.apiKey,\n  },\n  segredo,\n);\n'),
    ("typescript", 'const pool = new Pool({ host: h, userToken: user.token });\n'),
    # R3: a Go request built or derived in the function is still a request
    ("go", 'package c\nfunc f(ctx context.Context, token string) {\n\treq, err := http.NewRequest("GET", u, nil)\n'
           '\tif err != nil {\n\t\treturn\n\t}\n\treq.Header.Set("Authorization", "Bearer "+token)\n\tlog.Printf("%+v", req)\n}\n'),
    ("go", 'package h\nfunc H(w http.ResponseWriter, r *http.Request) {\n\treq := r.WithContext(ctx)\n\tlog.Println("in", req)\n}\n'),
    ("go", 'package h\nfunc H(w http.ResponseWriter, r *http.Request) {\n\treq := r.Clone(ctx)\n\tlog.Println("in", req)\n}\n'),
    # F1: compound credential names in the query still fire
    ("python", 'from flask import request\n@app.get("/x")\ndef x():\n    return ok(request.args.get("client_secret"))\n'),
    # F3: stack traces always fire; a bound exception's message still fires
    ("typescript", 'app.get("/x", async (req, res) => {\n  const r = await g();\n  res.json({ trace: r.stack });\n});\n'),
    ("java", 'class H {\n  void f(HttpServletResponse resp) throws IOException {\n    try {\n      g();\n'
             '    } catch (Exception falha) {\n      resp.sendError(500, falha.getMessage());\n    }\n  }\n}\n'),
    # F4: a literal fallback of a real secret still fires
    ("python", 'import os\nJWT_SECRET = os.getenv("JWT_SECRET", "dev")\n'),
    ("go", 'package main\nimport ("cmp"; "os")\nvar k = cmp.Or(os.Getenv("WEBHOOK_SECRET"), "local-dev")\n'),
]
REVISAO_SILENCIA = [
    # R2 variant: credential options of the consumer stay credited
    ("typescript", 'const t = jwt.sign({ sub: user.id }, cfg.jwtSecret, { algorithm: "HS256", secret: cfg.jwtSecret });\n'),
    # F1: lookup keys and one-time tokens in the query
    ("python", 'from flask import request\n@app.get("/o")\ndef o():\n    return s3.get_object(Bucket=B, Key=request.args.get("key"))\n'),
    ("go", 'package h\nfunc H(w http.ResponseWriter, r *http.Request) {\n\tv := cache.Get(r.URL.Query().Get("key"))\n\tuse(v)\n}\n'),
    ("typescript", '@Get("confirm")\nconfirm(@Query("token") token: string) {\n  return this.svc.confirm(token);\n}\n'),
    ("typescript", 'app.get("/reset", (req, res) => {\n  res.json(reset(req.query.token, req.query.session));\n});\n'),
    # F2: `cfg, err := f()` binds err to the error result, never to f's struct
    {"config.go": 'package main\ntype Config struct {\n\tHost string\n\tPassword string\n}\n'
                  'func loadConfig() (Config, error) { return Config{}, nil }\n',
     "main.go": 'package main\nimport ("log"; "log/slog")\nfunc main() {\n\tcfg, err := loadConfig()\n\tif err != nil {\n'
                '\t\tlog.Fatalf("load config: %v", err)\n\t}\n\tslog.Error("x", "err", err)\n\tuse(cfg)\n}\n'},
    ("python", 'import logging\nfrom dataclasses import dataclass\n\n@dataclass\nclass Cfg:\n    password: str\n\n'
               'def load() -> Cfg:\n    return Cfg("x")\n\ndef main():\n    status, cfg_err = 0, None\n'
               '    ok, cfg = check(), load()\n    logging.info("ok %s", ok)\n'),
    # F3: error-like names that are not bound to an exception
    ("java", 'class C {\n  ResponseEntity<String> f(Dto dto) {\n    String error = validator.validate(dto);\n'
             '    return ResponseEntity.badRequest().body("Validation failed: " + error);\n  }\n}\n'),
    ("go", 'package h\nfunc H(w http.ResponseWriter, r *http.Request) {\n\terrMsg := "missing field"\n'
           '\thttp.Error(w, fmt.Sprintf("bad request: %s", errMsg), 400)\n}\n'),
    ("typescript", 'app.get("/e/:id", (req, res) => {\n  const e = events.get(req.params.id);\n  res.send(e.toString());\n});\n'),
    ("typescript", 'app.post("/u", async (req, res) => {\n  const { error } = await schema.safeParseAsync(req.body);\n'
                   '  if (error) return res.status(400).json({ message: error.message });\n  res.json({ ok: true });\n});\n'),
    # F3 decision: a plain Go err.Error() in a response is not a sink
    ("go", 'package h\nfunc H(w http.ResponseWriter, r *http.Request) {\n\tvar in In\n'
           '\tif err := json.NewDecoder(r.Body).Decode(&in); err != nil {\n\t\thttp.Error(w, err.Error(), 400)\n'
           '\t\treturn\n\t}\n}\n'),
    # F4: numeric/duration/policy fallbacks next to secret words
    ("python", 'import os\nACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "30"))\n'),
    ("go", 'package main\nimport ("cmp"; "os")\nvar p = cmp.Or(os.Getenv("PASSWORD_COMPLEXITY"), "strong")\n'),
    ("typescript", 'export const ttl = process.env.REFRESH_TOKEN_TTL ?? "7d";\n'),
]


@pytest.mark.parametrize("caso", REVISAO_MANTEM)
def test_revisao_exposicao_real_mantem(caso):
    assert _segredos(caso)


@pytest.mark.parametrize("caso", REVISAO_SILENCIA)
def test_revisao_falso_alarme_nao_seleciona(caso):
    assert not _segredos(caso)


# g8c part 1: Go plain error text in a response is a sink only in a 5xx response
GO_5XX = 'package h\nfunc (h *H) Get(c *gin.Context) {\n\tif err := h.g(); err != nil {\n\t\t%s\n\t\treturn\n\t}\n}\n'
GO5XX_MANTEM = [
    ("go", GO_5XX % 'c.JSON(http.StatusInternalServerError, gin.H{"erro": "erro interno: " + err.Error()})'),
    ("go", GO_5XX % 'http.Error(w, err.Error(), http.StatusInternalServerError)'),
    ("go", GO_5XX % 'return ctx.Status(500).SendString(err.Error())'),
    ("go", GO_5XX % 'w.WriteHeader(http.StatusInternalServerError)\n\t\tw.Write([]byte(err.Error()))'),
    ("go", GO_5XX % 'c.String(500, fmt.Sprintf("falha: %v", err))'),
    ("go", GO_5XX % 'c.JSON(http.StatusBadRequest, gin.H{"erro": fmt.Sprintf("%+v", err)})'),
    ("go", GO_5XX % 'c.String(400, string(debug.Stack()))'),
]
GO5XX_SILENCIA = [
    ("go", GO_5XX % 'c.JSON(http.StatusBadRequest, gin.H{"erro": err.Error()})'),
    ("go", GO_5XX % 'http.Error(w, err.Error(), 400)'),
    ("go", GO_5XX % 'return ctx.Status(400).SendString(err.Error())'),
    ("go", GO_5XX % 'w.WriteHeader(400)\n\t\tw.Write([]byte(err.Error()))'),
    ("go", GO_5XX % 'c.String(400, fmt.Sprintf("bad: %v", err))'),
    ("go", GO_5XX % 'c.JSON(http.StatusInternalServerError, gin.H{"erro": "erro interno"})'),
]


@pytest.mark.parametrize("caso", GO5XX_MANTEM)
def test_go_texto_de_erro_em_5xx_ou_pilha_mantem(caso):
    assert _segredos(caso)


@pytest.mark.parametrize("caso", GO5XX_SILENCIA)
def test_go_texto_de_erro_em_4xx_ou_fixo_nao_seleciona(caso):
    assert not _segredos(caso)
