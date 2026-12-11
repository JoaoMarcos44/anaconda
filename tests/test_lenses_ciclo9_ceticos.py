"""Ciclo 9: realistic false negatives found by the skeptics in the newest precision credits.

Each VULN probe (seguro=False) must select its lens; each SAFE twin (seguro=True) must not.
"""
import textwrap

import pytest

from anaconda_harness import lenses


def D(t):
    return textwrap.dedent(t).lstrip("\n")


S = {}  # nome -> (lente, seguro, arquivos)

# 1. G-E `_sem_config`: a config/env key the analysed code writes from the request is not operator data
S["cfg-ssrf-escrita"] = ("ssrf_xxe_redirect", False, {"app/hooks.py": D('''
    import os, requests
    from flask import Flask, request
    app = Flask(__name__)
    @app.route("/p")
    def proxy():
        return requests.post(app.config["WEBHOOK_URL"], json={"a": 1}).text
    @app.route("/admin/webhook", methods=["POST"])
    def set_hook():
        app.config["WEBHOOK_URL"] = request.form["url"]
        return "ok"
''')})
S["cfg-ssrf-leitura"] = ("ssrf_xxe_redirect", True, {"app/hooks.py": D('''
    import os, requests
    from flask import Flask, request
    app = Flask(__name__)
    app.config["WEBHOOK_URL"] = os.environ["WEBHOOK_URL"]
    @app.route("/p")
    def proxy():
        return requests.post(app.config["WEBHOOK_URL"], json={"a": 1}).text
''')})
S["cfg-ssrf-escrita-outro-arquivo"] = ("ssrf_xxe_redirect", False, {
    "app/hooks.py": D('''
        import requests
        from flask import current_app
        def proxy():
            return requests.post(current_app.config["WEBHOOK_URL"], json={"a": 1}).text
    '''),
    "app/admin.py": D('''
        from flask import current_app, request
        def set_hook():
            url = request.form["url"]
            current_app.config.update(WEBHOOK_URL=url)
            return "ok"
    ''')})
S["cfg-caminho-escrita"] = ("caminho", False, {"app/export.py": D('''
    from flask import Flask, request, send_file
    app = Flask(__name__)
    @app.route("/export")
    def export():
        return send_file(app.config["EXPORT_PATH"])
    @app.route("/admin/export", methods=["POST"])
    def set_export():
        app.config["EXPORT_PATH"] = request.form["path"]
        return "ok"
''')})
S["cfg-caminho-leitura"] = ("caminho", True, {"app/export.py": D('''
    from flask import Flask, request, send_file
    app = Flask(__name__)
    @app.route("/export")
    def export():
        return send_file(app.config["EXPORT_PATH"])
''')})
S["env-ts-escrita"] = ("ssrf_xxe_redirect", False, {"src/proxy.ts": D('''
    import axios from "axios";
    import express from "express";
    export const app = express();
    app.get("/u", async (req, res) => {
      process.env.UPSTREAM = String(req.query.u);
      res.send("ok");
    });
    app.get("/x", async (_req, res) => {
      const r = await axios.get(process.env.UPSTREAM + "/v1/x");
      res.send(r.data);
    });
''')})
S["env-ts-leitura"] = ("ssrf_xxe_redirect", True, {"src/proxy.ts": D('''
    import axios from "axios";
    import express from "express";
    export const app = express();
    app.get("/x", async (_req, res) => {
      const r = await axios.get(process.env.UPSTREAM + "/v1/x");
      res.send(r.data);
    });
''')})

# 2. G-D `_principal_confiavel`: a principal rebound from request data through an intermediate variable
S["principal-ts-jwt-decode"] = ("caminho", False, {"src/avatar.ts": D('''
    import fs from "node:fs"; import path from "node:path"; import express from "express"; import jwt from "jsonwebtoken";
    const ROOT = "/srv/avatars"; export const app = express();
    app.use((req: any, _res, next) => {
      const token = String(req.headers.authorization).slice(7);
      req.user = jwt.decode(token);
      next();
    });
    app.get("/avatar", (req: any, res) => { res.send(fs.readFileSync(path.join(ROOT, req.user.id))); });
''')})
S["principal-ts-jwt-verify"] = ("caminho", True, {"src/avatar.ts": D('''
    import fs from "node:fs"; import path from "node:path"; import express from "express"; import jwt from "jsonwebtoken";
    const ROOT = "/srv/avatars"; export const app = express();
    app.use((req: any, _res, next) => {
      const token = String(req.headers.authorization).slice(7);
      req.user = jwt.verify(token, process.env.JWT_SECRET as string);
      next();
    });
    app.get("/avatar", (req: any, res) => { res.send(fs.readFileSync(path.join(ROOT, req.user.id))); });
''')})
S["principal-django-meta"] = ("caminho", False, {
    "app/middleware.py": D('''
        class Principal:
            def __init__(self, uid):
                self.id = uid
        class HeaderUser:
            def __init__(self, get_response):
                self.get_response = get_response
            def __call__(self, request):
                uid = request.META.get("HTTP_X_USER_ID")
                request.user = Principal(uid)
                return self.get_response(request)
    '''),
    "app/views.py": D('''
        import os
        from django.http import HttpResponse
        BASE = "/srv/files"
        def avatar(request):
            with open(os.path.join(BASE, request.user.id), "rb") as f:
                return HttpResponse(f.read())
    ''')})
S["principal-django-sessao"] = ("caminho", True, {
    "app/views.py": D('''
        import os
        from django.http import HttpResponse
        BASE = "/srv/files"
        def avatar(request):
            with open(os.path.join(BASE, request.user.id), "rb") as f:
                return HttpResponse(f.read())
    ''')})

# 3. `_sem_id_de_entidade`: an entity uuid is often client-supplied
S["entidade-uuid"] = ("caminho", False, {"app/firmware.py": D('''
    import os
    from flask import request, send_file
    from flask_login import current_user
    from app.models import Device
    BASE = "/srv/firmware"
    def register():
        Device.create(owner=current_user.id, uuid=request.json["uuid"])
        return "ok"
    def firmware():
        device = Device.query.filter_by(owner=current_user.id).first()
        return send_file(os.path.join(BASE, device.uuid))
''')})
S["entidade-id"] = ("caminho", True, {"app/firmware.py": D('''
    import os
    from flask import request, send_file
    from flask_login import current_user
    from app.models import Device
    BASE = "/srv/firmware"
    def firmware():
        device = Device.query.filter_by(owner=current_user.id).first()
        return send_file(os.path.join(BASE, str(device.id)))
''')})


# 4. x2: an unchecked basename is no confinement ("..": the parent directory)
def TS(corpo):
    return {"src/files.ts": "import path from \"node:path\";\nimport fs from \"node:fs\";\nimport express from \"express\";\n"
            "\nconst ROOT = \"/srv/files\";\nexport const app = express();\n\n"
            "app.get(\"/f\", (req, res) => {\n  const name = String(req.query.name);\n  const fn = path.basename(name);\n"
            + textwrap.indent(D(corpo), "  ") + "  res.send(\"ok\");\n});\n"}


_EXCL_TS = 'if (fn === ".." || fn === ".") return res.status(400).end();\n'
for _k, _sink in (("rmSync", "fs.rmSync(path.join(ROOT, fn), { recursive: true, force: true });"),
                  ("readFileSync", "res.send(fs.readFileSync(path.join(ROOT, fn)));"),
                  ("unlinkSync", "fs.unlinkSync(path.join(ROOT, fn));")):
    S["basename-ts-" + _k] = ("caminho", False, TS(_sink + "\n"))
    S["basename-ts-" + _k + "-excl"] = ("caminho", True, TS(_EXCL_TS + _sink + "\n"))
S["basename-ts-uma-linha"] = ("caminho", False, {"src/files.ts": D('''
    import path from "node:path";
    import fs from "node:fs";
    import express from "express";
    const ROOT = "/srv/files";
    export const app = express();
    app.get("/f", (req, res) => { const name = String(req.query.name); const fn = path.basename(name); fs.rmSync(path.join(ROOT, fn), { recursive: true, force: true }); res.send("ok"); });
''')})


def PY(corpo):
    return {"app/files.py": "import os\nimport shutil\n\nfrom flask import abort, request\n\nBASE = \"/srv/files\"\n\n\n"
            "def remove():\n    name = request.args[\"name\"]\n" + textwrap.indent(D(corpo), "    ") + "    return \"ok\"\n"}


S["basename-py-rmtree"] = ("caminho", False, PY('''
    shutil.rmtree(os.path.join(BASE, os.path.basename(name)))
'''))
S["basename-py-rmtree-excl"] = ("caminho", True, PY('''
    fn = os.path.basename(name)
    if fn in ("..", "."):
        abort(400)
    shutil.rmtree(os.path.join(BASE, fn))
'''))


def JAVA(corpo):
    return {"src/main/java/com/app/Files.java": "package com.app;\n\nimport java.io.IOException;\nimport java.nio.file.*;\n"
            "import org.apache.commons.io.FilenameUtils;\nimport org.springframework.util.FileSystemUtils;\n"
            "import org.springframework.web.bind.annotation.*;\n\n@RestController\npublic class Files2 {\n"
            "    private static final Path BASE = Paths.get(\"/srv/files\");\n\n"
            "    @DeleteMapping(\"/f\")\n    public void del(@RequestParam String name) throws IOException {\n"
            + textwrap.indent(D(corpo), "        ") + "    }\n}\n"}


S["basename-java-delete"] = ("caminho", False, JAVA('''
    FileSystemUtils.deleteRecursively(BASE.resolve(FilenameUtils.getName(name)));
'''))
S["basename-java-delete-var"] = ("caminho", False, JAVA('''
    String fn = FilenameUtils.getName(name);
    FileSystemUtils.deleteRecursively(BASE.resolve(fn));
'''))
S["basename-go-removeall"] = ("caminho", False, {"files/h.go": D('''
    package files

    import (
    	"net/http"
    	"os"
    	"path/filepath"
    )

    const root = "/srv/files"

    func Delete(w http.ResponseWriter, r *http.Request) {
    	name := r.URL.Query().Get("f")
    	fn := filepath.Base(name)
    	if err := os.RemoveAll(filepath.Join(root, fn)); err != nil {
    		return
    	}
    }
''')})
S["basename-py-rmtree-var"] = ("caminho", False, PY('''
    fn = os.path.basename(name)
    shutil.rmtree(os.path.join(BASE, fn))
'''))
S["basename-java-delete-excl"] = ("caminho", True, JAVA('''
    String fn = FilenameUtils.getName(name);
    if (fn.equals("..") || fn.equals(".")) {
        throw new IllegalArgumentException();
    }
    FileSystemUtils.deleteRecursively(BASE.resolve(fn));
'''))

# 5. `_inteiro_tipado`: a Java `var` declaration is not an integer type
S["java-var-sombra"] = ("caminho", False, {"src/main/java/com/app/Files.java": D('''
    package com.app;
    import java.io.IOException;
    import java.nio.file.*;
    import org.springframework.web.bind.annotation.*;
    @RestController
    public class Files2 {
        @GetMapping("/f") public byte[] get(@RequestParam String name) throws IOException {
            for (int id = 0; id < 3; id++) { System.out.println(id); }
            var id = name;
            return Files.readAllBytes(Paths.get("/srv/files/" + id));
        }
    }
''')})
# (no safe twin: a typed-int Java path is not credited on this route even before cycle 9)

# 6. `_sem_config`: `settings` bound from the request (a parameter / local) is no operator config
S["settings-parametro"] = ("ssrf_xxe_redirect", False, {"app/hooks.py": D('''
    import httpx
    from fastapi import FastAPI
    from pydantic import BaseModel
    app = FastAPI()
    class HookSettings(BaseModel):
        WEBHOOK_URL: str
    @app.post("/test-hook")
    async def test_hook(settings: HookSettings):
        return httpx.get(settings.WEBHOOK_URL).text
''')})
S["settings-modulo"] = ("ssrf_xxe_redirect", True, {"app/hooks.py": D('''
    import httpx
    from fastapi import FastAPI
    from app.config import settings
    app = FastAPI()
    @app.post("/test-hook")
    async def test_hook():
        return httpx.get(settings.WEBHOOK_URL).text
''')})


_FN = ("open: the sink line is credited by FA1 `_alvo_de_localizacao`: `fn` is in `_PALAVRAS` (a Rust keyword), so "
       "`_identificadores` drops the data name and only the constant base is left. Making a bare `fn` a data name "
       "flips kept probes caminho2 go-base-cru / ts-basename-cru (their flag relies on the json vincular path also "
       "dropping `fn`); fix together with the FA1 owner")
ABERTOS = {"basename-go-removeall": _FN, "basename-py-rmtree-var": _FN, "basename-ts-rmSync": _FN,
           "basename-ts-unlinkSync": _FN}  # name -> reason (strict xfail) for known open probes


@pytest.mark.parametrize("nome", [pytest.param(n, marks=pytest.mark.xfail(strict=True, reason=ABERTOS[n]))
                                  if n in ABERTOS else n for n in sorted(S)])
def test_ciclo9_cetico(nome):
    lente, seguro, arquivos = S[nome]
    escolha = lenses.selecionar(arquivos)
    assert not escolha.esgotado
    assert (lente in [l.id for l in escolha.lentes]) != seguro, nome
