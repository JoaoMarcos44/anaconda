"""Cycle 6 synthetic projects and expected decisions."""
import textwrap


def _cycle6_cases() -> dict:
    D = textwrap.dedent
    C = {}

    def add(n, lens, files, kept): C[n] = (lens, files, kept)

    # ---- M1a/M1c: file-level facts inside helper summaries
    TM1 = lambda base="const ROOT = resolve(\"/srv/files\");", extra="": {"src/f.ts": D("""
        import { resolve, relative, isAbsolute } from "node:path";
        import { readFileSync } from "node:fs";

        %s
        %s
        function inside(n: string): string | null {
          const full = resolve(ROOT, n);
          const rel = relative(ROOT, full);
          if (rel === "" || rel.startsWith("..") || isAbsolute(rel)) return null;
          return full;
        }

        export function h(n: string) {
          const f = inside(n);
          if (!f) return;
          return readFileSync(f);
        }
    """) % (base, extra)}
    add("M1a+ts-ajudante-relative", "caminho", TM1(), False)
    add("M1a-ts-relative-sombreado", "caminho", {"src/f.ts": TM1()["src/f.ts"].replace(
        'import { resolve, relative, isAbsolute } from "node:path";',
        'import { resolve, isAbsolute } from "node:path";\n\nfunction relative(a: string, b: string) { return b; }')}, True)
    add("M1a-ts-base-let", "caminho", TM1('let ROOT = resolve("/srv/files");'), True)
    add("M1c+ts-base-var-no-texto", "caminho", TM1('const ROOT = resolve("/var/lib/app");'), False)
    add("M1c-ts-base-let-var-no-texto", "caminho", TM1('let ROOT = resolve("/var/lib/app");'), True)

    # ---- M1b: brace-less returns in helpers
    TM1b = lambda early="return null": {"src/v.ts": D("""
        const HOSTS = new Set(["a.example.test", "b.example.test"]);
        const FALLBACK = "https://a.example.test/";

        function vet(s: string | null): URL | null {
          if (!s) %s;
          try {
            const u = new URL(s);
            if (u.protocol !== "https:") return null;
            return HOSTS.has(u.hostname) ? u : null;
          } catch {
            return null;
          }
        }

        export async function buscar(raw: string | null) {
          const t = vet(raw);
          if (!t) return;
          return fetch(t);
        }
    """) % early}
    add("M1b+ts-retornos-sem-chaves", "ssrf_xxe_redirect", TM1b(), False)
    add("M1b-ts-retorno-cedo-de-dado", "ssrf_xxe_redirect", TM1b("return new URL(FALLBACK + s)"), True)

    # ---- M1d: extra disjuncts in JSON GUARD lines
    GM1 = lambda guard: {"src/v.go": D("""
        package v

        import (
        \t"net/http"
        \t"net/url"
        )

        const apiHost = "api.example.test"

        func vet(raw string, strict bool, other *url.URL) (*url.URL, bool) {
        \tu, err := url.Parse(raw)
        \tif err != nil || u.Scheme != "https" {
        \t\treturn nil, false
        \t}
        \t%s {
        \t\treturn nil, false
        \t}
        \treturn u, true
        }

        func Buscar(raw string) {
        \tt, ok := vet(raw, true, nil)
        \tif !ok {
        \t\treturn
        \t}
        \thttp.Get(t.String())
        }
    """) % guard}
    add("M1d+go-disjuncao", "ssrf_xxe_redirect", GM1('if u.Hostname() != apiHost || (u.Port() != "" && u.Port() != "443")'), False)
    add("M1d-go-conjuncao-topo", "ssrf_xxe_redirect", GM1("if u.Hostname() != apiHost && strict"), True)
    add("M1d-go-atribuicao", "ssrf_xxe_redirect", GM1("if u.Hostname() != apiHost || (u = other) == nil"), True)
    PM1 = lambda guard: {"src/s.py": D("""
        import hashlib
        import hmac
        import pickle


        def _mac(key, body):
            return hmac.new(key, body, hashlib.sha256).digest()


        def load(key, sig, body, ok):
            if %s:
                raise PermissionError()
            return pickle.loads(body)
    """) % guard}
    add("M1d+py-mac-disjuncao", "desserializacao", PM1("not ok or not hmac.compare_digest(sig, _mac(key, body))"), False)
    add("M1d-py-mac-conjuncao", "desserializacao", PM1("not ok and not hmac.compare_digest(sig, _mac(key, body))"), True)
    add("M1d-go-mac-sem-saida", "desserializacao", {"src/s.go": D("""
        package s

        import (
        \t"bytes"
        \t"crypto/hmac"
        \t"crypto/sha256"
        \t"encoding/gob"
        \t"log"
        )

        func mac(key, b []byte) []byte {
        \tm := hmac.New(sha256.New, key)
        \tm.Write(b)
        \treturn m.Sum(nil)
        }

        func Load(key, sig, body []byte, x bool) {
        \tif !hmac.Equal(sig, mac(key, body)) || x {
        \t\tlog.Print("bad")
        \t}
        \tvar v map[string]string
        \tgob.NewDecoder(bytes.NewReader(body)).Decode(&v)
        }
    """)}, True)
    # ---- M2a: immutable literal constants are protected data
    RM2 = lambda decl: {"src/d.rs": D("""
        use std::fs::File;

        %s
        const KNOWN: [&str; 2] = ["main", "audit"];

        pub fn dump(db: String) -> Result<(), String> {
            if !KNOWN.contains(&db.as_str()) {
                return Err("denied".into());
            }
            let target = format!("{}/{}.dump", OUT_DIR, db);
            File::create(&target).map_err(|e| e.to_string())?;
            Ok(())
        }
    """) % decl}
    add("M2a+rust-const", "caminho", RM2('const OUT_DIR: &str = "/var/out";'), False)
    add("M2a+rust-static", "caminho", RM2('static OUT_DIR: &str = "/var/out";'), False)
    add("M2a-rust-static-mut", "caminho", RM2('static mut OUT_DIR: &str = "/var/out";'), True)
    add("M2a-rust-nao-literal", "caminho", RM2('const OUT_DIR: &str = env!("X");'), True)
    GM2 = lambda decl: {"src/d.go": D("""
        package d

        import (
        \t"os"
        \t"strings"
        )

        %s

        func Ler(name string) ([]byte, error) {
        \tif strings.Contains(name, "/") || strings.Contains(name, "..") {
        \t\treturn nil, os.ErrPermission
        \t}
        \treturn os.ReadFile(outDir + "/" + name)
        }
    """) % decl}
    add("M2a+go-const", "caminho", GM2('const outDir = "/var/out"'), False)
    add("M2a+go-bloco-const", "caminho", GM2('const (\n\tmode = 1\n\toutDir = "/var/out"\n)'), False)
    add("M2a-go-var", "caminho", GM2('var outDir = "/var/out"'), True)

    # ---- M2a (L1): a binding between the top level and the sink shadows the constant
    GS = lambda body: {"src/s.go": "package s\n\nimport \"database/sql\"\n\nconst col = \"id\"\n\n" + body}
    add("M2a+go-const-sql", "injecao", GS('func handler(db *sql.DB) { db.Query("SELECT * FROM t ORDER BY " + col) }\n'), False)
    add("M2a-go-parametro-sombra", "injecao", GS('func handler(db *sql.DB, col string) { db.Query("SELECT * FROM t ORDER BY " + col) }\n'), True)
    TS = lambda signature, body='return db.query("SELECT * FROM t ORDER BY " + name);': {"src/s.ts": (
        'import { Pool } from "pg";\n\nconst name = "id";\n\nexport async function handler(' + signature + ') {\n  '
        + body + '\n}\n')}
    add("M2a+ts-const-sql", "injecao", TS("db: Pool"), False)
    add("M2a-ts-parametro-sombra", "injecao", TS("db: Pool, name: string"), True)
    add("M2a-ts-desestruturado-sombra", "injecao", TS("db: Pool, { name }: any"), True)
    add("M2a-ts-catch-sombra", "injecao", TS("db: Pool", 'try { await db.query("SELECT 1"); } catch (name) {\n    return db.query("SELECT * FROM t ORDER BY " + name);\n  }'), True)
    JS = lambda body, signature="Statement st": {"src/S.java": D("""
        import java.sql.*;
        import java.util.*;

        class S {
            private static final String col = "id";

            public ResultSet handle(%s) throws SQLException {
        %s
            }
        }
    """) % (signature, textwrap.indent(D(body), "        "))}
    SQLJ = 'return st.executeQuery("SELECT * FROM t ORDER BY " + col);'
    add("M2a+java-const-sql", "injecao", JS(SQLJ), False)
    add("M2a-java-parametro-sombra", "injecao", JS(SQLJ, "Statement st, String col"), True)
    JSQ = JS(SQLJ, "Statement st, List<String> xs")["src/S.java"]
    JV = lambda body: {"src/S.java": JSQ.replace(SQLJ, body)}
    add("M2a+java-local-outro-nome", "injecao", JV('String x = xs.get(0);\n        ' + SQLJ), False)
    add("M2a-java-local-sombra", "injecao", JV('String col = xs.get(0);\n        ' + SQLJ), True)
    LAMBDA = 'xs.forEach(%s -> { try { st.executeQuery("SELECT * FROM t ORDER BY " + col); } catch (SQLException e) { } });\n        return null;'
    add("M2a+java-lambda-outro-nome", "injecao", JV(LAMBDA % "x"), False)
    add("M2a-java-lambda-sombra", "injecao", JV(LAMBDA % "col"), True)
    CATCH = 'try { return st.executeQuery("SELECT 1"); } catch (%s) {\n            return st.executeQuery("SELECT * FROM t ORDER BY " + col);\n        }'
    add("M2a+java-catch-outro-nome", "injecao", JV(CATCH % "SQLException e"), False)
    add("M2a-java-catch-sombra", "injecao", JV(CATCH % "SQLException col"), True)

    JT = lambda params: {"src/Q.java": D("""
        import java.sql.*;

        class Q {
            private static final String table = "users";

            void query(%s) throws Exception { st.executeQuery("SELECT * FROM t ORDER BY " + table); }
        }
    """) % params}
    add("M2a+java-campo-minusculo", "injecao", JT("Statement st"), False)
    add("M2a-java-campo-minusculo-sombra", "injecao", JT("Statement st, String table"), True)
    add("M2a-go-parametro-table", "injecao", {"src/t.go": 'package t\n\nimport "database/sql"\n\nconst table = "users"\n\n'
        'func q(db *sql.DB, table string) { db.Query("SELECT * FROM " + table) }\n'}, True)
    # ---- M2a (L1 round 2): parameter lists spanning lines; whole-file binding scan
    TSN = lambda body: {"src/m.ts": 'import { Pool } from "pg";\n\nconst name = "id";\n\n' + D(body)}
    add("M2a-ts-assinatura-multilinha", "injecao", TSN("""
        export async function handler(
          db: Pool,
          name: string,
        ) {
          return db.query("SELECT * FROM t ORDER BY " + name);
        }
    """), True)
    add("M2a-ts-propriedade-function", "injecao", TSN("""
        export const api = {
          run: async function (
            db: Pool,
            name: string,
          ) {
            return db.query("SELECT * FROM t ORDER BY " + name);
          },
        };
    """), True)
    add("M2a-ts-arrow-padrao", "injecao", TSN("""
        export function handler(db: Pool, req: any) {
          const go = (name = req.q) => { return db.query("SELECT * FROM t ORDER BY " + name); };
          return go();
        }
    """), True)
    add("M2a+ts-leitura-simples", "injecao", TSN("""
        export function handler(db: Pool) {
          console.log(name);
          return db.query("SELECT * FROM t ORDER BY " + name);
        }
    """), False)
    add("M2a-go-func-literal-multilinha", "injecao", {"src/l.go": D("""
        package l

        import "database/sql"

        const col = "id"

        func apply(xs []string, f func(string)) {
        \tfor _, x := range xs {
        \t\tf(x)
        \t}
        }

        func Handler(db *sql.DB, xs []string) {
        \tapply(xs, func(
        \t\tcol string,
        \t) {
        \t\tdb.Query("SELECT * FROM t ORDER BY " + col)
        \t})
        }
    """)}, True)
    # ---- M2a (L2 round 2): long signatures and Java binding forms
    many = "".join("  a%d: string,\n" % k for k in range(11))
    add("M2a-ts-desestruturado-longo", "injecao", {"src/q.ts": 'import { Pool } from "pg";\n\nconst table = "users";\n\n'
        "interface Args { [k: string]: string }\n\nexport async function q(db: Pool, {\n"
        + "".join("  a%d,\n" % k for k in range(11)) + "  table,\n}: Args) {\n"
        '  return db.query("SELECT * FROM " + table);\n}\n'}, True)
    add("M2a-ts-arrow-longa", "injecao", {"src/q.ts": 'import { Pool } from "pg";\n\nconst table = "users";\n\n'
        "export const q = async (\n  db: Pool,\n" + many + "  table: string,\n) => {\n"
        '  return db.query("SELECT * FROM " + table);\n};\n'}, True)
    add("M2a-go-assinatura-longa", "injecao", {"src/q.go": 'package q\n\nimport "database/sql"\n\nconst table = "users"\n\n'
        "func Q(\n\tdb *sql.DB,\n" + "".join("\ta%d string,\n" % k for k in range(12)) + "\ttable string,\n) {\n"
        '\tdb.Query("SELECT * FROM " + table)\n}\n'}, True)
    GG = lambda func: {"src/g.go": 'package g\n\nimport "database/sql"\n\nconst table = "users"\n\ntype S[K comparable] struct{ m map[K]string }\n\n'
        + func + '\n'}
    add("M2a+go-generica-sem-sombra", "injecao", GG('func Q[T ~string](db *sql.DB, t T) { db.Query("SELECT * FROM " + table) }'), False)
    add("M2a-go-generica-parametro", "injecao", GG('func Q[T ~string](db *sql.DB, table T) { db.Query("SELECT * FROM " + string(table)) }'), True)
    add("M2a-go-generica-multilinha", "injecao", GG('func Q[T ~string](\n\tdb *sql.DB,\n\ttable T,\n) {\n\tdb.Query("SELECT * FROM " + string(table))\n}'), True)
    add("M2a-go-generica-colchetes-aninhados", "injecao", GG('func Q[E any, T ~[]E](\n\tdb *sql.DB,\n\ttable string,\n\t_ T,\n) {\n\tdb.Query("SELECT * FROM " + table)\n}'), True)
    add("M2a-go-metodo-receptor-generico", "injecao", GG('func (s *S[K]) Q(\n\tdb *sql.DB,\n\ttable string,\n) {\n\tdb.Query("SELECT * FROM " + table)\n}'), True)
    JB = lambda body: {"src/A.java": "import java.sql.*;\n\nclass A {\n    private static final String col = \"id\";\n\n" + D(body) + "}\n"}
    add("M2a-java-instanceof-padrao", "injecao", JB("""
        ResultSet q(Statement st, Object o) throws SQLException {
            if (o instanceof String col && !col.isEmpty()) {
                return st.executeQuery("SELECT * FROM t ORDER BY " + col);
            }
            return null;
        }
    """), True)
    add("M2a-java-construtor", "injecao", JB("""
        A(Statement st, String col) {
            try { st.executeQuery("SELECT * FROM t ORDER BY " + col); } catch (SQLException e) { }
        }
    """), True)
    add("M2a-java-classe-aninhada", "injecao", JB("""
        static class Inner {
            private String col;
            ResultSet q(Statement st) throws SQLException {
                return st.executeQuery("SELECT * FROM t ORDER BY " + col);
            }
        }
    """), True)
    add("M2a-java-segunda-classe", "injecao", {"src/A.java": JB("void nada() { }\n")["src/A.java"] + D("""

        class B {
            String col;
            ResultSet q(Statement st) throws SQLException {
                return st.executeQuery("SELECT * FROM t ORDER BY " + col);
            }
        }
    """)}, True)

    PS2 = lambda prog, usage: {"src/r2.py": "import subprocess\nfrom subprocess import PIPE, Popen\n\n\ndef rodar(user):\n    p = " + prog + "\n    p.wait\n    " + usage + "\n"}
    add("STDIN+py-popen-duas-etapas", "injecao", PS2('subprocess.Popen(["bash"], stdin=PIPE)', "p.communicate(user)"), True)
    add("STDIN+py-popen-stdin-write", "injecao", PS2('Popen(["sh", "-s"], stdin=PIPE)', "p.stdin.write(user)"), True)
    add("STDIN-py-popen-sort", "injecao", PS2('Popen(["sort"], stdin=PIPE)', "p.communicate(user)"), False)
    add("STDIN-py-popen-literal", "injecao", PS2('Popen(["bash"], stdin=PIPE)', 'p.communicate(b"echo ok")'), False)

    # ---- L1: a shell/interpreter fed data through stdin is code injection
    PS = lambda call: {"src/r.py": "import subprocess\nfrom subprocess import PIPE, Popen\n\n\ndef rodar(user, data):\n    " + call + "\n"}
    add("STDIN+py-sh-input", "injecao", PS('subprocess.run(["sh"], input=user)'), True)
    add("STDIN+py-bash-s-input", "injecao", PS('subprocess.run(["bash", "-s"], input=data)'), True)
    add("STDIN+py-popen-communicate", "injecao", PS('Popen(["bash"], stdin=PIPE).communicate(user)'), True)
    add("STDIN-py-sort", "injecao", PS('subprocess.run(["sort"], input=user)'), False)
    add("STDIN-py-bash-script", "injecao", PS('subprocess.run(["bash", "job.sh"], input=user)'), False)
    add("STDIN-py-sh-literal", "injecao", PS('subprocess.run(["sh"], input="echo ok")'), False)

    # ---- M2b: process-builder I/O redirection is not command text
    RM2b = lambda chain: {"src/p.rs": D("""
        use std::fs::File;
        use std::process::{Command, Stdio};

        const KNOWN: [&str; 2] = ["main", "audit"];

        pub fn dump(db: String, raw: String, cmd: String) -> std::io::Result<()> {
            if !KNOWN.contains(&db.as_str()) {
                return Ok(());
            }
            let file = File::create("/var/out/dump.sql")?;
            %s.status()?;
            Ok(())
        }
    """) % chain}
    add("M2b+rust-stdout", "injecao", RM2b('Command::new("pg_dump").arg("--no-owner").arg(&db).stdout(Stdio::from(file))'), False)
    add("M2b-rust-shell", "injecao", RM2b('Command::new("sh").arg("-c").arg(cmd).stdout(Stdio::piped())'), True)
    add("M2b-rust-arg-cru", "injecao", RM2b('Command::new("tool").arg(&raw).stdout(Stdio::from(file))'), True)
    # ---- M3: K6 for returned values
    RM3 = lambda branch, ret="Ok(p)": {"src/w.rs": D("""
        use std::fs;
        use std::io;
        use std::path::PathBuf;

        const ROOT: &str = "/srv/www";

        fn denied() -> io::Error {
            io::Error::new(io::ErrorKind::PermissionDenied, "denied")
        }

        fn locate(req: &str, extra: &str) -> io::Result<PathBuf> {
            let root = fs::canonicalize(ROOT)?;
            let mut p = fs::canonicalize(root.join(req))?;
            if !p.starts_with(&root) {
                return Err(denied());
            }
            if p.is_dir() {
        %s
            }
            %s
        }

        pub fn servir(req: &str) -> io::Result<Vec<u8>> {
            let p = locate(req, "")?;
            fs::read(p)
        }
    """) % (textwrap.indent(D(branch), "        "), ret)}
    GUARDED = """
        p = fs::canonicalize(p.join("index.html"))?;
        if !p.starts_with(&root) {
            return Err(denied());
        }
    """
    add("M3+rust-toda-definicao", "caminho", RM3(GUARDED), False)
    add("M3-rust-definicao-sem-guarda", "caminho", RM3('p = p.join("index.html");'), True)
    add("M3-rust-retorna-outra-expressao", "caminho", RM3(GUARDED, "Ok(p.join(extra))"), True)

    # ---- M4a: tuple returns (only the first name is credited)
    PM4 = lambda helper, call: {"src/q.py": D("""
        ALLOWED_COLS = ("state", "kind")


        %s


        def listar(cur, filters):
            %s
    """) % (D(helper).strip().replace("\n", "\n"), call)}
    WHERE = """
        def _where(f):
            parts, params = [], []
            for col in ALLOWED_COLS:
                if f.get(col):
                    parts.append(f"{col} = ?")
                    params.append(f[col])
            sql = (" WHERE " + " AND ".join(parts)) if parts else ""
            return sql, params
    """
    add("M4a+py-tupla", "injecao", PM4(WHERE, 'where, params = _where(filters)\n    cur.execute("SELECT * FROM t" + where, params)'), False)
    add("M4a-py-tupla-segundo-nome", "injecao", PM4(WHERE, 'params, where = _where(filters)\n    cur.execute("SELECT * FROM t" + where, params)'), True)
    add("M4a-py-primeiro-cru", "injecao", PM4('def _where(f):\n    return f.get("x"), "a"', 'where, params = _where(filters)\n    cur.execute("SELECT * FROM t" + where, params)'), True)

    # ---- M4b: conditional expressions in composed SQL
    JM4 = lambda suffix: {"src/Q.java": D("""
        import java.sql.*;
        import java.util.*;

        class Q {
            private static final Set<String> COLS = Set.of("name", "sku");

            ResultSet listar(Connection c, String column, boolean descending, String dir) throws SQLException {
                if (!COLS.contains(column)) throw new IllegalArgumentException(column);
                String sql = "SELECT * FROM t ORDER BY " + column + %s;
                return c.createStatement().executeQuery(sql);
            }
        }
    """) % suffix}
    add("M4b+java-ternario-literais", "injecao", JM4('(descending ? " DESC" : " ASC")'), False)
    add("M4b-java-ternario-dado", "injecao", JM4('(descending ? dir : " ASC")'), True)
    # ---- M5: origins across continuation lines and through private callees; immutable map lookups
    JM5 = lambda key, mod="private", extra="": {"src/S.java": D("""
        import java.sql.*;
        import java.util.*;

        class S {
            private static final Map<String, String> SORTS = Map.of("name", "name", "sku", "sku");
            private Connection c;

            public List<String> handle(Map<String, String> q) throws SQLException {
                return search(SORTS.getOrDefault(%s, "name"));
            }
        %s
            %s List<String> search(String col) throws SQLException {
                String sql = "SELECT id FROM t ORDER BY "
                        + col;
                c.prepareStatement(sql).executeQuery();
                return List.of();
            }
        }
    """) % (key, textwrap.indent(D(extra), "    "), mod)}
    add("M5+java-privado-multilinha", "injecao", JM5('q.getOrDefault("s", "name")'), False)
    add("M5-java-publico", "injecao", JM5('q.getOrDefault("s", "name")', "public"), True)
    add("M5-java-segundo-chamador-cru", "injecao", JM5('q.getOrDefault("s", "name")', extra="""
        public List<String> outro(Map<String, String> q) throws SQLException {
            return search(q.get("s"));
        }
    """), True)
    add("M5-java-padrao-dado", "injecao", {"src/S.java": JM5('q.getOrDefault("s", "name")')["src/S.java"].replace(
        'SORTS.getOrDefault(q.getOrDefault("s", "name"), "name")', 'SORTS.getOrDefault(q.get("s"), q.get("d"))')}, True)
    JM5b = lambda rhs: {"src/S.java": D("""
        import java.sql.*;
        import java.util.*;

        class S {
            private static final Map<String, String> SORTS = Map.of("name", "name", "sku", "sku");

            public ResultSet handle(Statement st, Map<String, String> q) throws SQLException {
                String col = %s;
                return st.executeQuery("SELECT id FROM t ORDER BY " + col);
            }
        }
    """) % rhs}
    add("M5+java-mapa-chave-aninhada", "injecao", JM5b('SORTS.getOrDefault(q.getOrDefault("s", "name"), "name")'), False)
    add("M5-java-mapa-padrao-dado", "injecao", JM5b('SORTS.getOrDefault(q.get("s"), q.get("d"))'), True)
    JM = lambda params: {"src/S.java": JM5b('SORTS.getOrDefault(q.getOrDefault("s", "name"), "name")')["src/S.java"].replace(
        "Statement st, Map<String, String> q", params)}
    add("M5+java-mapa-nao-sombreado", "injecao", JM("Statement st, Map<String, String> q"), False)
    add("M5-java-mapa-sombreado-parametro", "injecao", JM("Statement st, Map<String, String> q, Map<String, String> SORTS"), True)

    # ---- M7: MAC verification completed (disjuncts, method on the same receiver, encode-only package uses)
    GM7 = lambda guard, extra="": {"src/c.go": D("""
        package c

        import (
        \t"bytes"
        \t"crypto/hmac"
        \t"crypto/sha256"
        \t"encoding/gob"
        )

        type Codec struct{ Key []byte }

        type Other struct{ Key []byte }

        type T struct{ N string }

        func (c Codec) mac(p []byte) []byte {
        \tm := hmac.New(sha256.New, c.Key)
        \tm.Write(p)
        \treturn m.Sum(nil)
        }

        func (o Other) mac(p []byte) []byte {
        \tm := hmac.New(sha256.New, o.Key)
        \tm.Write(p)
        \treturn m.Sum(nil)
        }

        func (c Codec) Encode(v T) ([]byte, error) {
        \tvar b bytes.Buffer
        \terr := gob.NewEncoder(&b).Encode(v)
        \treturn b.Bytes(), err
        }

        func (c Codec) Decode(sig, body, other []byte, ok bool, err error, o Other) (*T, bool) {
        \t%s {
        \t\treturn nil, false
        \t}
        \tvar v T
        \tgob.NewDecoder(bytes.NewReader(body)).Decode(&v)
        \treturn &v, true
        }
        %s
    """) % (guard, extra)}
    add("M7+go-metodo-receptor", "desserializacao", GM7("if !ok || err != nil || !hmac.Equal(sig, c.mac(body))"), False)
    add("M7-go-outro-buffer", "desserializacao", GM7("if !hmac.Equal(sig, c.mac(other))"), True)
    add("M7-go-outro-tipo-receptor", "desserializacao", GM7("if !hmac.Equal(sig, o.mac(body))"), True)
    add("M7+go-so-codificacao", "desserializacao", {"src/e.go": 'package e\n\nimport (\n\t"bytes"\n\t"encoding/gob"\n)\n\nfunc Enc(v any) []byte {\n\tvar b bytes.Buffer\n\tgob.NewEncoder(&b).Encode(v)\n\treturn b.Bytes()\n}\n'}, False)
    add("M7-go-pacote-como-valor", "desserializacao", GM7("if !hmac.Equal(sig, c.mac(body))", "\nvar _ = gob.Register\n"), True)
    # ---- M8a (K14b): projection helpers (M8b NOT implemented: decision)
    TM8 = lambda helper, usage="const body = toPublic(user, n);\n  res.end(JSON.stringify(body));": {"src/p.ts": D("""
        import { ServerResponse } from "http";

        interface UserRow {
          name: string;
          bio: string;
          passwordHash: string;
        }

        %s

        export function perfil(res: ServerResponse, user: UserRow, n: number) {
          %s
        }
    """) % (helper, usage)}
    PUB = "function toPublic(u: UserRow, n: number) { return { name: u.name, bio: u.bio, followers: n }; }"
    add("M8a+ts-projecao", "segredos", TM8(PUB), False)
    add("M8a+ts-projecao-await", "segredos", TM8(PUB.replace("function", "async function"), "const body = await toPublic(user, n);\n  res.end(JSON.stringify(body));"), False)
    add("M8a-ts-valor-secreto", "segredos", TM8("function toPublic(u: UserRow, n: number) { return { name: u.name, avatar: u.passwordHash }; }"), True)
    add("M8a-ts-exportado", "segredos", TM8("export " + PUB), True)
    add("M8a-ts-espalha", "segredos", TM8("function toPublic(u: UserRow, n: number) { return { ...u, extra: 1 }; }"), True)
    add("M8a-ts-outra-serializacao", "segredos", TM8(PUB, "const body = toPublic(user, n);\n  res.end(JSON.stringify(body));\n  res.end(JSON.stringify(user));"), True)
    add("M8a-ts-chave-secreta", "segredos", TM8("function toPublic(u: UserRow, n: number) { return { name: u.name, passwordHash: n }; }"), True)
    add("M8a-ts-sem-modulo", "segredos", {"src/p.ts": TM8(PUB)["src/p.ts"].replace('import { ServerResponse } from "http";', "").replace("export function", "function")}, True)
    # ---- M9: numeric helpers inside other calls; rune helper only with len(..) arguments
    GM9 = lambda helper, arg="len(args)": {"src/q.go": D("""
        package q

        import (
        \t"database/sql"
        \t"net/url"
        \t"strings"
        )

        %s

        func Listar(db *sql.DB, q url.Values, userInt int) {
        \twhere := []string{}
        \targs := []any{}
        \tfor _, k := range []string{"state", "kind"} {
        \t\tif v := q.Get(k); v != "" {
        \t\t\targs = append(args, v)
        \t\t\twhere = append(where, k+" = $"+h(%s))
        \t\t}
        \t}
        \tdb.Query("SELECT * FROM t WHERE "+strings.Join(where, " AND "), args...)
        }
    """) % (helper, arg)}
    RUNE = "func h(n int) string { return string(rune('0' + n)) }"
    add("M9+go-runa-len", "injecao", GM9(RUNE), False)
    add("M9-go-runa-inteiro-qualquer", "injecao", GM9(RUNE, "userInt"), True)
    add("M9-go-runa-sem-base", "injecao", GM9("func h(n int) string { return string(rune(n)) }"), True)
    add("M9+go-itoa-aninhado", "injecao", {"src/q.go": GM9("func h(n int) string { return strconv.Itoa(n) }", "userInt")["src/q.go"].replace('\t"strings"\n', '\t"strconv"\n\t"strings"\n')}, False)
    # ---- M10: TS argv held in a const array
    TM10 = lambda argv, extra="", api="execFile": {"src/g.ts": D("""
        import { execFile, exec } from "node:child_process";
        import { promisify } from "node:util";

        const run = promisify(%s);
        const BASE = "/srv/repos";
        const DATE = /^[0-9]{8}$/;

        export async function historico(res: any, q: any, extra: string) {
          const o = { repo: String(q.repo), since: String(q.since), limit: Math.min(Number(q.limit) || 20, 100) };
          if (!/^[a-z0-9_-]+$/i.test(o.repo) || !DATE.test(o.since)) { res.end(); return; }
          const argv = %s;
        %s
          await run("git", argv, { timeout: 1000 });
        }
    """) % (api, argv, textwrap.indent(D(extra), "  "))}
    ARGV = '["-C", `${BASE}/${o.repo}`, "log", `--since=${o.since}`, "-n", String(o.limit)]'
    add("M10+ts-argv-const", "injecao", TM10(ARGV), False)
    add("M10-ts-argv-mutado", "injecao", TM10(ARGV, "argv.push(extra);"), True)
    add("M10-ts-argv-sem-prefixo", "injecao", TM10('[o.repo, "log"]'), True)
    add("M10-ts-argv-alias-shell", "injecao", TM10(ARGV, api="exec"), True)
    add("M10-ts-argv-repassado", "injecao", TM10(ARGV, "console.log(argv);"), True)
    add("M10-ts-argv-sem-checagem", "injecao", TM10('["log", `--author=${extra}`]'), True)
    # ---- M10b: argv proof steps (options helper, numeric forms, disjunct guards, separated format regexes)
    def TB(body, helper=""):
        return {"src/b.ts": (
            'import { execFile } from "node:child_process";\nimport { promisify } from "node:util";\n\n'
            'const run = promisify(execFile);\nconst BASE = "/srv/data";\nconst MAX_N = 200;\n'
            'const DAY_RE = /^\\d{4}-\\d{2}-\\d{2}$/;\n\n' + helper + '\n\n'
            'export async function handler(res: any, url: URL, q: URLSearchParams, raw: string, strict: boolean) {\n'
            + textwrap.indent(D(body).strip(), "  ") + '\n}\n')}
    OPTS = ('function parseOpts(u: URL) { const tag = u.searchParams.get("t") ?? ""; '
            'const n = Math.min(Number(u.searchParams.get("n") ?? 10) || 10, MAX_N); return { tag, n }; }')
    USAGE1 = """
        const o = parseOpts(url);
        if (!/^[a-z0-9]+$/.test(o.tag)) return;
        %s
        const argv = ["show", `${BASE}/${o.tag}`, "-n", String(o.n)];
        await run("tool", argv);
    """
    add("M10b1+ts-ajudante-opcoes", "injecao", TB(USAGE1 % "", OPTS), False)
    add("M10b1-ts-ajudante-exportado", "injecao", TB(USAGE1 % "", "export " + OPTS), True)
    add("M10b1-ts-ajudante-espalha", "injecao", TB(USAGE1 % "", 'const defaults = { n: 1 };\nfunction parseOpts(u: URL) { const tag = u.searchParams.get("t") ?? ""; return { ...defaults, tag }; }'), True)
    add("M10b1-ts-campo-escrito", "injecao", TB(USAGE1 % "o.tag = raw;", OPTS), True)
    add("M10b1-ts-objeto-repassado", "injecao", TB(USAGE1 % "mutate(o);", OPTS + "\nfunction mutate(x: any) { x.tag = \"-x\"; }"), True)
    add("M10b1-ts-sem-guarda", "injecao", TB(USAGE1.replace("if (!/^[a-z0-9]+$/.test(o.tag)) return;", "") % "", OPTS), True)

    ARGV2 = lambda argv, before="": TB(before + "\nawait run(\"git\", " + argv + ");")
    NUMERIC = 'String(Math.min(Number(q.get("n") ?? 5) || 5, MAX_N))'
    add("M10b2-ts-numero-posicional", "injecao", ARGV2('["log", ' + NUMERIC + ']'), True)
    add("M10b2-ts-number-posicional", "injecao", ARGV2('["log", String(Number(raw))]'), True)
    add("M10b2-ts-numero-primeiro", "injecao", ARGV2('[String(Number(raw)), "file"]'), True)
    add("M10b2-ts-min-com-dado", "injecao", ARGV2('["log", "-n", String(Math.min(Number(raw), raw))]'), True)
    add("M10b2-ts-nao-numerico", "injecao", ARGV2('["log", "-n", String(q.get("n") || 5)]'), True)
    add("M10b2+ts-valor-de-opcao", "injecao", ARGV2('["log", "-n", ' + NUMERIC + ']'), False)
    add("M10b2+ts-opcao-longa", "injecao", ARGV2('["log", `--max-count=${Math.min(Number(raw) || 5, MAX_N)}`]'), False)
    add("M10b2+ts-max-zero", "injecao", ARGV2('["log", String(Math.max(0, Number(raw) || 0))]'), False)
    add("M10b2+ts-guarda-nao-negativo", "injecao", ARGV2('["log", String(n)]', "const n = Number(raw);\nif (n < 1) return;"), False)
    add("M10b2-ts-sem-guarda-nao-negativo", "injecao", ARGV2('["log", String(n)]', "const n = Number(raw);"), True)

    G3 = lambda guard: TB("""
        const o = { tag: String(q.get("t")), day: String(q.get("d")) };
        %s
        await run("git", ["log", `--tag=${o.tag}`, `--since=${o.day}`]);
    """ % guard)
    add("M10b3+ts-disjuncao", "injecao", G3("if (!/^[a-z0-9]+$/.test(o.tag) || !DAY_RE.test(o.day)) { res.end(); return; }"), False)
    add("M10b3-ts-conjuncao", "injecao", G3("if (!/^[a-z0-9]+$/.test(o.tag) && strict) { return; }\nif (!DAY_RE.test(o.day)) return;"), True)
    add("M10b3-ts-atribuicao", "injecao", G3("if (!/^[a-z0-9]+$/.test(o.tag) || (o.day = raw)) { return; }\nif (!DAY_RE.test(o.day)) return;"), True)
    add("M10b3-ts-sem-saida", "injecao", G3("if (!/^[a-z0-9]+$/.test(o.tag) || strict) { res.end(); }\nif (!DAY_RE.test(o.day)) return;"), True)

    G4 = lambda guard, pre="": TB(pre + """
        const d = String(q.get("d"));
        %s
        await run("git", ["log", d]);
    """ % guard)
    add("M10b4+ts-regex-nomeada", "injecao", G4("if (!DAY_RE.test(d)) return;"), False)
    add("M10b4+ts-regex-pontos", "injecao", G4("if (!/^[0-9]{1,3}\\.[0-9]{1,3}$/.test(d)) return;"), False)
    add("M10b4-ts-sem-ancora-final", "injecao", G4("if (!/^\\d{4}-\\d{2}-\\d{2}/.test(d)) return;"), True)
    add("M10b4-ts-ponto-livre", "injecao", G4("if (!/^\\d{4}.\\d{2}$/.test(d)) return;"), True)
    add("M10b4-ts-separador-fora", "injecao", G4("if (!/^\\d{4};\\d{2}$/.test(d)) return;"), True)
    add("M10b4-ts-regex-let", "injecao", {"src/b.ts": G4("if (!DAY_RE.test(d)) return;")["src/b.ts"].replace("const DAY_RE", "let DAY_RE")}, True)
    # ---- M10b-5: nested object literals in benign exit-block calls; destructured exec results
    G5 = lambda guard, extra="": TB("""
        const o = { tag: String(q.get("t")), day: String(q.get("d")) };
        %s
        %s
        await run("git", ["log", `--tag=${o.tag}`, `--since=${o.day}`]);
    """ % (guard, extra))
    add("M10b5a+ts-resposta-encadeada", "injecao", G5('if (!/^[a-z]+$/.test(o.tag) || !DAY_RE.test(o.day)) { res.writeHead(400).end(JSON.stringify({ error: "bad" })); return; }'), False)
    add("M10b5a-ts-sem-saida", "injecao", G5('if (!/^[a-z]+$/.test(o.tag)) { res.end(JSON.stringify({ got: o.tag })); }', "if (!DAY_RE.test(o.day)) return;"), True)
    add("M10b5a-ts-atribuicao", "injecao", G5('if (!/^[a-z]+$/.test(o.tag)) { o.tag = "x"; res.end(JSON.stringify({})); return; }', "if (!DAY_RE.test(o.day)) return;"), True)
    D5 = lambda call, extra="": TB("""
        const o = { tag: String(q.get("t")) };
        if (!/^[a-z]+$/.test(o.tag)) return;
        const argv = ["show", `${BASE}/${o.tag}`];
        %s
        res.end(stdout);
    """ % call, extra)
    add("M10b5b+ts-desestruturado", "injecao", D5('const { stdout } = await run("tool", argv);'), False)
    add("M10b5b+ts-desestruturado-lista", "injecao", D5('const [stdout] = await run("tool", argv);'), False)
    add("M10b5b-ts-alias-shell", "injecao", {"src/b.ts": D5('const { stdout } = await sh(`tool ${raw}`);')["src/b.ts"].replace(
        "const run = promisify(execFile);", "const run = promisify(execFile);\nconst sh = promisify(exec);").replace(
        'import { execFile }', 'import { exec, execFile }').replace('const argv = ["show", `${BASE}/${o.tag}`];\n', "")}, True)
    return C
