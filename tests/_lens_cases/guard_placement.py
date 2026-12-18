"""Round 3f and 3g controls for loops, helpers and conditional guards."""
import textwrap

from tests._lens_cases.immutable_guards import _D, _j


_PY_GUARD = 'ALLOWED = frozenset({"a", "b"})\n\n\ndef listar(cur, req):\n    col = req.args["c"]\n    if col not in ALLOWED:\n        raise ValueError(col)\n'
_PY_SINK = '    cur.execute("SELECT * FROM t ORDER BY " + col)\n'
_TS_GUARD = ('const ALLOWED: ReadonlySet<string> = new Set(["a", "b"]);\n\n'
              'export function listar(db: Db, req: Req) {\n  let name = String(req.query.a);\n'
              '  if (!ALLOWED.has(name)) {\n    throw new Error("x");\n  }\n')
_TS_SINK = '  return db.query("SELECT * FROM t ORDER BY " + name);\n}\n'
_JV_CAB = 'static final Set<String> ALLOWED = Set.of("a", "b");\n'
_RS_CAB = 'const ALLOWED: [&str; 2] = ["a", "b"];\n\n'


def _jv(body: str) -> dict:
    return {"src/Rel.java": _j(body, _JV_CAB)}


def _py(middle: str) -> dict:
    return {"src/caso.py": _PY_GUARD + textwrap.indent(_D(middle), "    ") + _PY_SINK}


def _ts(middle: str) -> dict:
    return {"src/caso.ts": _TS_GUARD + textwrap.indent(_D(middle), "  ") + _TS_SINK}


_SAFE_JAVA = _D('''
    class Safe {
        static final Set<String> ALLOWED = Set.of("a", "b");
        static String clean(String s) {
            if (!ALLOWED.contains(s)) {
                throw new IllegalArgumentException(s);
            }
            return s;
        }
    }
''')
_APP_JAVA = _D('''
    {imports}
    class App {{
        ResultSet q(Statement st, String raw) throws SQLException {{
            return st.executeQuery("SELECT * FROM t ORDER BY " + {call});
        }}
    }}
''')
_CHECK_PY = 'ALLOWED = frozenset({"a", "b"})\n\n\ndef check(col):\n    if col not in ALLOWED:\n        raise ValueError(col)\n'

SKEPTIC_3F = [
    # 1. Reassignment and compound operators.
    ("1-py-ponto-virgula", "injecao", _py('''
        n = 0; col = req.args["d"]
    ''')),
    ("1-py-composta", "injecao", _py('''
        d = {}; col += req.args["d"]
    ''')),
    ("1-ts-ponto-virgula", "injecao", _ts('''
        let tmp = 0; name = String(req.query.b);
    ''')),
    ("1-ts-virgula", "injecao", _ts('''
        const x = 1, y = (name = String(req.query.b));
    ''')),
    ("1-ts-closure", "injecao", {"src/caso.ts": _D('''
        const ALLOWED: ReadonlySet<string> = new Set(["a", "b"]);

        export function listar(db: Db, req: Req) {
          let name = String(req.query.a);
          const reset = () => { name = String(req.query.b); };
          if (!ALLOWED.has(name)) {
            throw new Error("x");
          }
          reset();
          return db.query("SELECT * FROM t ORDER BY " + name);
        }
    ''')}),
    ("1-java-ponto-virgula", "injecao", _jv('''
        ResultSet q(Statement st, String col, String raw) throws SQLException {
            if (!ALLOWED.contains(col)) {
                throw new IllegalArgumentException(col);
            }
            int z = 1; col = raw;
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
    ''')),
    ("1-java-encadeada", "injecao", _jv('''
        ResultSet q(Statement st, String col, String raw) throws SQLException {
            if (!ALLOWED.contains(col)) {
                throw new IllegalArgumentException(col);
            }
            String a = col = raw;
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
    ''')),
    ("1-rust-ponto-virgula", "injecao", {"src/caso.rs": _RS_CAB + _D('''
        fn listar(conn: &Connection, col: &str, raw: &str) -> Result<()> {
            if !ALLOWED.contains(&col) {
                bail!("x");
            }
            let q = 1; let col = raw;
            conn.execute(&format!("SELECT * FROM t ORDER BY {}", col), [])?;
            Ok(())
        }
    ''')}),
    ("1-rust-parametro-closure", "injecao", {"src/caso.rs": _RS_CAB + _D('''
        fn listar(conn: &Connection, col: &str, raw: &str) -> Result<()> {
            if !ALLOWED.contains(&col) {
                bail!("x");
            }
            raw.split(',').try_for_each(|col| conn.execute(&format!("SELECT {}", col), []).map(|_| ()))?;
            Ok(())
        }
    ''')}),
    # 2. Masking literals, nested templates and continuations.
    ("2-ts-regex-crase", "injecao", _ts('''
        const fence = /```/;
        name = String(req.query.b);
        const fim = /```/;
    ''')),
    ("2-ts-regex-comentario", "injecao", _ts('''
        const glob = /[/*]/;
        name = String(req.query.b);
        const g2 = /[*/]/;
    ''')),
    ("2-ts-template-aninhado", "injecao", {"src/caso.ts": _D('''
        const ALLOWED: ReadonlySet<string> = new Set(["a", "b"]);

        export function listar(db: Db, req: Req) {
          const name = String(req.query.a);
          const msg = `${"`"}
          if (!ALLOWED.has(name)) { throw new Error("x"); }
          `;
          return db.query("SELECT * FROM t ORDER BY " + name);
        }
    ''')}),
    ("2-py-continuacao", "injecao", {"src/caso.py": 'ALLOWED = frozenset({"a", "b"})\n\n\ndef listar(cur, req):\n'
                                     '    col = req.args["c"]\n    s = "x\\\n    if col not in ALLOWED:\\\n'
                                     '        raise ValueError(col)\\\n    "\n' + _PY_SINK}),
    ("2-py-fstring-aninhada", "injecao", _py('''
        t = f"{"\'\'\'"}"
        col = req.args["d"]
        u = f"{"\'\'\'"}"
    ''')),
    ("2-rust-raw-bytes", "injecao", {"src/caso.rs": _RS_CAB + _D(r'''
        fn listar(conn: &Connection, col: &str, raw: &str) -> Result<()> {
            if !ALLOWED.contains(&col) {
                bail!("x");
            }
            let p = br"C:\";
            let col = raw;
            conn.execute(&format!("SELECT * FROM t ORDER BY {}", col), [])?;
            Ok(())
        }
    ''')}),
    ("2-java-text-block", "injecao", _jv(r'''
        ResultSet q(Statement st, String col, String raw) throws SQLException {
            if (!ALLOWED.contains(col)) {
                throw new IllegalArgumentException(col);
            }
            String doc = """
                a \""" b
                """;
            col = raw;
            String doc2 = """
                x""";
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
    ''')),
    ("2-java-unicode", "injecao", _jv(r'''
        ResultSet q(Statement st, String col, String raw) throws SQLException {
            if (!ALLOWED.contains(col)) {
                throw new IllegalArgumentException(col);
            }
            String s = "\u0022; col = raw; //";
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
    ''')),
    # 3. Async helper called without await.
    ("3-py-async", "injecao", {"src/caso.py": _CHECK_PY.replace("def check", "async def check") + _D('''


        async def listar(cur, col):
            check(col)
            await cur.execute("SELECT * FROM t ORDER BY " + col)
    ''')}),
    ("3-ts-async", "injecao", {"src/caso.ts": _D('''
        const ALLOWED: ReadonlySet<string> = new Set(["a", "b"]);

        async function check(col: string) {
          if (!ALLOWED.has(col)) {
            throw new Error(col);
          }
        }

        export async function listar(db: Db, col: string) {
          check(col);
          return db.query("SELECT * FROM t ORDER BY " + col);
        }
    ''')}),
    # 4/B. Name resolution.
    ("4-py-import-externo", "injecao", {"src/helpers.py": _CHECK_PY, "src/app.py": _D('''
        from thirdparty import check


        def listar(cur, col):
            check(col)
            cur.execute("SELECT * FROM t ORDER BY " + col)
    ''')}),
    ("4-ts-import-externo", "injecao", {"src/helpers.ts": _D('''
        const ALLOWED: ReadonlySet<string> = new Set(["a", "b"]);

        export function check(col: string) {
          if (!ALLOWED.has(col)) {
            throw new Error(col);
          }
        }
    '''), "src/app.ts": _D('''
        import { check } from "some-lib";

        export function listar(db: Db, col: string) {
          check(col);
          return db.query("SELECT * FROM t ORDER BY " + col);
        }
    ''')}),
    ("4-py-self-outra-classe", "injecao", {"src/caso.py": _D('''
        ALLOWED = frozenset({"a", "b"})


        class A:
            def check(self, col):
                if col not in ALLOWED:
                    raise ValueError(col)


        class B(Base):
            def listar(self, cur, col):
                self.check(col)
                cur.execute("SELECT * FROM t ORDER BY " + col)
    ''')}),
    ("B-java-import-estatico", "injecao", {"src/Safe.java": _SAFE_JAVA, "src/App.java": _APP_JAVA.format(
        imports="import static org.lib.Strings.clean;", call="clean(raw)")}),
    ("B-java-sem-qualificador", "injecao", {"src/Safe.java": _SAFE_JAVA, "src/App.java": _APP_JAVA.format(
        imports="", call="clean(raw)")}),
    ("B-java-variavel-minuscula", "injecao", {"src/Safe.java": _SAFE_JAVA, "src/App.java": _APP_JAVA.format(
        imports="", call="safe.clean(raw)")}),
    ("B-java-diretorio", "injecao", {"src/util/Safe.java": _SAFE_JAVA, "src/App.java": _APP_JAVA.format(
        imports="", call="util.clean(raw)")}),
    ("B-java-import-outro-pacote", "injecao", {"src/x/Safe.java": _SAFE_JAVA, "src/y/App.java": _APP_JAVA.format(
        imports="import org.other.Safe;", call="Safe.clean(raw)")}),
    ("B-java-classe-aninhada", "injecao", {"src/Outer.java": _D('''
        class Outer {
            static class Inner {
                static final Set<String> ALLOWED = Set.of("a", "b");
                static String clean(String s) {
                    if (!ALLOWED.contains(s)) {
                        throw new IllegalArgumentException(s);
                    }
                    return s;
                }
            }
        }
    '''), "src/App.java": _APP_JAVA.format(imports="", call="Outer.clean(raw)")}),
    ("B-rust-use-externo", "injecao", {"src/safe.rs": _RS_CAB + _D('''
        pub fn clean(s: &str) -> Result<&str> {
            if !ALLOWED.contains(&s) {
                bail!("x");
            }
            Ok(s)
        }
    '''), "src/app.rs": _D('''
        use other_crate::clean;

        fn listar(conn: &Connection, inp: &str) -> Result<()> {
            clean(inp)?;
            conn.execute(&format!("SELECT * FROM t ORDER BY {}", inp), [])?;
            Ok(())
        }
    ''')}),
    ("B-rust-self-outro-impl", "injecao", {"src/caso.rs": _RS_CAB + _D('''
        impl A {
            fn clean(&self, s: &str) -> Result<()> {
                if !ALLOWED.contains(&s) {
                    bail!("x");
                }
                Ok(())
            }
        }

        impl B {
            fn listar(&self, conn: &Connection, inp: &str) -> Result<()> {
                self.clean(inp)?;
                conn.execute(&format!("SELECT * FROM t ORDER BY {}", inp), [])?;
                Ok(())
            }
        }
    ''')}),
    ("B-teste-integracao", "injecao", {"src/it/java/Safe.java": _SAFE_JAVA, "src/App.java": _APP_JAVA.format(
        imports="", call="Safe.clean(raw)")}),
    # 5. Allowlist forms, parentheses and casts.
    ("5-py-string-parenteses", "injecao", {"src/caso.py": _PY_GUARD.replace(
        'frozenset({"a", "b"})', '("id, name")') + _PY_SINK}),
    ("5-ts-as-push", "injecao", {"src/caso.ts": _D('''
        const ALLOWED = ["a", "b"] as const;

        export function abrir(extra: string) {
          (ALLOWED as unknown as string[]).push(extra);
        }

        export function listar(db: Db, name: string) {
          if (!ALLOWED.includes(name)) {
            throw new Error("x");
          }
          return db.query("SELECT * FROM t ORDER BY " + name);
        }
    ''')}),
    ("5-ts-as-any", "injecao", {"src/caso.ts": _D('''
        const ALLOWED = ["a", "b"] as const;
        const mut: string[] = ALLOWED as any;

        export function abrir(extra: string) {
          mut.push(extra);
        }

        export function listar(db: Db, name: string) {
          if (!ALLOWED.includes(name)) {
            throw new Error("x");
          }
          return db.query("SELECT * FROM t ORDER BY " + name);
        }
    ''')}),
    ("5-py-rebind-outro-modulo", "injecao", {"src/cols.py": _PY_GUARD + _PY_SINK, "src/boot.py": _D('''
        import sys
        import cols

        cols.ALLOWED = frozenset(sys.argv)
    ''')}),
    # 6. Pattern found only in a docstring or template.
    ("6-py-docstring", "caminho", {"src/caso.py": _D('''
        import os
        import re

        """
        NOME = re.compile(r"^[a-z]+$")
        """
        NOME = re.compile(r".*")


        def ler(nome):
            if not NOME.fullmatch(nome):
                raise ValueError(nome)
            return open(os.path.join(BASE, nome)).read()
    ''')}),
    ("6-ts-template", "caminho", {"src/caso.ts": _D('''
        const doc = `
        const NOME = /^[a-z]+$/;
        `;
        const NOME = /^.*$/;

        export function ler(nome: string) {
          if (!NOME.test(nome)) throw new Error("nome");
          return fs.readFileSync(path.join(RAIZ, nome));
        }
    ''')}),
    # 7/A. Brace structure.
    ("7-ts-mal-indentado", "injecao", {"src/caso.ts": _D('''
        const ALLOWED: ReadonlySet<string> = new Set(["a", "b"]);

        export function listar(db: Db, req: Req, m: boolean) {
          const name = String(req.query.a);
          if (m) {
          if (!ALLOWED.has(name)) {
            throw new Error("x");
          }
          }
          return db.query("SELECT * FROM t ORDER BY " + name);
        }
    ''')}),
    ("7-go-mal-indentado", "caminho", {"src/caso.go": _D('''
        var nomeValido = regexp.MustCompile(`^[a-z]+$`)

        func ler(nome string, m bool) ([]byte, error) {
        \tif m {
        \tif !nomeValido.MatchString(nome) {
        \t\treturn nil, errors.New("x")
        \t}
        \t}
        \treturn os.ReadFile(filepath.Join(base, nome))
        }
    ''').replace("\\t", "\t")}),
    ("A-java-if-plano", "injecao", _jv('''
        ResultSet q(Statement st, String col, boolean x) throws SQLException {
            if (x) {
            if (!ALLOWED.contains(col)) throw new IllegalArgumentException(col);
            }
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
    ''')),
    ("A-java-synchronized", "injecao", _jv('''
        ResultSet q(Statement st, String col) throws SQLException {
            synchronized (this) {
            if (!ALLOWED.contains(col)) throw new IllegalArgumentException(col);
            }
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
    ''')),
    ("A-java-lambda", "injecao", _jv('''
        ResultSet q(Statement st, String col) throws SQLException {
            Runnable r = () -> {
            if (!ALLOWED.contains(col)) throw new IllegalArgumentException(col);
            };
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
    ''')),
    ("A-java-if-sem-chaves", "injecao", _jv('''
        ResultSet q(Statement st, String col, boolean x) throws SQLException {
            if (x)
            if (!ALLOWED.contains(col)) throw new IllegalArgumentException(col);
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
    ''')),
    ("A-java-primeira-linha-if", "injecao", _jv('''
        ResultSet q(Statement st, String col, boolean x) throws SQLException {
                if (x) {
            if (!ALLOWED.contains(col)) throw new IllegalArgumentException(col);
                }
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
    ''')),
    ("A-rust-plano", "injecao", {"src/caso.rs": _RS_CAB + _D('''
        fn listar(conn: &Connection, col: &str, x: bool) -> Result<()> {
            if x {
            if !ALLOWED.contains(&col) {
                bail!("x");
            }
            }
            conn.execute(&format!("SELECT * FROM t ORDER BY {}", col), [])?;
            Ok(())
        }
    ''')}),
    ("A-rust-closure", "injecao", {"src/caso.rs": _RS_CAB + _D('''
        fn listar(conn: &Connection, col: &str) -> Result<()> {
            let chk = || {
            if !ALLOWED.contains(&col) {
                bail!("x");
            }
            Ok(())
            };
            conn.execute(&format!("SELECT * FROM t ORDER BY {}", col), [])?;
            Ok(())
        }
    ''')}),
    ("A-rust-braco-match", "injecao", {"src/caso.rs": _RS_CAB + _D('''
        fn listar(conn: &Connection, col: &str, k: u8) -> Result<()> {
            match k {
            1 => {}
            _ => {
            if !ALLOWED.contains(&col) {
                bail!("x");
            }
            }
            }
            conn.execute(&format!("SELECT * FROM t ORDER BY {}", col), [])?;
            Ok(())
        }
    ''')}),
    # 8. Double escaping in raw regular expressions.
    ("8-py-barra-literal", "caminho", {"src/caso.py": _D(r'''
        import os
        import re


        def ler(nome):
            if not re.fullmatch(r"\\w+", nome):
                raise ValueError(nome)
            return open(os.path.join(BASE, nome)).read()
    ''')}),
    # 9. JSON controls without dominance, exit or binding.
    ("9-ts-ramo-irmao", "caminho", {"src/caso.ts": _D('''
        const PERMITIDOS = ["a.txt", "b.txt"] as const;

        export function ler(nome: string, m: boolean) {
          if (m) {
            if (!PERMITIDOS.includes(nome)) throw new Error("x");
          } else {
            return fs.readFileSync(path.join(RAIZ, nome));
          }
        }
    ''')}),
    ("9-ts-push", "caminho", {"src/caso.ts": _D('''
        const PERMITIDOS = ["a.txt", "b.txt"];

        export function ler(nome: string, extra: string) {
          PERMITIDOS.push(extra);
          if (!PERMITIDOS.includes(nome)) throw new Error("x");
          return fs.readFileSync(path.join(RAIZ, nome));
        }
    ''')}),
    ("9-ts-so-loga", "caminho", {"src/caso.ts": _D('''
        const PERMITIDOS = ["a.txt", "b.txt"] as const;

        export function ler(nome: string) {
          if (!PERMITIDOS.includes(nome)) console.log("fora da lista");
          return fs.readFileSync(path.join(RAIZ, nome));
        }
    ''')}),
    ("9-ts-reatribui", "caminho", {"src/caso.ts": _D('''
        const PERMITIDOS = ["a.txt", "b.txt"] as const;

        export function ler(req: Req) {
          let nome = String(req.query.a);
          if (!PERMITIDOS.includes(nome)) throw new Error("x");
          nome = String(req.query.b);
          return fs.readFileSync(path.join(RAIZ, nome));
        }
    ''')}),
    ("9-go-ok-loga", "caminho", {"src/caso.go": _D('''
        var permitidos = map[string]bool{"a.txt": true}

        func ler(nome string) ([]byte, error) {
        \tif _, ok := permitidos[nome]; !ok {
        \t\tlog.Printf("fora: %s", nome)
        \t}
        \treturn os.ReadFile(filepath.Join(base, nome))
        }
    ''').replace("\\t", "\t")}),
    ("9-go-islocal-loga", "caminho", {"src/caso.go": _D('''
        func ler(nome string) ([]byte, error) {
        \tlog.Printf("%v", filepath.IsLocal(nome))
        \treturn os.ReadFile(filepath.Join(base, nome))
        }
    ''').replace("\\t", "\t")}),
    ("9-py-realpath-loga", "caminho", {"src/caso.py": _D('''
        import logging
        import os


        def ler(nome):
            p = os.path.realpath(os.path.join(BASE, nome))
            logging.info(p.startswith(BASE))
            return open(p).read()
    ''')}),
    ("9-py-hostname-loga", "ssrf_xxe_redirect", {"src/caso.py": _D('''
        import logging
        from urllib.parse import urlparse

        import requests


        def buscar(url):
            u = urlparse(url)
            logging.info(u.hostname == "api.example.test")
            return requests.get(url, timeout=5)
    ''')}),
    ("9-ts-hostname-loga", "ssrf_xxe_redirect", {"src/caso.ts": _D('''
        export async function buscar(raw: string) {
          const u = new URL(raw);
          console.log(u.hostname === "api.example.test");
          return fetch(u);
        }
    ''')}),
    ("9-go-host-loga", "ssrf_xxe_redirect", {"src/caso.go": _D('''
        func buscar(raw string) (*http.Response, error) {
        \tu, err := url.Parse(raw)
        \tif err != nil {
        \t\treturn nil, err
        \t}
        \tlog.Println(u.Host == "api.example.test")
        \treturn http.Get(u.String())
        }
    ''').replace("\\t", "\t")}),
    # E. Directory prefix without a separator.
    ("E-java-prefixo-sem-separador", "caminho", {"src/Rel.java": _j('''
        public InputStream abrir(String nome) throws IOException {
            File f = new File(BASE_DIR, nome);
            if (!f.getCanonicalPath().startsWith(BASE_DIR)) {
                throw new SecurityException(nome);
            }
            return new FileInputStream(f);
        }
    ''', 'static final String BASE_DIR = "/srv/data";\n')}),
    # G. Recall for whitespace, multiline calls and static imports.
    ("G-java-espacos", "injecao", {"src/Rel.java": _j('''
        void rodar(String c) throws IOException {
            Runtime . getRuntime ( ) . exec ( c );
        }
    ''')}),
    ("G-java-cadeia", "injecao", {"src/Rel.java": _j('''
        void rodar(String c) throws IOException {
            Runtime
                .getRuntime()
                .exec(c);
        }
    ''')}),
    ("G-java-import-estatico", "injecao", {"src/Rel.java": "import static java.lang.Runtime.getRuntime;\n\n" + _j('''
        void rodar(String c) throws IOException {
            getRuntime().exec(c);
        }
    ''')}),
    ("G-java-qualificado", "caminho", {"src/Rel.java": _j('''
        java.io.InputStream abrir(String name) throws java.io.IOException {
            return new java.io.FileInputStream(new java.io.File(BASE, name));
        }
    ''')}),
]


# Fail closed (3f): a deny-list check inside a loop that only `continue`s is not a top-level guard of the sink.
GUARD_IN_LOOP = [
        'export function mesclar(alvo: any, origem: any) {\n  for (const chave of Object.keys(origem)) {\n'
        '    if (chave === "__proto__" || chave === "constructor" || chave === "prototype") continue;\n'
        '    alvo[chave] = origem[chave];\n  }\n  return alvo;\n}\n',
]


# Fail closed (3f, item 9): controls that are not a top-level guard nor a binding of the sink value no longer
# suppress: entry names checked after the archive is opened, a Go map (mutable) allowlist, and a check whose
# failure branch reassigns the value instead of exiting.
CONTROL_WITHOUT_PROOF = [
    ("ssrf_xxe_redirect", "go",
     'var permitidos = map[string]bool{"api.example.test": true}\n\n'
        'func buscar(bruto string) (*http.Response, error) {\n\tu, err := url.Parse(bruto)\n'
        '\tif err != nil || !permitidos[u.Hostname()] {\n\t\treturn nil, errors.New("host")\n\t}\n'
        '\treturn http.Get(u.String())\n}\n'),
    # integration (cycle 8): the failing branch reassigns from the request again, so the check proves nothing; the
    # canonical Django form (failing branch resets to a literal "/") is credited by P9, see test_lenses_cycle8.py
    ("ssrf_xxe_redirect", "python",
     'def voltar(request):\n    proximo = request.GET.get("next", "/")\n'
        '    if not url_has_allowed_host_and_scheme(proximo, allowed_hosts={request.get_host()}):\n'
        '        proximo = request.GET.get("fallback", "/")\n    return redirect(proximo)\n'),
]


# Round 3g regression cases.

_G3_CHECK = 'ALLOWED = frozenset({"a", "b"})\n\n\ndef check(col):\n    if col not in ALLOWED:\n        raise ValueError(col)\n'
_G3_APP = lambda imp: _D(f'''
    {imp}


    def listar(cur, col):
        check(col)
        cur.execute("SELECT * FROM t ORDER BY " + col)
''')
_G3_TSG = _D('''
    const ALLOWED: ReadonlySet<string> = new Set(["a", "b"]);

    export function check(col: string) {
      if (!ALLOWED.has(col)) {
        throw new Error(col);
      }
    }
''')
_G3_TSAPP = lambda spec: _D(f'''
    import {{ check }} from "{spec}";

    export function listar(db: Db, col: string) {{
      check(col);
      return db.query("SELECT * FROM t ORDER BY " + col);
    }}
''')
_G3_SAFE = lambda pkg: (f"package {pkg};\n\n" if pkg else "") + _D('''
    class Safe {
        static final Set<String> ALLOWED = Set.of("a", "b");
        static String clean(String s) {
            if (!ALLOWED.contains(s)) {
                throw new IllegalArgumentException(s);
            }
            return s;
        }
    }
''')
_G3_JAPP = lambda header: header + _D('''

    class App {
        ResultSet q(Statement st, String raw) throws SQLException {
            String c = Safe.clean(raw);
            return st.executeQuery("SELECT * FROM t ORDER BY " + c);
        }
    }
''')
_G3_PYLOOP = lambda after: _G3_CHECK.replace("def check(col):\n    if col not in ALLOWED:\n        raise ValueError(col)\n", "") + _D(f'''
    def listar(cur, req, rows):
        col = req.args["c"]
        if col not in ALLOWED:
            raise ValueError(col)
        for r in rows:
            cur.execute("SELECT * FROM t ORDER BY " + col)
            {after}
''')
_G3_TSLOOP = lambda after: _D(f'''
    const ALLOWED: ReadonlySet<string> = new Set(["a", "b"]);

    export function listar(db: Db, req: Req, rows: Row[]) {{
      let name = String(req.query.a);
      if (!ALLOWED.has(name)) {{
        throw new Error("x");
      }}
      for (const r of rows) {{
        db.query("SELECT * FROM t ORDER BY " + name);
        {after}
      }}
    }}
''')
_G3_PYPATH = lambda join_args: _D(f'''
    import os
    from werkzeug.utils import secure_filename


    def baixar(req):
        name = secure_filename(req.args["n"])
        folder = req.args["f"]
        return open(os.path.join({join_args})).read()
''')
_G3_TSPATH = lambda join_args: _D(f'''
    import * as fs from "fs";
    import * as path from "path";

    export function baixar(req: Req) {{
      const name = path.basename(String(req.query.n));
      const dir = String(req.query.d);
      return fs.readFileSync(path.join({join_args}));
    }}
''')
_G3_GOPATH = lambda join_args: _D(f'''
    package main

    import (
    \t"net/http"
    \t"os"
    \t"path/filepath"
    )

    func baixar(w http.ResponseWriter, r *http.Request) {{
    \tnome := filepath.Base(r.URL.Query().Get("n"))
    \tdir := r.URL.Query().Get("d")
    \tdados, _ := os.ReadFile(filepath.Join({join_args}))
    \tw.Write(dados)
    }}
''')
_G3_RS = lambda middle: _D(f'''
    const ALLOWED: [&str; 2] = ["a", "b"];

    fn listar(conn: &Connection, c0: &str, raw: &str) -> Result<()> {{
        let mut col = String::from(c0);
        if !ALLOWED.contains(&col.as_str()) {{
            bail!("no");
        }}
        {middle}
        conn.execute(&format!("SELECT * FROM t ORDER BY {{}}", col), [])?;
        Ok(())
    }}
''')
_G3_CAB = 'ALLOWED = frozenset({"a", "b"})\n\n\n'
_G3_TSC = 'const ALLOWED: ReadonlySet<string> = new Set(["a", "b"]);\n\n'


def _G3_py(body: str) -> dict:
    return {"src/c.py": _G3_CAB + _D(body)}


def _G3_ts(body: str) -> dict:
    return {"src/c.ts": _G3_TSC + _D(body)}


SKEPTIC_3G = [
    ("1-py-rel-outro", "injecao", {"other/validators.py": _G3_CHECK, "app/views.py": _G3_APP("from .validators import check")}),
    ("1-py-abs-outro", "injecao", {"lib_b/validators.py": _G3_CHECK, "app/views.py": _G3_APP("from lib_a.validators import check")}),
    ("1-ts-outro", "injecao", {"src/b/guards.ts": _G3_TSG, "src/a/app.ts": _G3_TSAPP("./guards")}),
    ("2-py-laco", "injecao", {"src/c.py": _G3_PYLOOP('col = r["next"]')}),
    ("2-ts-laco", "injecao", {"src/c.ts": _G3_TSLOOP("name = r.next;")}),
    ("3-py-pasta", "caminho", {"src/c.py": _G3_PYPATH('"/srv", folder, name')}),
    ("3-ts-pasta", "caminho", {"src/c.ts": _G3_TSPATH('"/srv", dir, name')}),
    ("3-go-pasta", "caminho", {"src/c.go": _G3_GOPATH('"/srv", dir, nome')}),
    ("4-rs-push", "injecao", {"src/c.rs": _G3_RS("col.push_str(raw);").replace("&col.as_str()", "&col")}),
    ("5-java-outro-pacote", "injecao", {"src/b/Safe.java": _G3_SAFE("b"), "src/c/App.java": _G3_JAPP("package c;\n")}),
    ("5-java-curinga", "injecao", {"src/b/Safe.java": _G3_SAFE("b"), "src/c/App.java": _G3_JAPP("package c;\n\nimport org.other.*;\n")}),
    # 3h. SQL builder writes after a call.
    ("1h-q-depois", "injecao", _G3_py('''
    def listar(cur, col, rows):
        if col not in ALLOWED:
            raise ValueError(col)
        q = "SELECT * FROM t ORDER BY " + col
        for r in rows:
            cur.execute(q)
            q += r
 ''')),
    ("1h-q-antes", "injecao", _G3_py('''
    def listar(cur, col, rows):
        if col not in ALLOWED:
            raise ValueError(col)
        q = "SELECT * FROM t ORDER BY " + col
        for r in rows:
            q += r
            cur.execute(q)
 ''')),
    ("1h-parts-depois", "injecao", _G3_py('''
    def listar(cur, col, rows):
        if col not in ALLOWED:
            raise ValueError(col)
        parts = [col]
        for r in rows:
            cur.execute(f"SELECT {', '.join(parts)} FROM t")
            parts.append(r)
 ''')),
    ("1h-parts-q-depois", "injecao", _G3_py('''
    def listar(cur, col, rows):
        if col not in ALLOWED:
            raise ValueError(col)
        parts = [col]
        for r in rows:
            q = "SELECT " + ", ".join(parts) + " FROM t"
            cur.execute(q)
            parts.append(r)
 ''')),
    ("1h-ts-push-depois", "injecao", _G3_ts('''
    export function listar(db: Db, col: string, rows: string[]) {
      if (!ALLOWED.has(col)) {
        throw new Error(col);
      }
      const parts: string[] = [col];
      for (const r of rows) {
        db.query("SELECT " + parts.join(", ") + " FROM t");
        parts.push(r);
      }
    }
 ''')),
]

# Control case with the correct form still neutralized.
SKEPTIC_3G_SAFE = [
    ("1-py-rel-ok", "injecao", {"app/validators.py": _G3_CHECK, "app/views.py": _G3_APP("from .validators import check")}),
    ("1-py-abs-ok", "injecao", {"src/lib_a/validators.py": _G3_CHECK, "app/views.py": _G3_APP("from lib_a.validators import check")}),
    ("1-ts-ok", "injecao", {"src/a/guards.ts": _G3_TSG, "src/a/app.ts": _G3_TSAPP("./guards")}),
    ("1-ts-ok-pai", "injecao", {"src/guards/index.ts": _G3_TSG, "src/a/app.ts": _G3_TSAPP("../guards")}),
    ("2-py-laco-ok", "injecao", {"src/c.py": _G3_PYLOOP('n = r["next"]')}),
    ("2-ts-laco-ok", "injecao", {"src/c.ts": _G3_TSLOOP("const n = r.next;")}),
    ("3-py-ok", "caminho", {"src/c.py": _G3_PYPATH('"/srv", name')}),
    ("3-ts-ok", "caminho", {"src/c.ts": _G3_TSPATH('"/srv", name')}),
    ("3-go-ok", "caminho", {"src/c.go": _G3_GOPATH('"/srv", nome')}),
    ("4-rs-ok", "injecao", {"src/c.rs": _G3_RS("let n = raw.len();").replace("&col.as_str()", "&col")}),
    ("5-java-mesmo-pacote", "injecao", {"src/b/Safe.java": _G3_SAFE("b"), "src/b/App.java": _G3_JAPP("package b;\n")}),
    ("5-java-import", "injecao", {"src/b/Safe.java": _G3_SAFE("b"), "src/c/App.java": _G3_JAPP("package c;\n\nimport b.Safe;\n")}),
    ("1h-q-ok", "injecao", _G3_py('''
    def listar(cur, col, rows):
        if col not in ALLOWED:
            raise ValueError(col)
        q = "SELECT * FROM t ORDER BY " + col
        for r in rows:
            cur.execute(q)
            n = r
 ''')),
    ("1h-parts-ok", "injecao", _G3_py('''
    def listar(cur, col, rows):
        if col not in ALLOWED:
            raise ValueError(col)
        parts = [col]
        for r in rows:
            cur.execute(f"SELECT {', '.join(parts)} FROM t")
 ''')),
    ("1h-ts-push-ok", "injecao", _G3_ts('''
    export function listar(db: Db, col: string, rows: string[]) {
      if (!ALLOWED.has(col)) {
        throw new Error(col);
      }
      const parts: string[] = [col];
      for (const r of rows) {
        db.query("SELECT " + parts.join(", ") + " FROM t");
      }
    }
 ''')),
]
