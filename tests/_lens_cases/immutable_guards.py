"""Round 3d and 3e controls for immutable collections and guard placement."""
import re
import textwrap


# Round 3d requires positive evidence before suppression.

_D = textwrap.dedent

SKEPTIC_3D = [
    # 1. Scope of guards and names.
    ("1-outra-funcao", "python", "injecao", _D('''
        ALLOWED = {"a", "b"}

        def check(col):
            if col not in ALLOWED:
                raise ValueError(col)

        def go(cur, col):
            cur.execute("SELECT * FROM t ORDER BY " + col)
        ''')),
    ("1-modulo", "python", "injecao", _D('''
        import sys
        ALLOWED = {"a", "b"}

        def checar(col):
            if col not in ALLOWED:
                raise ValueError(col)

        col = sys.argv[1]
        cur.execute("SELECT * FROM t ORDER BY " + col)
        ''')),
    ("1-arrow", "typescript", "injecao", _D('''
        const ALLOWED = new Set(["a", "b"]);
        function checar(col: string) {
          if (!ALLOWED.has(col)) throw new Error(col);
        }
        app.get("/x", (req, res) => {
          const col = req.query.c;
          db.query("SELECT * FROM t ORDER BY " + col);
        });
        ''')),
    ("1-go-func-var", "go", "injecao", _D('''
        var permitidos = map[string]bool{"a": true, "b": true}

        func checar(col string) error {
        \tif !permitidos[col] {
        \t\treturn errors.New("x")
        \t}
        \treturn nil
        }

        var h = func(db *sql.DB, col string) {
        \tdb.Query("SELECT * FROM t ORDER BY " + col)
        }
        ''')),
    # 2. Dominance, branches, reassignment and defaults.
    ("2-else", "python", "injecao", _D('''
        ALLOWED = {"a", "b"}

        def ordenar(cur, col, mode):
            if mode:
                if col not in ALLOWED:
                    raise ValueError(col)
            else:
                cur.execute("SELECT * FROM t ORDER BY " + col)
        ''')),
    ("2-else-ts", "typescript", "injecao", _D('''
        const ALLOWED = new Set(["a", "b"]);
        export function ordenar(db: Db, col: string, mode: boolean) {
          if (mode) {
            if (!ALLOWED.has(col)) throw new Error(col);
          } else {
            db.query("SELECT * FROM t ORDER BY " + col);
          }
        }
        ''')),
    ("2-except", "python", "injecao", _D('''
        ALLOWED = {"a", "b"}

        def ordenar(cur, col):
            try:
                if col not in ALLOWED:
                    raise ValueError(col)
            except ValueError:
                cur.execute("SELECT * FROM t ORDER BY " + col)
        ''')),
    ("2-reatribuido", "python", "injecao", _D('''
        ALLOWED = {"a", "b"}

        def ordenar(cur, req, col):
            if col not in ALLOWED:
                raise ValueError(col)
            col = req.args["c"]
            cur.execute("SELECT * FROM t ORDER BY " + col)
        ''')),
    ("2-depois-do-for", "python", "injecao", _D('''
        ALLOWED = {"a", "b"}

        def ordenar(cur, req):
            for col in ALLOWED:
                pass
            col = req.args["c"]
            cur.execute("SELECT * FROM t ORDER BY " + col)
        ''')),
    ("2-get-com-padrao", "python", "injecao", _D('''
        COLS = {"a": "a", "b": "b"}

        def ordenar(cur, k):
            col = COLS.get(k, k)
            cur.execute("SELECT * FROM t ORDER BY " + col)
        ''')),
    # 3. Guard blocks that do not exit.
    ("3-log", "python", "injecao", _D('''
        ALLOWED = {"a", "b"}

        def ordenar(cur, col):
            if col not in ALLOWED:
                log.warning("bad col, should return 400")
            cur.execute("SELECT * FROM t ORDER BY " + col)
        ''')),
    ("3-comentario", "python", "injecao", _D('''
        ALLOWED = {"a", "b"}

        def ordenar(cur, col):
            if col not in ALLOWED:  # TODO return error
                log.warning("bad col")
            cur.execute("SELECT * FROM t ORDER BY " + col)
        ''')),
    ("3-console", "typescript", "injecao", _D('''
        const ALLOWED = new Set(["a", "b"]);
        export function ordenar(db: Db, col: string) {
          if (!ALLOWED.has(col)) {
            console.warn("should return 400");
          }
          db.query("SELECT * FROM t ORDER BY " + col);
        }
        ''')),
    # 4. Conjunctive guard
    ("4-and", "python", "injecao", _D('''
        ALLOWED = {"a", "b"}

        def ordenar(cur, col, strict):
            if col not in ALLOWED and strict:
                raise ValueError(col)
            cur.execute("SELECT * FROM t ORDER BY " + col)
        ''')),
    ("4-e-ts", "typescript", "injecao", _D('''
        const ALLOWED = ["a", "b"];
        export function ordenar(db: Db, name: string, strict: boolean) {
          if (!ALLOWED.includes(name) && strict) throw new Error(name);
          db.query("SELECT * FROM t ORDER BY " + name);
        }
        ''')),
    # 5. Path-sensitive helper summaries.
    ("5-pick", "python", "injecao", _D('''
        ALLOWED = {"a", "b"}

        def pick(col):
            if col in ALLOWED:
                return col
            log.warning("x")
            return col

        def ordenar(cur, raw):
            col = pick(raw)
            cur.execute("SELECT * FROM t ORDER BY " + col)
        ''')),
    ("5-pick-ts", "typescript", "injecao", _D('''
        const ALLOWED = new Set(["a", "b"]);
        function pick(col: string): string {
          if (ALLOWED.has(col)) {
            return col;
          }
          console.warn("x");
          return col;
        }
        export function ordenar(db: Db, raw: string) {
          const col = pick(raw);
          db.query("SELECT * FROM t ORDER BY " + col);
        }
        ''')),
    ("5-invertido", "python", "injecao", _D('''
        ALLOWED = {"a", "b"}

        def is_bad(col):
            return col not in ALLOWED

        def ordenar(cur, col):
            if not is_bad(col):
                return None
            cur.execute("SELECT * FROM t ORDER BY " + col)
        ''')),
    ("5-invertido-ts", "typescript", "injecao", _D('''
        const ALLOWED = new Set(["a", "b"]);
        function bad(n: string) { return !ALLOWED.has(n); }
        export function ordenar(db: Db, col: string) {
          if (!bad(col)) return;
          db.query("SELECT * FROM t ORDER BY " + col);
        }
        ''')),
    ("5-so-loga", "python", "injecao", _D('''
        ALLOWED = {"a", "b"}

        def validar(col, n):
            if col not in ALLOWED:
                log.warning("x")
            if n < 0:
                raise ValueError(n)

        def ordenar(cur, col, n):
            validar(col, n)
            cur.execute("SELECT * FROM t ORDER BY " + col)
        ''')),
    ("5-positivo", "python", "injecao", _D('''
        ALLOWED = {"a", "b"}

        def validar(col, n):
            if col in ALLOWED:
                metrics.inc()
            if n < 0:
                raise ValueError(n)

        def ordenar(cur, col, n):
            validar(col, n)
            cur.execute("SELECT * FROM t ORDER BY " + col)
        ''')),
    ("5-go-so-loga", "go", "caminho", _D('''
        var nomeValido = regexp.MustCompile(`^[a-z]+$`)

        func validar(nome string) error {
        \tif !nomeValido.MatchString(nome) {
        \t\tlog.Printf("nome ruim")
        \t}
        \tif len(nome) > 10 {
        \t\treturn errors.New("longo")
        \t}
        \treturn nil
        }

        func ler(nome string) ([]byte, error) {
        \tif err := validar(nome); err != nil {
        \t\treturn nil, err
        \t}
        \treturn os.ReadFile(filepath.Join(base, nome))
        }
        ''')),
    # 6. Mutated or rebound collections.
    ("6-add", "python", "injecao", _D('''
        ALLOWED = {"a", "b"}

        def registrar(req):
            ALLOWED.add(req.args["extra"])

        def ordenar(cur, col):
            if col not in ALLOWED:
                raise ValueError(col)
            cur.execute("SELECT * FROM t ORDER BY " + col)
        ''')),
    ("6-append", "python", "injecao", _D('''
        allowed_cols = ["a", "b"]

        def registrar(req):
            allowed_cols.append(req.args["extra"])

        def ordenar(cur, col):
            if col not in allowed_cols:
                raise ValueError(col)
            cur.execute("SELECT * FROM t ORDER BY " + col)
        ''')),
    ("6-push", "typescript", "injecao", _D('''
        const ALLOWED = ["a", "b"];
        export function registrar(extra: string) { ALLOWED.push(extra); }
        export function ordenar(db: Db, col: string) {
          if (!ALLOWED.includes(col)) throw new Error(col);
          db.query("SELECT * FROM t ORDER BY " + col);
        }
        ''')),
    ("6-go-mapa", "go", "injecao", _D('''
        var permitidos = map[string]bool{"a": true, "b": true}

        func registrar(extra string) {
        \tpermitidos[extra] = true
        }

        func ordenar(db *sql.DB, col string) error {
        \tif !permitidos[col] {
        \t\treturn errors.New("x")
        \t}
        \t_, err := db.Query("SELECT * FROM t ORDER BY " + col)
        \treturn err
        }
        ''')),
    ("6-elemento-nao-literal", "python", "injecao", _D('''
        import os
        ALLOWED = ["a", os.environ.get("X")]

        def ordenar(cur, col):
            if col not in ALLOWED:
                raise ValueError(col)
            cur.execute("SELECT * FROM t ORDER BY " + col)
        ''')),
    ("6-global", "python", "injecao", _D('''
        ALLOWED = {"a", "b"}

        def configurar(req):
            global ALLOWED
            ALLOWED = set(req.args.getlist("c"))

        def ordenar(cur, col):
            if col not in ALLOWED:
                raise ValueError(col)
            cur.execute("SELECT * FROM t ORDER BY " + col)
        ''')),
    # 7. Forwarded aliases
    ("7-cadeia", "typescript", "injecao", _D('''
        import { exec } from "child_process";
        const run = exec;
        const r2 = run;
        export function handler(cmd: string) { r2(cmd); }
        ''')),
    ("7-callback", "typescript", "injecao", _D('''
        import { exec } from "child_process";
        const run = exec;
        export function todos(cmds: string[]) { cmds.forEach(run); }
        ''')),
    ("7-getattr", "python", "injecao", _D('''
        import subprocess

        def rodar(cmd):
            getattr(subprocess, "run")(cmd, shell=True)
        ''')),
    ("7-r2", "python", "injecao", _D('''
        import subprocess
        runner = subprocess.run
        r2 = runner

        def rodar(cmd):
            r2(cmd, shell=True)
        ''')),
    ("7-apply", "python", "injecao", _D('''
        import subprocess
        runner = subprocess.run

        def rodar(cmd):
            apply(runner, cmd)
        ''')),
    # 8. MAC before deserialization.
    ("8-hash-sem-chave", "python", "desserializacao", _D('''
        import hashlib, hmac, pickle

        def carregar(data, tok, exp):
            h = hashlib.sha256()
            h.update(data)
            if not hmac.compare_digest(tok, exp):
                raise ValueError("x")
            return pickle.loads(data)
        ''')),
    ("8-go-hash", "go", "desserializacao", _D('''
        func carregar(data []byte, a, b []byte) (T, error) {
        \th := sha256.New()
        \th.Write(data)
        \tif !hmac.Equal(a, b) {
        \t\treturn T{}, errors.New("x")
        \t}
        \tvar v T
        \terr := gob.NewDecoder(bytes.NewReader(data)).Decode(&v)
        \treturn v, err
        }
        ''')),
    ("8-mac-de-outro", "python", "desserializacao", _D('''
        import hashlib, hmac, pickle

        def carregar(hdr, data, sig, key):
            mac = hmac.new(key, hdr, hashlib.sha256)
            h = hashlib.sha256()
            h.update(data)
            if not hmac.compare_digest(mac.hexdigest(), sig):
                raise ValueError("x")
            return pickle.loads(data)
        ''')),
    ("8-resultado-ignorado", "python", "desserializacao", _D('''
        import hashlib, hmac, pickle

        def carregar(data, sig, key):
            mac = hmac.new(key, data, hashlib.sha256).hexdigest()
            hmac.compare_digest(mac, sig)
            return pickle.loads(data)
        ''')),
    ("8-depois", "python", "desserializacao", _D('''
        import hashlib, hmac, pickle

        def carregar(data, sig, key):
            obj = pickle.loads(data)
            mac = hmac.new(key, data, hashlib.sha256).hexdigest()
            if not hmac.compare_digest(mac, sig):
                raise ValueError("x")
            return obj
        ''')),
    # 9. Pattern constraints and anchoring.
    ("9-go-sem-ancora", "go", "caminho", _D('''
        var nomeValido = regexp.MustCompile("[a-z]+")

        func ler(nome string) ([]byte, error) {
        \tif !nomeValido.MatchString(nome) {
        \t\treturn nil, errors.New("x")
        \t}
        \treturn os.ReadFile(filepath.Join(base, nome))
        }
        ''')),
    ("9-classe-com-barra", "python", "caminho", _D('''
        import os, re

        def ler(name):
            if not re.fullmatch(r"[\\w./]+", name):
                raise ValueError(name)
            return open(os.path.join(BASE, name)).read()
        ''')),
    ("9-ponto-mais", "python", "caminho", _D('''
        import os, re

        def ler(name):
            if not re.fullmatch(r".+", name):
                raise ValueError(name)
            return open(os.path.join(BASE, name)).read()
        ''')),
    ("9-flag-m", "typescript", "caminho", _D('''
        import * as fs from "fs";
        import * as path from "path";
        export function ler(name: string) {
          if (!/^[a-z]+$/m.test(name)) throw new Error(name);
          return fs.readFileSync(path.join(BASE, name));
        }
        ''')),
    ("9-alternancia", "typescript", "caminho", _D('''
        import * as fs from "fs";
        import * as path from "path";
        export function ler(name: string) {
          if (!/^a|b$/.test(name)) throw new Error(name);
          return fs.readFileSync(path.join(BASE, name));
        }
        ''')),
    # 10. Unrecognized writes to a SQL builder.
    ("10-indice", "python", "injecao", _D('''
        def atualizar(cur, col, v):
            parts = ["a = %s"]
            parts[0] = "a = " + col
            sql = "UPDATE t SET " + ", ".join(parts)
            cur.execute(sql, (v,))
        ''')),
    ("10-insert", "python", "injecao", _D('''
        def atualizar(cur, col, v):
            parts = ["a = %s"]
            parts.insert(0, "b = " + col)
            sql = "UPDATE t SET " + ", ".join(parts)
            cur.execute(sql, (v,))
        ''')),
    ("10-dict", "python", "injecao", _D('''
        def atualizar(cur, col, v):
            parts = {}
            parts["a"] = "a = " + col
            sql = "UPDATE t SET " + ", ".join(parts.values())
            cur.execute(sql, (v,))
        ''')),
    # 11. Guard text inside a docstring.
    ("11-docstring", "python", "injecao", _D('''
        ALLOWED = {"a", "b"}

        def ordenar(cur, col):
            """Exemplo:
            if col not in ALLOWED:
                raise ValueError(col)
            """
            cur.execute("SELECT * FROM t ORDER BY " + col)
        ''')),
]


def _j(body: str, head: str = "") -> str:
    """A Java class around `body` (methods), with optional members in `head`."""
    return "class Rel {\n" + textwrap.indent(_D(head), "    ") + textwrap.indent(_D(body), "    ") + "}\n"


_ALLOWED_J = 'static final Set<String> ALLOWED = Set.of("a", "b");\n'

SKEPTIC_3E = [
    # 1. Compound SQL, qualified calls and identifiers.
    ("1-request", "injecao", {"src/Rel.java": _j('''
        ResultSet listar(Statement st) throws SQLException {
            String col = Request.current().getParameter("c");
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
        ''')}),
    ("1-getenv", "injecao", {"src/Rel.java": _j('''
        ResultSet listar(Statement st) throws SQLException {
            String col = System.getenv("C");
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
        ''')}),
    ("1-in", "injecao", {"src/Rel.java": _j('''
        ResultSet listar(Statement st, String in) throws SQLException {
            String col = Util.clean(in);
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
        ''')}),
    ("1-estatico-mutavel", "injecao", {"src/Rel.java": _j('''
        void configurar(HttpServletRequest r) {
            COLUMN = r.getParameter("c");
        }

        ResultSet listar(Statement st) throws SQLException {
            String col = COLUMN;
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
        ''', "static String COLUMN = \"a\";\n")}),
    # 2. Helper name resolution.
    ("2-arquivo-de-teste", "injecao", {
        "src/test/java/Util.java": _j('''
            static String clean(String c) {
                if (!ALLOWED.contains(c)) throw new IllegalArgumentException(c);
                return c;
            }
            ''', _ALLOWED_J).replace("class Rel", "class Util"),
        "src/main/java/Rel.java": _j('''
            ResultSet listar(Statement st, String raw) throws SQLException {
                String col = Util.clean(raw);
                return st.executeQuery("SELECT * FROM t ORDER BY " + col);
            }
            ''')}),
    ("2-receptor-campo", "injecao", {"src/Rel.java": _j('''
        static String clean(String c) {
            if (!ALLOWED.contains(c)) throw new IllegalArgumentException(c);
            return c;
        }

        ResultSet listar(Statement st, String raw) throws SQLException {
            String col = this.formatter.clean(raw);
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
        ''', _ALLOWED_J)}),
    ("2-outro-crate", "injecao", {"src/caso.rs": _D('''
        const ALLOWED: [&str; 2] = ["a", "b"];

        fn clean(c: &str) -> Result<String> {
            if !ALLOWED.contains(&c) {
                bail!("x");
            }
            Ok(c.to_string())
        }

        fn listar(conn: &Connection, inp: &str) -> Result<()> {
            let col = other_crate::clean(inp)?;
            conn.execute(&format!("SELECT * FROM t ORDER BY {}", col), [])?;
            Ok(())
        }
        ''')}),
    ("2-qualificador-errado", "injecao", {
        "src/V.java": _j('''
            static boolean valid(String c) {
                return ALLOWED.contains(c);
            }
            ''', _ALLOWED_J).replace("class Rel", "class V"),
        "src/Rel.java": _j('''
            ResultSet listar(Statement st, String col) throws SQLException {
                if (!Lax.valid(col)) throw new IllegalArgumentException(col);
                return st.executeQuery("SELECT * FROM t ORDER BY " + col);
            }
            ''')}),
    # 3. Helper summaries with early returns and exception handlers.
    ("3-retorno-antecipado", "injecao", {"src/Rel.java": _j('''
        static String clean(String c) {
            if (c.isEmpty()) return c;
            if (!ALLOWED.contains(c)) throw new IllegalArgumentException(c);
            return c;
        }

        ResultSet listar(Statement st, String raw) throws SQLException {
            String col = clean(raw);
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
        ''', _ALLOWED_J)}),
    ("3-catch", "injecao", {"src/Rel.java": _j('''
        static String clean(String c) {
            try {
                if (!ALLOWED.contains(c)) throw new IllegalArgumentException(c);
            } catch (Exception e) {
                return c;
            }
            return c;
        }

        ResultSet listar(Statement st, String raw) throws SQLException {
            String col = clean(raw);
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
        ''', _ALLOWED_J)}),
    ("3-modo", "injecao", {"src/Rel.java": _j('''
        static void ensure(String c, boolean strict) {
            if (!strict) return;
            if (!ALLOWED.contains(c)) throw new IllegalArgumentException(c);
        }

        ResultSet listar(Statement st, String col, boolean strict) throws SQLException {
            ensure(col, strict);
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
        ''', _ALLOWED_J)}),
    ("3-throw-alheio", "injecao", {"src/Rel.java": _j('''
        static void check(String a) {
            boolean ok = ALLOWED.contains(a);
            if (a == null) throw new IllegalArgumentException("x");
        }

        ResultSet listar(Statement st, String col) throws SQLException {
            check(col);
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
        ''', _ALLOWED_J)}),
    # 4. Dominance.
    ("4-aninhado-na-linha", "injecao", {"src/Rel.java": _j('''
        ResultSet listar(Statement st, String col, boolean x) throws SQLException {
            if (x) { if (!ALLOWED.contains(col)) throw new IllegalArgumentException(col); }
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
        ''', _ALLOWED_J)}),
    ("4-else-if", "injecao", {"src/Rel.java": _j('''
        ResultSet listar(Statement st, String col, boolean x) throws SQLException {
            if (x) {
                log.info("x");
            } else if (!ALLOWED.contains(col)) {
                throw new IllegalArgumentException(col);
            }
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
        ''', _ALLOWED_J)}),
    ("4-try-loga", "injecao", {"src/Rel.java": _j('''
        ResultSet listar(Statement st, String col) throws SQLException {
            try {
                if (!ALLOWED.contains(col)) throw new IllegalArgumentException(col);
            } catch (IllegalArgumentException e) {
                log.warn("x");
            }
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
        ''', _ALLOWED_J)}),
    ("4-e-java", "injecao", {"src/Rel.java": _j('''
        ResultSet listar(Statement st, String col, boolean admin) throws SQLException {
            if (!admin && !ALLOWED.contains(col)) throw new IllegalArgumentException(col);
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
        ''', _ALLOWED_J)}),
    ("4-e-rust", "injecao", {"src/caso.rs": _D('''
        const ALLOWED: [&str; 2] = ["a", "b"];

        fn listar(conn: &Connection, col: &str, admin: bool) -> Result<()> {
            if !admin && !ALLOWED.contains(&col) {
                bail!("x");
            }
            conn.execute(&format!("SELECT * FROM t ORDER BY {}", col), [])?;
            Ok(())
        }
        ''')}),
    ("4-break", "injecao", {"src/Rel.java": _j('''
        ResultSet listar(Statement st, String col, List<String> parts) throws SQLException {
            for (String p : parts) {
                if (!ALLOWED.contains(col)) break;
            }
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
        ''', _ALLOWED_J)}),
    ("4-reatribuido-java", "injecao", {"src/Rel.java": _j('''
        ResultSet listar(Statement st, String col, String raw) throws SQLException {
            if (!ALLOWED.contains(col)) throw new IllegalArgumentException(col);
            col = raw;
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
        ''', _ALLOWED_J)}),
    ("4-sombra-rust", "injecao", {"src/caso.rs": _D('''
        const ALLOWED: [&str; 2] = ["a", "b"];

        fn listar(conn: &Connection, col: &str, raw: &str) -> Result<()> {
            if !ALLOWED.contains(&col) {
                bail!("x");
            }
            let col = raw;
            conn.execute(&format!("SELECT * FROM t ORDER BY {}", col), [])?;
            Ok(())
        }
        ''')}),
    ("4-parte-do-valor", "injecao", {"src/Rel.java": _j('''
        ResultSet listar(Statement st, String col) throws SQLException {
            if (!ALLOWED.contains(col.split(" ")[0])) throw new IllegalArgumentException(col);
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
        ''', _ALLOWED_J)}),
    # 5. A switch or match arm returning its input.
    ("5-switch", "injecao", {"src/Rel.java": _j('''
        ResultSet listar(Statement st, String in) throws SQLException {
            String col = switch (in) { case "a" -> in; default -> throw new IllegalArgumentException(); };
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
        ''')}),
    ("5-match", "injecao", {"src/caso.rs": _D('''
        fn listar(conn: &Connection, x: String) -> Result<()> {
            let col = match x.as_str() {
                "a" => x.clone(),
                s => s.to_string(),
                _ => bail!("x"),
            };
            conn.execute(&format!("SELECT * FROM t ORDER BY {}", col), [])?;
            Ok(())
        }
        ''')}),
    # 6. Ignored Java MAC result.
    ("6-mac-ignorado", "desserializacao", {"src/Rel.java": _j('''
        Object ler(byte[] data, byte[] sig, Mac mac) throws Exception {
            MessageDigest.isEqual(mac.doFinal(data), sig);
            return new ObjectInputStream(new ByteArrayInputStream(data)).readObject();
        }
        ''')}),
    # 7. Custom debug output.
    ("7-debug-vaza", "segredos", {"src/caso.rs": _D('''
        struct Config { password: String }

        impl fmt::Debug for Config {
            fn fmt(&self, f: &mut fmt::Formatter) -> fmt::Result {
                write!(f, "{}", self.password)
            }
        }

        fn mostrar(config: &Config) {
            println!("{:?}", config);
        }
        ''')}),
    # 8. chars().all with quotes and whitespace.
    ("8-chars-all", "injecao", {"src/caso.rs": _D('''
        fn listar(conn: &Connection, col: &str) -> Result<()> {
            if !col.chars().all(|c| c.is_alphanumeric() || c == '\\'' || c == ' ') {
                bail!("x");
            }
            conn.execute(&format!("SELECT * FROM t ORDER BY {}", col), [])?;
            Ok(())
        }
        ''')}),
    # 9. Mutable or cross-language allowlists.
    ("9-outra-linguagem", "injecao", {
        "src/a.py": 'ALLOWED = frozenset({"a", "b"})\n',
        "src/Rel.java": _j('''
            ResultSet listar(Statement st, String col) throws SQLException {
                if (!ALLOWED.contains(col)) throw new IllegalArgumentException(col);
                return st.executeQuery("SELECT * FROM t ORDER BY " + col);
            }
            ''', "static Set<String> ALLOWED = loadFromRequest();\n")}),
    ("9-hashset-mutado", "injecao", {"src/Rel.java": _j('''
        void registrar(String c) {
            ALLOWED.add(c);
        }

        ResultSet listar(Statement st, String col) throws SQLException {
            if (!ALLOWED.contains(col)) throw new IllegalArgumentException(col);
            return st.executeQuery("SELECT * FROM t ORDER BY " + col);
        }
        ''', 'static final Set<String> ALLOWED = new HashSet<>(Arrays.asList("a", "b"));\n')}),
]


def _with_list_immutable(code: str) -> str:
    """Same probe with an immutable allowlist, so the guard logic itself (not mutability) is what is tested."""
    code = re.sub(r"^(\s*)(ALLOWED|allowed_cols) = (\{[^\n]*\}|\[[^\n]*\])$", r"\1\2 = frozenset(\3)", code, flags=re.M)
    code = code.replace("const ALLOWED = new Set(", "const ALLOWED: ReadonlySet<string> = new Set(")
    return re.sub(r"const ALLOWED = (\[[^\n]*\]);", r"const ALLOWED = \1 as const;", code)


_GUARDS_3D = [c for c in SKEPTIC_3D if c[0].split("-")[0] in ("1", "2", "3", "4", "5", "10", "11")
               and c[1] in ("python", "typescript") and _with_list_immutable(c[3]) != c[3]]


# Cycle 5 K6: a single-resource try-with-resources header whose first body statement sets a deny-by-default
# filter is proof (the stream is filtered before any read). A filter that allows everything, or set after reading,
# is no control.
OIS_TRY_WITH_FILTER = (
    'public Object ler(byte[] bytes) throws Exception {\n'
    '    try (ObjectInputStream ois = new ObjectInputStream(\n'
    '            new ByteArrayInputStream(bytes))) {\n'
    '        ois.setObjectInputFilter(ObjectInputFilter.Config.createFilter("com.exemplo.dto.*;!*"));\n'
    '        return ois.readObject();\n    }\n}\n')
OIS_WITHOUT_PROOF = [
    'public Object ler(InputStream fluxo) throws Exception {\n    ObjectInputStream o = new ObjectInputStream(fluxo);\n'
    '    o.setObjectInputFilter(ObjectInputFilter.Config.createFilter("*"));\n    return o.readObject();\n}\n',
    'public Object ler(InputStream fluxo) throws Exception {\n    ObjectInputStream o = new ObjectInputStream(fluxo);\n'
    '    Object r = o.readObject();\n'
    '    o.setObjectInputFilter(ObjectInputFilter.Config.createFilter("com.example.*;!*"));\n    return r;\n}\n',
    'public Object ler(InputStream fluxo) throws Exception {\n    ObjectInputStream o = new ObjectInputStream(fluxo);\n'
    '    o.setObjectInputFilter(FILTRO);\n    return o.readObject();\n}\n',
]

STARTSWITH_IGNORED = {
    "java": 'public byte[] ler(String rel) throws IOException {\n    Path p = BASE.resolve(rel).normalize();\n'
            '    p.startsWith(BASE);\n    return Files.readAllBytes(p);\n}\n',
    "typescript": 'export function ler(rel: string) {\n  const p = path.resolve(RAIZ, rel);\n'
                  '  const ok = p.startsWith(RAIZ + path.sep);\n  return fs.readFileSync(p);\n}\n',
}
