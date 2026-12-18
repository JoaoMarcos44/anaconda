"""Cycle 5 argument roles and helper summaries."""
import textwrap


# Round 5, first batch. Argument roles and helper summaries.
# K9 covers private calls, ternaries and loop guards.

def _cycle5_cases() -> dict:
    D = textwrap.dedent
    C = {}

    # each case: (lens, files, expected_kept)
    def add(n, lens, files, kept): C[n] = (lens, files, kept)

    # ---- K4a python commonpath
    PY4 = lambda body: {"src/store.py": 'import os\n\nSTORE_DIR = "/srv/store"\nOTHER_DIR = "/srv/other"\n\n\ndef ler(name):\n' + textwrap.indent(D(body), "    ")}
    add("K4a+", "caminho", PY4('''
        p = os.path.realpath(os.path.join(STORE_DIR, name))
        if os.path.commonpath([STORE_DIR, p]) != STORE_DIR:
            raise PermissionError(name)
        return open(p, "rb")
    '''), False)
    add("K4a+ordem", "caminho", PY4('''
        p = os.path.abspath(os.path.join(STORE_DIR, name))
        if os.path.commonpath([p, STORE_DIR]) != STORE_DIR:
            raise PermissionError(name)
        return open(p, "rb")
    '''), False)
    add("K4a-nao-normalizado", "caminho", PY4('''
        p = os.path.join(STORE_DIR, name)
        if os.path.commonpath([STORE_DIR, p]) != STORE_DIR:
            raise PermissionError(name)
        return open(p, "rb")
    '''), True)
    add("K4a-outra-base", "caminho", PY4('''
        p = os.path.realpath(os.path.join(STORE_DIR, name))
        if os.path.commonpath([STORE_DIR, p]) != OTHER_DIR:
            raise PermissionError(name)
        return open(p, "rb")
    '''), True)
    add("K4a-commonprefix", "caminho", PY4('''
        p = os.path.realpath(os.path.join(STORE_DIR, name))
        if os.path.commonprefix([STORE_DIR, p]) != STORE_DIR:
            raise PermissionError(name)
        return open(p, "rb")
    '''), True)
    add("K4b+py-relpath", "caminho", PY4('''
        p = os.path.realpath(os.path.join(STORE_DIR, name))
        r = os.path.relpath(p, STORE_DIR)
        if r.startswith(".."):
            raise PermissionError(name)
        return open(p, "rb")
    '''), False)
    # ---- K4b TS relative
    TS4 = lambda imp, body, extra="": {"src/files.ts": imp + '\nimport * as fs from "node:fs";\n\nconst ROOT_DIR = "/srv/root";\n' + extra + '\nexport function abrir(name: string) {\n' + textwrap.indent(D(body), "  ") + "}\n"}
    IMP_REL = 'import { resolve, relative, isAbsolute } from "node:path";'
    add("K4b+ts", "caminho", TS4(IMP_REL, '''
        const full = resolve(ROOT_DIR, name);
        const rel = relative(ROOT_DIR, full);
        if (rel === "" || rel.startsWith("..") || isAbsolute(rel)) return null;
        return fs.readFileSync(full);
    '''), False)
    add("K4b-ts-sem-isAbsolute", "caminho", TS4(IMP_REL, '''
        const full = resolve(ROOT_DIR, name);
        const rel = relative(ROOT_DIR, full);
        if (rel.startsWith("..")) return null;
        return fs.readFileSync(full);
    '''), True)
    add("K4b-ts-sem-saida", "caminho", TS4(IMP_REL, '''
        const full = resolve(ROOT_DIR, name);
        const rel = relative(ROOT_DIR, full);
        if (rel.includes("..")) {
          console.log(rel);
        }
        return fs.readFileSync(full);
    '''), True)
    add("K4b-ts-sombra-local", "caminho", TS4('import { resolve, isAbsolute } from "node:path";', '''
        const full = resolve(ROOT_DIR, name);
        const rel = relative(ROOT_DIR, full);
        if (rel === "" || rel.startsWith("..") || isAbsolute(rel)) return null;
        return fs.readFileSync(full);
    ''', "\nfunction relative(a: string, b: string): string {\n  return b;\n}\n"), True)
    GO = lambda body, extra="": {"src/files.go": 'package files\n\nimport (\n\t"errors"\n\t"os"\n\t"path/filepath"\n\t"strings"\n)\n\nconst rootDir = "/srv/root"\n\nvar errDenied = errors.New("denied")\n' + extra + '\nfunc abrir(name string) ([]byte, error) {\n' + textwrap.indent(D(body), "\t") + "}\n"}
    add("K4b+go", "caminho", GO('''
        full := filepath.Join(rootDir, name)
        rel, err := filepath.Rel(rootDir, full)
        if err != nil || strings.HasPrefix(rel, "..") {
            return nil, errDenied
        }
        return os.ReadFile(full)
    '''.replace("    ", "\t")), False)
    add("K4b-go-erro-ignorado", "caminho", GO('''
        full := filepath.Join(rootDir, name)
        rel, _ := filepath.Rel(rootDir, full)
        if strings.HasPrefix(rel, "..") {
            return nil, errDenied
        }
        return os.ReadFile(full)
    '''.replace("    ", "\t")), True)
    # ---- K4c Rust
    RS4 = lambda body: {"src/files.rs": 'use std::fs;\nuse std::io;\nuse std::path::Path;\n\nconst DATA_ROOT: &str = "/srv/data";\n\nfn ler(req: &str) -> io::Result<Vec<u8>> {\n    let root = fs::canonicalize(DATA_ROOT)?;\n' + textwrap.indent(D(body), "    ") + "}\n"}
    add("K4c+", "caminho", RS4('''
        let full = fs::canonicalize(Path::new(DATA_ROOT).join(req))?;
        if !full.starts_with(&root) {
            return Err(denied());
        }
        fs::read(full)
    '''), False)
    add("K4c+metodo", "caminho", RS4('''
        let full = Path::new(DATA_ROOT).join(req).canonicalize()?;
        if !full.starts_with(&root) {
            return Err(denied());
        }
        fs::read(full)
    '''), False)
    add("K4c-unwrap_or_default", "caminho", RS4('''
        let full = fs::canonicalize(Path::new(DATA_ROOT).join(req)).unwrap_or_default();
        if !full.starts_with(&root) {
            return Err(denied());
        }
        fs::read(full)
    '''), True)
    add("K4c-sem-canonicalize", "caminho", RS4('''
        let full = Path::new(DATA_ROOT).join(req);
        if !full.starts_with(&root) {
            return Err(denied());
        }
        fs::read(full)
    '''), True)
    # ---- K4d TS root equality
    IMP_P = 'import * as path from "node:path";'
    add("K4d+", "caminho", TS4(IMP_P, '''
        const full = path.resolve(ROOT_DIR, name);
        if (full !== ROOT_DIR && !full.startsWith(ROOT_DIR + path.sep)) throw new Error("outside");
        return fs.readFileSync(full);
    '''), False)
    add("K4d-outra-constante", "caminho", TS4(IMP_P, '''
        const full = path.resolve(ROOT_DIR, name);
        if (full !== OTHER_FILE && !full.startsWith(ROOT_DIR + path.sep)) throw new Error("outside");
        return fs.readFileSync(full);
    ''', 'const OTHER_FILE = "/etc/passwd";\n'), True)
    add("K4d-conjuncao-arbitraria", "caminho", TS4(IMP_P, '''
        const full = path.resolve(ROOT_DIR, name);
        if (isAdmin && !full.startsWith(ROOT_DIR + path.sep)) throw new Error("outside");
        return fs.readFileSync(full);
    ''', 'let isAdmin = false;\n'), True)
    # ---- K4e Java disjunct
    JV = lambda body: {"src/Files2.java": 'import java.nio.file.*;\n\nclass Store {\n    private static final Path ROOT = Paths.get("/srv/root").toAbsolutePath().normalize();\n\n    byte[] ler(String name) throws Exception {\n' + textwrap.indent(D(body), "        ") + "    }\n}\n"}
    add("K4e+", "caminho", JV('''
        Path p = ROOT.resolve(name).normalize();
        if (!p.startsWith(ROOT) || p.equals(ROOT)) throw new SecurityException("x");
        return Files.readAllBytes(p);
    '''), False)
    add("K4e-atribuicao-disjunto", "caminho", JV('''
        Path p = ROOT.resolve(name).normalize();
        if (!p.startsWith(ROOT) || (p = other()) == null) throw new SecurityException("x");
        return Files.readAllBytes(p);
    '''), True)
    add("K4e-conjuncao", "caminho", JV('''
        Path p = ROOT.resolve(name).normalize();
        if (!p.startsWith(ROOT) && strict) throw new SecurityException("x");
        return Files.readAllBytes(p);
    '''), True)
    # ---- K4f Go rooted clean
    add("K4f+", "caminho", GO('''
        full := filepath.Join(rootDir, filepath.Clean("/"+name))
        return os.ReadFile(full)
    '''.replace("    ", "\t")), False)
    add("K4f-sem-separador", "caminho", GO('''
        full := filepath.Join(rootDir, filepath.Clean(name))
        return os.ReadFile(full)
    '''.replace("    ", "\t")), True)
    add("K4f-argumento-depois", "caminho", GO('''
        b := os.Getenv("B")
        full := filepath.Join(rootDir, filepath.Clean("/"+name), b)
        return os.ReadFile(full)
    '''.replace("    ", "\t")), True)
    # ---- K2 Go helper
    GOU = lambda body, helper: {"src/proxy.go": 'package proxy\n\nimport (\n\t"net/http"\n\t"net/url"\n)\n\nconst apiHost = "api.example.test"\n\n' + D(helper).replace("    ", "\t") + '\nfunc handle(client *http.Client, in string) {\n' + textwrap.indent(D(body).replace("    ", "\t"), "\t") + "}\n"}
    VET_GO = '''
    func vetted(raw string) (*url.URL, bool) {
        u, err := url.Parse(raw)
        if err != nil || u.Scheme != "https" {
            return nil, false
        }
        if u.Hostname() != apiHost {
            return nil, false
        }
        return u, true
    }
    '''
    add("K2+go", "ssrf_xxe_redirect", GOU('''
        t, ok := vetted(in)
        if !ok {
            return
        }
        client.Get(t.String())
    ''', VET_GO), False)
    add("K2-go-ok-ignorado", "ssrf_xxe_redirect", GOU('''
        t, _ := vetted(in)
        client.Get(t.String())
    ''', VET_GO), True)
    add("K2-go-sem-saida", "ssrf_xxe_redirect", GOU('''
        t, ok := vetted(in)
        if !ok {
            return
        }
        client.Get(t.String())
    ''', '''
    func vetted(raw string) (*url.URL, bool) {
        u, _ := url.Parse(raw)
        if u.Hostname() != apiHost {
            log(raw)
        }
        return u, true
    }
    '''), True)
    add("K2-go-outro-valor", "ssrf_xxe_redirect", GOU('''
        t := vetted(in)
        if t == nil {
            return
        }
        client.Get(t.String())
    ''', '''
    func vetted(raw string) *url.URL {
        u, _ := url.Parse(raw)
        v := other(u)
        if v.Hostname() != apiHost {
            return nil
        }
        return u
    }
    '''), True)
    TSU = lambda helper, extra="": {"src/proxy.ts": 'const PERMITTED: ReadonlySet<string> = new Set(["a.example.test"]);\nconst FALLBACK = "https://a.example.test/";\n\n' + D(helper) + '\nexport async function proxy(s: string) {\n  const t = vet(s);\n  if (!t) return;\n  return fetch(t);\n}\n'}
    add("K2+ts", "ssrf_xxe_redirect", TSU('''
        function vet(s: string): URL | null {
          try {
            const u = new URL(s);
            return PERMITTED.has(u.hostname) ? u : null;
          } catch {
            return null;
          }
        }
    '''), False)
    add("K2-ts-catch-dados", "ssrf_xxe_redirect", TSU('''
        function vet(s: string): URL | null {
          try {
            const u = new URL(s);
            return PERMITTED.has(u.hostname) ? u : null;
          } catch {
            return new URL(FALLBACK + s);
          }
        }
    '''), True)
    add("K2-ts-senao-dados", "ssrf_xxe_redirect", TSU('''
        function vet(s: string): URL | null {
          const u = new URL(s);
          return PERMITTED.has(u.hostname) ? u : new URL(s);
        }
    '''), True)
    RSU = lambda helper: {"src/place.rs": 'use std::fs;\nuse std::io;\nuse std::path::PathBuf;\n\n' + D(helper) + '\nfn servir(root: &PathBuf, req: &str) -> io::Result<Vec<u8>> {\n    let p = place_of(root, req)?;\n    fs::read(p)\n}\n'}
    add("K2+rs", "caminho", RSU('''
        fn place_of(root: &PathBuf, req: &str) -> io::Result<PathBuf> {
            let p = fs::canonicalize(root.join(req))?;
            if !p.starts_with(root) {
                return Err(denied());
            }
            Ok(p)
        }
    '''), False)
    add("K2-rs-ok-outro", "caminho", RSU('''
        fn place_of(root: &PathBuf, req: &str) -> io::Result<PathBuf> {
            let p = fs::canonicalize(root.join(req))?;
            if !p.starts_with(root) {
                return Err(denied());
            }
            Ok(p.join(EXTRA))
        }
    '''), True)
    # ---- K1
    add("K1+java-copy", "caminho", {"src/Up.java": D('''
        import java.io.InputStream;
        import java.nio.file.*;

        class Up {
            private static final Path ROOT = Paths.get("/srv/up");

            void salvar(InputStream inputStream, String name) throws Exception {
                Path checkedPath = ROOT.resolve(name).normalize();
                if (!checkedPath.startsWith(ROOT)) {
                    throw new SecurityException(name);
                }
                Files.copy(inputStream, checkedPath, StandardCopyOption.REPLACE_EXISTING);
            }
        }
    ''')}, False)
    add("K1-java-copy-dois-caminhos", "caminho", {"src/Up.java": D('''
        import java.nio.file.*;

        class Up {
            private static final Path ROOT = Paths.get("/srv/up");

            void copiar(Path srcPath, String name) throws Exception {
                Path dstPath = ROOT.resolve(name).normalize();
                if (!dstPath.startsWith(ROOT)) {
                    throw new SecurityException(name);
                }
                Files.copy(srcPath, dstPath);
            }
        }
    ''')}, True)
    GOH = lambda body: {"src/h.go": 'package h\n\nimport (\n\t"bytes"\n\t"database/sql"\n\t"net/http"\n\t"net/url"\n\t"strings"\n)\n\nconst apiHost = "api.example.test"\n\n' + 'func h(client *http.Client, db *sql.DB, in string, body []byte, userSQL string, args []any) {\n' + textwrap.indent(D(body).replace("    ", "\t"), "\t") + "}\n"}
    add("K1+go-post", "ssrf_xxe_redirect", GOH('''
        vetted, err := url.Parse(in)
        if err != nil || vetted.Hostname() != apiHost {
            return
        }
        client.Post(vetted.String(), "application/json", bytes.NewReader(body))
    '''), False)
    add("K1+go-query-args", "injecao", GOH('''
        fixedClauses := []string{"a = $1", "b = $2"}
        db.Query("SELECT id FROM t WHERE " + strings.Join(fixedClauses, " AND "), args...)
    '''), False)
    add("K1-go-query-user", "injecao", GOH('''
        db.Query(userSQL, args...)
    '''), True)
    add("K1-py-join-um-segmento", "caminho", {"src/j.py": D('''
        import os
        from werkzeug.utils import secure_filename

        BASE = "/srv"


        def ler(a, b):
            return open(os.path.join(BASE, secure_filename(a), b)).read()
    ''')}, True)
    # ---- K9
    JQ = lambda calls, mod="private": {"src/Rel.java": D('''
        import java.sql.*;
        import java.util.*;

        class Rel {
            private static final Map<String, String> SORTS = Map.of("nome", "nome", "id", "id");

            %s List<String> query(Statement st, String col) throws SQLException {
                st.executeQuery("SELECT * FROM t ORDER BY " + col);
                return List.of();
            }

        %s
        }
    ''') % (mod, textwrap.indent(D(calls), "    "))}
    SAFE = '''
        List<String> listar(Statement st, String k) throws SQLException {
            String col = SORTS.getOrDefault(k, "id");
            return query(st, col);
        }
    '''
    add("K9+java-privado", "injecao", JQ(SAFE), False)
    add("K9-java-publico", "injecao", JQ(SAFE, "public"), True)
    add("K9-java-segundo-chamador", "injecao", JQ(SAFE + '''
        List<String> cru(Statement st, String k) throws SQLException {
            return query(st, k);
        }
    '''), True)
    add("K9-java-referencia", "injecao", JQ(SAFE + '''
        java.util.function.Function<String, Object> f = c -> null;
        Object g = (Object) (java.util.function.BiFunction<Statement, String, List<String>>) this::query;
    '''), True)
    add("K9b+ts-ternario", "ssrf_xxe_redirect", {"src/t.ts": D('''
        const PERMITTED: ReadonlySet<string> = new Set(["a.example.test"]);

        function vetHost(h: string): string | null {
          if (!PERMITTED.has(h)) {
            return null;
          }
          return h;
        }

        export async function f(useIt: boolean, a: string) {
          const x = useIt ? vetHost(a) : null;
          if (!x) return;
          return fetch(`https://${x}/estado`);
        }
    ''')}, False)
    add("K9b-ts-ternario-sem-exclusao", "ssrf_xxe_redirect", {"src/t.ts": D('''
        const PERMITTED: ReadonlySet<string> = new Set(["a.example.test"]);

        function vetHost(h: string): string | null {
          if (!PERMITTED.has(h)) {
            return null;
          }
          return h;
        }

        export async function f(useIt: boolean, a: string) {
          const x = useIt ? vetHost(a) : a;
          if (!x) return;
          return fetch(`https://${x}/estado`);
        }
    ''')}, True)
    # ---- (a) guard inside loop
    add("A+py-guarda-no-laco", "injecao", {"src/l.py": D('''
        ALLOWED = frozenset({"a", "b"})


        def listar(cur, rows):
            for r in rows:
                col = r["c"]
                if col not in ALLOWED:
                    raise ValueError(col)
                cur.execute("SELECT * FROM t ORDER BY " + col)
    ''')}, False)
    add("A-py-escrita-entre", "injecao", {"src/l.py": D('''
        ALLOWED = frozenset({"a", "b"})


        def listar(cur, rows):
            for r in rows:
                col = r["c"]
                if col not in ALLOWED:
                    raise ValueError(col)
                col += r["x"]
                cur.execute("SELECT * FROM t ORDER BY " + col)
    ''')}, True)
    add("A-py-escrita-depois", "injecao", {"src/l.py": D('''
        ALLOWED = frozenset({"a", "b"})


        def listar(cur, rows, col):
            for r in rows:
                if col not in ALLOWED:
                    raise ValueError(col)
                cur.execute("SELECT * FROM t ORDER BY " + col)
            col = rows[0]["c"]
    ''')}, False)
    add("A-py-guarda-antes-da-reatribuicao", "injecao", {"src/l.py": D('''
        ALLOWED = frozenset({"a", "b"})


        def listar(cur, rows, col):
            for r in rows:
                if col not in ALLOWED:
                    raise ValueError(col)
                cur.execute("SELECT * FROM t ORDER BY " + col)
                col = r["c"]
    ''')}, False)
    add("A-py-guarda-condicional", "injecao", {"src/l.py": D('''
        ALLOWED = frozenset({"a", "b"})


        def listar(cur, rows, strict):
            for r in rows:
                col = r["c"]
                if strict:
                    if col not in ALLOWED:
                        raise ValueError(col)
                cur.execute("SELECT * FROM t ORDER BY " + col)
    ''')}, True)
    add("A+ts-guarda-no-laco", "injecao", {"src/l.ts": D('''
        const ALLOWED: ReadonlySet<string> = new Set(["a", "b"]);

        export function listar(db: Db, rows: Row[]) {
          for (const r of rows) {
            const name = String(r.c);
            if (!ALLOWED.has(name)) {
              throw new Error("x");
            }
            db.query("SELECT * FROM t ORDER BY " + name);
          }
        }
    ''')}, False)
    # ---- (b) combining path-join controls
    add("B+py-transform-e-lista", "caminho", {"src/j.py": D('''
        import os
        from werkzeug.utils import secure_filename

        BASE = "/srv"
        PASTAS = frozenset({"a", "b"})


        def ler(req):
            name = secure_filename(req.args["n"])
            folder = req.args["f"]
            if folder not in PASTAS:
                raise ValueError(folder)
            return open(os.path.join(BASE, folder, name)).read()
    ''')}, False)
    add("B-py-lista-mutavel", "caminho", {"src/j.py": D('''
        import os
        from werkzeug.utils import secure_filename

        BASE = "/srv"
        PASTAS = {"a", "b"}


        def ler(req):
            name = secure_filename(req.args["n"])
            folder = req.args["f"]
            if folder not in PASTAS:
                raise ValueError(folder)
            return open(os.path.join(BASE, folder, name)).read()
    ''')}, True)
    add("B+ts-transform-e-lista", "caminho", {"src/j.ts": D('''
        import * as fs from "fs";
        import * as path from "path";

        const PASTAS: ReadonlySet<string> = new Set(["a", "b"]);

        export function ler(req: Req) {
          const name = path.basename(String(req.query.n));
          const dir = String(req.query.d);
          if (!PASTAS.has(dir)) {
            throw new Error("x");
          }
          return fs.readFileSync(path.join("/srv", dir, name));
        }
    ''')}, False)
    add("B+go-transform-e-lista", "caminho", {"src/j.go": 'package j\n\nimport (\n\t"errors"\n\t"os"\n\t"path/filepath"\n)\n\n' + D('''
        func ler(dir, nome string) ([]byte, error) {
            if !filepath.IsLocal(dir) {
                return nil, errors.New("dir")
            }
            nome = filepath.Base(nome)
            return os.ReadFile(filepath.Join("/srv", dir, nome))
        }
    ''').replace("    ", "\t")}, False)
    # ---- (c) recall: concatenation with join
    add("C-py-join-concat", "injecao", {"src/q.py": D('''
        def listar(cur, parts):
            cur.execute("SELECT " + ", ".join(parts) + " FROM t")
    ''')}, True)
    add("C-py-join-concat-fim", "injecao", {"src/q.py": D('''
        def listar(cur, parts):
            cur.execute("SELECT " + ", ".join(parts))
    ''')}, True)
    add("C-ts-join-concat", "injecao", {"src/q.ts": D('''
        export function listar(db: Db, parts: string[]) {
          return db.query("SELECT " + parts.join(", ") + " FROM t");
        }
    ''')}, True)
    add("C-java-join-concat", "injecao", {"src/Q.java": D('''
        import java.sql.*;
        import java.util.*;

        class Q {
            ResultSet listar(Statement st, List<String> parts) throws SQLException {
                return st.executeQuery("SELECT " + String.join(", ", parts) + " FROM t");
            }
        }
    ''')}, True)
    add("C+py-join-lista-permitida", "injecao", {"src/q.py": D('''
        COLS = ("a", "b")


        def listar(cur):
            cur.execute("SELECT " + ", ".join(COLS) + " FROM t")
    ''')}, False)

    add("K2-ts-ternario-negado", "ssrf_xxe_redirect", TSU("""
        function vet(s: string): URL | null {
          const u = new URL(s);
          return !PERMITTED.has(u.hostname) ? u : null;
        }
    """), True)
    PYU = lambda body: {"src/v.py": D("""
        import requests
        from urllib.parse import urlparse

        PERMITTED = frozenset({"a.example.test"})


        def vet(s):
            u = urlparse(s)
            return s if u.hostname in PERMITTED else None


    """) + D(body)}
    add("K2+py-ternario-sentinela", "ssrf_xxe_redirect", PYU("""
        def proxy(s):
            t = vet(s)
            if t is None:
                raise ValueError(s)
            return requests.get(t)
    """), False)
    add("K2-py-sem-exclusao", "ssrf_xxe_redirect", PYU("""
        def proxy(s):
            t = vet(s)
            return requests.get(t)
    """), True)
    add("A-ts-escrita-entre", "injecao", {"src/l.ts": D("""
        const ALLOWED: ReadonlySet<string> = new Set(["a", "b"]);

        export function listar(db: Db, rows: Row[]) {
          for (const r of rows) {
            let name = String(r.c);
            if (!ALLOWED.has(name)) {
              throw new Error("x");
            }
            name += r.x;
            db.query("SELECT * FROM t ORDER BY " + name);
          }
        }
    """)}, True)
    add("K1-go-query-slice-mutado", "injecao", GOH("""
        fixedClauses := []string{"a = $1"}
        fixedClauses = append(fixedClauses, userSQL)
        db.Query("SELECT id FROM t WHERE " + strings.Join(fixedClauses, " AND "), args...)
    """), True)
    add("K9-py-privado-decorado", "injecao", {"src/r.py": D("""
        ALLOWED = frozenset({"a", "b"})


        @app.get("/x")
        def _listar(cur, col):
            cur.execute("SELECT * FROM t ORDER BY " + col)


        def rota(cur, k):
            if k not in ALLOWED:
                raise ValueError(k)
            return _listar(cur, k)
    """)}, True)
    add("K9-py-privado-convencao", "injecao", {"src/r.py": D("""
        ALLOWED = frozenset({"a", "b"})


        def _listar(cur, col):
            cur.execute("SELECT * FROM t ORDER BY " + col)


        def rota(cur, k):
            if k not in ALLOWED:
                raise ValueError(k)
            return _listar(cur, k)
    """)}, True)
    add("K9-py-privado-passado", "injecao", {"src/r.py": D("""
        ALLOWED = frozenset({"a", "b"})


        def _listar(cur, col):
            cur.execute("SELECT * FROM t ORDER BY " + col)


        def rota(cur, k):
            if k not in ALLOWED:
                raise ValueError(k)
            return _listar(cur, k)


        HANDLERS = {"x": _listar}
    """)}, True)
    return C
