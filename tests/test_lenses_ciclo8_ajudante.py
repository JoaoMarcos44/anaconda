"""Ciclo 8 (G-A / G-C): retorno de ajudante validado e APIs de arquivo seguras por construção.

G-A: o argumento do sink vem de um ajudante definido nos arquivos analisados cujo retorno, em todo caminho, é
nulo (excluído no ponto de chamada) ou um valor que as guardas da própria lente creditam quando o retorno é
julgado como sink sintético. G-C: send_from_directory / safe_join / os.OpenInRoot / http.Dir com diretório sem
dado de requisição. Cada crédito tem sondas que mantêm a lente. Hosts usam example.test.
"""
import textwrap

import pytest

from anaconda_harness import lenses


def D(texto: str) -> str:
    return textwrap.dedent(texto).lstrip("\n")


def _lentes(arquivos: dict[str, str]) -> list[str]:
    escolha = lenses.selecionar({c: D(t) for c, t in arquivos.items()})
    assert not escolha.esgotado
    return [l.id for l in escolha.lentes]


# ---------------------------------------------------------------------------------------------------------------
# G-A, caminho

TS_HELPER = '''
import path from "node:path";

export const INVOICE_ROOT = path.resolve(process.env.INVOICE_ROOT ?? "/srv/billing/invoices");

export function invoicePath(tenantId: string, fileName: string): string | null {
  const tenantRoot = path.resolve(INVOICE_ROOT, tenantId);
  if (!tenantRoot.startsWith(INVOICE_ROOT + path.sep)) {
    return null;
  }
  const candidate = path.resolve(tenantRoot, fileName);
  if (!candidate.startsWith(tenantRoot + path.sep)) {
    return null;
  }
  return candidate;
}
'''
TS_ROTA = '''
import { Router, Request, Response } from "express";
import { promises as fs } from "node:fs";
import { invoicePath } from "../storage/invoicePaths";

export const invoiceRouter = Router();

invoiceRouter.get("/invoices/:file", async (req: Request, res: Response) => {
  const target = invoicePath(req.user!.tenantId, req.params.file);
  if (!target) {
    return res.status(404).json({ error: "not found" });
  }

  try {
    await fs.access(target);
  } catch {
    return res.status(404).json({ error: "not found" });
  }

  res.download(target, (err) => {
    if (err && !res.headersSent) {
      res.status(500).json({ error: "download failed" });
    }
  });
});
'''


def _ts(helper=TS_HELPER, rota=TS_ROTA):
    return {"src/storage/invoicePaths.ts": helper, "src/routes/invoices.ts": rota}


PY_HELPER_NONE = '''
import os

from flask import abort, request, send_file

BASE_DIR = "/srv/reports"


def resolve_report(name):
    candidate = os.path.realpath(os.path.join(BASE_DIR, name))
    if os.path.commonpath([candidate, BASE_DIR]) != BASE_DIR:
        return None
    return candidate


def download():
    target = resolve_report(request.args["name"])
    if target is None:
        abort(404)
    return send_file(target)
'''

PY_HELPER_RAISE = '''
import os

from flask import request

BASE_DIR = "/srv/reports"


def resolve_report(name):
    candidate = os.path.realpath(os.path.join(BASE_DIR, name))
    if not candidate.startswith(BASE_DIR + os.sep):
        raise ValueError("outside the report folder")
    return candidate


def download():
    target = resolve_report(request.args["name"])
    with open(target, "rb") as fh:
        return fh.read()
'''

RUST_MATCH = '''
use std::io;
use std::path::{Path, PathBuf};

pub struct MediaStore {
    root: PathBuf,
}

impl MediaStore {
    pub fn open(root: impl AsRef<Path>) -> io::Result<Self> {
        let root = std::fs::canonicalize(root)?;
        Ok(Self { root })
    }

    pub fn locate(&self, relative: &str) -> Option<PathBuf> {
        let candidate = self.root.join(relative.trim_start_matches('/'));
        let resolved = std::fs::canonicalize(candidate).ok()?;
        if resolved.starts_with(&self.root) && resolved.is_file() {
            Some(resolved)
        } else {
            None
        }
    }

    pub fn read(&self, relative: &str) -> io::Result<Vec<u8>> {
        match self.locate(relative) {
            Some(path) => std::fs::read(path),
            None => Err(io::Error::new(io::ErrorKind::NotFound, "no such media file")),
        }
    }
}
'''

RUST_IF_LET = RUST_MATCH.replace('''        match self.locate(relative) {
            Some(path) => std::fs::read(path),
            None => Err(io::Error::new(io::ErrorKind::NotFound, "no such media file")),
        }''', '''        if let Some(path) = self.locate(relative) {
            return std::fs::read(path);
        }
        Err(io::Error::new(io::ErrorKind::NotFound, "no such media file"))''')

RUST_PROPAGA = RUST_MATCH.replace('''    pub fn read(&self, relative: &str) -> io::Result<Vec<u8>> {
        match self.locate(relative) {
            Some(path) => std::fs::read(path),
            None => Err(io::Error::new(io::ErrorKind::NotFound, "no such media file")),
        }
    }''', '''    pub fn read(&self, relative: &str) -> Option<Vec<u8>> {
        let path = self.locate(relative)?;
        std::fs::read(path).ok()
    }''')

GO_HELPER = '''
package files

import (
    "errors"
    "net/http"
    "os"
    "path/filepath"
)

const root = "/srv/files"

func resolve(name string) (string, error) {
    if !filepath.IsLocal(name) {
        return "", errors.New("outside root")
    }
    return filepath.Join(root, name), nil
}

func Download(w http.ResponseWriter, r *http.Request) {
    target, err := resolve(r.URL.Query().Get("file"))
    if err != nil {
        http.NotFound(w, r)
        return
    }
    f, err := os.Open(target)
    if err != nil {
        return
    }
    defer f.Close()
}
'''

CREDITA_CAMINHO = {
    "ts-cross-file-null": _ts(),
    "py-none-excluido": {"app/reports.py": PY_HELPER_NONE},
    "py-raise": {"app/reports.py": PY_HELPER_RAISE},
    "rust-match-some": {"src/storage.rs": RUST_MATCH},
    "rust-if-let": {"src/storage.rs": RUST_IF_LET},
    "rust-interrogacao": {"src/storage.rs": RUST_PROPAGA},
    "go-err-excluido": {"files/download.go": GO_HELPER},
}


@pytest.mark.parametrize("nome", sorted(CREDITA_CAMINHO))
def test_ga_caminho_credita(nome):
    assert "caminho" not in _lentes(CREDITA_CAMINHO[nome]), nome


MANTEM_CAMINHO = {
    # the helper hands the raw input back on one path
    "ts-cru-num-caminho": _ts(TS_HELPER.replace('''  if (!tenantRoot.startsWith(INVOICE_ROOT + path.sep)) {
    return null;
  }''', '''  if (!tenantRoot.startsWith(INVOICE_ROOT + path.sep)) {
    return fileName;
  }''')),
    "py-cru-num-caminho": {"app/reports.py": PY_HELPER_NONE.replace('''        return None
    return candidate''', '''        return name
    return candidate''')},
    # the check only logs
    "py-so-registra": {"app/reports.py": PY_HELPER_NONE.replace('''        return None
    return candidate''', '''        print("suspicious path")
    return candidate''')},
    "ts-so-registra": _ts(TS_HELPER.replace('''  if (!candidate.startsWith(tenantRoot + path.sep)) {
    return null;
  }''', '''  if (!candidate.startsWith(tenantRoot + path.sep)) {
    console.warn("outside");
  }''')),
    # the null is never excluded at the call site
    "ts-nulo-nao-excluido": _ts(rota=TS_ROTA.replace('''  if (!target) {
    return res.status(404).json({ error: "not found" });
  }
''', "")),
    "py-nulo-nao-excluido": {"app/reports.py": PY_HELPER_NONE.replace('''    if target is None:
        abort(404)
''', "")},
    "go-err-nao-excluido": {"files/download.go": GO_HELPER.replace('''    if err != nil {
        http.NotFound(w, r)
        return
    }
    f, err''', '''    f, err''')},
    "go-err-descartado": {"files/download.go": GO_HELPER.replace("target, err := resolve(", "target, _ := resolve(")},
    # the call site uses the original input
    "py-usa-entrada-original": {"app/reports.py": PY_HELPER_NONE.replace("return send_file(target)",
                                                                       'return send_file(request.args["name"])')},
    "rust-usa-entrada-original": {"src/storage.rs": RUST_MATCH.replace("Some(path) => std::fs::read(path),",
                                                                       "Some(_path) => std::fs::read(relative),")},
    # the helper is shadowed / defined twice with different bodies
    "py-definido-duas-vezes": {"app/reports.py": PY_HELPER_NONE.replace('''def download():''', '''def resolve_report(name):
    return os.path.join(BASE_DIR, name)


def download():''')},
    "py-sombreado-local-xfail": {"app/reports.py": PY_HELPER_NONE.replace('''    target = resolve_report(''', '''    resolve_report = getattr(request, "resolver")
    target = resolve_report(''')},
    "ts-sombreado-parametro": _ts(rota=TS_ROTA.replace("async (req: Request, res: Response) =>",
                                                        "async (req: Request, res: Response, invoicePath: any) =>")),
    # a helper outside the analysed files gives no credit
    "ts-ajudante-fora": {"src/routes/invoices.ts": TS_ROTA},
    "py-ajudante-importado-fora": {"app/views.py": '''
        from flask import abort, request, send_file
        from app.paths import resolve_report


        def download():
            target = resolve_report(request.args["name"])
            if target is None:
                abort(404)
            return send_file(target)
        '''},
    # TS startsWith(base) without a separator
    "ts-sem-separador": _ts(TS_HELPER.replace("candidate.startsWith(tenantRoot + path.sep)",
                                              "candidate.startsWith(tenantRoot)")),
    # Rust: the None arm reaches the sink with the raw value; or the arm binds nothing from the helper
    "rust-braco-none-usa-cru": {"src/storage.rs": RUST_MATCH.replace(
        '''None => Err(io::Error::new(io::ErrorKind::NotFound, "no such media file")),''',
        '''None => std::fs::read(relative),''')},
    "rust-ajudante-sem-checagem": {"src/storage.rs": RUST_MATCH.replace(
        "if resolved.starts_with(&self.root) && resolved.is_file() {", "if resolved.is_file() {")},
}


@pytest.mark.parametrize("nome", [pytest.param(n, marks=pytest.mark.xfail(
    strict=True, reason="pre-existing: _de_ajudante (not G-A) credits a helper shadowed by a local binding"))
    if n.endswith("-xfail") else n for n in sorted(MANTEM_CAMINHO)])
def test_ga_caminho_mantem(nome):
    assert "caminho" in _lentes(MANTEM_CAMINHO[nome]), nome


# ---------------------------------------------------------------------------------------------------------------
# G-A, ssrf (exact-host allowlist on the parsed URL)

PY_SSRF = '''
from urllib.parse import urlparse

import requests
from flask import abort, request

ALLOWED_HOSTS = frozenset({"api.example.test", "cdn.example.test"})


def vetted_url(raw):
    parsed = urlparse(raw)
    if parsed.scheme != "https" or parsed.hostname not in ALLOWED_HOSTS:
        return None
    return raw


def fetch():
    url = vetted_url(request.args["url"])
    if not url:
        abort(400)
    return requests.get(url, timeout=5).text
'''

TS_SSRF = '''
const ALLOWED_HOSTS: ReadonlySet<string> = new Set(["api.example.test"]);

function vettedUrl(raw: string): string | null {
  const parsed = new URL(raw);
  if (!ALLOWED_HOSTS.has(parsed.hostname)) {
    return null;
  }
  return raw;
}

export async function proxy(req: any) {
  const url = vettedUrl(req.query.url);
  if (!url) return null;
  return fetch(url);
}
'''


def test_ga_ssrf_credita():
    assert "ssrf_xxe_redirect" not in _lentes({"app/fetch.py": PY_SSRF})
    assert "ssrf_xxe_redirect" not in _lentes({"src/proxy.ts": TS_SSRF})


def test_ga_ssrf_mantem():
    cru = PY_SSRF.replace('''        return None
    return raw''', '''        return raw
    return raw''')
    assert "ssrf_xxe_redirect" in _lentes({"app/fetch.py": cru})
    sem_exclusao = PY_SSRF.replace('''    if not url:
        abort(400)
''', "")
    assert "ssrf_xxe_redirect" in _lentes({"app/fetch.py": sem_exclusao})
    original = TS_SSRF.replace("return fetch(url);", "return fetch(req.query.url);")
    assert "ssrf_xxe_redirect" in _lentes({"src/proxy.ts": original})


# ---------------------------------------------------------------------------------------------------------------
# G-C: framework-safe file APIs

FLASK_SFD = '''
from flask import Blueprint, send_from_directory

EXPORT_ROOT = "/srv/exports"
bp = Blueprint("exports", __name__)


@bp.get("/<path:name>")
def download_export(name: str):
    return send_from_directory(
        DIRECTORY,
        name,
        as_attachment=True,
    )
'''


def test_gc_send_from_directory_credita():
    assert "caminho" not in _lentes({"exports/routes.py": FLASK_SFD.replace("DIRECTORY", "EXPORT_ROOT")})
    assert "caminho" not in _lentes({"exports/routes.py": FLASK_SFD.replace("DIRECTORY", '"/srv/exports"')})
    helper = FLASK_SFD.replace("DIRECTORY", "_export_dir()").replace('''@bp.get''', '''def _export_dir():
    return os.path.join(EXPORT_ROOT, "public")


@bp.get''').replace("from flask", "import os\nfrom flask")
    assert "caminho" not in _lentes({"exports/routes.py": helper})


@pytest.mark.xfail(strict=True, reason="pre-existing: lenses.json credits send_from_directory( at line scope "
                                       "without looking at the directory argument")
def test_gc_send_from_directory_diretorio_do_pedido():
    pedido = FLASK_SFD.replace("DIRECTORY", 'request.args["dir"]').replace("send_from_directory", "request, send_from_directory", 1)
    assert "caminho" in _lentes({"exports/routes.py": pedido})


def test_gc_send_from_directory_mantem():
    local = FLASK_SFD.replace("DIRECTORY", "EXPORT_ROOT").replace('''@bp.get''', '''def send_from_directory(d, n, **kw):
    return open(n).read()


@bp.get''')
    assert "caminho" in _lentes({"exports/routes.py": local})
    send_file = '''
        import os
        from flask import send_file

        EXPORT_ROOT = "/srv/exports"


        def download_export(name):
            return send_file(os.path.join(EXPORT_ROOT, name))
        '''
    assert "caminho" in _lentes({"exports/routes.py": send_file})


SAFE_JOIN = '''
from flask import abort, request
from MODULE import safe_join

UPLOADS = "/srv/uploads"


def read_upload():
    target = safe_join(UPLOADS, request.args["name"])
EXCLUDE    with open(target, "rb") as fh:
        return fh.read()
'''


def test_gc_safe_join_credita():
    werkzeug = SAFE_JOIN.replace("MODULE", "werkzeug.security").replace(
        "EXCLUDE", "    if target is None:\n        abort(404)\n")
    assert "caminho" not in _lentes({"app/uploads.py": werkzeug})
    django = SAFE_JOIN.replace("MODULE", "django.utils._os").replace("EXCLUDE", "")
    assert "caminho" not in _lentes({"app/uploads.py": django})


def test_gc_safe_join_mantem():
    sem_exclusao = SAFE_JOIN.replace("MODULE", "werkzeug.security").replace("EXCLUDE", "")
    assert "caminho" in _lentes({"app/uploads.py": sem_exclusao})
    base_do_pedido = SAFE_JOIN.replace("MODULE", "django.utils._os").replace("EXCLUDE", "").replace(
        "safe_join(UPLOADS,", 'safe_join(request.args["root"],')
    assert "caminho" in _lentes({"app/uploads.py": base_do_pedido})
    desconhecido = SAFE_JOIN.replace("MODULE", "app.paths").replace("EXCLUDE", "")
    assert "caminho" in _lentes({"app/uploads.py": desconhecido})


GO_DIR = '''
package static

import "net/http"

const publicRoot = "/srv/public"

func Handler() http.Handler {
    return http.FileServer(http.Dir(ROOT))
}
'''


def test_gc_http_dir():
    assert "caminho" not in _lentes({"static/h.go": GO_DIR.replace("ROOT", "publicRoot")})
    pedido = GO_DIR.replace("func Handler() http.Handler {", "func Handler(r *http.Request) http.Handler {").replace(
        "ROOT", 'r.URL.Query().Get("root")')
    assert "caminho" in _lentes({"static/h.go": pedido})


# ---------------------------------------------------------------------------------------------------------------
# Cost: many files, many helper calls


def _medido(arquivos, monkeypatch):
    indices = []
    original = lenses._Indice.__init__

    def guardar(self, *args, **kwargs):
        original(self, *args, **kwargs)
        indices.append(self)

    monkeypatch.setattr(lenses._Indice, "__init__", guardar)
    escolha = lenses.selecionar(arquivos)
    return escolha, indices[-1].gasto


def _projeto(n: int) -> dict[str, str]:
    arquivos = {}
    for k in range(n):
        chamadas = "\n".join(f'''
def download_{k}_{c}():
    target = resolve_report_{k}(request.args["name{c}"])
    if target is None:
        abort(404)
    return send_file(target)
''' for c in range(10))
        arquivos[f"app/m{k}.py"] = D(PY_HELPER_NONE).replace("resolve_report", f"resolve_report_{k}").replace(
            "def download():", "def download_main():") + chamadas
    return arquivos


def test_ga_custo_cresce_linear(monkeypatch):
    pequeno, gasto_pequeno = _medido(_projeto(10), monkeypatch)
    grande, gasto_grande = _medido(_projeto(40), monkeypatch)
    assert not pequeno.esgotado and not grande.esgotado
    assert "caminho" not in [l.id for l in grande.lentes]
    assert gasto_grande <= 4 * gasto_pequeno * 1.5, (gasto_pequeno, gasto_grande)


JAVA_HELPER = '''
package com.app.docs;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.NoSuchFileException;
import java.nio.file.Path;
import java.nio.file.Paths;

public final class DocStore {
    private static final Path BASE = Paths.get("/srv/docs").toAbsolutePath().normalize();

    static Path resolveDoc(String name) {
        Path candidate = BASE.resolve(name).normalize();
        if (!candidate.startsWith(BASE)) {
            return null;
        }
        return candidate;
    }

    public byte[] read(String name) throws IOException {
        Path target = resolveDoc(name);
        if (target == null) {
            throw new NoSuchFileException(name);
        }
        return Files.readAllBytes(target);
    }
}
'''


def test_ga_java():
    assert "caminho" not in _lentes({"src/main/java/com/app/docs/DocStore.java": JAVA_HELPER})
    sem_exclusao = JAVA_HELPER.replace('''        if (target == null) {
            throw new NoSuchFileException(name);
        }
''', "")
    assert "caminho" in _lentes({"src/main/java/com/app/docs/DocStore.java": sem_exclusao})
    cru = JAVA_HELPER.replace('''            return null;
        }
        return candidate;''', '''            return Paths.get(name);
        }
        return candidate;''')
    assert "caminho" in _lentes({"src/main/java/com/app/docs/DocStore.java": cru})


# ---------------------------------------------------------------------------------------------------------------
# G-A base trust: the containment base must be a literal/constant/config or a configuration-time field; a per-call
# parameter never is (no closed-world caller reasoning)

PY_BASE_PARAMETRO = '''
import os

from flask import abort, request, send_file


def resolve_in(base, name):
    candidate = os.path.realpath(os.path.join(base, name))
    if not candidate.startswith(base + os.sep):
        return None
    return candidate


def download():
    target = resolve_in(request.args["dir"], request.args["name"])
    if target is None:
        abort(404)
    return send_file(target)
'''

TS_STORE = '''
import path from "node:path";
import { promises as fs } from "node:fs";

class Store {
  private readonly root: string;

  constructor(root: string) {
    this.root = path.resolve(root);
  }

  locate(name: string): string | null {
    const candidate = path.resolve(this.root, name);
    if (!candidate.startsWith(this.root + path.sep)) {
      return null;
    }
    return candidate;
  }

  async read(name: string) {
    const target = this.locate(name);
    if (!target) {
      return null;
    }
    return fs.readFile(target);
  }
}

ORIGIN
'''


@pytest.mark.xfail(strict=True, reason="pre-existing: _de_ajudante (Python helper summary, not G-A) does not check "
                                       "the containment base")
def test_ga_base_parametro_python():
    assert "caminho" in _lentes({"app/files.py": PY_BASE_PARAMETRO})


def test_ga_base_parametro_ts():
    parametro = TS_HELPER.replace("export function invoicePath(tenantId: string, fileName: string)",
                                  "export function invoicePath(root: string, fileName: string)").replace(
        "const tenantRoot = path.resolve(INVOICE_ROOT, tenantId);\n  if (!tenantRoot.startsWith(INVOICE_ROOT + path.sep)) {\n    return null;\n  }\n",
        "const tenantRoot = root;\n")
    assert "const tenantRoot = root;" in parametro
    assert "caminho" in _lentes(_ts(parametro, TS_ROTA.replace("req.user!.tenantId", "req.query.root")))


def test_ga_base_confiavel():
    pedido = TS_STORE.replace("ORIGIN", "export function make(req: any) {\n  return new Store(req.query.dir);\n}")
    assert "caminho" in _lentes({"src/store.ts": pedido})
    escrita_fora = TS_STORE.replace("ORIGIN", "export function retarget(s: any, d: string) {\n  s.root = d;\n}")
    assert "caminho" in _lentes({"src/store.ts": escrita_fora})
    # Rust (D-053 shape): the root is canonicalized in the constructor only -> credited; a later write -> kept
    assert "caminho" not in _lentes({"src/storage.rs": RUST_MATCH})
    religado = RUST_MATCH.replace("    pub fn locate(", """    pub fn retarget(&mut self, root: PathBuf) {
        self.root = root;
    }

    pub fn locate(""")
    assert "caminho" in _lentes({"src/storage.rs": religado})
    sem_construtor = RUST_MATCH.replace("""    pub fn open(root: impl AsRef<Path>) -> io::Result<Self> {
        let root = std::fs::canonicalize(root)?;
        Ok(Self { root })
    }
""", "")
    assert "caminho" in _lentes({"src/storage.rs": sem_construtor})
