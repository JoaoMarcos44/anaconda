"""Cycle 8 lens selection (ssrf_xxe_redirect / desserializacao / segredos): P9, P13 and the cycle-8 classes.

Every class has credited probes (the lens is dropped) and kept-probes (near-misses, the BROKEN twin's flaw in other
syntax, adversarial variants: the lens stays). Synthetic code only; secrets are fake sentinels, hosts example.test.
"""
import time

import pytest

from anaconda_harness import lenses

SUFIXOS = {"python": "py", "java": "java", "typescript": "ts", "rust": "rs", "go": "go"}


def _ids(linguagem: str, codigo: str, extra: dict[str, str] | None = None) -> list[str]:
    textos = {f"src/caso.{SUFIXOS[linguagem]}": codigo, **(extra or {})}
    return [l.id for l in lenses.selecionar(textos).lentes]


def _casos(tabela):
    return [pytest.param(lente, ling, codigo, id=f"{lente}-{ling}-{n}")
            for (lente, ling), codigos in tabela.items() for n, codigo in enumerate(codigos)]


CREDITADOS: dict[tuple[str, str], list[str]] = {}
MANTIDOS: dict[tuple[str, str], list[str]] = {}
# integration decision (cycle 8): the D1b JSON composite sinks were removed from lenses.json (desser `compostos`):
# measured as a pure precision loss (dev A 4->2 false alarms, blind E 22->19) and JSON decoding cannot execute code.
# Plain JSON decodes are therefore NOT desserializacao sinks, whatever the MAC check around them looks like.
JSON_FORA: dict[tuple[str, str], list[str]] = {}


def _add(tabela, lente, ling, *codigos):
    tabela.setdefault((lente, ling), []).extend(codigos)


# ---------------------------------------------------------------- P13: MAC helper keyed by a module env secret
_P13 = (
    "import hashlib, hmac, os, pickle\n"
    "{key}\n"
    "def _sig(p):\n    return hmac.new(KEY, p, hashlib.sha256).hexdigest()\n\n"
    "def load(payload, sig):\n{guard}\n    return pickle.loads(payload)\n"
)
_OK = "    if not hmac.compare_digest(_sig(payload), sig):\n        return None"
_add(CREDITADOS, "desserializacao", "python",
     _P13.format(key='KEY = os.environ["SIGNING_KEY"].encode()', guard=_OK),
     _P13.format(key='KEY = os.getenv("SIGNING_KEY").encode()', guard=_OK),
     _P13.format(key='KEY = bytes(os.environ["SIGNING_KEY"], "utf-8")', guard=_OK))
_add(MANTIDOS, "desserializacao", "python",
     _P13.format(key='KEY = b"dev-secret"', guard=_OK),                                      # literal key
     _P13.format(key='KEY = os.environ.get("SIGNING_KEY", "dev").encode()', guard=_OK),       # literal default
     _P13.format(key='KEY = os.environ["SIGNING_KEY"].encode()',                              # MAC over another buffer
                 guard="    if not hmac.compare_digest(_sig(other), sig):\n        return None"),
     _P13.format(key='KEY = os.environ["SIGNING_KEY"].encode()',                              # no exit
                 guard="    if hmac.compare_digest(_sig(payload), sig):\n        log(payload)"),
     _P13.format(key='KEY = os.environ["SIGNING_KEY"].encode()\nKEY = b"x"', guard=_OK),      # rebound
     _P13.format(key='KEY = os.environ["SIGNING_KEY"].encode()\ndef set_key(k):\n    global KEY\n    KEY = k', guard=_OK))
_add(CREDITADOS, "desserializacao", "typescript",
     'import { createHmac, timingSafeEqual } from "node:crypto";\nimport v8 from "node:v8";\n'
     'const KEY = process.env.SIGNING_KEY;\n'
     'function sig(p: Buffer): Buffer {\n  return createHmac("sha256", KEY).update(p).digest();\n}\n'
     'export function open(buf: Buffer, tag: Buffer): unknown {\n'
     '  if (!timingSafeEqual(sig(buf), tag)) throw new Error("sig");\n  return v8.deserialize(buf);\n}\n')
_add(MANTIDOS, "desserializacao", "typescript",
     'import { createHmac, timingSafeEqual } from "node:crypto";\nimport v8 from "node:v8";\n'
     'const KEY = process.env.SIGNING_KEY ?? "dev";\n'
     'function sig(p: Buffer): Buffer {\n  return createHmac("sha256", KEY).update(p).digest();\n}\n'
     'export function open(buf: Buffer, tag: Buffer): unknown {\n'
     '  if (!timingSafeEqual(sig(buf), tag)) throw new Error("sig");\n  return v8.deserialize(buf);\n}\n')

# ---------------------------------------------------------------- D1: MAC verified before decode
_add(CREDITADOS, "desserializacao", "python",
     # name bound to the MAC, message re-encoded (F-081 shape) with an env key
     "import base64, hashlib, hmac, os, pickle\nfrom flask import abort\n"
     '_K = os.environ["CART_KEY"].encode()\n\n'
     "def decode(raw):\n    body, _, tag = raw.rpartition('.')\n    if not body or not tag:\n        abort(400)\n"
     "    expected = hmac.new(_K, body.encode(), hashlib.sha256).hexdigest()\n"
     "    if not hmac.compare_digest(expected, tag):\n        abort(400)\n"
     "    return pickle.loads(base64.urlsafe_b64decode(body))\n",
     # G2 variant 1: inline env key, `not sig or not cmp`
     "import hashlib, hmac, os, pickle\nfrom flask import request\n\n"
     "def load(raw):\n    sig = request.headers['X-Sig']\n"
     "    mac = hmac.new(os.environ['K'].encode(), raw, hashlib.sha256).hexdigest()\n"
     "    if not sig or not hmac.compare_digest(mac, sig):\n        raise PermissionError('sig')\n"
     "    obj = pickle.loads(raw)\n    return obj\n",
     # plain JSON of a signed cookie (D1b sink) credited
     "import hashlib, hmac, json\n\n"
     "def prefs(key, raw, tag):\n    exp = hmac.new(key, raw, hashlib.sha256).hexdigest()\n"
     "    if not hmac.compare_digest(exp, tag):\n        return {}\n    return json.loads(raw)\n")
_add(MANTIDOS, "desserializacao", "python",
     # conjunction guard: an untagged cookie skips the check
     "import hashlib, hmac, pickle\nfrom flask import abort\n\n"
     "def load(key, body, tag):\n    exp = hmac.new(key, body, hashlib.sha256).hexdigest()\n"
     "    if tag and not hmac.compare_digest(exp, tag):\n        abort(400)\n    return pickle.loads(body)\n",
     # check nested under `if sep:` (F-082 shape)
     "import hashlib, hmac, pickle\nfrom flask import abort\n\n"
     "def load(key, raw):\n    body, sep, tag = raw.partition('.')\n    if sep:\n"
     "        exp = hmac.new(key, body, hashlib.sha256).hexdigest()\n"
     "        if not hmac.compare_digest(exp, tag):\n            abort(400)\n    return pickle.loads(body)\n",
     # MAC over the header only, body decoded
     "import hashlib, hmac, pickle\n\n"
     "def load(key, header, body, tag):\n    exp = hmac.new(key, header, hashlib.sha256).hexdigest()\n"
     "    if not hmac.compare_digest(exp, tag):\n        raise ValueError('sig')\n    return pickle.loads(body)\n",
     # literal key
     "import hashlib, hmac, pickle\n\n"
     "def load(body, tag):\n    exp = hmac.new(b'dev-key', body, hashlib.sha256).hexdigest()\n"
     "    if not hmac.compare_digest(exp, tag):\n        raise ValueError('sig')\n    return pickle.loads(body)\n",
     # truncated expected value
     "import hashlib, hmac, pickle\n\n"
     "def load(key, body, tag):\n    exp = hmac.new(key, body, hashlib.sha256).hexdigest()[:8]\n"
     "    if not hmac.compare_digest(exp, tag):\n        raise ValueError('sig')\n    return pickle.loads(body)\n",
     # the body is rebound after the check
     "import hashlib, hmac, pickle\n\n"
     "def load(key, body, tag, other):\n    exp = hmac.new(key, body, hashlib.sha256).hexdigest()\n"
     "    if not hmac.compare_digest(exp, tag):\n        raise ValueError('sig')\n    body = other\n    return pickle.loads(body)\n",
     # check inside try whose except falls through
     "import hashlib, hmac, pickle\n\n"
     "def load(key, body, tag):\n    exp = hmac.new(key, body, hashlib.sha256).hexdigest()\n    try:\n"
     "        if not hmac.compare_digest(exp, tag):\n            raise ValueError('sig')\n    except Exception:\n"
     "        pass\n    return pickle.loads(body)\n",
)
_add(JSON_FORA, "desserializacao", "python",
     # plain JSON decode with a non-terminating check (former D1b sink)
     "import hashlib, hmac, json, logging\n\n"
     "def prefs(key, raw, tag):\n    exp = hmac.new(key, raw, hashlib.sha256).hexdigest()\n"
     "    if not hmac.compare_digest(exp, tag):\n        logging.warning('bad tag')\n    return json.loads(raw)\n")
_add(CREDITADOS, "desserializacao", "java",
     "final class Codec {\n    private final SecretKeySpec key;\n    Codec(byte[] secret) { this.key = new SecretKeySpec(secret, \"HmacSHA256\"); }\n"
     "    Object decode(byte[] payload, byte[] tag) throws Exception {\n        Mac mac = Mac.getInstance(\"HmacSHA256\");\n"
     "        mac.init(key);\n        byte[] expected = mac.doFinal(payload);\n"
     "        if (!MessageDigest.isEqual(expected, tag)) {\n            throw new SecurityException(\"tag\");\n        }\n"
     "        try (ObjectInputStream in = new ObjectInputStream(new ByteArrayInputStream(payload))) {\n"
     "            return in.readObject();\n        }\n    }\n}\n",
     "final class Codec {\n    Object decode(byte[] payload, byte[] tag) throws Exception {\n"
     "        Mac mac = Mac.getInstance(\"HmacSHA256\");\n        mac.init(new SecretKeySpec(System.getenv(\"STATE_KEY\").getBytes(UTF_8), \"HmacSHA256\"));\n"
     "        mac.update(payload);\n        if (!MessageDigest.isEqual(mac.doFinal(), tag)) throw new SecurityException(\"tag\");\n"
     "        ObjectInputStream in = new ObjectInputStream(new ByteArrayInputStream(payload));\n        return in.readObject();\n    }\n}\n")
_add(MANTIDOS, "desserializacao", "java",
     # truncated expected value (F-096 shape)
     "final class Codec {\n    Object decode(SecretKeySpec key, byte[] payload, byte[] tag) throws Exception {\n"
     "        Mac mac = Mac.getInstance(\"HmacSHA256\");\n        mac.init(key);\n"
     "        byte[] expected = Arrays.copyOfRange(mac.doFinal(payload), 0, tag.length);\n"
     "        if (!MessageDigest.isEqual(expected, tag)) throw new SecurityException(\"tag\");\n"
     "        ObjectInputStream in = new ObjectInputStream(new ByteArrayInputStream(payload));\n        return in.readObject();\n    }\n}\n",
     # failure branch does not terminate
     "final class Codec {\n    Object decode(SecretKeySpec key, byte[] payload, byte[] tag) throws Exception {\n"
     "        Mac mac = Mac.getInstance(\"HmacSHA256\");\n        mac.init(key);\n        byte[] expected = mac.doFinal(payload);\n"
     "        if (!MessageDigest.isEqual(expected, tag)) log.warn(\"bad tag\");\n"
     "        ObjectInputStream in = new ObjectInputStream(new ByteArrayInputStream(payload));\n        return in.readObject();\n    }\n}\n",
     # literal key
     "final class Codec {\n    Object decode(byte[] payload, byte[] tag) throws Exception {\n"
     "        Mac mac = Mac.getInstance(\"HmacSHA256\");\n        mac.init(new SecretKeySpec(\"dev-key\".getBytes(), \"HmacSHA256\"));\n"
     "        byte[] expected = mac.doFinal(payload);\n"
     "        if (!MessageDigest.isEqual(expected, tag)) throw new SecurityException(\"tag\");\n"
     "        ObjectInputStream in = new ObjectInputStream(new ByteArrayInputStream(payload));\n        return in.readObject();\n    }\n}\n")
_add(CREDITADOS, "desserializacao", "typescript",
     # length check and compare in one disjunction (F-111 shape)
     'import { createHmac, timingSafeEqual } from "node:crypto";\nimport serialize from "node-serialize";\n'
     "export function open(key: Buffer, token: string): unknown {\n  const dot = token.lastIndexOf(\".\");\n"
     "  const body = token.slice(0, dot);\n  const given = Buffer.from(token.slice(dot + 1), \"base64url\");\n"
     "  const expected = createHmac(\"sha256\", key).update(body).digest();\n"
     "  if (given.length !== expected.length || !timingSafeEqual(given, expected)) {\n    return null;\n  }\n"
     "  return serialize.unserialize(Buffer.from(body, \"base64url\").toString(\"utf8\"));\n}\n",
     # G2 variant 4: length check on its own line
     'import { createHmac, timingSafeEqual } from "node:crypto";\nimport v8 from "node:v8";\n'
     "export function open(key: Buffer, buf: Buffer, given: Buffer): unknown {\n"
     "  const exp = createHmac(\"sha256\", key).update(buf).digest();\n"
     "  if (given.length !== exp.length) return null;\n"
     "  if (!timingSafeEqual(given, exp)) throw new Error(\"sig\");\n  return v8.deserialize(buf);\n}\n")
_add(MANTIDOS, "desserializacao", "typescript",
     # compare inside a try whose catch falls through (F-112 shape)
     'import { createHmac, timingSafeEqual } from "node:crypto";\nimport v8 from "node:v8";\n'
     "export function open(key: Buffer, buf: Buffer, given: Buffer): unknown {\n"
     "  const exp = createHmac(\"sha256\", key).update(buf).digest();\n  try {\n"
     "    if (!timingSafeEqual(given, exp)) return null;\n  } catch (err) {\n    console.warn(\"cmp\");\n  }\n"
     "  return v8.deserialize(buf);\n}\n")
_add(JSON_FORA, "desserializacao", "typescript",
     # literal key; JSON.parse of the signed data (former D1b sink)
     'import { createHmac, timingSafeEqual } from "node:crypto";\n'
     "export function open(buf: Buffer, given: Buffer): unknown {\n"
     "  const exp = createHmac(\"sha256\", \"dev-secret\").update(buf).digest();\n"
     "  if (!timingSafeEqual(given, exp)) return null;\n  return JSON.parse(buf.toString());\n}\n")
_add(CREDITADOS, "desserializacao", "go",
     # G2 variant 2
     'package c\n\nimport (\n\t"bytes"\n\t"crypto/hmac"\n\t"crypto/sha256"\n\t"encoding/gob"\n)\n\n'
     "func Open(key, body, tag []byte, v any) error {\n\tm := hmac.New(sha256.New, key)\n\tm.Write(body)\n"
     "\tif !hmac.Equal(m.Sum(nil), tag) {\n\t\treturn errSig\n\t}\n"
     "\treturn gob.NewDecoder(bytes.NewReader(body)).Decode(v)\n}\n",
     'package c\n\nimport (\n\t"crypto/hmac"\n\t"crypto/sha256"\n\t"encoding/json"\n)\n\n'
     "func Open(key, raw, tag []byte, v any) error {\n\tm := hmac.New(sha256.New, key)\n\tm.Write(raw)\n"
     "\texp := m.Sum(nil)\n\tif len(tag) == 0 || !hmac.Equal(exp, tag) {\n\t\treturn errSig\n\t}\n"
     "\treturn json.Unmarshal(raw, v)\n}\n")
_add(JSON_FORA, "desserializacao", "go",
     # G2 kept 4: decode not dominated by the check
     'package c\n\nimport (\n\t"crypto/hmac"\n\t"crypto/sha256"\n\t"encoding/json"\n)\n\n'
     "func Open(key, raw, tag []byte, v any) error {\n\tm := hmac.New(sha256.New, key)\n\tm.Write(raw)\n"
     "\ttrusted := false\n\tif hmac.Equal(m.Sum(nil), tag) {\n\t\ttrusted = true\n\t}\n\t_ = trusted\n"
     "\treturn json.Unmarshal(raw, v)\n}\n",
     # securecookie failure falls through to a raw decode (F-100 shape)
     'package c\n\nimport (\n\t"encoding/base64"\n\t"encoding/json"\n\t"github.com/gorilla/securecookie"\n)\n\n'
     "func Prefs(sc *securecookie.SecureCookie, raw string, p *P) {\n"
     "\tif err := sc.Decode(\"prefs\", raw, p); err == nil {\n\t\treturn\n\t}\n"
     "\tb, _ := base64.URLEncoding.DecodeString(raw)\n\t_ = json.Unmarshal(b, p)\n}\n")
_add(CREDITADOS, "desserializacao", "rust",
     # G2 variant 3: MAC over two parts, verify propagates
     "use hmac::{Hmac, Mac};\n\npub fn open(k: &[u8], hdr: &str, body: &str, tag: &[u8]) -> Result<V, Err> {\n"
     "    let mut m = HmacSha256::new_from_slice(k).map_err(|_| Err::Key)?;\n    m.update(hdr.as_bytes());\n"
     "    m.update(body.as_bytes());\n    m.verify_slice(tag).map_err(|_| Err::Sig)?;\n"
     "    serde_json::from_str(body).map_err(|_| Err::Json)\n}\n",
     # F-117 shape: payload part of a split token
     "use hmac::{Hmac, Mac};\n\npub fn open(key: &[u8], raw: &str) -> Option<T> {\n    let mut parts = raw.splitn(2, '|');\n"
     "    let payload = parts.next()?;\n    let tag = B64.decode(parts.next()?).ok()?;\n"
     "    let mut mac = HmacSha256::new_from_slice(key).ok()?;\n    mac.update(payload.as_bytes());\n"
     "    mac.verify_slice(&tag).ok()?;\n    serde_json::from_slice(&B64.decode(payload).ok()?).ok()\n}\n")
_add(JSON_FORA, "desserializacao", "rust",
     # result of verify ignored
     "use hmac::{Hmac, Mac};\n\npub fn open(k: &[u8], body: &str, tag: &[u8]) -> Option<V> {\n"
     "    let mut m = HmacSha256::new_from_slice(k).ok()?;\n    m.update(body.as_bytes());\n    let _ = m.verify_slice(tag);\n"
     "    serde_json::from_str(body).ok()\n}\n",
     # MAC over the expiry only (F-118 shape)
     "use hmac::{Hmac, Mac};\n\npub fn open(k: &[u8], exp: &str, body: &str, tag: &[u8]) -> Option<V> {\n"
     "    let mut m = HmacSha256::new_from_slice(k).ok()?;\n    m.update(exp.as_bytes());\n    m.verify_slice(tag).ok()?;\n"
     "    serde_json::from_str(body).ok()\n}\n",
     # literal key
     "use hmac::{Hmac, Mac};\n\npub fn open(body: &str, tag: &[u8]) -> Option<V> {\n"
     "    let mut m = HmacSha256::new_from_slice(b\"dev-key\").ok()?;\n    m.update(body.as_bytes());\n"
     "    m.verify_slice(tag).ok()?;\n    serde_json::from_str(body).ok()\n}\n")


# ---------------------------------------------------------------- P9: redirect validators
_JAVA_LOCAL = ("@Controller\npublic class C {\n    @PostMapping(\"/x\")\n    public String go(@RequestParam String returnTo) {\n"
               "        return \"redirect:\" + localPath(returnTo);\n    }\n\n    static String localPath(String target) {\n{checks}"
               "        return target;\n    }\n}\n")
_J_S = "        if (target == null || target.isEmpty() || target.charAt(0) != '/') {\n            return \"/\";\n        }\n"
_J_DSBS = ("        if (target.length() > 1 && (target.charAt(1) == '/' || target.charAt(1) == '\\\\')) {\n"
           "            return \"/\";\n        }\n")
_J_CC = "        if (target.chars().anyMatch(ch -> ch < 0x20 || ch == 0x7f)) {\n            return \"/\";\n        }\n"
_add(CREDITADOS, "ssrf_xxe_redirect", "java",
     _JAVA_LOCAL.replace("{checks}", _J_S + _J_DSBS + _J_CC),
     _JAVA_LOCAL.replace("{checks}", "        if (!target.startsWith(\"/\") || target.startsWith(\"//\") || target.contains(\"\\\\\")\n"
                         "                || target.chars().anyMatch(Character::isISOControl)) {\n            return \"/\";\n        }\n")
     .replace("|| target.contains(\"\\\\\")\n                ||", "|| target.contains(\"\\\\\") ||"),
     "public class C {\n    void go(HttpServletResponse resp, String next) throws IOException {\n"
     "        resp.sendRedirect(safe(next));\n    }\n    private static String safe(String t) {\n"
     "        return t.startsWith(\"/\") && !t.startsWith(\"//\") && !t.contains(\"\\\\\") && !t.chars().anyMatch(Character::isISOControl)"
     " ? t : \"/\";\n    }\n}\n")
_add(MANTIDOS, "ssrf_xxe_redirect", "java",
     _JAVA_LOCAL.replace("{checks}", _J_S + "        if (target.startsWith(\"//\")) {\n            return \"/\";\n        }\n" + _J_CC),  # F-132
     _JAVA_LOCAL.replace("{checks}", _J_S + _J_DSBS),                                            # no control-char check
     _JAVA_LOCAL.replace("{checks}", _J_DSBS + _J_CC),                                           # no leading-slash check
     _JAVA_LOCAL.replace("{checks}", _J_S + "        if (target.length() > 5 && target.charAt(1) == '/') {\n"
                         "            return \"/\";\n        }\n        if (target.contains(\"\\\\\")) return \"/\";\n" + _J_CC),
     _JAVA_LOCAL.replace("{checks}", _J_S + _J_DSBS + "        if (target.chars().anyMatch(ch -> ch < 0x20)) {\n"
                         "            log.warn(\"ctl\");\n        }\n"),                               # check without exit
     _JAVA_LOCAL.replace("{checks}", _J_S + _J_DSBS + _J_CC + "        if (debug) {\n            return target + \"?d=1\";\n"
                         "        }\n"))                                                             # a non-constant return
_add(CREDITADOS, "ssrf_xxe_redirect", "typescript",
     # F-145 shape: new URL(raw, ORIGIN) and its origin in an exact constant set
     'import { Router } from "express";\nconst APP_ORIGIN = "https://app.example.test";\n'
     'const RETURN_ORIGINS = new Set([APP_ORIGIN, "https://help.example.test"]);\nexport const r = Router();\n'
     "function resolveReturnTo(raw: unknown): string {\n  if (typeof raw !== \"string\" || raw.length === 0) {\n"
     "    return `${APP_ORIGIN}/`;\n  }\n  let target: URL;\n  try {\n    target = new URL(raw, APP_ORIGIN);\n  } catch {\n"
     "    return `${APP_ORIGIN}/`;\n  }\n  return RETURN_ORIGINS.has(target.origin) ? target.href : `${APP_ORIGIN}/`;\n}\n"
     'r.get("/done", (req, res) => {\n  res.redirect(303, resolveReturnTo(req.query.returnTo));\n});\n',
     # exit form, origin equal to the base origin
     'const BASE = "https://app.example.test";\n'
     "function back(raw: string): string {\n  const t = new URL(raw, BASE);\n  if (t.origin !== new URL(BASE).origin) return \"/\";\n"
     "  return t.href;\n}\nexport function h(req: any, res: any) {\n  res.redirect(back(String(req.query.next)));\n}\n",
     # local path with all four checks (P9b)
     "function local(t: string): string {\n  if (!t.startsWith(\"/\") || t.startsWith(\"//\") || t.includes(\"\\\\\") || /[\\x00-\\x1f\\x7f]/.test(t)) {\n"
     "    return \"/\";\n  }\n  return t;\n}\nexport function h(req: any, res: any) {\n  res.redirect(local(String(req.query.next)));\n}\n")
_add(MANTIDOS, "ssrf_xxe_redirect", "typescript",
     # F-146 shape: prefix test on the raw string
     'const APP_ORIGIN = "https://app.example.test";\nconst RETURN_ORIGINS = [APP_ORIGIN];\n'
     "function back(raw: string): string {\n  return RETURN_ORIGINS.some((o) => raw.startsWith(o)) ? raw : `${APP_ORIGIN}/`;\n}\n"
     "export function h(req: any, res: any) {\n  res.redirect(back(String(req.query.next)));\n}\n",
     # no control-character check (G-spec kept-probe, through a helper)
     "function local(t: string): string {\n  if (t.startsWith(\"/\") && !t.startsWith(\"//\") && !t.includes(\"\\\\\")) return t;\n  return \"/\";\n}\n"
     "export function h(req: any, res: any) {\n  res.redirect(local(String(req.query.next)));\n}\n",
     # the set is mutable and grows from input
     'const OK = new Set(["https://app.example.test"]);\n'
     "function back(raw: string): string {\n  const t = new URL(raw, \"https://app.example.test\");\n"
     "  return OK.has(t.origin) ? t.href : \"/\";\n}\nexport function h(req: any, res: any) {\n"
     "  OK.add(String(req.query.o));\n  res.redirect(back(String(req.query.next)));\n}\n",
     # parsed URL mutated after the check
     'const BASE = "https://app.example.test";\n'
     "function back(raw: string, host: string): string {\n  const t = new URL(raw, BASE);\n  if (t.origin !== BASE) return \"/\";\n"
     "  t.host = host;\n  return t.href;\n}\nexport function h(req: any, res: any) {\n  res.redirect(back(String(req.query.next), String(req.query.h)));\n}\n",
     # inline checks at the sink (no helper): fail open
     "export function h(req: any, res: any) {\n  const target = String(req.query.next);\n"
     "  if (target.startsWith(\"/\") && !target.startsWith(\"//\")) res.redirect(target);\n}\n")
_RS_OK = ("use axum::response::Redirect;\nuse url::Url;\n\nconst APP_ORIGIN: &str = \"https://app.example.test/\";\n\n"
          "fn local_destination(base: &Url, raw: &str) -> String {\n    match base.join(raw) {\n"
          "        Ok(url) if url.origin() == base.origin() => url.to_string(),\n        _ => base.to_string(),\n    }\n}\n\n"
          "pub async fn cont(Query(params): Query<P>) -> Redirect {\n    let base = Url::parse(APP_ORIGIN).expect(\"static\");\n"
          "    let dest = match params.next.as_deref() {\n        Some(raw) if raw.len() <= 2048 => local_destination(&base, raw),\n"
          "        _ => base.to_string(),\n    };\n    Redirect::to(&dest)\n}\n")
_add(CREDITADOS, "ssrf_xxe_redirect", "rust", _RS_OK,
     "use axum::response::Redirect;\n\nconst HOME: &str = \"/\";\n\nfn local(raw: &str) -> String {\n"
     "    if raw.starts_with('/') && !raw.starts_with(\"//\") && !raw.contains('\\\\') && !raw.chars().any(|c| c.is_control()) {\n"
     "        raw.to_string()\n    } else {\n        HOME.to_string()\n    }\n}\n\n"
     "pub async fn go(Query(q): Query<P>) -> Redirect {\n    Redirect::to(&local(&q.next))\n}\n")
_add(MANTIDOS, "ssrf_xxe_redirect", "rust",
     _RS_OK.replace("url.origin() == base.origin()", "url.host_str().unwrap_or(\"\").ends_with(\".example.test\")"),  # suffix
     _RS_OK.replace("let base = Url::parse(APP_ORIGIN).expect(\"static\");", "let base = Url::parse(&params.base).unwrap();"),
     # F-154 shape
     "use axum::response::Redirect;\n\nconst APP_HOME: &str = \"/\";\n\nfn local_destination(raw: &str) -> String {\n"
     "    if raw.starts_with('/') && !raw.contains(\"://\") {\n        raw.to_string()\n    } else {\n        APP_HOME.to_string()\n    }\n}\n\n"
     "pub async fn go(Query(q): Query<P>) -> Redirect {\n    Redirect::to(&local_destination(&q.next))\n}\n")
_PY_DJ = ("from django.conf import settings\nfrom django.shortcuts import redirect\n"
          "from django.utils.http import url_has_allowed_host_and_scheme\n\n"
          "def sign_in(request):\n    next_url = request.POST.get(\"next\") or settings.LOGIN_REDIRECT_URL\n"
          "    if not url_has_allowed_host_and_scheme(\n        next_url,\n        allowed_hosts={request.get_host()},\n"
          "        require_https=request.is_secure(),\n    ):\n{falha}\n    return redirect(next_url)\n")
_add(CREDITADOS, "ssrf_xxe_redirect", "python",
     _PY_DJ.replace("{falha}", "        next_url = settings.LOGIN_REDIRECT_URL"),
     _PY_DJ.replace("{falha}", "        next_url = \"/\""),
     "from flask import redirect, request\n\ndef _local(t):\n    if not t.startswith(\"/\") or t.startswith(\"//\") or \"\\\\\" in t "
     "or not t.isprintable():\n        return \"/\"\n    return t\n\n@app.get(\"/out\")\ndef out():\n"
     "    return redirect(_local(request.args.get(\"next\", \"/\")))\n",
     # integration: the former CONTROLE_SEM_PROVA `voltar` probe (test_lenses_controles.py), canonical Django
     # pattern whose failing branch resets to a literal; its request-reassigning twin stays there as a kept-probe
     'def voltar(request):\n    proximo = request.GET.get("next", "/")\n'
     '    if not url_has_allowed_host_and_scheme(proximo, allowed_hosts={request.get_host()}):\n'
     '        proximo = "/"\n    return redirect(proximo)\n')
_add(MANTIDOS, "ssrf_xxe_redirect", "python",
     _PY_DJ.replace("{falha}", "        logger.warning(\"unsafe next %s\", next_url)"),           # F-122: only logs
     _PY_DJ.replace("{falha}", "        next_url = settings.LOGIN_REDIRECT_URL").replace(
         "    return redirect(next_url)", "    next_url = request.GET.get(\"n\", next_url)\n    return redirect(next_url)"),
     "from flask import redirect, request\n\ndef _local(t):\n    if not t.startswith(\"/\") or t.startswith(\"//\"):\n"
     "        return \"/\"\n    return t\n\n@app.get(\"/out\")\ndef out():\n    return redirect(_local(request.args.get(\"next\", \"/\")))\n")
_GO_LT = ("package s\n\nimport (\n\t\"net/http\"\n\t\"net/url\"\n\t\"strings\"\n)\n\n"
          "func localTarget(raw string) (string, bool) {\n\tu, err := url.Parse(raw)\n"
          "\tif err != nil || u.Scheme != \"\" || u.Host != \"\" || u.User != nil || u.Opaque != \"\" {\n\t\treturn \"\", false\n\t}\n"
          "\tif !strings.HasPrefix(u.Path, \"/\") || strings.HasPrefix(u.Path, \"//\"){bs} {\n\t\treturn \"\", false\n\t}\n"
          "{ret}}\n\nfunc Logout(w http.ResponseWriter, r *http.Request) {\n\tdest, ok := localTarget(r.FormValue(\"next\"))\n"
          "\tif !ok {\n\t\tdest = \"/\"\n\t}\n\thttp.Redirect(w, r, dest, http.StatusSeeOther)\n}\n")
_GO_REFEITO = "\tclean := url.URL{Path: u.Path, RawQuery: u.RawQuery}\n\treturn clean.String(), true\n"
_add(CREDITADOS, "ssrf_xxe_redirect", "go",
     _GO_LT.replace("{bs}", " || strings.Contains(u.Path, \"\\\\\")").replace("{ret}", _GO_REFEITO),     # F-139 shape
     _GO_LT.replace("{bs}", "").replace("{ret}", _GO_REFEITO),                                         # re-serialized path
     _GO_LT.replace("{bs}", " || strings.ContainsAny(raw, \"\\\\\")").replace("u.Path", "raw").replace("{ret}", "\treturn raw, true\n"))
_add(MANTIDOS, "ssrf_xxe_redirect", "go",
     _GO_LT.replace("{bs}", "").replace("{ret}", "\treturn raw, true\n"),                              # F-140 shape
     _GO_LT.replace("{bs}", " || strings.Contains(u.Path, \"\\\\\")").replace(
         "\tif !strings.HasPrefix(u.Path, \"/\") || ", "\tif ").replace("{ret}", _GO_REFEITO),          # no leading "/" check
     _GO_LT.replace("{bs}", "").replace("{ret}", "\tclean := url.URL{Path: u.Path, Host: u.Host}\n\treturn clean.String(), true\n"))


def test_p9_redirect_validado_publico_para_novos_sinks():
    """`_redirect_validado` judges any target expression: F-139 (gin) is credited, F-140 is not."""
    def prova(codigo: str, alvo: str, linha: str) -> bool:
        caminho = "src/caso.go"
        linhas = codigo.splitlines()
        indice = lenses._Indice({caminho: ("go", linhas)})
        ctx = lenses._Contexto("go", linhas, [lenses._logica(linhas, i) for i in range(len(linhas))], codigo,
                               lenses.lente("ssrf_xxe_redirect"), indice, indice.codigo(caminho), caminho)
        i = next(n for n, l in enumerate(linhas) if linha in l)
        return lenses._redirect_validado(ctx, alvo, i)
    gin = ("\nfunc Register(r *gin.Engine) {\n\tr.POST(\"/logout\", func(c *gin.Context) {\n"
           "\t\tdest, ok := localTarget(c.PostForm(\"next\"))\n\t\tif !ok {\n\t\t\tdest = \"/\"\n\t\t}\n"
           "\t\tc.Redirect(http.StatusSeeOther, dest)\n\t})\n}\n")
    f139 = _GO_LT.replace("{bs}", " || strings.Contains(u.Path, \"\\\\\")").replace("{ret}", _GO_REFEITO) + gin
    f140 = _GO_LT.replace("{bs}", "").replace("{ret}", "\treturn raw, true\n") + gin
    assert prova(f139, "dest", "c.Redirect(")
    assert not prova(f140, "dest", "c.Redirect(")
    assert prova(f139, "localTarget(c.PostForm(\"x\"))", "c.Redirect(")
    assert not prova(f139, "c.PostForm(\"next\")", "c.Redirect(")


# ---------------------------------------------------------------- D2: restricted Unpickler subclass
_UNP = ("import io, pickle\n\n{lista}\n\nclass _Safe(pickle.Unpickler):\n    def find_class(self, module, name):\n{corpo}\n\n"
        "def load(data):\n    return _Safe(io.BytesIO(data)).load()\n")
_PARES = '_ALLOWED = {\n    ("builtins", "set"),\n    ("datetime", "date"),\n    ("decimal", "Decimal"),\n}'
_POS = ("        if (module, name) in _ALLOWED:\n            return super().find_class(module, name)\n"
        "        raise pickle.UnpicklingError(f\"{module}.{name}\")")
_add(CREDITADOS, "desserializacao", "python",
     _UNP.format(lista=_PARES, corpo=_POS),
     _UNP.format(lista='_ALLOWED = frozenset({"builtins.list", "decimal.Decimal"})',
                 corpo="        if f\"{module}.{name}\" in _ALLOWED:\n            return super().find_class(module, name)\n"
                       "        raise pickle.UnpicklingError(module)"),
     _UNP.format(lista='from collections import OrderedDict\n_MAP = {("collections", "OrderedDict"): OrderedDict}',
                 corpo="        try:\n            return _MAP[(module, name)]\n        except KeyError:\n"
                       "            raise pickle.UnpicklingError(module)"),
     _UNP.format(lista=_PARES, corpo="        if (module, name) not in _ALLOWED:\n            raise pickle.UnpicklingError(module)\n"
                                     "        return super().find_class(module, name)"))
_add(MANTIDOS, "desserializacao", "python",
     _UNP.format(lista='_ALLOWED = {"builtins", "datetime"}',                                   # module only (F-086)
                 corpo="        if module in _ALLOWED:\n            return super().find_class(module, name)\n"
                       "        raise pickle.UnpicklingError(module)"),
     _UNP.format(lista=_PARES, corpo="        if (module, name) in _ALLOWED or module.startswith(\"app.\"):\n"
                                     "            return super().find_class(module, name)\n        raise pickle.UnpicklingError(module)"),
     _UNP.format(lista=_PARES.replace('("decimal", "Decimal")', '("builtins", "getattr")'), corpo=_POS),  # gadget entry
     _UNP.format(lista=_PARES.replace('("decimal", "Decimal")', '("os", "system")'), corpo=_POS),
     _UNP.format(lista=_PARES + "\n_ALLOWED.add(EXTRA)", corpo=_POS),                            # mutated
     _UNP.format(lista=_PARES, corpo="        return super().find_class(module, name)"),           # no restriction
     _UNP.format(lista=_PARES, corpo="        pass").replace("    def find_class(self, module, name):\n        pass\n", "    pass\n"))

# ---------------------------------------------------------------- D3: torch.load(weights_only=True)
_add(CREDITADOS, "desserializacao", "python",
     "import io, torch\n\ndef load(data):\n    return torch.load(io.BytesIO(data), map_location=\"cpu\", weights_only=True)\n",
     "import torch\n\ndef load(path):\n    sd = torch.load(\n        path,\n        weights_only = True,\n    )\n    return sd\n")
_add(MANTIDOS, "desserializacao", "python",
     "import torch\n\ndef load(f):\n    return torch.load(f)\n",
     "import torch\n\ndef load(f, strict):\n    return torch.load(f, weights_only=strict)\n",
     "import torch\n\ndef load(f):\n    with torch.serialization.safe_globals([Foo]):\n        return torch.load(f, weights_only=True)\n",
     "import torch\n\ndef load(f):\n    try:\n        return torch.load(f, weights_only=True)\n    except Exception:\n"
     "        return torch.load(f, weights_only=False)\n",
     "import torch\n\ndef load(f):\n    return torch.load(f, weights_only=True) or pickle.loads(f.read())\n")

# ---------------------------------------------------------------- D4: ObjectInputFilter ending in !*
_OIS = ("public class S {\n{campo}    Object read(InputStream body) throws Exception {\n"
        "        try (ObjectInputStream in = new ObjectInputStream(body)) {\n            in.setObjectInputFilter({f});\n"
        "            return in.readObject();\n        }\n    }\n}\n")
_add(CREDITADOS, "desserializacao", "java",
     _OIS.replace("{campo}", "    private static final ObjectInputFilter F = ObjectInputFilter.Config.createFilter(\n"
                  "            \"maxdepth=6;app.cart.CartLine;\"\n            + \"java.util.ArrayList;java.lang.String;!*\");\n")
     .replace("{f}", "F"),
     _OIS.replace("{campo}", "").replace("{f}", "ObjectInputFilter.Config.createFilter(\"maxdepth=5;java.util.ArrayList;"
                                                "java.lang.Integer;!*\")"),
     "public class S {\n    Object read(byte[] b) throws Exception {\n        var in = new ObjectInputStream(new ByteArrayInputStream(b));\n"
     "        in.setObjectInputFilter(ObjectInputFilter.Config.createFilter(\"com.acme.dto.Order;java.lang.String;!*\"));\n"
     "        return in.readObject();\n    }\n}\n")
_add(MANTIDOS, "desserializacao", "java",
     _OIS.replace("{campo}", "").replace("{f}", "ObjectInputFilter.Config.createFilter(\"app.cart.CartLine;java.lang.String\")"),
     _OIS.replace("{campo}", "").replace("{f}", "ObjectInputFilter.Config.createFilter(\"*;!org.apache.commons.**\")"),
     _OIS.replace("{campo}", "").replace("{f}", "ObjectInputFilter.Config.createFilter(System.getProperty(\"filter\"))"),
     _OIS.replace("{campo}", "").replace("{f}", "ObjectInputFilter.Config.createFilter(\"org.apache.commons.collections.**;!*\")"),
     _OIS.replace("{campo}", "").replace("{f}", "ObjectInputFilter.Config.createFilter(\"java.**;!*\")"),
     "public class S {\n    Object read(InputStream x, InputStream y) throws Exception {\n        ObjectInputStream a = new ObjectInputStream(x);\n"
     "        ObjectInputStream b = new ObjectInputStream(y);\n"
     "        a.setObjectInputFilter(ObjectInputFilter.Config.createFilter(\"app.cart.CartLine;!*\"));\n        return b.readObject();\n    }\n}\n",
     "public class S {\n    Object read(InputStream x) throws Exception {\n        ObjectInputStream in = new ObjectInputStream(x);\n"
     "        Object o = in.readObject();\n        in.setObjectInputFilter(ObjectInputFilter.Config.createFilter(\"app.cart.CartLine;!*\"));\n"
     "        return o;\n    }\n}\n")

# ---------------------------------------------------------------- D5: narrow Jackson PTV
_PTV = ("@Configuration\nclass M {\n    ObjectMapper m() {\n        PolymorphicTypeValidator ptv = BasicPolymorphicTypeValidator.builder()\n"
        "{regras}                .build();\n        ObjectMapper mapper = new ObjectMapper();\n"
        "        mapper.activateDefaultTyping(ptv, ObjectMapper.DefaultTyping.NON_FINAL);\n        return mapper;\n    }\n}\n")
_add(CREDITADOS, "desserializacao", "java",
     _PTV.replace("{regras}", "                .allowIfSubType(\"app.dashboard.widgets.\")\n                .allowIfSubType(LinkedHashMap.class)\n"),
     "class M {\n    ObjectMapper m(ObjectMapper mapper) {\n        mapper.activateDefaultTyping(BasicPolymorphicTypeValidator.builder()"
     ".allowIfSubType(\"com.acme.events.\").allowIfSubType(HashMap.class).build(), DefaultTyping.NON_FINAL);\n"
     "        return mapper;\n    }\n}\n",
     _PTV.replace("{regras}", "                .allowIfBaseType(Shape.class)\n") + "\ninterface Shape {}\n")
_add(MANTIDOS, "desserializacao", "java",
     _PTV.replace("{regras}", "                .allowIfSubType(\"app.dashboard.widgets.\")\n                .allowIfBaseType(Object.class)\n"),
     _PTV.replace("{regras}", "                .allowIfSubType(\"java.\")\n"),
     _PTV.replace("{regras}", "                .allowIfSubType(\"\")\n"),
     _PTV.replace("{regras}", "                .allowIfBaseType(Serializable.class)\n"),
     _PTV.replace("{regras}", "                .allowIfSubType(Map.class)\n"),
     _PTV.replace("{regras}", "                .allowIfSubType(t -> true)\n"),
     _PTV.replace("{regras}", "                .allowIfSubType(\"org.springframework.\")\n"),
     "class M {\n    private final PolymorphicTypeValidator ptv;\n    M(PolymorphicTypeValidator ptv) { this.ptv = ptv; }\n"
     "    ObjectMapper m(ObjectMapper mapper) {\n        mapper.activateDefaultTyping(ptv, DefaultTyping.NON_FINAL);\n"
     "        return mapper;\n    }\n}\n")

# ---------------------------------------------------------------- D6: spring-kafka trusted packages "*"
_add(MANTIDOS, "desserializacao", "java",
     "class C {\n    void f(JsonDeserializer<Order> deser) {\n        deser.addTrustedPackages(\"*\");\n    }\n}\n",
     "class C {\n    Map<String, Object> cfg() {\n        Map<String, Object> cfg = new HashMap<>();\n"
     "        cfg.put(JsonDeserializer.TRUSTED_PACKAGES, System.getenv().getOrDefault(\"TP\", \"*\"));\n        return cfg;\n    }\n}\n",
     "class C {\n    Map<String, Object> cfg(Environment env) {\n        Map<String, Object> cfg = new HashMap<>();\n"
     "        cfg.put(JsonDeserializer.TRUSTED_PACKAGES,\n                env.getProperty(\"tp\", \"*\"));\n        return cfg;\n    }\n}\n",
     "class C {\n    void f(Properties props) {\n        props.put(\"spring.json.trusted.packages\", \"*\");\n    }\n}\n")
_add(CREDITADOS, "desserializacao", "java",
     "class C {\n    JsonDeserializer<Order> d() {\n        return new JsonDeserializer<>(Order.class).trustedPackages(\"com.acme.orders\");\n    }\n}\n",
     "class C {\n    void f(Properties props) {\n        props.put(\"spring.json.trusted.packages\", \"com.acme.events,com.acme.common\");\n    }\n}\n")

# ---------------------------------------------------------------- D9: js-yaml safe schema through a constant
_add(CREDITADOS, "desserializacao", "typescript",
     'import * as yaml from "js-yaml";\nconst RULES = yaml.CORE_SCHEMA;\nexport function p(d: string) {\n  return yaml.load(d, { schema: RULES });\n}\n',
     'import * as yaml from "js-yaml";\nconst opts = { schema: yaml.JSON_SCHEMA };\nexport function p(s: string) {\n  return yaml.load(s, opts);\n}\n',
     'import jsyaml from "js-yaml";\nconst SAFE = jsyaml.FAILSAFE_SCHEMA;\nexport function p(src: string, out: unknown[]) {\n'
     '  jsyaml.loadAll(src, (d) => out.push(d), { schema: SAFE });\n}\n')
_add(MANTIDOS, "desserializacao", "typescript",
     'import * as yaml from "js-yaml";\nconst S = yaml.CORE_SCHEMA.extend([fnType]);\nexport function p(d: string) {\n  return yaml.load(d, { schema: S });\n}\n',
     'import * as yaml from "js-yaml";\nlet S = yaml.CORE_SCHEMA;\nif (legacy) S = yaml.DEFAULT_SCHEMA;\n'
     'export function p(d: string) {\n  return yaml.load(d, { schema: S });\n}\n',
     'import * as yaml from "js-yaml";\nexport function p(d: string, opts: any) {\n  return yaml.load(d, { schema: opts.schema });\n}\n',
     'import * as yaml from "js-yaml";\nimport { all as jsTypes } from "js-yaml-js-types";\nexport const S = jsTypes;\n',
     'import * as yaml from "js-yaml";\nexport function p(d: string) {\n  return yaml.load(d);\n}\n')

# ---------------------------------------------------------------- D10: bincode limit bound to the call
_add(CREDITADOS, "desserializacao", "rust",
     "use bincode::Options;\n\npub fn read<R: Read>(mut r: R) -> Option<Beat> {\n"
     "    bincode::DefaultOptions::new().with_limit(1024).deserialize_from(&mut r).ok()\n}\n",
     "pub fn read(buf: &[u8]) -> Option<Beat> {\n    let cfg = bincode::config::standard().with_limit::<65536>();\n"
     "    bincode::serde::decode_from_slice(buf, cfg).ok().map(|x| x.0)\n}\n",
     "use bincode::Options;\n\npub fn read<R: Read>(mut r: R) -> Option<Beat> {\n"
     "    let o = bincode::DefaultOptions::new().with_limit(4096);\n    o.deserialize_from(&mut r).ok()\n}\n")
_add(MANTIDOS, "desserializacao", "rust",
     "use bincode::Options;\n\npub fn read<R: Read>(mut r: R) -> Option<Beat> {\n"
     "    let o = bincode::DefaultOptions::new();\n    o.deserialize_from(&mut r).ok()\n}\n",
     "use bincode::Options;\n\npub fn read<R: Read>(mut r: R, buf: &[u8]) -> Option<Beat> {\n"
     "    let o = bincode::DefaultOptions::new().with_limit(4096);\n    let _ = o.deserialize_from::<_, Beat>(&mut r);\n"
     "    bincode::deserialize(buf).ok()\n}\n",
     "pub fn read(buf: &[u8]) -> Option<Beat> {\n    bincode::serde::decode_from_slice(buf, bincode::config::standard()).ok().map(|x| x.0)\n}\n")

# ---------------------------------------------------------------- vm.runIn*Context used as a data parser (desser routing)
_add(MANTIDOS, "desserializacao", "typescript",
     'import vm from "node:vm";\nexport function parse(source: string) {\n'
     '  return vm.runInNewContext(`(${source})`, Object.create(null), { timeout: 50 });\n}\n',
     'export function parse(text: string) {\n  return eval("(" + text + ")");\n}\n',
     'import vm from "node:vm";\nexport function parse(src: string) {\n  return new vm.Script("(" + src + ")").runInNewContext({});\n}\n')
_add(CREDITADOS, "desserializacao", "typescript",
     'import JSON5 from "json5";\nexport function parse(source: string) {\n  return JSON5.parse(source);\n}\n')


# ---------------------------------------------------------------- C2 (E1+E2): JAXP hardening, any depth, sufficient sets
_XXE = ("class X {{\n    void f(HttpServletRequest req) throws Exception {{\n        try (InputStream in = req.getInputStream()) {{\n"
        "            {t} f = {t}.newInstance();\n{aj}            {uso}\n        }}\n    }}\n}}\n")
_D = '            f.setFeature("http://apache.org/xml/features/disallow-doctype-decl", true);\n'
_add(CREDITADOS, "ssrf_xxe_redirect", "java",
     _XXE.format(t="SAXParserFactory", aj=_D, uso="f.newSAXParser().parse(in, new DefaultHandler());"),
     _XXE.format(t="DocumentBuilderFactory", aj='            f.setAttribute(XMLConstants.ACCESS_EXTERNAL_DTD, "");\n',
                 uso="f.newDocumentBuilder().parse(in);"),
     _XXE.format(t="XMLInputFactory", aj="            f.setProperty(XMLInputFactory.SUPPORT_DTD, false);\n",
                 uso="f.createXMLStreamReader(in);"),
     _XXE.format(t="SAXParserFactory", uso="f.newSAXParser().parse(in, new DefaultHandler());", aj="".join(
         '            f.setFeature("http://xml.org/sax/features/%s", false);\n' % x
         for x in ("external-general-entities", "external-parameter-entities"))
         + '            f.setFeature("http://apache.org/xml/features/nonvalidating/load-external-dtd", false);\n'))
_add(MANTIDOS, "ssrf_xxe_redirect", "java",
     _XXE.format(t="SAXParserFactory", aj='            f.setFeature("http://xml.org/sax/features/external-general-entities", false);\n',
                 uso="f.newSAXParser().parse(in, new DefaultHandler());"),
     _XXE.format(t="DocumentBuilderFactory", aj='            f.setAttribute(XMLConstants.ACCESS_EXTERNAL_SCHEMA, "");\n',
                 uso="f.newDocumentBuilder().parse(in);"),
     _XXE.format(t="TransformerFactory", aj='            f.setAttribute(XMLConstants.ACCESS_EXTERNAL_DTD, "");\n',
                 uso="f.newTransformer(new StreamSource(in));"),
     _XXE.format(t="SAXParserFactory", aj="            SAXParser p = f.newSAXParser();\n" + _D, uso="p.parse(in, new DefaultHandler());"),
     _XXE.format(t="DocumentBuilderFactory", aj="            if (strict) {\n    " + _D + "            }\n",
                 uso="f.newDocumentBuilder().parse(in);"),
     _XXE.format(t="SAXParserFactory", aj=_D + '            f.setFeature("http://apache.org/xml/features/disallow-doctype-decl", false);\n',
                 uso="f.newSAXParser().parse(in, new DefaultHandler());"),
     _XXE.format(t="DocumentBuilderFactory", aj=_D, uso="DocumentBuilderFactory.newInstance().newDocumentBuilder().parse(in);"))

# ---------------------------------------------------------------- X4: Rust same-file literal URL constant
_add(CREDITADOS, "ssrf_xxe_redirect", "rust",
     'const HOOK_URL: &str = "https://hooks.example.test/v1/notify";\n\npub async fn send(c: &reqwest::Client, b: String) {\n'
     '    let _ = c.post(HOOK_URL).body(b).send().await;\n}\n',
     'pub static API_URL: &\'static str = "https://api.example.test";\n\npub fn get(c: &Client) {\n    c.get(API_URL).send();\n}\n')
_add(MANTIDOS, "ssrf_xxe_redirect", "rust",
     'const HOOK_URL: &str = "https://hooks.example.test/v1/notify";\n\npub async fn send(c: &reqwest::Client, q: Query<P>) {\n'
     '    let HOOK_URL = q.target.clone();\n    let _ = c.post(HOOK_URL).send().await;\n}\n',
     'pub async fn send(c: &reqwest::Client, q: Query<P>) {\n    let _ = c.post(&q.webhook_url).send().await;\n}\n')



# ---------------------------------------------------------------- C3: lxml parser from a same-file factory / constant
_LX = "from lxml import etree\nfrom flask import request\n\n{pre}\n\ndef view():\n    return etree.{f}(request.data, {p})\n"
_add(CREDITADOS, "ssrf_xxe_redirect", "python",
     _LX.format(pre="def _p():\n    return etree.XMLParser(resolve_entities=False, no_network=True)", f="fromstring", p="parser=_p()"),
     _LX.format(pre="SAFE_PARSER = etree.XMLParser(resolve_entities=False, huge_tree=False)", f="XML", p="SAFE_PARSER"),
     _LX.format(pre="", f="fromstring", p="parser=etree.XMLParser(resolve_entities=False)"))
_add(MANTIDOS, "ssrf_xxe_redirect", "python",
     _LX.format(pre="def _p(expand=False):\n    return etree.XMLParser(resolve_entities=expand)", f="fromstring",
                p='parser=_p(request.args.get("x") == "1")'),
     _LX.format(pre="", f="fromstring", p="parser=etree.XMLParser(load_dtd=True, resolve_entities=False, no_network=False)"),
     _LX.format(pre="def _p():\n    return etree.XMLParser(resolve_entities=True)", f="fromstring", p="parser=_p()"),
     _LX.format(pre="SAFE_PARSER = etree.XMLParser(resolve_entities=False)\nSAFE_PARSER.resolvers.add(FileResolver())",
                f="XML", p="SAFE_PARSER"),
     _LX.format(pre="SAFE_PARSER = etree.XMLParser(resolve_entities=False)\nSAFE_PARSER = etree.XMLParser()", f="XML",
                p="SAFE_PARSER"),
     _LX.format(pre="def _p():\n    return etree.XMLParser()", f="fromstring", p="parser=_p()"))

# ---------------------------------------------------------------- C6: Go lestrrat-go/libxml2 parser option flags
_LG = ('package feeds\n\nimport (\n\t"io"\n\t"net/http"\n\n\t"github.com/lestrrat-go/libxml2/parser"\n)\n\n'
       'func Import(w http.ResponseWriter, r *http.Request) {{\n\tbody, _ := io.ReadAll(r.Body)\n{pre}\tdoc, _ := {p}.Parse(body)\n\t_ = doc\n}}\n')
_add(CREDITADOS, "ssrf_xxe_redirect", "go",
     _LG.format(pre="", p="parser.New(parser.XMLParseNoNet)"),
     _LG.format(pre="", p="parser.New(parser.XMLParseNoBlanks | parser.XMLParseNoNet)"))
_add(MANTIDOS, "ssrf_xxe_redirect", "go",
     _LG.format(pre="", p="parser.New(parser.XMLParseNoNet, parser.XMLParseNoEnt)"),
     _LG.format(pre="\topts := []parser.Option{parser.XMLParseNoNet}\n\tif r.URL.Query().Get(\"dtd\") != \"\" {\n"
                    "\t\topts = append(opts, parser.XMLParseDTDLoad)\n\t}\n", p="parser.New(opts...)"),
     _LG.format(pre="", p="parser.New(parser.XMLParseDTDLoad)"),
     _LG.format(pre="", p="parser.New(cfg.Options...)"))


# ---------------------------------------------------------------- scale: cycle-8 scans stay inside the budget
def test_ciclo8_escala_nao_esgota_orcamento():
    blocos = [c for codigos in CREDITADOS.values() for c in codigos] + [c for codigos in MANTIDOS.values() for c in codigos]
    textos = {}
    for n in range(4):
        for (lente, ling), codigos in list(CREDITADOS.items()) + list(MANTIDOS.items()):
            for m, c in enumerate(codigos):
                textos[f"src/r{n}/{lente}_{m}_{len(textos)}.{SUFIXOS[ling]}"] = c * 6
    t0 = time.perf_counter()
    escolha = lenses.selecionar(textos)
    dt = time.perf_counter() - t0
    assert blocos and not escolha.esgotado
    assert dt < 60, dt


# ---------------------------------------------------------------- parametrized runners (keep last)

@pytest.mark.parametrize("lente,linguagem,codigo", _casos(CREDITADOS))
def test_credito_ciclo8_suprime(lente, linguagem, codigo):
    assert lente not in _ids(linguagem, codigo)


@pytest.mark.parametrize("lente,linguagem,codigo", _casos(MANTIDOS))
def test_quase_ciclo8_mantem(lente, linguagem, codigo):
    assert lente in _ids(linguagem, codigo)


@pytest.mark.parametrize("lente,linguagem,codigo", _casos(JSON_FORA))
def test_json_simples_fora_de_desser(lente, linguagem, codigo):
    """Former D1b kept-probes (F-099/100, F-117/118 shapes, decode on the verification-failure path): plain JSON
    decoding is no desserializacao sink after the integration decision above."""
    assert lente not in _ids(linguagem, codigo)
