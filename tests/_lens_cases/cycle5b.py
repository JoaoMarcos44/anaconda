"""Second group of cycle 5 control cases."""
import textwrap


def _cycle5b_cases() -> dict:
    D = textwrap.dedent
    C = {}

    def add(n, lens, files, kept): C[n] = (lens, files, kept)

    # ---- K9 narrowed (skeptics L1/L2): credit only Java `private` without reflection/method refs and non-exported
    # top-level functions of TS/JS ES modules; Go, Python and Rust never (callers outside the analysed files)
    add("K9-go-nao-exportado", "injecao", {"src/r.go": D("""
        package db

        import "database/sql"

        func runQuery(db *sql.DB, col string) {
        \tdb.Query("SELECT * FROM t ORDER BY " + col)
        }

        func Entry(db *sql.DB) {
        \trunQuery(db, "id")
        }
    """)}, True)
    RS = lambda extra: {"src/r.rs": D("""
        use rusqlite::Connection;
        %s
        fn run_query(conn: &Connection, col: &str) {
            conn.execute(&format!("SELECT * FROM t ORDER BY {}", col), []).unwrap();
        }

        pub fn entry(conn: &Connection) {
            run_query(conn, "id");
        }
    """) % extra}
    add("K9-rust-sem-modulos", "injecao", RS(""), True)
    add("K9-rust-mod-filho", "injecao", RS("\nmod child;\n"), True)
    PYQ = lambda extra: {"src/db.py": D("""
        def _query(cur, col):
            cur.execute("SELECT * FROM t ORDER BY " + col)


        def listar(cur):
            return _query(cur, "id")
        %s
    """) % extra}
    add("K9-py-underscore", "injecao", PYQ(""), True)
    add("K9-py-importado", "injecao", {**PYQ(""), "src/outro.py": "from .db import _query\n\n\ndef f(cur, c):\n    return _query(cur, c)\n"}, True)
    add("K9-py-globals", "injecao", PYQ('\n\ndef despachar(cur, op, arg):\n    return globals()["_" + op](cur, arg)\n'), True)
    add("K9-py-getattr", "injecao", {"src/db.py": D("""
        class H:
            def _handle_sort(self, cur, col):
                cur.execute("SELECT * FROM t ORDER BY " + col)

            def run(self, cur):
                return self._handle_sort(cur, "id")

            def despachar(self, op, cur, arg):
                return getattr(self, "_handle_" + op)(cur, arg)
    """)}, True)
    JK9 = lambda extra: {"src/Rel.java": D("""
        import java.sql.*;

        class Rel {
            private void query(Statement st, String col) throws SQLException {
                st.executeQuery("SELECT * FROM t ORDER BY " + col);
            }

            void listar(Statement st) throws SQLException {
                query(st, "id");
            }
        %s
        }
    """) % textwrap.indent(D(extra), "    ")}
    add("K9+java-privado-literal", "injecao", JK9(""), False)
    add("K9-java-method-ref", "injecao", JK9("""
        java.util.function.BiConsumer<Statement, String> f() { return this::query; }
    """), True)
    add("K9-java-reflexao-outro-arquivo", "injecao", {**JK9(""), "src/Util.java": D("""
        class Util {
            static void chamar(Object o, String n) throws Exception {
                java.lang.reflect.Method m = o.getClass().getDeclaredMethod(n);
                m.setAccessible(true);
                m.invoke(o);
            }
        }
    """)}, True)
    add("K9-java-reflexao", "injecao", JK9("""
        void r(Object o, String n) throws Exception { o.getClass().getDeclaredMethod(n).invoke(o); }
    """), True)
    TQ = lambda head, extra="": {"src/q.ts": head + D("""
        function runQuery(db: any, col: string) {
          return db.query("SELECT * FROM t ORDER BY " + col);
        }

        export function listar(db: any) {
          return runQuery(db, "id");
        }
        """).replace("export function", "export function" if head else "function") + extra}
    add("K9+ts-modulo", "injecao", TQ('import { Pool } from "pg";\n\n'), False)
    add("K9-ts-script", "injecao", TQ(""), True)
    add("K9-ts-module-exports", "injecao", TQ('import { Pool } from "pg";\n\n', "\nmodule.exports = { runQuery };\n"), True)
    add("K9-ts-exports-ponto", "injecao", TQ('import { Pool } from "pg";\n\n', "\nexports.runQuery = runQuery;\n"), True)
    add("K9-ts-export-alias", "injecao", TQ('import { Pool } from "pg";\n\n', "\nexport { runQuery as runQuery };\n"), True)
    add("K9-ts-em-objeto", "injecao", TQ('import { Pool } from "pg";\n\n', "\nconst HANDLERS = { sort: runQuery };\n"), True)
    add("K9-ts-passado", "injecao", TQ('import { Pool } from "pg";\n\n', "\nregister(runQuery);\n"), True)
    add("K9-ts-eval", "injecao", TQ('import { Pool } from "pg";\n\n', "\nexport function d(n: string) { return eval(n); }\n"), True)

    # ---- recall: requests.request / session.request (K1 role: argument 1 or url=)
    RQ = lambda body: {"src/c.py": "import requests\n\n\ndef chamar(session, method, target, url):\n    " + body + "\n"}
    add("R-requests-request", "ssrf_xxe_redirect", RQ('return requests.request("GET", url)'), True)
    add("R-session-request", "ssrf_xxe_redirect", RQ("return session.request(method, target)"), True)
    add("R-self-session-request-kw", "ssrf_xxe_redirect", RQ("return self.http_session.request(method=method, url=target)"), True)
    add("R-requests-request-literais", "ssrf_xxe_redirect", RQ('return requests.request("GET", "https://api.example.test/v1")'), False)

    # ---- L2: the checked URL (or the value it was parsed from) rebound between guard and sink loses the credit
    JU = lambda middle: {"src/F.java": D("""
        import java.net.*;
        import java.util.*;

        class F {
            private static final Set<String> HOSTS = Set.of("a.example.test");

            void f(String base, String path) throws Exception {
                URL u = new URL(base);
                if (!HOSTS.contains(u.getHost())) throw new SecurityException();
        %s
                new URL(base).openConnection();
            }
        }
    """) % textwrap.indent(D(middle), "        ")}
    add("L2+java-sem-religar", "ssrf_xxe_redirect", JU(""), False)
    add("L2-java-religado", "ssrf_xxe_redirect", JU("base = base + path;"), True)
    JF2 = lambda mod, middle: {"src/F.java": D("""
        import java.net.*;
        import java.util.*;

        class F {
            private static final Set<String> HOSTS = Set.of("a.example.test");
            private %sString base;

            F(String b) { this.base = b; }

            void trocar(String b) { this.base = b; }

            void f() throws Exception {
                URL u = new URL(this.base);
                if (!HOSTS.contains(u.getHost())) throw new SecurityException();
        %s
                new URL(this.base).openConnection();
            }
        }
    """) % (mod, textwrap.indent(D(middle), "        "))}
    add("L2+java-campo-sem-chamada", "ssrf_xxe_redirect", JF2("", ""), False)
    add("L2+java-campo-final-com-chamada", "ssrf_xxe_redirect", JF2("final ", "atualizar();"), False)
    add("L2-java-campo-com-chamada", "ssrf_xxe_redirect", JF2("", "atualizar();"), True)
    add("L2-java-concatenado", "ssrf_xxe_redirect", JU("base += path;"), True)
    RU = lambda middle: {"src/f.rs": D("""
        use url::Url;

        const HOSTS: [&str; 1] = ["a.example.test"];

        pub async fn f(base: String, path: String) -> Result<(), String> {
            let u = Url::parse(&base).map_err(|e| e.to_string())?;
            if !HOSTS.contains(&u.host_str().unwrap_or("")) {
                return Err("denied".into());
            }
        %s
            reqwest::get(&base).await.map_err(|e| e.to_string())?;
            Ok(())
        }
    """) % textwrap.indent(D(middle), "    ")}
    add("L2+rust-sem-religar", "ssrf_xxe_redirect", RU(""), False)
    add("L2-rust-sombra", "ssrf_xxe_redirect", RU('let base = format!("{}{}", base, path);'), True)
    add("L2-rust-religado", "ssrf_xxe_redirect", RU("let mut base = base;\nbase = path;"), True)

    PU = lambda middle: {"src/c.py": D("""
        import requests
        from urllib.parse import urlparse

        HOSTS = frozenset({"a.example.test"})


        def f(u, path):
            p = urlparse(u)
            if p.hostname not in HOSTS:
                raise ValueError(u)
        %s
            return requests.get(u, timeout=5)
    """) % textwrap.indent(D(middle), "    ")}
    add("L2+py-sem-religar", "ssrf_xxe_redirect", PU(""), False)
    add("L2-py-religado", "ssrf_xxe_redirect", PU("u = u + path"), True)
    add("L2-py-concatenado", "ssrf_xxe_redirect", PU("u += path"), True)
    TU = lambda middle: {"src/c.ts": D("""
        const HOSTS = new Set(["a.example.test"]);

        export async function f(base: string, path: string) {
          const u = new URL(base);
          if (!HOSTS.has(u.hostname)) throw new Error("denied");
        %s
          return fetch(base);
        }
    """) % textwrap.indent(D(middle), "  ")}
    add("L2+ts-sem-religar", "ssrf_xxe_redirect", TU(""), False)
    add("L2-ts-religado", "ssrf_xxe_redirect", TU("base = base + path;"), True)
    TU5 = lambda middle, sink="fetch(u)": {"src/c.ts": D("""
        const HOSTS = ["a.example.test"];

        export async function f(raw: string, other: string) {
          const u = new URL(raw);
          if (!HOSTS.includes(u.hostname)) throw new Error("denied");
        %s
          return %s;
        }
    """) % (textwrap.indent(D(middle), "  "), sink)}
    add("L1+ts-url-sem-mutacao", "ssrf_xxe_redirect", TU5(""), False)
    add("L1-ts-url-hostname-escrito", "ssrf_xxe_redirect", TU5("u.hostname = other;"), True)
    add("L1-ts-url-href-escrito", "ssrf_xxe_redirect", TU5("u.href = other;"), True)
    add("L1-ts-url-object-assign", "ssrf_xxe_redirect", TU5("Object.assign(u, { host: other });"), True)
    # mutating the parsed copy does not change the checked string itself
    add("L1+ts-url-copia-mutada-sink-no-texto", "ssrf_xxe_redirect", TU5("u.host = other;", "fetch(raw)"), False)

    # ---- K6 construction-then-check inside any block
    JO = lambda body: {"src/D.java": D("""
        import java.io.*;
        import java.util.Base64;

        class D {
            Object ler(String raw) throws Exception {
                Object obj = null;
        %s
                return obj;
            }
        }
    """) % textwrap.indent(D(body), "        ")}
    FILTER = 'in.setObjectInputFilter(ObjectInputFilter.Config.createFilter("x.y.Order;!*"));'
    add("K6+java-try-recursos", "desserializacao", JO("""
        try (ObjectInputStream in = new ObjectInputStream(new ByteArrayInputStream(Base64.getDecoder().decode(raw)))) {
            %s
            obj = in.readObject();
        }
    """ % FILTER), False)
    add("K6+java-dentro-if", "desserializacao", JO("""
        if (raw != null) {
            ObjectInputStream in = new ObjectInputStream(new ByteArrayInputStream(Base64.getDecoder().decode(raw)));
            %s
            obj = in.readObject();
        }
    """ % FILTER), False)
    add("K6-java-try-nao-primeiro", "desserializacao", JO("""
        try (ObjectInputStream in = new ObjectInputStream(new ByteArrayInputStream(Base64.getDecoder().decode(raw)))) {
            System.out.println(in);
            %s
            obj = in.readObject();
        }
    """ % FILTER), True)
    add("K6-java-try-aninhado", "desserializacao", JO("""
        try (ObjectInputStream in = new ObjectInputStream(new ByteArrayInputStream((byte[]) new ObjectInputStream(System.in).readObject()))) {
            %s
            obj = in.readObject();
        }
    """ % FILTER), True)
    add("K6-java-try-curinga", "desserializacao", JO("""
        try (ObjectInputStream in = new ObjectInputStream(new ByteArrayInputStream(Base64.getDecoder().decode(raw)))) {
            in.setObjectInputFilter(ObjectInputFilter.Config.createFilter("x.y.*;*"));
            obj = in.readObject();
        }
    """), True)
    add("K6-java-try-outro-fluxo", "desserializacao", JO("""
        try (ObjectInputStream in = new ObjectInputStream(new ByteArrayInputStream(Base64.getDecoder().decode(raw)));
             ObjectInputStream in2 = new ObjectInputStream(System.in)) {
            %s
            obj = in2.readObject();
        }
    """ % FILTER), True)
    RK6 = lambda middle: {"src/w.rs": D("""
        use std::fs;
        use std::path::PathBuf;

        const DEFAULT_PAGE: &str = "index.html";

        pub fn servir(base: &PathBuf, seg: &str) -> Result<Vec<u8>, String> {
            let mut p = fs::canonicalize(base.join(seg)).map_err(|e| e.to_string())?;
            if !p.starts_with(base) {
                return Err("denied".into());
            }
            if p.is_dir() {
        %s
            }
            fs::read(&p).map_err(|e| e.to_string())
        }
    """) % textwrap.indent(D(middle), "        ")}
    add("K6+rust-toda-definicao-guardada", "caminho", RK6("""
        p = fs::canonicalize(p.join(DEFAULT_PAGE)).map_err(|e| e.to_string())?;
        if !p.starts_with(base) {
            return Err("denied".into());
        }
    """), False)
    add("K6-rust-definicao-sem-guarda", "caminho", RK6("p = p.join(DEFAULT_PAGE);"), True)

    # ---- K7 constant folding of a static final createFilter over literal concatenation
    JK7 = lambda decl: {"src/D.java": D("""
        import java.io.*;

        class D {
            %s

            Object ler(InputStream src) throws Exception {
                ObjectInputStream in = new ObjectInputStream(src);
                in.setObjectInputFilter(F);
                return in.readObject();
            }
        }
    """) % decl}
    add("K7+static-final", "desserializacao", JK7('private static final ObjectInputFilter F = ObjectInputFilter.Config.createFilter("maxdepth=4;" + "x.y.Order;!*");'), False)
    add("K7-nao-final", "desserializacao", JK7('private static ObjectInputFilter F = ObjectInputFilter.Config.createFilter("maxdepth=4;" + "x.y.Order;!*");'), True)
    add("K7-curinga", "desserializacao", JK7('private static final ObjectInputFilter F = ObjectInputFilter.Config.createFilter("x.y.*;" + "*");'), True)
    add("K7-sem-negar-tudo", "desserializacao", JK7('private static final ObjectInputFilter F = ObjectInputFilter.Config.createFilter("x.y.Order;" + "maxdepth=4");'), True)
    add("K7-parte-nao-literal", "desserializacao", JK7('private static final ObjectInputFilter F = ObjectInputFilter.Config.createFilter(PREFIX + "!*");'), True)
    add("K7-sem-declaracao", "desserializacao", JK7(''), True)
    add("K7-parametro-sombreia", "desserializacao", {"src/D.java": JK7('private static final ObjectInputFilter F = ObjectInputFilter.Config.createFilter("x.y.Order;!*");')["src/D.java"].replace("Object ler(InputStream src)", "Object ler(InputStream src, ObjectInputFilter F)")}, True)

    # ---- K8 MAC-verified decode (+ import lines covered by their call sites)
    GK8 = lambda guard, middle="": {"src/s.go": D("""
        package s

        import (
        \t"bytes"
        \t"crypto/hmac"
        \t"crypto/sha256"
        \t"encoding/gob"
        \t"log"
        )

        type C struct{ key []byte }

        type T struct{ N string }

        func sign(key, msg []byte) []byte {
        \tm := hmac.New(sha256.New, key)
        \tm.Write(msg)
        \treturn m.Sum(nil)
        }

        func (c *C) Load(sig, body, other []byte) (*T, bool) {
        %s
        %s
        \tvar v T
        \tgob.NewDecoder(bytes.NewReader(body)).Decode(&v)
        \tlog.Println(len(other))
        \treturn &v, true
        }
    """) % (guard, middle)}
    G_OK = "\tif !hmac.Equal(sig, sign(c.key, body)) {\n\t\treturn nil, false\n\t}"
    add("K8+go-hmac", "desserializacao", GK8(G_OK), False)
    add("K8-go-outro-buffer", "desserializacao", GK8(G_OK.replace("c.key, body", "c.key, other")), True)
    add("K8-go-sem-saida", "desserializacao", GK8("\tif hmac.Equal(sig, sign(c.key, body)) {\n\t\tlog.Println(\"ok\")\n\t}"), True)
    add("K8-go-chave-literal", "desserializacao", GK8(G_OK.replace("c.key", '[]byte("SENTINELA_FALSA_K")')), True)
    add("K8-go-religado", "desserializacao", GK8(G_OK, "\tbody = other"), True)
    add("K8-go-sem-guarda", "desserializacao", GK8(""), True)
    PK8 = lambda guard: {"src/s.py": D("""
        import hashlib
        import hmac
        import pickle


        def load(key, sig, body, other):
        %s
            return pickle.loads(body)
    """) % textwrap.indent(D(guard), "    ")}
    add("K8+py-compare-digest", "desserializacao", PK8("""
        if not hmac.compare_digest(sig, hmac.new(key, body, hashlib.sha256).digest()):
            raise ValueError("sig")
    """), False)
    add("K8-py-outro-buffer", "desserializacao", PK8("""
        if not hmac.compare_digest(sig, hmac.new(key, other, hashlib.sha256).digest()):
            raise ValueError("sig")
    """), True)
    add("K8-py-chave-literal", "desserializacao", PK8("""
        if not hmac.compare_digest(sig, hmac.new(b"SENTINELA_FALSA_K", body, hashlib.sha256).digest()):
            raise ValueError("sig")
    """), True)
    add("K8-py-igualdade-simples", "desserializacao", PK8("""
        if sig != hmac.new(key, body, hashlib.sha256).digest():
            raise ValueError("sig")
    """), True)
    add("K8-py-mac-contra-mac", "desserializacao", PK8("""
        if not hmac.compare_digest(hmac.new(key, body, hashlib.sha256).digest(), hmac.new(key, body, hashlib.sha256).digest()):
            raise ValueError("sig")
    """), True)
    add("K8-py-mac-contra-nome-mac", "desserializacao", PK8("""
        esperado = hmac.new(key, body, hashlib.sha256).digest()
        if not hmac.compare_digest(esperado, hmac.new(key, body, hashlib.sha256).digest()):
            raise ValueError("sig")
    """), True)
    add("K8-go-mac-contra-mac", "desserializacao", GK8("\tif !hmac.Equal(sign(c.key, body), sign(c.key, body)) {\n\t\treturn nil, false\n\t}"), True)
    add("K8-go-import-sem-chamada", "desserializacao", {"src/i.go": 'package i\n\nimport (\n\t"encoding/gob"\n)\n\nvar _ = gob.Register\n'}, True)

    # ---- K12 body-proved masking helpers (segredos)
    PK12 = lambda body: {"src/m.py": D("""
        import logging

        logger = logging.getLogger(__name__)


        def _hide(v):
            %s


        def entrar(token):
            logger.info("token=%%s", _hide(token))
    """) % body}
    add("K12+py-fatia-curta", "segredos", PK12('return v[:2] + "***" if v else ""'), False)
    add("K12+py-literal", "segredos", PK12('return "***"'), False)
    add("K12-py-valor-inteiro", "segredos", PK12('return v + "***"'), True)
    add("K12-py-fatia-ilimitada", "segredos", PK12('return v[:n] + "***"'), True)
    add("K12-py-fatia-longa", "segredos", PK12('return v[:8] + "***"'), True)
    add("K12-py-ramo-devolve-valor", "segredos", PK12('return v[:2] + "***" if v else v'), True)
    add("K12-py-fatia-final-aberta", "segredos", PK12('return v[2:] + "***"'), True)
    TK12 = lambda body: {"src/m.ts": D("""
        function hide(v: string): string {
          %s
        }

        export function entrar(token: string) {
          console.log("token", hide(token));
        }
    """) % body}
    add("K12+ts-slice", "segredos", TK12('return v ? v.slice(0, 4) + "***" : "";'), False)
    add("K12-ts-slice-longo", "segredos", TK12('return v.slice(0, 12) + "***";'), True)
    add("K12-ts-substring-aberto", "segredos", TK12('return v.substring(4) + "***";'), True)

    # ---- K10 validated argv for non-shell exec (+ aliases)
    TK10 = lambda api, body: {"src/g.ts": D("""
        import { execFile, exec } from "node:child_process";
        import { promisify } from "node:util";

        const run = promisify(%s);
        const DIR = "/srv/repos";

        export async function historico(repo: string, d: string, userArg: string) {
        %s
        }
    """) % (api, textwrap.indent(D(body), "  "))}
    CHECKS = 'if (!/^[a-z0-9-]{1,40}$/.test(repo)) return;\n'
    add("K10+ts-alias-execfile", "injecao", TK10("execFile", CHECKS + 'await run("git", ["log", `${DIR}/${repo}`]);'), False)
    add("K10+ts-prefixo-literal", "injecao", TK10("execFile", 'if (!/^[0-9-]{1,10}$/.test(d)) return;\nawait run("git", ["log", "--since=" + d]);'), False)
    add("K10-ts-alias-shell", "injecao", TK10("exec", CHECKS + "await run(`git log ${repo}`);"), True)
    add("K10-ts-sem-checagem", "injecao", TK10("execFile", 'await run("git", [userArg]);'), True)
    add("K10-ts-programa-dinamico", "injecao", TK10("execFile", CHECKS + 'await run(repo, ["log"]);'), True)
    add("K10-ts-checagem-outro", "injecao", TK10("execFile", CHECKS + 'await run("git", ["log", userArg]);'), True)
    add("K10-ts-traco-inicial", "injecao", TK10("execFile", 'await run("git", ["log", "-" + userArg]);'), True)
    K10D = lambda rx: {"src/g.ts": D("""
        import { execFile } from "node:child_process";

        export function historico(repo: string) {
          if (!/%s/.test(repo)) return;
          execFile("git", ["log", repo]);
        }
    """) % rx}
    add("K10+ts-direto", "injecao", K10D("^[a-z0-9][a-z0-9-]{0,39}$"), False)
    add("K10-ts-direto-traco-permitido", "injecao", K10D("^[a-z0-9-]{1,40}$"), True)
    add("K10-ts-shell-importado-usado", "injecao", {"src/g.ts": D("""
        import { execFile, exec } from "node:child_process";

        export function historico(repo: string) {
          if (!/^[a-z0-9][a-z0-9-]{0,39}$/.test(repo)) return;
          execFile("git", ["log", repo]);
          exec("git gc");
        }
    """)}, True)
    add("K10-ts-programa-shell", "injecao", {"src/g.ts": D("""
        import { execFile } from "node:child_process";

        export function historico(repo: string) {
          if (!/^[a-z0-9][a-z0-9-]{0,39}$/.test(repo)) return;
          execFile("sh", ["-c", repo]);
        }
    """)}, True)

    # ---- K11 composed SQL: inline literal ranges, numeric helpers, helper bodies
    GK11 = lambda sequence: {"src/q.go": D("""
        package q

        import (
        \t"database/sql"
        \t"net/url"
        \t"strconv"
        \t"strings"
        )

        func Listar(db *sql.DB, q url.Values, keysFromRequest []string) {
        \twhere := []string{}
        \targs := []any{}
        \tfor _, k := range %s {
        \t\tif v := q.Get(k); v != "" {
        \t\t\targs = append(args, v)
        \t\t\twhere = append(where, k+" = $"+strconv.Itoa(len(args)))
        \t\t}
        \t}
        \tdb.Query("SELECT * FROM t WHERE "+strings.Join(where, " AND "), args...)
        }
    """) % sequence}
    add("K11+go-range-literal", "injecao", GK11('[]string{"state", "kind"}'), False)
    add("K11-go-range-requisicao", "injecao", GK11("keysFromRequest"), True)
    PK11 = lambda sequence: {"src/q.py": D("""
        def listar(cur, q, chaves):
            where, args = [], []
            for c in %s:
                if q.get(c):
                    args.append(q[c])
                    where.append(c + " = %%s")
            cur.execute("SELECT * FROM t WHERE " + " AND ".join(where), args)
    """) % sequence}
    add("K11+py-for-tupla-literal", "injecao", PK11('("state", "kind")'), False)
    add("K11-py-for-parametro", "injecao", PK11("chaves"), True)
    add("K11-py-for-lista-mutavel-nomeada", "injecao", {"src/q.py": "COLS = [\"state\", \"kind\"]\n\n\n" + PK11("COLS")["src/q.py"]}, True)
    PK11n = lambda body: {"src/q.py": D("""
        def _num(n):
            %s


        def listar(cur, n, args):
            cur.execute("SELECT * FROM t LIMIT " + _num(n), args)
    """) % body}
    # C7-2: the receiver must be a proven handle (`cur = conn.cursor()`); a bare parameter receiver keeps the lens
    add("K11+py-ajudante-numerico", "injecao", {"src/q.py": PK11n("return str(int(n))")["src/q.py"].replace(
        "def listar(cur, n, args):\n", "def listar(conn, n, args):\n    cur = conn.cursor()\n")}, False)
    add("K11-py-ajudante-numerico-receptor-parametro", "injecao", PK11n("return str(int(n))"), True)
    add("K11-py-ajudante-texto", "injecao", PK11n("return str(n)"), True)

    PK11h = lambda sequence: {"src/q.py": D("""
        def _where(filtros, chaves):
            partes = []
            for c in %s:
                if c in filtros:
                    partes.append(c + " = %%s")
            return " AND ".join(partes)


        def listar(cur, filtros, chaves, args):
            cur.execute("SELECT * FROM t WHERE " + _where(filtros, chaves), args)
    """) % sequence}
    add("K11+py-ajudante-composto", "injecao", PK11h('("state", "kind")'), False)
    add("K11-py-ajudante-composto-parametro", "injecao", PK11h("chaves"), True)

    # ---- K13 redacting custom formatters (segredos, Rust Debug)
    RK13 = lambda derive, field, usage='let config = Conf::from_env();\n    println!("{:?}", config);': {"src/c.rs": D("""
        use std::fmt;

        %sstruct Conf {
            host: String,
            api_key: String,
        }

        impl Conf {
            fn from_env() -> Conf {
                Conf { host: std::env::var("HOST").unwrap_or_default(), api_key: std::env::var("API_KEY").unwrap_or_default() }
            }
        }

        impl fmt::Debug for Conf {
            fn fmt(&self, f: &mut fmt::Formatter) -> fmt::Result {
                f.debug_struct("Conf").field("host", &self.host).field("api_key", %s).finish()
            }
        }

        pub fn run() {
            %s
        }
    """) % (derive, field, usage)}
    add("K13+rust-debug-redigido", "segredos", RK13("", '&"<hidden>"'), False)
    add("K13-rust-debug-le-segredo", "segredos", RK13("", "&self.api_key"), True)
    add("K13-rust-derive", "segredos", RK13("#[derive(Clone)]\n#[derive(Debug)]\n", '&"<hidden>"'), True)
    add("K13-rust-tipo-desconhecido", "segredos", RK13("", '&"<hidden>"', 'let config = load();\n    println!("{:?}", config);'), True)

    # ---- K14 projection vs whole-record serialization (segredos)
    TK14 = lambda output: {"src/u.ts": D("""
        import { ServerResponse } from "http";

        export function perfil(res: ServerResponse, user: { id: string; name: string; passwordHash: string }) {
          %s
        }
    """) % output}
    add("K14+ts-projecao", "segredos", TK14("res.end(JSON.stringify({ id: user.id, name: user.name }));"), False)
    add("K14-ts-registro-inteiro", "segredos", TK14("res.end(JSON.stringify(user));"), True)
    add("K14-ts-espalhamento", "segredos", TK14("res.end(JSON.stringify({ ...user, extra: 1 }));"), True)
    add("K14-ts-json-espalhamento", "segredos", TK14("res.json({ ...user, extra: 1 });"), True)

    TK14b = lambda output: {"src/m.ts": D("""
        interface Conta {
          id: string;
          apiKey: string;
        }

        export function mostrar(res: any, c: Conta) {
          %s
        }
    """) % output}
    add("K14+ts-tipo-projecao", "segredos", TK14b("res.json({ id: c.id });"), False)
    add("K14-ts-tipo-inteiro", "segredos", TK14b("res.json(c);"), True)
    add("K14-ts-tipo-espalhado", "segredos", TK14b("res.json({ ...c, ok: true });"), True)

    # ---- K15 benign call statements before the guard exit
    GK15 = lambda body: {"src/h.go": D("""
        package h

        import (
        \t"net/http"
        \t"os"
        \t"path/filepath"
        \t"strings"
        )

        func Servir(w http.ResponseWriter, r *http.Request, name string, defaultName string) {
        \tif strings.Contains(name, "/") || strings.Contains(name, "..") {
        %s
        \t}
        \tos.ReadFile(filepath.Join("/srv/data", name))
        }
    """) % textwrap.indent(D(body), "\t\t")}
    add("K15+go-notfound-return", "caminho", GK15("http.NotFound(w, r)\nreturn"), False)
    add("K15-go-sem-saida", "caminho", GK15("http.NotFound(w, r)"), True)
    add("K15-go-atribuicao", "caminho", GK15("name = defaultName\nreturn"), True)
    add("K15-go-laco", "caminho", GK15("for i := 0; i < 1; i++ {\n\thttp.NotFound(w, r)\n}\nreturn"), True)
    TK15 = lambda body: {"src/h.ts": D("""
        import * as fs from "fs";
        import * as path from "path";

        export function servir(res: any, t: string) {
          if (!/^[a-z0-9]{1,20}$/.test(t)) { %s }
          return fs.readFileSync(path.join("/srv/data", t));
        }
    """) % body}
    add("K15+ts-writehead-end-return", "caminho", TK15('res.writeHead(400).end("denied"); return;'), False)
    add("K15-ts-sem-saida", "caminho", TK15('res.writeHead(400).end("denied");'), True)
    add("K15-ts-break", "caminho", TK15('res.writeHead(400).end("denied"); break;'), True)

    # ---- K16 same-file helpers in test-named files (never across files)
    HELPER16 = 'def clean(name):\n    if "/" in name or ".." in name:\n        raise ValueError(name)\n    return name\n'
    USAGE16 = 'def ler(name):\n    n = clean(name)\n    return open(os.path.join("/srv/data", n), "rb")\n'
    add("K16+py-mesmo-arquivo-teste", "caminho", {"src/test_h.py": "import os\n\n\n" + HELPER16 + "\n\n" + USAGE16}, False)
    add("K16-py-ajudante-so-no-teste", "caminho", {"src/h.py": "import os\nfrom test_h import clean\n\n\n" + USAGE16,
                                                   "src/test_h.py": "import os\n\n\n" + HELPER16}, True)

    # ---- K17 borrow/view adapters in membership checks
    RK17 = lambda arg: {"src/k.rs": D("""
        use std::fs;

        const KNOWN: [&str; 2] = ["a.txt", "b.txt"];

        pub fn ler(name: String) -> Result<String, String> {
            if !KNOWN.contains(%s) {
                return Err("denied".into());
            }
            fs::read_to_string(format!("/srv/data/{}", name)).map_err(|e| e.to_string())
        }
    """) % arg}
    add("K17+rust-as-str", "caminho", RK17("&name.as_str()"), False)
    add("K17+rust-as-ref", "caminho", RK17("name.as_ref()"), False)
    add("K17+rust-deref", "caminho", RK17("&*name"), False)
    add("K17-rust-transformado", "caminho", RK17("&name.to_lowercase().as_str()"), True)
    add("K17-rust-outro-valor", "caminho", RK17("&other.as_str()"), True)

    # ---- L1: a sink inside the guard's own failure branch is not guarded (block end, K15 sink-free bodies)
    add("L1-py-sink-no-ramo", "injecao", {"src/r.py": D("""
        ALLOWED = frozenset({"a", "b"})


        def listar(cur, col):
            if col not in ALLOWED:
                cur.execute("SELECT * FROM t ORDER BY " + col)
                raise ValueError(col)
            return cur.fetchall()
    """)}, True)
    add("L1-ts-sink-no-ramo", "injecao", {"src/r.ts": D("""
        const ALLOWED = new Set(["a", "b"]);

        export function listar(db: any, col: string) {
          if (!ALLOWED.has(col)) {
            db.query("SELECT * FROM t ORDER BY " + col);
            throw new Error("bad");
          }
          return 1;
        }
    """)}, True)
    add("L1-java-sink-no-ramo", "injecao", {"src/R.java": D("""
        import java.sql.*;
        import java.util.*;

        class R {
            private static final Set<String> ALLOWED = Set.of("a", "b");

            void listar(Statement st, String col) throws SQLException {
                if (!ALLOWED.contains(col)) {
                    st.executeQuery("SELECT * FROM t ORDER BY " + col);
                    throw new IllegalArgumentException(col);
                }
            }
        }
    """)}, True)
    GL1 = lambda body: {"src/r.go": D("""
        package r

        import (
        \t"database/sql"
        \t"regexp"
        )

        var validCol = regexp.MustCompile(`^[a-z]{1,20}$`)

        func Listar(db *sql.DB, col string) error {
        \tif !validCol.MatchString(col) {
        %s
        \t\treturn nil
        \t}
        \tdb.Query("SELECT * FROM t ORDER BY " + col)
        \treturn nil
        }
    """) % body}
    add("L1-go-sink-no-ramo", "injecao", GL1('\t\tdb.Query("SELECT * FROM t ORDER BY " + col)'), True)
    add("L1+go-guarda-depois", "injecao", GL1('\t\tlog.Println("rejected")'), False)
    add("L1-ts-sink-no-ramo-mesma-linha", "injecao", {"src/r.ts": D("""
        const ALLOWED = new Set(["a", "b"]);

        export function listar(db: any, col: string) {
          if (!ALLOWED.has(col)) { db.query("SELECT * FROM t ORDER BY " + col); return; }
          return db.query("SELECT * FROM t ORDER BY " + col);
        }
    """)}, True)
    add("L1+ts-guarda-depois", "injecao", {"src/r.ts": D("""
        const ALLOWED = new Set(["a", "b"]);

        export function listar(db: any, col: string) {
          if (!ALLOWED.has(col)) {
            console.log("rejected");
            throw new Error("bad");
          }
          return db.query("SELECT * FROM t ORDER BY " + col);
        }
    """)}, False)

    # ---- recall: .request( on HTTP-client receivers (name part, or bound in the file to a client constructor)
    RQ2 = lambda body: {"src/c.py": "import requests\nimport httpx\nimport urllib3\n\n\n" + D(body)}
    add("R-sessao-ligada", "ssrf_xxe_redirect", RQ2("""
        def f(m, target):
            s = requests.Session()
            return s.request(m, target)
    """), True)
    add("R-httpx-client-with", "ssrf_xxe_redirect", RQ2("""
        def f(target):
            with httpx.Client() as c:
                return c.request("GET", target)
    """), True)
    add("R-urllib3-http", "ssrf_xxe_redirect", RQ2("""
        http = urllib3.PoolManager()


        def f(target):
            return http.request("GET", target)
    """), True)
    add("R-client-por-nome", "ssrf_xxe_redirect", RQ2("""
        def f(api_client, target):
            return api_client.request("GET", target)
    """), True)
    add("R-self-request-sem-ligacao", "ssrf_xxe_redirect", {"src/c.py": D("""
        class Handler:
            def f(self, m, target):
                return self.request(m, target)
    """)}, False)

    TK14c = lambda dest: {"src/u.ts": D("""
        export function perfil(res: any, row: any) {
          %s
          res.json({ ...user });
        }
    """) % dest}
    # L1 (OWASP API3): removing one secret field still leaks the others the record may hold: no rest credit
    add("K14-ts-resto-sem-senha", "segredos", TK14c("const { password, ...user } = row;"), True)
    add("K14-ts-resto-sem-hash", "segredos", TK14c("const { id, passwordHash, salt, ...user } = row;"), True)
    add("K14-ts-resto-com-reset-token", "segredos", {"src/u.ts": D("""
        interface Row { id: string; password: string; resetToken: string; }

        export function perfil(res: any, row: Row) {
          const { password, ...user } = row;
          res.json({ ...user });
        }
    """)}, True)
    add("K14-ts-resto-sem-campo-secreto", "segredos", TK14c("const { id, ...user } = row;"), True)
    add("K14-ts-espalhado-simples", "segredos", TK14c("const user = row;"), True)
    add("K14-ts-resto-religado", "segredos", TK14c("const { password, ...user } = row;\n  Object.assign(user, row);"), True)

    # ---- L2: Java failure-branch sink; OIS filters must be narrow
    add("L2-java-sink-no-ramo-update", "injecao", {"src/R.java": D("""
        import java.sql.*;
        import java.util.*;

        class R {
            private static final Set<String> ALLOWED = Set.of("a", "b");

            void gravar(Statement st, String col) throws SQLException {
                if (!ALLOWED.contains(col)) {
                    st.executeUpdate("INSERT INTO audit VALUES ('" + col + "')");
                    throw new IllegalArgumentException(col);
                }
            }
        }
    """)}, True)
    JF = lambda pattern_filter: {"src/D.java": D("""
        import java.io.*;

        class D {
            Object ler(InputStream src) throws Exception {
                ObjectInputStream in = new ObjectInputStream(src);
                in.setObjectInputFilter(ObjectInputFilter.Config.createFilter("%s"));
                return in.readObject();
            }
        }
    """) % pattern_filter}
    add("L2-ois-com-duplo", "desserializacao", JF("com.**;!*"), True)
    add("L2-ois-gadget", "desserializacao", JF("org.apache.commons.collections.**;!*"), True)
    add("L2-ois-java-tudo", "desserializacao", JF("java.**;!*"), True)
    add("L2-ois-dois-segmentos", "desserializacao", JF("com.example.*;!*"), True)
    add("L2+ois-estreito", "desserializacao", JF("com.example.dto.*;java.util.*;!*"), False)
    add("L2-ois-pojonode", "desserializacao", JF("com.fasterxml.jackson.databind.node.POJONode;!*"), True)
    add("L2-ois-url-dns", "desserializacao", JF("java.net.URL;!*"), True)
    add("L2+ois-duplo-estreito", "desserializacao", JF("com.example.dto.**;java.util.*;!*"), False)
    add("L2+ois-classe-e-limite", "desserializacao", JF("maxdepth=5;com.example.Order;java.lang.String;!*"), False)

    # ---- K3 conjunctive predicate helpers
    RK3 = lambda body: {"src/f.rs": D("""
        use std::fs;
        use std::path::Path;

        fn ok_name(s: &str) -> bool {
            %s
        }

        pub fn ler(tag: &str) -> Result<String, String> {
            if !ok_name(tag) {
                return Err("bad".to_string());
            }
            fs::read_to_string(Path::new("/srv/tags").join(tag)).map_err(|e| e.to_string())
        }
    """) % body}
    add("K3+rust-conjuncao", "caminho", RK3("!s.is_empty() && s.len() <= 40 && s.chars().all(|c| c.is_ascii_alphanumeric())"), False)
    add("K3-rust-disjuncao", "caminho", RK3("s.is_empty() || s.chars().all(|c| c.is_ascii_alphanumeric())"), True)
    add("K3-rust-negacao", "caminho", RK3("!(s.contains(\"..\"))"), True)
    add("K3-rust-negacao-conjunto", "caminho", RK3("!(s.len() <= 40 && s.chars().all(|c| c.is_ascii_alphanumeric()))"), True)
    add("K3-rust-sem-checagem", "caminho", RK3("!s.is_empty() && s.len() <= 40"), True)
    PK3 = lambda body, sequence='frozenset({"a.example.test", "b.example.test"})': {"src/h.py": D("""
        import requests
        from urllib.parse import urlparse

        _PERMITTED = %s


        def _host_ok(u):
            p = urlparse(u)
            return %s


        def buscar(u):
            if not _host_ok(u):
                raise ValueError(u)
            return requests.get(u, timeout=5)
    """) % (sequence, body)}
    add("K3+py-conjuncao", "ssrf_xxe_redirect", PK3('(p.scheme == "https" and p.hostname in _PERMITTED)'), False)
    add("K3-py-disjuncao", "ssrf_xxe_redirect", PK3('(p.scheme == "https" or p.hostname in _PERMITTED)'), True)
    add("K3-py-lista-mutavel", "ssrf_xxe_redirect", PK3('(p.scheme == "https" and p.hostname in _PERMITTED)', '{"a.example.test"}'), True)
    add("K3-py-ternario", "ssrf_xxe_redirect", PK3('p.hostname in _PERMITTED if p else True'), True)

    # ---- K5 TS non-exported const literal allowlist (Python/Go closed world NOT implemented: decision)
    TK5 = lambda decl, extra="": {"src/h.ts": D("""
        import axios from "axios";

        %s

        export async function buscar(raw: string) {
          const u = new URL(raw);
          if (!PERMITTED.has(u.hostname)) throw new Error("denied");
          %s
          return axios.get(u.toString());
        }
    """) % (decl, extra)}
    SET = 'const PERMITTED = new Set(["a.example.test", "b.example.test"]);'
    add("K5+ts-set", "ssrf_xxe_redirect", TK5(SET), False)
    add("K5+ts-array", "ssrf_xxe_redirect", {"src/h.ts": TK5('const PERMITTED = ["a.example.test", "b.example.test"];')["src/h.ts"].replace("PERMITTED.has(u.hostname)", "PERMITTED.includes(u.hostname)")}, False)
    add("K5-ts-exportado", "ssrf_xxe_redirect", TK5("export " + SET), True)
    add("K5-ts-export-lista", "ssrf_xxe_redirect", TK5(SET + "\nexport { PERMITTED };"), True)
    add("K5-ts-mutado", "ssrf_xxe_redirect", TK5(SET, "PERMITTED.add(raw);"), True)
    add("K5-ts-nao-literal", "ssrf_xxe_redirect", TK5("const PERMITTED = new Set(loadHosts());"), True)
    add("K5-ts-passado", "ssrf_xxe_redirect", TK5(SET, "register(PERMITTED);"), True)
    add("K5-ts-let", "ssrf_xxe_redirect", TK5(SET.replace("const", "let")), True)
    add("K5-ts-script", "ssrf_xxe_redirect", {"src/h.ts": TK5(SET)["src/h.ts"].replace('import axios from "axios";', "").replace("export async function", "async function")}, True)
    add("K5-py-set-mutavel", "ssrf_xxe_redirect", {"src/h.py": D("""
        import requests
        from urllib.parse import urlparse

        _PERMITTED = {"a.example.test", "b.example.test"}


        def buscar(u):
            p = urlparse(u)
            if p.hostname not in _PERMITTED:
                raise ValueError(u)
            return requests.get(u, timeout=5)
    """)}, True)
    add("K5-go-map-mutavel", "ssrf_xxe_redirect", {"src/h.go": D("""
        package h

        import (
        \t"net/http"
        \t"net/url"
        )

        var permitted = map[string]bool{"a.example.test": true}

        func Buscar(raw string) error {
        \tu, err := url.Parse(raw)
        \tif err != nil || !permitted[u.Hostname()] {
        \t\treturn err
        \t}
        \t_, err = http.Get(u.String())
        \treturn err
        }
    """)}, True)
    return C
