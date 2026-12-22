"""Additional cycle 7b recall and multi-file controls."""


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
