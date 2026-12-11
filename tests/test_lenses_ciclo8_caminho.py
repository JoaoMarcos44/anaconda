"""Cycle 8, caminho lens: precision credits (C4, C11-C16, P2a-P2d, P3, P8, P12) and their kept near-misses.

Each credited probe (espera=False) must clear the caminho lens; each kept probe (espera=True) is the broken twin of
a credit written in other syntax, or an adversarial variant, and must keep it.
"""
import textwrap
import time

import pytest

from anaconda_harness import lenses

SUF = {"python": "py", "java": "java", "typescript": "ts", "rust": "rs", "go": "go"}

PROBES = [
    # --- C11 binding hygiene: a sanitizer credits only its own result; a decoder after the guard breaks it ---
    ("c11-py-resultado", "python", '''
        AVATARES = "/srv/avatares"

        def enviar(request):
            f = request.files["foto"]
            nome = secure_filename(f.filename)
            f.save(os.path.join(AVATARES, nome))
        ''', False),
    ("c11-py-ignora-resultado", "python", '''
        AVATARES = "/srv/avatares"

        def enviar(request):
            f = request.files["foto"]
            nome = secure_filename(f.filename)
            f.save(os.path.join(AVATARES, f.filename))
        ''', True),
    ("c11-go-decodifica-depois", "go", '''
        func (s *Store) Open(escaped string) (*os.File, error) {
        \tif !filepath.IsLocal(escaped) {
        \t\treturn nil, errors.New("bad")
        \t}
        \tname, err := url.PathUnescape(escaped)
        \tif err != nil {
        \t\treturn nil, err
        \t}
        \treturn os.Open(filepath.Join("/srv/docs", name))
        }
        ''', True),
    ("c11-go-decodifica-antes", "go", '''
        func (s *Store) Open(escaped string) (*os.File, error) {
        \tname, err := url.PathUnescape(escaped)
        \tif err != nil {
        \t\treturn nil, err
        \t}
        \tif !filepath.IsLocal(name) {
        \t\treturn nil, errors.New("bad")
        \t}
        \treturn os.Open(filepath.Join("/srv/docs", name))
        }
        ''', False),

    # --- C12 containment check with abort (construction line and later effects) ---
    ("c12-py-commonpath", "python", '''
        RAIZ = "/srv/relatorios"

        def baixar(nome):
            base = os.path.realpath(RAIZ)
            alvo = os.path.realpath(os.path.join(base, nome))
            if os.path.commonpath([base, alvo]) != base:
                abort(404)
            return send_file(alvo)
        ''', False),
    ("c12-py-commonpath-so-loga", "python", '''
        RAIZ = "/srv/relatorios"

        def baixar(nome):
            base = os.path.realpath(RAIZ)
            alvo = os.path.realpath(os.path.join(base, nome))
            if os.path.commonpath([base, alvo]) != base:
                log.warning("fora")
            return send_file(alvo)
        ''', True),
    ("c12-go-rel-err", "go", '''
        const root = "/srv/media"

        func thumb(w http.ResponseWriter, r *http.Request) {
        \tname := r.URL.Query().Get("f")
        \ttarget := filepath.Join(root, name)
        \trel, err := filepath.Rel(root, target)
        \tif err != nil || rel == ".." || strings.HasPrefix(rel, ".."+string(filepath.Separator)) {
        \t\thttp.NotFound(w, r)
        \t\treturn
        \t}
        \tf, _ := os.Open(target)
        \tdefer f.Close()
        }
        ''', False),
    ("c12-go-rel-sem-return", "go", '''
        const root = "/srv/media"

        func thumb(w http.ResponseWriter, r *http.Request) {
        \tname := r.URL.Query().Get("f")
        \ttarget := filepath.Join(root, name)
        \trel, err := filepath.Rel(root, target)
        \tif err != nil || rel == ".." || strings.HasPrefix(rel, ".."+string(filepath.Separator)) {
        \t\thttp.NotFound(w, r)
        \t}
        \tf, _ := os.Open(target)
        \tdefer f.Close()
        }
        ''', True),
    ("c12-java-canonical-separador", "java", '''
        class Pacotes {
            private static final File DESTINO = new File("/opt/pacotes");

            void gravar(String nome, InputStream in) throws IOException {
                String base = DESTINO.getCanonicalPath();
                File alvo = new File(DESTINO, nome);
                if (!alvo.getCanonicalPath().startsWith(base + File.separator)) {
                    throw new IOException("fora");
                }
                Files.copy(in, alvo.toPath());
            }
        }
        ''', False),
    ("c12-java-canonical-sem-separador", "java", '''
        class Pacotes {
            private static final File DESTINO = new File("/opt/pacotes");

            void gravar(String nome, InputStream in) throws IOException {
                String base = DESTINO.getCanonicalPath();
                File alvo = new File(DESTINO, nome);
                if (!alvo.getCanonicalPath().startsWith(base)) {
                    throw new IOException("fora");
                }
                Files.copy(in, alvo.toPath());
            }
        }
        ''', True),

    # --- C16 helper-return credit (with P2a stable field base, P2c positive form) ---
    ("c16-rust-canonicalize-ajudante", "rust", '''
        pub struct Raiz { root: PathBuf }

        impl Raiz {
            pub fn new(root: &Path) -> io::Result<Self> {
                Ok(Self { root: std::fs::canonicalize(root)? })
            }

            pub fn abrir(&self, relativo: &str) -> Option<PathBuf> {
                let candidato = std::fs::canonicalize(self.root.join(relativo)).ok()?;
                if candidato.starts_with(&self.root) && candidato.is_file() {
                    Some(candidato)
                } else {
                    None
                }
            }
        }
        ''', False),
    ("c16-rust-sem-canonicalize", "rust", '''
        pub struct Raiz { root: PathBuf }

        impl Raiz {
            pub fn new(root: &Path) -> io::Result<Self> {
                Ok(Self { root: std::fs::canonicalize(root)? })
            }

            pub fn abrir(&self, relativo: &str) -> Option<PathBuf> {
                let candidato = self.root.join(relativo);
                if candidato.starts_with(&self.root) && candidato.is_file() {
                    Some(candidato)
                } else {
                    None
                }
            }
        }
        ''', True),
    ("c16-rust-disjuncao", "rust", '''
        pub struct Raiz { root: PathBuf }

        impl Raiz {
            pub fn new(root: &Path) -> io::Result<Self> {
                Ok(Self { root: std::fs::canonicalize(root)? })
            }

            pub fn abrir(&self, relativo: &str) -> Option<PathBuf> {
                let candidato = std::fs::canonicalize(self.root.join(relativo)).ok()?;
                if candidato.starts_with(&self.root) || candidato.is_file() {
                    Some(candidato)
                } else {
                    None
                }
            }
        }
        ''', True),

    # --- C13 archive extraction: per-entry containment, no link materialization ---
    ("c13-go-tar-islocal", "go", {
        "src/untar.go": textwrap.dedent('''
            func extractTar(tr *tar.Reader, dest string) error {
            \tfor {
            \t\thdr, err := tr.Next()
            \t\tif err == io.EOF {
            \t\t\treturn nil
            \t\t}
            \t\tif err != nil {
            \t\t\treturn err
            \t\t}
            \t\tif !filepath.IsLocal(hdr.Name) {
            \t\t\treturn errors.New("bad entry")
            \t\t}
            \t\ttarget := filepath.Join(dest, hdr.Name)
            \t\tswitch hdr.Typeflag {
            \t\tcase tar.TypeDir:
            \t\t\terr = os.MkdirAll(target, 0o750)
            \t\tcase tar.TypeReg:
            \t\t\tvar out *os.File
            \t\t\tif out, err = os.OpenFile(target, os.O_CREATE|os.O_WRONLY, 0o640); err == nil {
            \t\t\t\t_, err = io.Copy(out, tr)
            \t\t\t\tout.Close()
            \t\t\t}
            \t\t}
            \t\tif err != nil {
            \t\t\treturn err
            \t\t}
            \t}
            }
            '''),
        "src/restore.go": textwrap.dedent('''
            const restoreRoot = "/var/lib/app/restore"

            func restore(c *gin.Context) {
            \tfh, err := c.FormFile("archive")
            \tif err != nil {
            \t\treturn
            \t}
            \tsrc, err := fh.Open()
            \tif err != nil {
            \t\treturn
            \t}
            \tdefer src.Close()
            \tgz, err := gzip.NewReader(src)
            \tif err != nil {
            \t\treturn
            \t}
            \tif err := extractTar(tar.NewReader(gz), restoreRoot); err != nil {
            \t\treturn
            \t}
            }
            '''),
    }, False),
    ("c13-go-tar-symlink", "go", {
        "src/untar.go": textwrap.dedent('''
            func extractTar(tr *tar.Reader, dest string) error {
            \tfor {
            \t\thdr, err := tr.Next()
            \t\tif err == io.EOF {
            \t\t\treturn nil
            \t\t}
            \t\tif err != nil {
            \t\t\treturn err
            \t\t}
            \t\tif !filepath.IsLocal(hdr.Name) {
            \t\t\treturn errors.New("bad entry")
            \t\t}
            \t\ttarget := filepath.Join(dest, hdr.Name)
            \t\tswitch hdr.Typeflag {
            \t\tcase tar.TypeSymlink:
            \t\t\terr = os.Symlink(hdr.Linkname, target)
            \t\tcase tar.TypeReg:
            \t\t\tvar out *os.File
            \t\t\tif out, err = os.OpenFile(target, os.O_CREATE|os.O_WRONLY, 0o640); err == nil {
            \t\t\t\t_, err = io.Copy(out, tr)
            \t\t\t\tout.Close()
            \t\t\t}
            \t\t}
            \t\tif err != nil {
            \t\t\treturn err
            \t\t}
            \t}
            }
            '''),
        "src/restore.go": textwrap.dedent('''
            const restoreRoot = "/var/lib/app/restore"

            func restore(c *gin.Context) {
            \tfh, err := c.FormFile("archive")
            \tif err != nil {
            \t\treturn
            \t}
            \tsrc, err := fh.Open()
            \tif err != nil {
            \t\treturn
            \t}
            \tdefer src.Close()
            \tgz, err := gzip.NewReader(src)
            \tif err != nil {
            \t\treturn
            \t}
            \tif err := extractTar(tar.NewReader(gz), restoreRoot); err != nil {
            \t\treturn
            \t}
            }
            '''),
    }, True),
    ("c13-rust-enclosed-continue", "rust", '''
        fn extrair(arquivo: File, destino: &Path) -> zip::result::ZipResult<()> {
            let mut zip = ZipArchive::new(arquivo)?;
            for i in 0..zip.len() {
                let mut item = zip.by_index(i)?;
                let Some(rel) = item.enclosed_name() else { continue };
                let mut saida = File::create(destino.join(rel))?;
                io::copy(&mut item, &mut saida)?;
            }
            Ok(())
        }
        ''', True),  # integration: `destino` is a raw parameter, no trusted base (closed-world callers refused)
    ("c13-rust-enclosed-continue-base-constante", "rust", '''
        const DESTINO: &str = "/srv/extraido";

        fn extrair(arquivo: File) -> zip::result::ZipResult<()> {
            let destino = Path::new(DESTINO);
            let mut zip = ZipArchive::new(arquivo)?;
            for i in 0..zip.len() {
                let mut item = zip.by_index(i)?;
                let Some(rel) = item.enclosed_name() else { continue };
                let mut saida = File::create(destino.join(rel))?;
                io::copy(&mut item, &mut saida)?;
            }
            Ok(())
        }
        ''', False),
    ("c13-rust-nome-cru", "rust", '''
        fn extrair(arquivo: File, destino: &Path) -> zip::result::ZipResult<()> {
            let mut zip = ZipArchive::new(arquivo)?;
            for i in 0..zip.len() {
                let mut item = zip.by_index(i)?;
                let nome = item.name().to_string();
                if nome.starts_with('/') { continue }
                let mut saida = File::create(destino.join(&nome))?;
                io::copy(&mut item, &mut saida)?;
            }
            Ok(())
        }
        ''', True),

    # --- C14 single-component name guards ---
    ("c14-go-clean-enraizado", "go", '''
        type Pages struct{ Root string }

        func (h *Pages) ServeHTTP(w http.ResponseWriter, r *http.Request) {
        \tname := r.URL.Query().Get("p")
        \tcleaned := filepath.Clean("/" + name)
        \tfull := filepath.Join("/srv/pages", cleaned)
        \thttp.ServeFile(w, r, full)
        }
        ''', False),
    ("c14-go-clean-cru", "go", '''
        type Pages struct{ Root string }

        func (h *Pages) ServeHTTP(w http.ResponseWriter, r *http.Request) {
        \tname := r.URL.Query().Get("p")
        \tcleaned := filepath.Clean(name)
        \tfull := filepath.Join("/srv/pages", cleaned)
        \thttp.ServeFile(w, r, full)
        }
        ''', True),
    ("c14-java-rejeita-pontos-e-barra", "java", '''
        class Anexos {
            private final Path raiz = Paths.get("/srv/anexos").toAbsolutePath().normalize();

            void salvar(MultipartFile file) throws IOException {
                String nome = StringUtils.cleanPath(file.getOriginalFilename());
                if (nome.isBlank() || nome.contains("..") || nome.contains("/")) {
                    throw new IllegalArgumentException("nome");
                }
                Path alvo = raiz.resolve(nome);
                Files.copy(file.getInputStream(), alvo);
            }
        }
        ''', False),
    ("c14-java-so-pontos", "java", '''
        class Anexos {
            private final Path raiz = Paths.get("/srv/anexos").toAbsolutePath().normalize();

            void salvar(MultipartFile file) throws IOException {
                String nome = file.getOriginalFilename();
                if (nome.contains("..")) {
                    throw new IllegalArgumentException("nome");
                }
                Path alvo = raiz.resolve(nome);
                Files.copy(file.getInputStream(), alvo);
            }
        }
        ''', True),
    ("c14-rust-todos-normais", "rust", '''
        const RAIZ: &str = "/srv/share";

        async fn ler(Query(q): Query<Params>) -> Result<Vec<u8>, StatusCode> {
            let pedido = Path::new(&q.path);
            let normal = pedido
                .components()
                .all(|c| matches!(c, Component::Normal(_)));
            if !normal {
                return Err(StatusCode::BAD_REQUEST);
            }
            let cheio = Path::new(RAIZ).join(pedido);
            tokio::fs::read(&cheio).await.map_err(|_| StatusCode::NOT_FOUND)
        }
        ''', False),
    ("c14-rust-so-parentdir", "rust", '''
        const RAIZ: &str = "/srv/share";

        async fn ler(Query(q): Query<Params>) -> Result<Vec<u8>, StatusCode> {
            let pedido = Path::new(&q.path);
            let sobe = pedido.components().any(|c| c == Component::ParentDir);
            if sobe {
                return Err(StatusCode::BAD_REQUEST);
            }
            let cheio = Path::new(RAIZ).join(pedido);
            tokio::fs::read(&cheio).await.map_err(|_| StatusCode::NOT_FOUND)
        }
        ''', True),
    ("c14-py-basename-sozinho", "python", '''
        PASTA = "/srv/arquivos"

        def ler(nome):
            seguro = os.path.basename(nome)
            return open(os.path.join(PASTA, seguro)).read()
        ''', True),
    ("c14-py-basename-com-prefixo", "python", '''
        PASTA = "/srv/arquivos"

        def gravar(nome, dados):
            seguro = os.path.basename(nome)
            guardado = f"{uuid.uuid4().hex}_{seguro}"
            with open(os.path.join(PASTA, guardado), "wb") as fh:
                fh.write(dados)
        ''', False),
    ("c14-py-basename-rejeita-pontos", "python", '''
        PASTA = "/srv/arquivos"

        def ler(nome):
            seguro = os.path.basename(nome)
            if seguro in ("", ".", ".."):
                raise ValueError(nome)
            return open(os.path.join(PASTA, seguro)).read()
        ''', False),
    ("c14-rust-file-name-uuid", "rust", '''
        const CAIXA: &str = "/srv/inbox";

        async fn receber(original: String, dados: Vec<u8>) -> io::Result<()> {
            let Some(base) = Path::new(&original).file_name().and_then(|n| n.to_str()) else {
                return Err(io::ErrorKind::InvalidInput.into());
            };
            let guardado = format!("{}-{}", Uuid::new_v4(), base);
            fs::write(Path::new(CAIXA).join(guardado), &dados)
        }
        ''', False),
    ("c14-rust-file-name-ignorado", "rust", '''
        const CAIXA: &str = "/srv/inbox";

        async fn receber(original: String, dados: Vec<u8>) -> io::Result<()> {
            let Some(base) = Path::new(&original).file_name().and_then(|n| n.to_str()) else {
                return Err(io::ErrorKind::InvalidInput.into());
            };
            fs::write(Path::new(CAIXA).join(&original), &dados)
        }
        ''', True),

    # --- C4 anchored regex guard, path profile ---
    ("c4-ts-regex-ancorada", "typescript", '''
        const NOTES_DIR = '/srv/notes';
        const NOME = /^[A-Za-z0-9_-]{1,64}\\.md$/;

        export async function salvar(req: Request, res: Response) {
          const name = req.params.name;
          if (NOME.exec(name) === null) {
            return res.status(400).end();
          }
          await writeFile(path.join(NOTES_DIR, name), req.body.content, 'utf8');
        }
        ''', False),
    ("c4-ts-regex-test", "typescript", '''
        const NOTES_DIR = '/srv/notes';

        export async function ler(req: Request, res: Response) {
          const name = req.params.name;
          if (!/^[a-z0-9-]+$/.test(name)) {
            return res.status(400).end();
          }
          return readFile(path.join(NOTES_DIR, name), 'utf8');
        }
        ''', False),
    ("c4-ts-regex-sem-ancora", "typescript", '''
        const NOTES_DIR = '/srv/notes';
        const NOME = /[A-Za-z0-9_-]{1,64}\\.md$/;

        export async function salvar(req: Request, res: Response) {
          const name = req.params.name;
          if (NOME.exec(name) === null) {
            return res.status(400).end();
          }
          await writeFile(path.join(NOTES_DIR, name), req.body.content, 'utf8');
        }
        ''', True),
    ("c4-ts-regex-aceita-pontos", "typescript", '''
        const NOTES_DIR = '/srv/notes';

        export async function ler(req: Request, res: Response) {
          const name = req.params.name;
          if (!/^[\\w.]+$/.test(name)) {
            return res.status(400).end();
          }
          return readFile(path.join(NOTES_DIR, name), 'utf8');
        }
        ''', True),

    # --- P3 res.sendFile root: proven constant root that is not "/" ---
    ("p3-ts-sendfile-root-constante", "typescript", '''
        const MANUAIS = path.resolve('/srv/manuais');

        router.get('/m/:file', (req, res) => {
          res.sendFile(req.params.file, { root: MANUAIS, dotfiles: 'deny' }, (err) => {
            if (err) res.status(404).end();
          });
        });
        ''', False),
    ("p3-ts-download-root-callback", "typescript", '''
        const PASTA = '/srv/exportes';

        router.get('/e/:file', (req, res) => {
          res.download(req.params.file, { root: PASTA }, (err) => {
            if (err) res.status(404).end();
          });
        });
        ''', False),
    ("p3-ts-sendfile-root-barra", "typescript", '''
        router.get('/m/:file', (req, res) => {
          res.sendFile(req.params.file, { root: '/' });
        });
        ''', True),
    ("p3-ts-sendfile-root-do-pedido", "typescript", '''
        router.get('/m/:file', (req, res) => {
          res.sendFile(req.params.file, { root: req.query.dir });
        });
        ''', True),

    # --- P8 URL-typed join is not a filesystem sink ---
    ("p8-rust-url-join", "rust", '''
        async fn proxima(base: &str, rel: &str) -> Result<String, Error> {
            let raiz = Url::parse("https://api.example.test/v1/")?;
            let alvo = raiz.join(rel)?;
            Ok(alvo.to_string())
        }
        ''', False),
    ("p8-rust-path-join", "rust", '''
        async fn proxima(rel: &str) -> io::Result<Vec<u8>> {
            let raiz = PathBuf::from("/srv/v1");
            let alvo = raiz.join(rel);
            tokio::fs::read(alvo).await
        }
        ''', True),

    # --- integration: a function parameter is never a trusted join base (its trust would come from the callers) ---
    ("int-param-base-py-mesmo-arquivo", "python", '''
        import os
        from flask import request

        def carregar(base):
            return open(os.path.join(base, "config.json")).read()

        def ver():
            return carregar(request.args["dir"])
        ''', True),
    ("int-param-base-py-dois-arquivos", "python", {
        "app/util.py": 'import os\n\n\ndef carregar(base):\n    return open(os.path.join(base, "config.json")).read()\n',
        "app/app.py": 'from flask import request\nfrom app.util import carregar\n\n\ndef ver():\n'
                      '    return carregar(request.args["dir"])\n'}, True),
    ("int-param-base-ts", "typescript", '''
        import fs from "fs";
        import path from "path";

        function carregar(base: string) {
          return fs.readFileSync(path.join(base, "config.json"), "utf8");
        }

        router.get("/cfg", (req, res) => {
          res.send(carregar(req.query.dir));
        });
        ''', True),
    ("int-campo-de-parametro-py", "python", '''
        import os

        class Leitor:
            def __init__(self, root):
                self.root = root

            def ler(self):
                return open(os.path.join(self.root, "config.json")).read()
        ''', False),  # round 3: configuration-time field (ctor parameter, no visible construction with request data)
    ("int-campo-de-parametro-go", "go", '''
        type Store struct {
        \tDir string
        }

        func NewStore(d string) *Store {
        \treturn &Store{Dir: d}
        }

        func (s *Store) Config() ([]byte, error) {
        \treturn os.ReadFile(filepath.Join(s.Dir, "config.json"))
        }
        ''', False),  # round 3: configuration-time field, same rule for a Go constructor
    # round 3: a visible construction site passing request data makes the field untrusted
    ("int-campo-construcao-requisicao-py", "python", '''
        import os
        from flask import request

        class Store:
            def __init__(self, root):
                self.root = root

            def read(self, nome):
                return open(os.path.join(self.root, nome)).read()

        def ver():
            s = Store(request.args["dir"])
            return s.read("x.json")
        ''', True),
    ("int-campo-literal-requisicao-go", "go", '''
        type FileServer struct {
        \tRoot string
        }

        func (s *FileServer) Config() ([]byte, error) {
        \treturn os.ReadFile(filepath.Join(s.Root, "config.json"))
        }

        func Handler(w http.ResponseWriter, r *http.Request) {
        \tfs := &FileServer{Root: r.URL.Query().Get("root")}
        \tb, _ := fs.Config()
        \tw.Write(b)
        }
        ''', True),
    # round 3: configuration-time field bases with a containment check (D-044 / D-053 shapes)
    ("int-campo-go-d044", "go", '''
        type FileServer struct {
        \tRoot string
        }

        func NewFileServer(root string) (*FileServer, error) {
        \tabs, err := filepath.Abs(root)
        \tif err != nil {
        \t\treturn nil, err
        \t}
        \treturn &FileServer{Root: abs}, nil
        }

        func (s *FileServer) Download(w http.ResponseWriter, r *http.Request) {
        \tname := r.URL.Query().Get("file")
        \tfull := filepath.Join(s.Root, filepath.FromSlash(name))
        \trel, err := filepath.Rel(s.Root, full)
        \tif err != nil || rel == ".." || strings.HasPrefix(rel, ".."+string(filepath.Separator)) {
        \t\thttp.NotFound(w, r)
        \t\treturn
        \t}
        \tf, err := os.Open(full)
        \tif err != nil {
        \t\treturn
        \t}
        \tdefer f.Close()
        }
        ''', False),
    ("int-campo-py-realpath-commonpath", "python", '''
        import os
        from flask import abort, request

        class Store:
            def __init__(self, root):
                self.root = os.path.realpath(root)

            def ler(self):
                alvo = os.path.realpath(os.path.join(self.root, request.args["f"]))
                if os.path.commonpath([self.root, alvo]) != self.root:
                    abort(404)
                return open(alvo).read()
        ''', False),
    ("int-campo-rust-canonicalize-new", "rust", '''
        pub struct Raiz { root: PathBuf }

        impl Raiz {
            pub fn new(root: &Path) -> io::Result<Self> {
                let root = std::fs::canonicalize(root)?;
                Ok(Self { root })
            }

            pub fn abrir(&self, relativo: &str) -> io::Result<Vec<u8>> {
                let candidato = std::fs::canonicalize(self.root.join(relativo))?;
                if !candidato.starts_with(&self.root) {
                    return Err(io::Error::new(io::ErrorKind::PermissionDenied, "fora"));
                }
                std::fs::read(candidato)
            }
        }
        ''', False),
    ("int-campo-literal-go", "go", '''
        type Store struct {
        \tDir string
        }

        func NewStore() *Store {
        \treturn &Store{Dir: "/srv/cfg"}
        }

        func (s *Store) Config() ([]byte, error) {
        \treturn os.ReadFile(filepath.Join(s.Dir, "config.json"))
        }
        ''', False),
    # P4 (integration glue): an imported module constant bound to an env read is an operator-set base
    ("int-p4-base-importada-py", "python", {
        "app/cfg.py": 'import os\n\nDATA_DIR = os.environ["DATA_DIR"]\n',
        "app/ler.py": 'import os\nfrom app.cfg import DATA_DIR\n\n\ndef ler():\n'
                      '    return open(os.path.join(DATA_DIR, "config.json")).read()\n'}, False),
    # closed-world callers refused: every caller passing a constant does not make the parameter a trusted base
    ("int-param-base-py-chamador-constante", "python", '''
        import os

        BASE = "/srv/cfg"

        def carregar(base):
            return open(os.path.join(base, "config.json")).read()

        def ver():
            return carregar(BASE)
        ''', True),
]


def _caminho(ling, codigo):
    textos = codigo if isinstance(codigo, dict) else {f"src/caso.{SUF[ling]}": textwrap.dedent(codigo)}
    return "caminho" in [l.id for l in lenses.selecionar(textos).lentes]


@pytest.mark.parametrize("nome,ling,codigo,espera", PROBES, ids=[p[0] for p in PROBES])
def test_ciclo8_caminho(nome, ling, codigo, espera):
    assert _caminho(ling, codigo) is espera, nome


def test_ciclo8_caminho_escala_nao_esgota():
    bloco = textwrap.dedent('''
        def baixar_{n}(nome):
            base = os.path.realpath(RAIZ)
            alvo = os.path.realpath(os.path.join(base, nome))
            if os.path.commonpath([base, alvo]) != base:
                abort(404)
            seguro = secure_filename(nome)
            f = open(os.path.join(RAIZ, seguro))
            return send_file(alvo)
        ''')
    codigo = 'RAIZ = "/srv/r"\n' + "".join(bloco.format(n=n) for n in range(400))
    inicio = time.monotonic()
    s = lenses.selecionar({"src/grande.py": codigo})
    decorrido = time.monotonic() - inicio
    assert s.esgotado is False
    assert decorrido < 30, decorrido
