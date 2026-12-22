"""Cycle 8 guard and literal range cases."""


GUARD_SHAPES: dict = {}


# G1 C1: finite literal ranges
PYH_G1 = 'from django.db import connection\n\nSORT = {\n    "name": "p.name",\n    "price": "p.price",\n}\n\n\ndef f(request):\n    k = request.GET.get("sort", "name")\n'
PYS_G1 = '    sql = f"SELECT a FROM t ORDER BY {column}"\n    with connection.cursor() as cur:\n        cur.execute(sql)\n'
GUARD_SHAPES.update({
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
GUARD_SHAPES.update({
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
GUARD_SHAPES.update({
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
GUARD_SHAPES.update({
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
GUARD_SHAPES.update({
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
