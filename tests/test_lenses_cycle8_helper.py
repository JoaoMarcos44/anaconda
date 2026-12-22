"""Check helper return values and directory APIs with synthetic fixtures."""
import textwrap

import pytest

from anaconda_harness import lenses


def D(text: str) -> str:
    return textwrap.dedent(text).lstrip("\n")


def _lenses(files: dict[str, str]) -> list[str]:
    choice = lenses.select({c: D(t) for c, t in files.items()})
    assert not choice.exhausted
    return [l.id for l in choice.lenses]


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
TS_ROUTE = '''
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


def _ts(helper=TS_HELPER, route=TS_ROUTE):
    return {"src/storage/invoicePaths.ts": helper, "src/routes/invoices.ts": route}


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

RUST_PROPAGATES = RUST_MATCH.replace('''    pub fn read(&self, relative: &str) -> io::Result<Vec<u8>> {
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

CREDITS_PATH = {
    "ts-cross-file-null": _ts(),
    "py-none-excluido": {"app/reports.py": PY_HELPER_NONE},
    "py-raise": {"app/reports.py": PY_HELPER_RAISE},
    "rust-match-some": {"src/storage.rs": RUST_MATCH},
    "rust-if-let": {"src/storage.rs": RUST_IF_LET},
    "rust-interrogacao": {"src/storage.rs": RUST_PROPAGATES},
    "go-err-excluido": {"files/download.go": GO_HELPER},
}


@pytest.mark.parametrize("name", sorted(CREDITS_PATH))
def test_ga_path_credited(name):
    assert "caminho" not in _lenses(CREDITS_PATH[name]), name


RETAINED_PATHS = {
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
    "ts-nulo-nao-excluido": _ts(route=TS_ROUTE.replace('''  if (!target) {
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
    "ts-sombreado-parametro": _ts(route=TS_ROUTE.replace("async (req: Request, res: Response) =>",
                                                        "async (req: Request, res: Response, invoicePath: any) =>")),
    # a helper outside the analysed files gives no credit
    "ts-ajudante-fora": {"src/routes/invoices.ts": TS_ROUTE},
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


@pytest.mark.parametrize("name", [pytest.param(n, marks=pytest.mark.xfail(
    strict=True, reason="pre-existing: _de_ajudante (not G-A) credits a helper shadowed by a local binding"))
    if n.endswith("-xfail") else n for n in sorted(RETAINED_PATHS)])
def test_ga_path_retained(name):
    assert "caminho" in _lenses(RETAINED_PATHS[name]), name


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


def test_ga_ssrf_credited():
    assert "ssrf_xxe_redirect" not in _lenses({"app/fetch.py": PY_SSRF})
    assert "ssrf_xxe_redirect" not in _lenses({"src/proxy.ts": TS_SSRF})


def test_ga_ssrf_retained():
    raw_source = PY_SSRF.replace('''        return None
    return raw''', '''        return raw
    return raw''')
    assert "ssrf_xxe_redirect" in _lenses({"app/fetch.py": raw_source})
    without_exclusion = PY_SSRF.replace('''    if not url:
        abort(400)
''', "")
    assert "ssrf_xxe_redirect" in _lenses({"app/fetch.py": without_exclusion})
    original = TS_SSRF.replace("return fetch(url);", "return fetch(req.query.url);")
    assert "ssrf_xxe_redirect" in _lenses({"src/proxy.ts": original})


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


def test_gc_send_from_directory_credited():
    assert "caminho" not in _lenses({"exports/routes.py": FLASK_SFD.replace("DIRECTORY", "EXPORT_ROOT")})
    assert "caminho" not in _lenses({"exports/routes.py": FLASK_SFD.replace("DIRECTORY", '"/srv/exports"')})
    helper = FLASK_SFD.replace("DIRECTORY", "_export_dir()").replace('''@bp.get''', '''def _export_dir():
    return os.path.join(EXPORT_ROOT, "public")


@bp.get''').replace("from flask", "import os\nfrom flask")
    assert "caminho" not in _lenses({"exports/routes.py": helper})


@pytest.mark.xfail(strict=True, reason="pre-existing: lenses.json credits send_from_directory( at line scope "
                                       "without looking at the directory argument")
def test_gc_send_from_directory_request_directory():
    request = FLASK_SFD.replace("DIRECTORY", 'request.args["dir"]').replace("send_from_directory", "request, send_from_directory", 1)
    assert "caminho" in _lenses({"exports/routes.py": request})


def test_gc_send_from_directory_retained():
    local = FLASK_SFD.replace("DIRECTORY", "EXPORT_ROOT").replace('''@bp.get''', '''def send_from_directory(d, n, **kw):
    return open(n).read()


@bp.get''')
    assert "caminho" in _lenses({"exports/routes.py": local})
    send_file = '''
        import os
        from flask import send_file

        EXPORT_ROOT = "/srv/exports"


        def download_export(name):
            return send_file(os.path.join(EXPORT_ROOT, name))
        '''
    assert "caminho" in _lenses({"exports/routes.py": send_file})


SAFE_JOIN = '''
from flask import abort, request
from MODULE import safe_join

UPLOADS = "/srv/uploads"


def read_upload():
    target = safe_join(UPLOADS, request.args["name"])
EXCLUDE    with open(target, "rb") as fh:
        return fh.read()
'''


def test_gc_safe_join_credited():
    werkzeug = SAFE_JOIN.replace("MODULE", "werkzeug.security").replace(
        "EXCLUDE", "    if target is None:\n        abort(404)\n")
    assert "caminho" not in _lenses({"app/uploads.py": werkzeug})
    django = SAFE_JOIN.replace("MODULE", "django.utils._os").replace("EXCLUDE", "")
    assert "caminho" not in _lenses({"app/uploads.py": django})


def test_gc_safe_join_retained():
    without_exclusion = SAFE_JOIN.replace("MODULE", "werkzeug.security").replace("EXCLUDE", "")
    assert "caminho" in _lenses({"app/uploads.py": without_exclusion})
    base_of_request = SAFE_JOIN.replace("MODULE", "django.utils._os").replace("EXCLUDE", "").replace(
        "safe_join(UPLOADS,", 'safe_join(request.args["root"],')
    assert "caminho" in _lenses({"app/uploads.py": base_of_request})
    unknown = SAFE_JOIN.replace("MODULE", "app.paths").replace("EXCLUDE", "")
    assert "caminho" in _lenses({"app/uploads.py": unknown})


GO_DIR = '''
package static

import "net/http"

const publicRoot = "/srv/public"

func Handler() http.Handler {
    return http.FileServer(http.Dir(ROOT))
}
'''


def test_gc_http_dir():
    assert "caminho" not in _lenses({"static/h.go": GO_DIR.replace("ROOT", "publicRoot")})
    request = GO_DIR.replace("func Handler() http.Handler {", "func Handler(r *http.Request) http.Handler {").replace(
        "ROOT", 'r.URL.Query().Get("root")')
    assert "caminho" in _lenses({"static/h.go": request})


# ---------------------------------------------------------------------------------------------------------------
# Cost: many files, many helper calls


def _measured(files, monkeypatch):
    indices = []
    original = lenses._Index.__init__

    def store(self, *args, **kwargs):
        original(self, *args, **kwargs)
        indices.append(self)

    monkeypatch.setattr(lenses._Index, "__init__", store)
    choice = lenses.select(files)
    return choice, indices[-1].spent


def _project(n: int) -> dict[str, str]:
    files = {}
    for k in range(n):
        calls = "\n".join(f'''
def download_{k}_{c}():
    target = resolve_report_{k}(request.args["name{c}"])
    if target is None:
        abort(404)
    return send_file(target)
''' for c in range(10))
        files[f"app/m{k}.py"] = D(PY_HELPER_NONE).replace("resolve_report", f"resolve_report_{k}").replace(
            "def download():", "def download_main():") + calls
    return files


def test_ga_cost_grows_linearly(monkeypatch):
    small, spent_small = _measured(_project(10), monkeypatch)
    large, spent_large = _measured(_project(40), monkeypatch)
    assert not small.exhausted and not large.exhausted
    assert "caminho" not in [l.id for l in large.lenses]
    assert spent_large <= 4 * spent_small * 1.5, (spent_small, spent_large)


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
    assert "caminho" not in _lenses({"src/main/java/com/app/docs/DocStore.java": JAVA_HELPER})
    without_exclusion = JAVA_HELPER.replace('''        if (target == null) {
            throw new NoSuchFileException(name);
        }
''', "")
    assert "caminho" in _lenses({"src/main/java/com/app/docs/DocStore.java": without_exclusion})
    raw_source = JAVA_HELPER.replace('''            return null;
        }
        return candidate;''', '''            return Paths.get(name);
        }
        return candidate;''')
    assert "caminho" in _lenses({"src/main/java/com/app/docs/DocStore.java": raw_source})


# ---------------------------------------------------------------------------------------------------------------
# G-A base trust: the containment base must be a literal/constant/config or a configuration-time field; a per-call
# parameter never is (no closed-world caller reasoning)

PY_BASE_PARAMETER = '''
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
def test_ga_python_base_parameter():
    assert "caminho" in _lenses({"app/files.py": PY_BASE_PARAMETER})


def test_ga_ts_base_parameter():
    parameter = TS_HELPER.replace("export function invoicePath(tenantId: string, fileName: string)",
                                  "export function invoicePath(root: string, fileName: string)").replace(
        "const tenantRoot = path.resolve(INVOICE_ROOT, tenantId);\n  if (!tenantRoot.startsWith(INVOICE_ROOT + path.sep)) {\n    return null;\n  }\n",
        "const tenantRoot = root;\n")
    assert "const tenantRoot = root;" in parameter
    assert "caminho" in _lenses(_ts(parameter, TS_ROUTE.replace("req.user!.tenantId", "req.query.root")))


def test_ga_trusted_base():
    request = TS_STORE.replace("ORIGIN", "export function make(req: any) {\n  return new Store(req.query.dir);\n}")
    assert "caminho" in _lenses({"src/store.ts": request})
    write_outside = TS_STORE.replace("ORIGIN", "export function retarget(s: any, d: string) {\n  s.root = d;\n}")
    assert "caminho" in _lenses({"src/store.ts": write_outside})
    # Rust (D-053 shape): the root is canonicalized in the constructor only -> credited; a later write -> kept
    assert "caminho" not in _lenses({"src/storage.rs": RUST_MATCH})
    rebound = RUST_MATCH.replace("    pub fn locate(", """    pub fn retarget(&mut self, root: PathBuf) {
        self.root = root;
    }

    pub fn locate(""")
    assert "caminho" in _lenses({"src/storage.rs": rebound})
    without_constructor = RUST_MATCH.replace("""    pub fn open(root: impl AsRef<Path>) -> io::Result<Self> {
        let root = std::fs::canonicalize(root)?;
        Ok(Self { root })
    }
""", "")
    assert "caminho" in _lenses({"src/storage.rs": without_constructor})
