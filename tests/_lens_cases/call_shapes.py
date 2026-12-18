"""Cycle 8 call and receiver cases."""


# ---- Cycle 8 fix round (synthetic, fake data, example.test). Each probe: (lens, files, kept). ----
CALL_SHAPES: dict = {}

# Items 1-3: Go helper FN (P1 statement), qualifier receivers, ssrf URL argument only
GOH_I = 'package h\n\nimport (\n\t"database/sql"\n\t"fmt"\n\t"net/http"\n\t"strings"\n)\n\ntype H struct{ DB *sql.DB }\n\n'
GOF_I = ('func (h *H) Find(w http.ResponseWriter, r *http.Request) {\n\tv := r.URL.Query().Get("v")\n'
         '\tif !strings.%s(v, "@") { http.Error(w, "x", 400); return }\n'
         '\tq := "SELECT a FROM t WHERE d IS NULL AND " +\n\t\tclause("lower(b)", v)\n'
         '\trows, err := h.DB.QueryContext(r.Context(), q)\n\t_ = rows\n\t_ = err\n}\n')
CL_I = 'func clause(col, v string) string { return fmt.Sprintf("%%s = \'%%s\'", col, %s) }\n\n'
CALL_SHAPES.update({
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
CALL_SHAPES.update({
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

# P4: env/config reads are operator data (caminho/ssrf targets only; SKEPTIC_3E "1-getenv" keeps SQL judged)
CALL_SHAPES.update({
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
    body = "".join(f'    + " AND a{k} = 1"\n' for k in range(n))
    return {"src/r.ts": 'import { Pool } from "pg";\nconst pool = new Pool();\n\nexport async function h(req: any) {\n'
            '  const sql = "SELECT * FROM t"\n    + " WHERE id = $1"\n' + body +
            '    + " AND name = \'"\n    + req.query.n\n    + "\'";\n  return pool.query(sql, [req.params.id]);\n}\n'}


def _java_ra(n: int) -> dict:
    body = "".join(f'            + " AND a{k} = 1"\n' for k in range(n))
    return {"src/R.java": 'import java.sql.*;\nimport javax.servlet.http.*;\n\nclass R {\n    ResultSet f(HttpServletRequest req, Connection conn) throws SQLException {\n'
            '        String sql = "SELECT * FROM t"\n            + " WHERE id = ?"\n' + body +
            '            + " AND name = \'"\n            + req.getParameter("n")\n            + "\'";\n'
            '        PreparedStatement ps = conn.prepareStatement(sql);\n        return ps.executeQuery();\n    }\n}\n'}


CALL_SHAPES.update({f"Ra-{l}-{n}": ("injecao", f(n), True) for l, f in (("ts", _ts_ra), ("java", _java_ra)) for n in (11, 20, 40)})
CALL_SHAPES["Ra-ts-curto-seguro"] = ("injecao", {"src/r.ts": 'import { Pool } from "pg";\nconst pool = new Pool();\n\nexport async function h(req: any) {\n'
  '  const sql = "SELECT * FROM t"\n' + "".join(f'    + " AND a{k} = 1"\n' for k in range(20)) + '    + " AND id = $1";\n  return pool.query(sql, [req.params.id]);\n}\n'}, False)

# R-b: Go raw string / TS template constants spanning lines
GO_RB = 'package u\n\nimport (\n\t"database/sql"\n\t"net/http"\n)\n\nvar db *sql.DB\n\nconst %s = `\nSELECT *\nFROM users\nWHERE id = $1`\n\nfunc H(w http.ResponseWriter, r *http.Request) {\n\trows, err := db.Query(%s, r.URL.Query().Get("id"))\n\t_ = rows\n\t_ = err\n}\n'
TS_RB = 'import { Pool } from "pg";\nconst pool = new Pool();\nconst %s = `\n  SELECT *\n  FROM users\n  WHERE id = $1`;\n\nexport async function h(req: any) {\n  return pool.query(%s, [req.query.id]);\n}\n'
CALL_SHAPES.update({
 "Rb+go-raw-maiusc": ("injecao", {"u/u.go": GO_RB % ("GET_USER", "GET_USER")}, False),
 "Rb+go-raw-minusc": ("injecao", {"u/u.go": GO_RB % ("getUser", "getUser")}, False),
 "Rb+ts-template-maiusc": ("injecao", {"src/u.ts": TS_RB % ("GET_USER", "GET_USER")}, False),
 "Rb-go-raw-sprintf-dado": ("injecao", {"u/u.go": GO_RB.replace("WHERE id = $1", "ORDER BY %%s").replace('import (', 'import (\n\t"fmt"').replace("db.Query(%s, r.URL.Query().Get(\"id\"))", "db.Query(fmt.Sprintf(%s, r.URL.Query().Get(\"o\")))") % ("GET_USER", "GET_USER")}, True),
 "Rb-go-raw-rebound-var": ("injecao", {"u/u.go": GO_RB.replace("const %s = `", "var %s = `").replace("func H(", "func Set(r *http.Request) { GET_USER = r.FormValue(\"q\") }\n\nfunc H(") % ("GET_USER", "GET_USER")}, True),
})

# FA1 location-derived constants (caminho), FA2 Python class-attribute literals
CALL_SHAPES.update({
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
USAGE_B2 = 'from flask import request\nfrom app.a import TABLE\n\n\ndef f(cur):\n    cur.execute(f"SELECT * FROM {TABLE} WHERE id = %s", (request.args["id"],))\n'
CALL_SHAPES.update({
 "B2+py-const": ("injecao", {"app/a.py": 'TABLE = "users"\n', "app/u.py": USAGE_B2}, False),
 "B2-py-setattr-computado": ("injecao", {"app/a.py": 'TABLE = "users"\n', "app/u.py": USAGE_B2,
     "app/cfg.py": 'import os\nfrom app import a\n\nfor k, v in os.environ.items():\n    setattr(a, k[4:], v)\n'}, True),
 "B2-py-globals-update": ("injecao", {"app/a.py": 'import os\n\nTABLE = "users"\nglobals().update({k: v for k, v in os.environ.items()})\n', "app/u.py": USAGE_B2}, True),
 "B2-py-dict-update": ("injecao", {"app/a.py": 'TABLE = "users"\n', "app/u.py": USAGE_B2,
     "app/cfg.py": 'import json\nimport app.a as a\n\na.__dict__.update(json.load(open("/etc/x.json")))\n'}, True),
})
