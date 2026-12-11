"""Integration round 5: skeptic fixes (containment base, FA1 bare config calls, config-field indirect rebinds)."""
import textwrap

import pytest

from anaconda_harness import lenses



def D(t):
    return textwrap.dedent(t).lstrip("\n")


# Local copies of the test_lenses_ciclo8_caminho2 builders: CI runs pytest with
# --import-mode=importlib, where test modules cannot import each other.
def PY(corpo, extra=""):
    return {"app/files.py": "import os\nfrom pathlib import Path\n\nfrom flask import abort, request, send_file\n" + extra
            + "\nBASE = \"/srv/files\"\n\n\ndef download():\n    name = request.args[\"name\"]\n"
            + textwrap.indent(D(corpo), "    ")}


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


# name -> (lens, files, kept): kept=True means the lens must stay selected
SONDAS = {}

# Fix 1: the prefix argument of a containment check must be a trusted base
SONDAS["F1-rust-raiz"] = ("caminho", RS('''
    let resolved = std::fs::canonicalize(PathBuf::from(ROOT).join(&name)).ok()?;
    if !resolved.starts_with("/") {
        return None;
    }
    std::fs::read(resolved).ok()
'''), True)
SONDAS["F1-rust-nome"] = ("caminho", RS('''
    let resolved = std::fs::canonicalize(PathBuf::from(ROOT).join(&name)).ok()?;
    if !resolved.starts_with(&name) {
        return None;
    }
    std::fs::read(resolved).ok()
'''), True)
SONDAS["F1-java-raiz"] = ("caminho", JAVA('''
    Path p = BASE.resolve(name).normalize();
    if (!p.startsWith(Paths.get("/"))) {
        throw new IllegalArgumentException("outside");
    }
    return Files.readAllBytes(p);
'''), True)
SONDAS["F1-py-raiz"] = ("caminho", PY('''
    p = os.path.realpath(os.path.join(BASE, name))
    if not p.startswith("/"):
        abort(404)
    return send_file(p)
'''), True)
SONDAS["F1-ts-raiz"] = ("caminho", TS('''
    const full = path.resolve(ROOT, name);
    if (!full.startsWith("/")) {
      return res.status(404).end();
    }
    res.send(fs.readFileSync(full));
'''), True)
# proper bases stay credited
SONDAS["F1+rust-root"] = ("caminho", RS('''
    let resolved = std::fs::canonicalize(PathBuf::from(ROOT).join(&name)).ok()?;
    if !resolved.starts_with(ROOT) {
        return None;
    }
    std::fs::read(resolved).ok()
'''), False)
SONDAS["F1+java-base"] = ("caminho", JAVA('''
    Path p = BASE.resolve(name).normalize();
    if (!p.startsWith(BASE)) {
        throw new IllegalArgumentException("outside");
    }
    return Files.readAllBytes(p);
'''), False)
SONDAS["F1+py-base-sep"] = ("caminho", PY('''
    p = os.path.realpath(os.path.join(BASE, name))
    if not p.startswith(BASE + os.sep):
        abort(404)
    return send_file(p)
'''), False)
SONDAS["F1+py-base-local"] = ("caminho", PY('''
    base = os.path.realpath(BASE)
    p = os.path.realpath(os.path.join(base, name))
    if not p.startswith(base + os.sep):
        abort(404)
    return send_file(p)
'''), False)
SONDAS["F1+ts-root-sep"] = ("caminho", TS('''
    const full = path.resolve(ROOT, name);
    if (!full.startsWith(ROOT + path.sep)) {
      return res.status(404).end();
    }
    res.send(fs.readFileSync(full));
'''), False)
SONDAS["F1+rust-campo"] = ("caminho", {"src/raiz.rs": D('''
    use std::io;
    use std::path::{Path, PathBuf};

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
    ''')}, False)
# optional: Java inline `.normalize()` slot
SONDAS["F1+java-normalize-inline"] = ("caminho", JAVA('''
    Path p = BASE.resolve(name);
    if (!p.normalize().startsWith(BASE)) {
        throw new IllegalArgumentException("outside");
    }
    return Files.readAllBytes(p.normalize());
'''), False)

# Fix 2: FA1 bare calls that are config reads
_FA1 = ("import os\n{imp}\nHERE = os.path.dirname(os.path.abspath(__file__))\n\n\n"
        "def load():\n    with open(os.path.join(HERE, {call})) as f:\n        return f.read()\n")
SONDAS["F2+py-getenv-importado"] = ("caminho", {"app/conf.py": _FA1.format(
    imp="from os import getenv\n", call='getenv("CONF_NAME", "app.ini")')}, False)
SONDAS["F2+py-os-getenv"] = ("caminho", {"app/conf.py": _FA1.format(imp="", call='os.getenv("CONF_NAME", "app.ini")')},
                             False)
SONDAS["F2+py-environ-get"] = ("caminho", {"app/conf.py": _FA1.format(
    imp="", call='os.environ.get("CONF_NAME", "app.ini")')}, False)

# Fix 3: config field rebound through a tuple target or setattr
_DOCS = D('''
    import os
    import httpx
    from urllib.parse import urljoin, urlsplit
    X = 1
    class Docs:
        def __init__(self):
            self.base = os.environ["DOCS_BASE"]
        def doc(self, request):
    {rebind}        tail = request.args["p"]
            t = urljoin(self.base, tail)
            if urlsplit(t)[:2] != urlsplit(self.base)[:2]:
                abort(400)
            return httpx.get(t)
    ''')
SONDAS["F3-py-tupla"] = ("ssrf_xxe_redirect", {"app/docs.py": _DOCS.format(
    rebind='        self.base, self.n = request.args["b"], 0\n')}, True)
SONDAS["F3-py-setattr"] = ("ssrf_xxe_redirect", {"app/docs.py": _DOCS.format(
    rebind='        setattr(self, "base", request.args["b"])\n')}, True)
SONDAS["F3+py-sem-religar"] = ("ssrf_xxe_redirect", {"app/docs.py": _DOCS.format(rebind="")}, False)

_CLIENTE_TS = D('''
    import axios from "axios"; import express from "express";
    class Client {
      base: string;
      constructor() { this.base = process.env.API_BASE ?? "https://api.example.com"; }
    {extra}  get(p: string) { return axios.get(`${this.base}/${p}`); }
    }
    const client = new Client(); export const app = express();
    app.post("/cfg", (req, res) => { {chamada}res.send("ok"); });
    ''')
SONDAS["F3-ts-object-assign"] = ("ssrf_xxe_redirect", {"src/client.ts": _CLIENTE_TS.replace(
    "{extra}", "  configure(opts: any) { Object.assign(this, opts); }\n").replace(
    "{chamada}", "client.configure(req.body); ")}, True)
SONDAS["F3-py-dict-update"] = ("ssrf_xxe_redirect", {"app/docs.py": _DOCS.format(
    rebind='        self.__dict__.update(request.args)\n')}, True)
SONDAS["F3-py-vars-update"] = ("ssrf_xxe_redirect", {"app/docs.py": _DOCS.format(
    rebind='        vars(self).update(request.args)\n')}, True)


@pytest.mark.parametrize("nome", sorted(SONDAS))
def test_integracao_r5_sonda(nome):
    lente, arquivos, mantida = SONDAS[nome]
    escolha = lenses.selecionar(arquivos)
    assert not escolha.esgotado
    assert (lente in [l.id for l in escolha.lentes]) == mantida, nome
