"""Cycle 8 value and configuration cases."""


VALUE_SHAPES: dict = {}


# L1-1: env/config base followed by a literal '/' is a fixed origin (ssrf)
TS_E1 = 'import express from "express";\nconst app = express();\nconst API = %s;\n\napp.get("/u/:id", async (req, res) => {\n  const r = await fetch(%s);\n  res.json(await r.json());\n});\n'
PY_E1 = 'import os\nimport requests\nfrom flask import request\n\nAPI = %s\n\n\ndef f():\n    return requests.get(%s).json()\n'
ENV_TS_E1 = 'process.env.API_URL ?? "https://api.example.test"'
ENV_PY_E1 = 'os.getenv("API_URL", "https://api.example.test")'
VALUE_SHAPES.update({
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
USAGE_L13 = 'from flask import request\nfrom app.a import TABLE\n\n\ndef f(cur):\n    cur.execute(f"SELECT * FROM {TABLE} WHERE id = %s", (request.args["id"],))\n'
VALUE_SHAPES.update({
 "L1+ts-catch-sem-sink": ("ssrf_xxe_redirect", {"src/a.ts": TSC_L13 % "fetch(`${BASE}/x/${req.params.id}`).catch((e) => console.log(e))"}, False),
 "L1-ts-catch-com-fetch": ("ssrf_xxe_redirect", {"src/a.ts": TSC_L13 % "fetch(`${BASE}/x`).catch(() => fetch(req.query.u))"}, True),
 "L1-ts-pipe-com-fetch": ("ssrf_xxe_redirect", {"src/a.ts": TSC_L13 % "fetch(`${BASE}/x`).then((r) => r.json()).catch(() => fetch(req.query.u as string))"}, True),
 "L1-py-dict-subscrito": ("injecao", {"app/a.py": 'TABLE = "users"\n', "app/u.py": USAGE_L13,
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
VALUE_SHAPES.update({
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
VALUE_SHAPES.update({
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
VALUE_SHAPES.update({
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
JUSE_GR = ('import org.springframework.web.client.RestClient;\nimport org.springframework.web.bind.annotation.*;\n\nclass Q {\n    private final RestClient carrier;\n'
        '    Q(RestClient c) { this.carrier = c; }\n    String q(@RequestParam String p) {\n'
        '        return carrier.get().uri(b -> b.%s.build()).retrieve().body(String.class);\n    }\n}\n')
VALUE_SHAPES.update({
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
 "U+java-baseurl-outro-arquivo": ("ssrf_xxe_redirect", {"src/Q.java": JUSE_GR % 'path("/q").queryParam("p", p)', "src/Cfg.java": JCFG_GR}, False),
 "U-java-host-outro-arquivo": ("ssrf_xxe_redirect", {"src/Q.java": JUSE_GR % 'host(p).path("/q")', "src/Cfg.java": JCFG_GR}, True),
 "U-java-sem-baseurl": ("ssrf_xxe_redirect", {"src/Q.java": JUSE_GR % 'path("/q").queryParam("p", p)'}, True),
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
VALUE_SHAPES.update({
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
