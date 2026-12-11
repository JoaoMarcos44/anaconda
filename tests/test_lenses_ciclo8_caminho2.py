"""Ciclo 8b: safe caminho idioms with vulnerable twins (python, typescript, java, go, rust).

Each SAFE probe must not select caminho; each VULN twin must. Probes listed in ABERTOS are known open (safe forms
still flagged, or a pre-existing hole that clears a twin) and are strict xfails.
"""
import pytest

from anaconda_harness import lenses

import textwrap


def D(t):
    return textwrap.dedent(t).lstrip("\n")


def PY(corpo, extra=""):
    return {"app/files.py": "import os\nfrom pathlib import Path\n\nfrom flask import abort, request, send_file\n" + extra
            + "\nBASE = \"/srv/files\"\n\n\ndef download():\n    name = request.args[\"name\"]\n"
            + textwrap.indent(D(corpo), "    ")}


def GO(corpo, imports='"net/http"\n\t"os"\n\t"path/filepath"'):
    return {"files/h.go": "package files\n\nimport (\n\t" + imports + "\n)\n\nconst root = \"/srv/files\"\n\n"
            "func Download(w http.ResponseWriter, r *http.Request) {\n\tname := r.URL.Query().Get(\"f\")\n"
            + textwrap.indent(D(corpo), "\t") + "}\n"}


def TS(corpo, extra=""):
    return {"src/files.ts": "import path from \"node:path\";\nimport fs from \"node:fs\";\nimport express from \"express\";\n"
            + extra + "\nconst ROOT = \"/srv/files\";\nexport const app = express();\n\n"
            "app.get(\"/f\", (req, res) => {\n  const name = String(req.query.name);\n"
            + textwrap.indent(D(corpo), "  ") + "});\n"}


def JAVA(corpo, extra=""):
    return {"src/main/java/com/app/Files.java": "package com.app;\n\nimport java.io.IOException;\nimport java.nio.file.*;\n"
            + extra + "import org.springframework.web.bind.annotation.*;\n\n@RestController\npublic class Files2 {\n"
            "    private static final Path BASE = Paths.get(\"/srv/files\").toAbsolutePath().normalize();\n\n"
            "    @GetMapping(\"/f\")\n    public byte[] get(@RequestParam String name) throws IOException {\n"
            + textwrap.indent(D(corpo), "        ") + "    }\n}\n"}


def RS(corpo, extra=""):
    return {"src/files.rs": "use axum::extract::Path;\nuse std::path::PathBuf;\n" + extra
            + "\nconst ROOT: &str = \"/srv/files\";\n\npub async fn get(Path(name): Path<String>) -> Option<Vec<u8>> {\n"
            + textwrap.indent(D(corpo), "    ") + "}\n"}


S = {}
# 1 clean-to-root
S["go-clean-raiz"] = (True, GO('''
    full := filepath.Join(root, filepath.Clean("/"+name))
    f, err := os.Open(full)
    if err != nil {
        return
    }
    defer f.Close()
'''))
S["go-clean-sem-raiz"] = (False, GO('''
    full := filepath.Join(root, filepath.Clean(name))
    f, err := os.Open(full)
    if err != nil {
        return
    }
    defer f.Close()
'''))
S["go-pathclean-raiz"] = (True, GO('''
    p := path.Clean("/" + name)
    f, err := os.Open(filepath.Join(root, p))
    if err != nil {
        return
    }
    defer f.Close()
''', '"net/http"\n\t"os"\n\t"path"\n\t"path/filepath"'))
S["go-pathclean-sem-raiz"] = (False, GO('''
    p := path.Clean(name)
    f, err := os.Open(filepath.Join(root, p))
    if err != nil {
        return
    }
    defer f.Close()
''', '"net/http"\n\t"os"\n\t"path"\n\t"path/filepath"'))
S["py-normpath-raiz"] = (True, PY('''
    rel = os.path.normpath("/" + name).lstrip("/")
    return send_file(os.path.join(BASE, rel))
'''))
S["py-normpath-sem-raiz"] = (False, PY('''
    rel = os.path.normpath(name).lstrip("/")
    return send_file(os.path.join(BASE, rel))
'''))
S["ts-posix-normalize-raiz"] = (True, TS('''
    const rel = path.posix.normalize("/" + name);
    res.send(fs.readFileSync(path.join(ROOT, rel)));
'''))
S["ts-posix-normalize-sem-raiz"] = (False, TS('''
    const rel = path.posix.normalize(name);
    res.send(fs.readFileSync(path.join(ROOT, rel)));
'''))
S["ts-normalize-replace"] = (True, TS('''
    const safe = path.normalize(name).replace(/^(\\.\\.(\\/|\\\\|$))+/, "");
    res.send(fs.readFileSync(path.join(ROOT, safe)));
'''))
S["ts-normalize-sem-replace"] = (False, TS('''
    const safe = path.normalize(name);
    res.send(fs.readFileSync(path.join(ROOT, safe)));
'''))
# 2 go validators
S["go-islocal"] = (True, GO('''
    if !filepath.IsLocal(name) {
        http.NotFound(w, r)
        return
    }
    f, err := os.Open(filepath.Join(root, name))
    if err != nil {
        return
    }
    defer f.Close()
'''))
S["go-sem-checagem"] = (False, GO('''
    f, err := os.Open(filepath.Join(root, name))
    if err != nil {
        return
    }
    defer f.Close()
'''))
S["go-validpath"] = (True, GO('''
    if !fs.ValidPath(name) {
        http.NotFound(w, r)
        return
    }
    f, err := os.Open(filepath.Join(root, name))
    if err != nil {
        return
    }
    defer f.Close()
''', '"io/fs"\n\t"net/http"\n\t"os"\n\t"path/filepath"'))
S["go-dirfs-readfile"] = (True, GO('''
    fsys := os.DirFS(root)
    data, err := fs.ReadFile(fsys, name)
    if err != nil {
        return
    }
    w.Write(data)
''', '"io/fs"\n\t"net/http"\n\t"os"'))
S["go-dirfs-open"] = (True, GO('''
    f, err := os.DirFS(root).Open(name)
    if err != nil {
        return
    }
    defer f.Close()
''', '"net/http"\n\t"os"'))
S["go-readfile-join"] = (False, GO('''
    data, err := os.ReadFile(filepath.Join(root, name))
    if err != nil {
        return
    }
    w.Write(data)
'''))
S["go-servefilefs"] = (True, GO('''
    http.ServeFileFS(w, r, os.DirFS(root), name)
''', '"net/http"\n\t"os"'))
S["go-servefile-join"] = (False, GO('''
    http.ServeFile(w, r, filepath.Join(root, name))
'''))
S["go-fileserverfs"] = (True, {"files/h.go": D('''
    package files

    import (
        "net/http"
        "os"
    )

    func Routes(mux *http.ServeMux) {
        mux.Handle("/static/", http.StripPrefix("/static/", http.FileServerFS(os.DirFS("/srv/static"))))
    }
''')})
S["go-embed"] = (True, {"files/h.go": D('''
    package files

    import (
        "embed"
        "io/fs"
        "net/http"
    )

    //go:embed assets
    var assets embed.FS

    func Download(w http.ResponseWriter, r *http.Request) {
        name := r.URL.Query().Get("f")
        data, err := fs.ReadFile(assets, "assets/"+name)
        if err != nil {
            return
        }
        w.Write(data)
    }
''')})
# 3 basename family
S["py-basename-excl"] = (True, PY('''
    fn = os.path.basename(name)
    if fn in ("", ".", ".."):
        abort(400)
    return send_file(os.path.join(BASE, fn))
'''))
S["py-basename-sufixo"] = (True, PY('''
    return send_file(os.path.join(BASE, os.path.basename(name) + ".pdf"))
'''))
S["py-basename-cru"] = (False, PY('''
    fn = os.path.basename(name)
    return send_file(os.path.join(BASE, fn))
'''))
S["py-pathname-excl"] = (True, PY('''
    fn = Path(name).name
    if fn in ("", ".", ".."):
        abort(400)
    return send_file(os.path.join(BASE, fn))
'''))
S["go-base-excl"] = (True, GO('''
    fn := filepath.Base(name)
    if fn == "." || fn == ".." || fn == "/" {
        return
    }
    f, err := os.Open(filepath.Join(root, fn))
    if err != nil {
        return
    }
    defer f.Close()
'''))
S["go-base-sufixo"] = (True, GO('''
    f, err := os.Open(filepath.Join(root, filepath.Base(name)+".pdf"))
    if err != nil {
        return
    }
    defer f.Close()
'''))
S["go-base-cru"] = (False, GO('''
    fn := filepath.Base(name)
    f, err := os.Open(filepath.Join(root, fn))
    if err != nil {
        return
    }
    defer f.Close()
'''))
S["ts-basename-excl"] = (True, TS('''
    const fn = path.basename(name);
    if (fn === "" || fn === "." || fn === "..") {
      return res.status(400).end();
    }
    res.send(fs.readFileSync(path.join(ROOT, fn)));
'''))
S["ts-basename-sufixo"] = (True, TS('''
    res.send(fs.readFileSync(path.join(ROOT, path.basename(name) + ".pdf")));
'''))
S["ts-basename-cru"] = (False, TS('''
    const fn = path.basename(name);
    res.send(fs.readFileSync(path.join(ROOT, fn)));
'''))
S["java-getfilename-excl"] = (True, JAVA('''
    String fn = Paths.get(name).getFileName().toString();
    if (fn.isEmpty() || fn.equals(".") || fn.equals("..")) {
        throw new IllegalArgumentException("bad");
    }
    return Files.readAllBytes(BASE.resolve(fn));
'''))
S["java-getname-sufixo"] = (True, JAVA('''
    return Files.readAllBytes(BASE.resolve(FilenameUtils.getName(name) + ".pdf"));
''', "import org.apache.commons.io.FilenameUtils;\n"))
S["java-getfilename-cru"] = (False, JAVA('''
    String fn = Paths.get(name).getFileName().toString();
    return Files.readAllBytes(BASE.resolve(fn));
'''))
S["rust-file-name"] = (True, RS('''
    let fname = std::path::Path::new(&name).file_name()?;
    std::fs::read(PathBuf::from(ROOT).join(fname)).ok()
'''))
S["rust-join-cru"] = (False, RS('''
    std::fs::read(PathBuf::from(ROOT).join(&name)).ok()
'''))
# 4 containment
S["py-startswith-sep"] = (True, PY('''
    p = os.path.realpath(os.path.join(BASE, name))
    if not p.startswith(BASE + os.sep):
        abort(404)
    return send_file(p)
'''))
S["py-startswith-sem-sep"] = (False, PY('''
    p = os.path.realpath(os.path.join(BASE, name))
    if not p.startswith(BASE):
        abort(404)
    return send_file(p)
'''))
S["py-commonpath"] = (True, PY('''
    p = os.path.realpath(os.path.join(BASE, name))
    if os.path.commonpath([p, BASE]) != BASE:
        abort(404)
    return send_file(p)
'''))
S["py-is-relative-to"] = (True, PY('''
    p = (Path(BASE) / name).resolve()
    if not p.is_relative_to(BASE):
        abort(404)
    return send_file(p)
'''))
S["py-resolve-sem-checagem"] = (False, PY('''
    p = (Path(BASE) / name).resolve()
    return send_file(p)
'''))
S["java-path-startswith"] = (True, JAVA('''
    Path p = BASE.resolve(name).normalize();
    if (!p.startsWith(BASE)) {
        throw new IllegalArgumentException("outside");
    }
    return Files.readAllBytes(p);
'''))
S["java-string-startswith"] = (False, JAVA('''
    String p = BASE.resolve(name).normalize().toString();
    if (!p.startsWith(BASE.toString())) {
        throw new IllegalArgumentException("outside");
    }
    return Files.readAllBytes(Paths.get(p));
'''))
S["ts-relative"] = (True, TS('''
    const full = path.resolve(ROOT, name);
    const rel = path.relative(ROOT, full);
    if (rel.startsWith("..") || path.isAbsolute(rel)) {
      return res.status(404).end();
    }
    res.send(fs.readFileSync(full));
'''))
S["ts-resolve-sem-checagem"] = (False, TS('''
    const full = path.resolve(ROOT, name);
    res.send(fs.readFileSync(full));
'''))
S["ts-startswith-sep"] = (True, TS('''
    const full = path.resolve(ROOT, name);
    if (!full.startsWith(ROOT + path.sep)) {
      return res.status(404).end();
    }
    res.send(fs.readFileSync(full));
'''))
S["go-rel"] = (True, GO('''
    full := filepath.Join(root, filepath.FromSlash(name))
    rel, err := filepath.Rel(root, full)
    if err != nil || rel == ".." || strings.HasPrefix(rel, ".."+string(filepath.Separator)) {
        http.NotFound(w, r)
        return
    }
    f, err := os.Open(full)
    if err != nil {
        return
    }
    defer f.Close()
''', '"net/http"\n\t"os"\n\t"path/filepath"\n\t"strings"'))
S["go-join-sem-rel"] = (False, GO('''
    full := filepath.Join(root, filepath.FromSlash(name))
    f, err := os.Open(full)
    if err != nil {
        return
    }
    defer f.Close()
'''))
S["rust-canonicalize"] = (True, RS('''
    let resolved = std::fs::canonicalize(PathBuf::from(ROOT).join(&name)).ok()?;
    if !resolved.starts_with(ROOT) {
        return None;
    }
    std::fs::read(resolved).ok()
'''))
# 5 frameworks
S["ts-sendfile-root"] = (True, TS('''
    res.sendFile(name, { root: ROOT });
'''))
S["ts-sendfile-join"] = (False, TS('''
    res.sendFile(path.join(ROOT, name));
'''))
S["ts-download-root"] = (True, TS('''
    res.download(name, name, { root: ROOT });
'''))
S["ts-static"] = (True, {"src/app.ts": D('''
    import express from "express";
    import path from "node:path";

    export const app = express();
    app.use("/static", express.static(path.join(__dirname, "public")));
''')})
S["ts-koa-send"] = (True, {"src/app.ts": D('''
    import Koa from "koa";
    import send from "koa-send";

    const app = new Koa();
    app.use(async (ctx) => {
      await send(ctx, ctx.path, { root: "/srv/public" });
    });
''')})
S["ts-fastify-sendfile"] = (True, {"src/app.ts": D('''
    import Fastify from "fastify";
    import fastifyStatic from "@fastify/static";

    const app = Fastify();
    app.register(fastifyStatic, { root: "/srv/public" });
    app.get("/f/:name", (req: any, reply: any) => {
      return reply.sendFile(req.params.name);
    });
''')})
S["rust-rocket-pathbuf"] = (True, {"src/main.rs": D('''
    use rocket::fs::NamedFile;
    use std::path::{Path, PathBuf};

    #[get("/files/<file..>")]
    async fn files(file: PathBuf) -> Option<NamedFile> {
        NamedFile::open(Path::new("static/").join(file)).await.ok()
    }
''')})
S["rust-servedir"] = (True, {"src/main.rs": D('''
    use axum::Router;
    use tower_http::services::ServeDir;

    pub fn app() -> Router {
        Router::new().nest_service("/assets", ServeDir::new("assets"))
    }
''')})
S["rust-actix-files"] = (True, {"src/main.rs": D('''
    use actix_files::Files;
    use actix_web::App;

    pub fn app() -> App<()> {
        App::new().service(Files::new("/static", "./static"))
    }
''')})
S["rust-axum-path-join"] = (False, RS('''
    std::fs::read(std::path::Path::new(ROOT).join(&name)).ok()
'''))
# 6 D-057 shape: inline helper call as the sink argument
S["go-inline-helper"] = (True, {"files/h.go": D('''
    package files

    import (
        "net/http"
        "os"
        "path/filepath"
    )

    const root = "/srv/files"
    const fallback = "/srv/files/index.html"

    func local(name string) string {
        if !filepath.IsLocal(name) {
            return fallback
        }
        return filepath.Join(root, name)
    }

    func Download(w http.ResponseWriter, r *http.Request) {
        f, err := os.Open(local(r.URL.Query().Get("f")))
        if err != nil {
            return
        }
        defer f.Close()
    }
''')})
S["go-inline-helper-cru"] = (False, {"files/h.go": S["go-inline-helper"][1]["files/h.go"].replace(
    "return fallback", "return name")})

# extra kept-probes for the ciclo 8b credits
S["py-normpath-raiz-sem-lstrip"] = (False, PY('''
    rel = os.path.normpath("/" + name)
    return send_file(os.path.join(BASE, rel))
'''))
S["ts-posix-normalize-resolve"] = (False, TS('''
    const rel = path.posix.normalize("/" + name);
    res.send(fs.readFileSync(path.resolve(ROOT, rel)));
'''))
S["ts-basename-sufixo-com-barra"] = (False, TS('''
    res.send(fs.readFileSync(path.join(ROOT, path.basename(name) + "/../x")));
'''))
S["ts-basename-checa-so-vazio"] = (False, TS('''
    const fn = path.basename(name);
    if (fn === "") {
      return res.status(400).end();
    }
    res.send(fs.readFileSync(path.join(ROOT, fn)));
'''))
S["go-clean-raiz-base-parametro"] = (False, {"files/h.go": D('''
    package files

    import (
        "os"
        "path/filepath"
    )

    func Serve(dir string, name string) (*os.File, error) {
        return os.Open(filepath.Join(dir, filepath.Clean("/"+name)))
    }
''')})
S["go-dirfs-raiz-do-pedido"] = (False, GO('''
    f, err := os.DirFS(r.URL.Query().Get("root")).Open(name)
    if err != nil {
        return
    }
    defer f.Close()
''', '"net/http"\n\t"os"'))
S["go-rel-so-igual"] = (False, GO('''
    full := filepath.Join(root, filepath.FromSlash(name))
    rel, err := filepath.Rel(root, full)
    if err != nil || rel == ".." {
        http.NotFound(w, r)
        return
    }
    f, err := os.Open(full)
    if err != nil {
        return
    }
    defer f.Close()
'''))
S["go-rel-uso-antes"] = (False, GO('''
    full := filepath.Join(root, filepath.FromSlash(name))
    os.Remove(full)
    rel, err := filepath.Rel(root, full)
    if err != nil || rel == ".." || strings.HasPrefix(rel, ".."+string(filepath.Separator)) {
        http.NotFound(w, r)
        return
    }
''', '"net/http"\n\t"os"\n\t"path/filepath"\n\t"strings"'))
S["rust-rocket-string"] = (False, {"src/main.rs": D('''
    use rocket::fs::NamedFile;
    use std::path::Path;

    #[get("/files/<file>")]
    async fn files(file: String) -> Option<NamedFile> {
        NamedFile::open(Path::new("static/").join(file)).await.ok()
    }
''')})
S["go-inline-helper-nulo"] = (False, {"files/h.go": S["go-inline-helper"][1]["files/h.go"].replace(
    "return fallback", 'return ""')})
S["ts-arrow-curta-vulneravel"] = (False, TS('''
    const full = path.join(ROOT, name);
    res.send(fs.readFileSync(full));
'''))


ABERTOS = {
    "go-validpath": "open: fs.ValidPath guard not credited (backslash is valid in a ValidPath on Windows)",
    "py-pathname-excl": "open: Path(x).name + '..' exclusion: the Path(...) call itself is a sink",
    "java-getfilename-excl": "open: Paths.get(x) inside the basename form is a sink of its own",
    # integration: rust-file-name and rust-canonicalize are credited by k8 (cycle 8 caminho) in the integrated tree
    "py-basename-cru": "pre-existing (snap-x1): os.path.basename without '..' exclusion already credited",
}


@pytest.mark.parametrize("nome", [pytest.param(n, marks=pytest.mark.xfail(strict=True, reason=ABERTOS[n]))
                                  if n in ABERTOS else n for n in sorted(S)])
def test_caminho2_sonda(nome):
    seguro, arquivos = S[nome]
    escolha = lenses.selecionar(arquivos)
    assert not escolha.esgotado
    assert ("caminho" in [l.id for l in escolha.lentes]) != seguro, nome
