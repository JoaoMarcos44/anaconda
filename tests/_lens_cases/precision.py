"""Cycle 7 controls for names, line breaks, and call boundaries."""


# --- C7-2: ALL-UPPERCASE names are data unless proven literal constants ---

_JH = 'import java.sql.*;\nimport javax.servlet.http.*;\nclass R {\n'
UPPERCASE_WITH_DATA = {  # tainted uppercase locals/params: each was suppressed at b9fa7ef (realistic false negatives)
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
UPPERCASE_CONSTANTS = {  # literal constants: credited exactly like lowercase ones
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


# --- C7-4 (adversarial): a Go type-parameter list split across lines still declares the parameters ---

_GO_TYPES = 'package q\n\nimport "database/sql"\n\nconst table = "itens"\n\n'
GO_TYPES_C7 = {  # name: (code, lens kept?)
    "quebrado": (_GO_TYPES + 'func Q[\n\tT ~string,\n](db *sql.DB, table T) {\n'
                 '\tdb.Query("SELECT * FROM " + string(table))\n}\n', True),
    "quebrado-dois": (_GO_TYPES + 'func Q[\n\tT ~string,\n\tU any,\n](\n\tdb *sql.DB,\n\ttable T,\n) {\n'
                      '\tdb.Query("SELECT * FROM " + string(table))\n}\n', True),
    "uma-linha": (_GO_TYPES + 'func Q[T ~string](db *sql.DB, table T) {\n'
                  '\tdb.Query("SELECT * FROM " + string(table))\n}\n', True),
    "sem-sombra": (_GO_TYPES + 'func Q[\n\tT ~string,\n](db *sql.DB, x T) {\n\tdb.Query("SELECT * FROM " + table)\n}\n',
                   False),
}


# --- Cycle 7b precision classes: P1 (whole statement), P7 (auth header), P6 (fixed origin), P2e/P2f ---

PROBES_7B = {  # name: (lens, files, lens kept?)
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
