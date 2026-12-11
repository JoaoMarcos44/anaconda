"""Cycle 8, diag-f-G3 classes C1, C8, C4, C5, C9 and C7 (ssrf_xxe_redirect).

Every class has credited probes beyond the F training files (the lens is dropped) and kept-probes for its vetoes
(the lens stays). Synthetic code only; hosts are example.test / corp.test.
"""
import time

import pytest

from anaconda_harness import lenses

LENTE = "ssrf_xxe_redirect"
SUFIXOS = {"python": "py", "java": "java", "typescript": "ts", "rust": "rs", "go": "go"}
CREDITADOS: list = []
MANTIDOS: list = []


def _ids(linguagem: str, codigo: str, extra: dict[str, str] | None = None) -> list[str]:
    textos = {f"src/caso.{SUFIXOS[linguagem]}": codigo, **(extra or {})}
    return [l.id for l in lenses.selecionar(textos).lentes]


def _add(tabela: list, classe: str, linguagem: str, *codigos, extra: dict[str, str] | None = None) -> None:
    for codigo in codigos:
        tabela.append(pytest.param(linguagem, codigo, extra, id=f"{classe}-{linguagem}-{len(tabela)}"))


# ---------------------------------------------------------------- C1: exact-host allowlist on the parsed URL
_C1_PY = ('import requests\nfrom urllib.parse import urlparse\n\n{const}\n\n\ndef fetch(request):\n'
          '    u = request.args["u"]\n    p = urlparse(u)\n{guard}\n    return requests.get({arg}{kw})\n')
_C1_OK = '    if p.scheme != "https" or (p.hostname or "") not in ALLOWED:\n        abort(400)'
_add(CREDITADOS, "C1", "python",
     _C1_PY.format(const='ALLOWED = {"img.corp.test"}', guard=_C1_OK, arg="p.geturl()", kw=", allow_redirects=False"),
     _C1_PY.format(const='ALLOWED = frozenset(["a.corp.test", "b.corp.test"])', guard=_C1_OK, arg="p.geturl()", kw=""),
     _C1_PY.format(const='ALLOWED = ("a.corp.test", "b.corp.test")',
                   guard='    host = p.hostname\n    if host not in ALLOWED or p.scheme not in ("http", "https"):\n'
                         '        raise ValueError("host")\n    target = "https://" + host + p.path',
                   arg="target", kw=""))
_add(MANTIDOS, "C1", "python",
     _C1_PY.format(const='ALLOWED = ("corp.test",)',                                       # suffix test
                   guard='    if p.scheme != "https" or not p.hostname.endswith(".corp.test"):\n        abort(400)',
                   arg="p.geturl()", kw=""),
     _C1_PY.format(const='ALLOWED = ("a.corp.test",)',                                     # any(endswith)
                   guard='    if p.scheme != "https" or not any(p.hostname.endswith(h) for h in ALLOWED):\n        abort(400)',
                   arg="p.geturl()", kw=""),
     _C1_PY.format(const='ALLOWED = "a.corp.test b.corp.test"', guard=_C1_OK, arg="p.geturl()", kw=""),   # str: substring
     _C1_PY.format(const='ALLOWED = ("a.corp.test")', guard=_C1_OK, arg="p.geturl()", kw=""),             # str, no comma
     _C1_PY.format(const='ALLOWED = {"img.corp.test"}', guard=_C1_OK, arg="u", kw=""),                     # raw string sent
     _C1_PY.format(const='ALLOWED = {"img.corp.test"}',                                    # check without abort
                   guard='    if p.scheme != "https" or (p.hostname or "") not in ALLOWED:\n        log.warning("x")',
                   arg="p.geturl()", kw=""),
     _C1_PY.format(const='ALLOWED = {"img.corp.test"}',                                    # no scheme check
                   guard='    if (p.hostname or "") not in ALLOWED:\n        abort(400)', arg="p.geturl()", kw=""),
     _C1_PY.format(const='ALLOWED = {"img.corp.test"}', guard=_C1_OK, arg="p.geturl()",   # follows redirects
                   kw=", allow_redirects=True"),
     _C1_PY.format(const='ALLOWED = {"img.corp.test"}\n\n\ndef allow(h):\n    ALLOWED.add(h)',   # mutable collection
                   guard=_C1_OK, arg="p.geturl()", kw=""),
     _C1_PY.format(const='OTHER = 1',                                                      # collection from request data
                   guard='    ALLOWED = set(request.args.getlist("h"))\n' + _C1_OK, arg="p.geturl()", kw=""),
     _C1_PY.format(const='ALLOWED = {"img.corp.test"}',                                    # P rebound after the check
                   guard=_C1_OK + '\n    p = urlparse(request.args["v"])', arg="p.geturl()", kw=""),
     _C1_PY.format(const='ALLOWED = ("a.corp.test", "b.corp.test")',                       # rebuild keeps raw text
                   guard='    host = p.hostname\n    if host not in ALLOWED or p.scheme != "https":\n'
                         '        raise ValueError("host")\n    target = "https://" + host + u',
                   arg="target", kw=""))

_C1_TS = ('{const}\n\nexport async function h(req: any, res: any) {{\n  const t = new URL(String(req.query.q));\n'
          '{guard}\n  return fetch({arg}, {{ redirect: "error" }});\n}}\n')
_C1_TS_OK = '  if (t.protocol !== "https:" || !HOSTS.has(t.hostname.toLowerCase())) return res.sendStatus(400);'
_add(CREDITADOS, "C1", "typescript",
     _C1_TS.format(const='const HOSTS = new Set(["api.partner.test"]);', guard=_C1_TS_OK, arg="t"),
     _C1_TS.format(const='const HOSTS = ["a.partner.test", "b.partner.test"] as const;',
                   guard='  const host = t.hostname;\n  if (!HOSTS.includes(host) || t.protocol !== "https:") {\n'
                         '    throw new Error("host");\n  }', arg="t.href"))
_add(MANTIDOS, "C1", "typescript",
     _C1_TS.format(const='let HOSTS = new Set(["api.partner.test"]);', guard=_C1_TS_OK, arg="t"),    # mutable binding
     _C1_TS.format(const='const HOSTS = new Set(["api.partner.test"]);',                               # includes on host
                   guard='  if (t.protocol !== "https:" || !t.hostname.includes("partner.test")) return res.sendStatus(400);',
                   arg="t"),
     _C1_TS.format(const='const HOSTS = new Set(["api.partner.test"]);', guard=_C1_TS_OK, arg="req.query.q"))

_C1_RS = ('use url::Url;\n\nstatic OK: [&str; 2] = ["a.corp.test", "b.corp.test"];\n\n'
          'pub async fn go(raw: String, client: reqwest::Client) -> Result<String, Error> {{\n'
          '    let url = Url::parse(&raw)?;\n{guard}\n    let r = client.get(url).send().await?;\n    Ok(r.text().await?)\n}}\n')
_add(CREDITADOS, "C1", "rust",
     _C1_RS.format(guard='    if url.scheme() != "https" || !OK.contains(&url.host_str().unwrap_or("")) {\n'
                         '        return Err(bad());\n    }'))
_add(MANTIDOS, "C1", "rust",
     _C1_RS.format(guard='    if url.scheme() != "https" || !url.host_str().unwrap_or("").ends_with(".corp.test") {\n'
                         '        return Err(bad());\n    }'),
     _C1_RS.format(guard='    if !OK.contains(&url.host_str().unwrap_or("")) {\n        log::warn!("x");\n    }'),
     _C1_RS.replace("static OK", "static mut OK").format(
         guard='    if url.scheme() != "https" || !OK.contains(&url.host_str().unwrap_or("")) {\n        return Err(bad());\n    }'))

_C1_GO = ('package p\n\nimport (\n\t"net/http"\n\t"net/url"\n)\n\n{const}\n\nvar apiClient = &http.Client{{}}\n\n'
          'func H(w http.ResponseWriter, r *http.Request) {{\n\tu, err := url.Parse(r.FormValue("u"))\n{guard}\n'
          '\tresp, err := apiClient.Get({arg})\n\t_ = resp\n}}\n')
_add(CREDITADOS, "C1", "go",
     _C1_GO.format(const='var allowed = map[string]bool{"a.corp.test": true}',
                   guard='\tif err != nil || u.Scheme != "https" || !allowed[u.Hostname()] {\n\t\thttp.Error(w, "x", 400)\n'
                         '\t\treturn\n\t}', arg="u.String()"),
     _C1_GO.format(const='const apiHost = "x"',
                   guard='\tif err != nil || u.Scheme != "https" || u.Hostname() != "api.corp.test" {\n\t\treturn\n\t}',
                   arg="u.String()"))
_add(MANTIDOS, "C1", "go",
     _C1_GO.format(const='var allowed = map[string]bool{"a.corp.test": true}',                         # no return
                   guard='\tif err != nil || u.Scheme != "https" || !allowed[u.Hostname()] {\n\t\thttp.Error(w, "x", 400)\n\t}',
                   arg="u.String()"),
     _C1_GO.format(const='var allowed = map[string]bool{"a.corp.test": true}\n\nfunc add(h string) { allowed[h] = true }',
                   guard='\tif err != nil || u.Scheme != "https" || !allowed[u.Hostname()] {\n\t\treturn\n\t}',
                   arg="u.String()"),
     _C1_GO.format(const='var allowed = map[string]bool{"a.corp.test": true}',                         # u.Host keeps port
                   guard='\tif err != nil || u.Scheme != "https" || !allowed[u.Host] {\n\t\treturn\n\t}', arg="u.String()"),
     _C1_GO.format(const='var allowed = map[string]bool{"a.corp.test": true}',                         # raw string
                   guard='\tif err != nil || u.Scheme != "https" || !allowed[u.Hostname()] {\n\t\treturn\n\t}',
                   arg='r.FormValue("u")'))

_C1_JAVA = ('import java.net.URI;\nimport java.net.http.HttpClient;\nimport java.net.http.HttpRequest;\nimport java.util.Set;\n\n'
            'public class Fetch {{\n    private static final Set<String> ALLOWED = Set.of("a.corp.test", "b.corp.test");\n'
            '    private final HttpClient http = HttpClient.newBuilder().followRedirects(HttpClient.Redirect.NEVER).build();\n\n'
            '    public byte[] get(String src) throws Exception {{\n        URI uri = URI.create(src);\n{guard}\n'
            '        HttpRequest req = HttpRequest.newBuilder({arg}).GET().build();\n'
            '        return http.send(req, java.net.http.HttpResponse.BodyHandlers.ofByteArray()).body();\n    }}\n}}\n')
_add(CREDITADOS, "C1", "java",
     _C1_JAVA.format(guard='        if (!"https".equals(uri.getScheme()) || !ALLOWED.contains(uri.getHost())) {\n'
                           '            throw new IllegalArgumentException("host");\n        }', arg="uri"))
_add(MANTIDOS, "C1", "java",
     _C1_JAVA.format(guard='        if (ALLOWED.contains(uri.getHost())) log.info("ok");', arg="URI.create(src)"),   # spec probe
     _C1_JAVA.format(guard='        if (!"https".equals(uri.getScheme()) || !uri.getHost().endsWith(".corp.test")) {\n'
                           '            throw new IllegalArgumentException("host");\n        }', arg="uri"),
     _C1_JAVA.replace("Redirect.NEVER", "Redirect.ALWAYS").format(
         guard='        if (!"https".equals(uri.getScheme()) || !ALLOWED.contains(uri.getHost())) {\n'
               '            throw new IllegalArgumentException("host");\n        }', arg="uri"))


# ---------------------------------------------------------------- C8: join onto a trusted base + origin equality
_C8_TS = ('const API_BASE = "https://api.partner.test/v1/";\n\nexport async function proxy(req: any, res: any) {{\n'
          '  const t = new URL(String(req.params.rel), {base});\n{guard}\n  return fetch(t);\n}}\n')
_add(CREDITADOS, "C8", "typescript",
     _C8_TS.format(base="API_BASE", guard='  if (t.origin !== new URL(API_BASE).origin) throw new Error("bad");'),
     # Base from the request, but the origin is compared with a constant: any other origin aborts (fails closed).
     _C8_TS.format(base="String(req.query.base)", guard='  if (t.origin !== new URL(API_BASE).origin) throw new Error("bad");'))
_add(MANTIDOS, "C8", "typescript",
     _C8_TS.format(base="API_BASE", guard='  if (t.hostname !== new URL(API_BASE).hostname) throw new Error("bad");'),
     _C8_TS.format(base="API_BASE", guard='  if (t.origin !== t.origin) throw new Error("bad");'),
     _C8_TS.format(base="API_BASE", guard='  if (t.origin !== new URL(API_BASE).origin) console.log("odd");'),
     _C8_TS.format(base="API_BASE", guard='  if (!t.pathname.startsWith("/v1/")) throw new Error("bad");'))

_C8_PY = ('import httpx\nfrom urllib.parse import urljoin, urlsplit\n\nBASE = "https://docs.corp.test/api/"\n\n\n'
          'def doc(request):\n    tail = request.args["p"]\n    t = urljoin({base}, tail)\n{guard}\n    return httpx.get(t)\n')
_add(CREDITADOS, "C8", "python",
     _C8_PY.format(base="BASE", guard='    if urlsplit(t)[:2] != urlsplit(BASE)[:2]:\n        abort(400)'),
     # Exact netloc equality with a literal base (cleared by the base engine's netloc check): a scheme change alone
     # can only downgrade https to http on the same host and port, it cannot reach another host. Safe.
     _C8_PY.format(base="BASE", guard='    if urlsplit(t).netloc != urlsplit(BASE).netloc:\n        abort(400)'))
_add(MANTIDOS, "C8", "python",
     _C8_PY.format(base='request.args["b"]', guard='    if urlsplit(t)[:2] != urlsplit(BASE)[:2]:\n        abort(400)'),
     _C8_PY.format(base="BASE", guard='    if "://" in tail:\n        abort(400)'))

_C8_RS = ('use url::Url;\n\nconst BASE: &str = "https://docs.corp.test/v1/";\n\n'
          'pub async fn doc(tail: String, client: reqwest::Client) -> Result<String, Error> {{\n'
          '    let base = Url::parse(BASE).unwrap();\n{bind}\n    let r = client.get(target).send().await?;\n'
          '    Ok(r.text().await?)\n}}\n')
_add(CREDITADOS, "C8", "rust",
     _C8_RS.format(bind='    let target = match base.join(&tail) {\n        Ok(t) if t.origin() == base.origin() => t,\n'
                        '        _ => return Err(bad()),\n    };'),
     _C8_RS.format(bind='    let target = base.join(&tail)?;\n    if target.origin() != base.origin() {\n'
                        '        return Err(bad());\n    }'))
_add(MANTIDOS, "C8", "rust",
     _C8_RS.format(bind='    let target = base.join(&tail)?;\n    if !target.path().starts_with(base.path()) {\n'
                        '        return Err(bad());\n    }'),                                                  # spec probe
     _C8_RS.format(bind='    let target = match base.join(&tail) {\n        Ok(t) if t.path().starts_with(base.path()) => t,\n'
                        '        _ => return Err(bad()),\n    };'),                                           # F-156 shape
     _C8_RS.replace("Url::parse(BASE)", "Url::parse(&tail)").format(
         bind='    let target = base.join(&tail)?;\n    if target.origin() != base.origin() {\n        return Err(bad());\n    }'))


_C8_RD = ('use axum::response::Redirect;\nuse url::Url;\n\nconst APP_ORIGIN: &str = "https://app.example.test";\n\n'
          'fn post_login_target(next: Option<&str>) -> String {{\n    let base = Url::parse(APP_ORIGIN).expect("static origin parses");\n'
          '    match next.and_then(|n| base.join(n).ok()) {{\n        Some(target) if {guard} => target.to_string(),\n'
          '        _ => {fallback},\n    }}\n}}\n\npub async fn finish(q: Query<Next>) -> Redirect {{\n'
          '    let target = post_login_target(q.next.as_deref());\n    Redirect::to(&target)\n}}\n')
_C8_RD_FB = 'base.join("home").expect("static path joins").to_string()'
_C8_RD_ML = ("pub async fn finish(q: Query<Next>) -> Redirect {{", "pub async fn finish(\n    State(st): State<App>,\n"
             "    Query(q): Query<Next>,\n) -> Response {{")
_add(CREDITADOS, "C8", "rust",
     _C8_RD.format(guard="target.origin() == base.origin()", fallback=_C8_RD_FB),                  # D-027 shape (helper)
     _C8_RD.replace(*_C8_RD_ML).format(guard="target.origin() == base.origin()", fallback=_C8_RD_FB),  # multi-line fn signature
     _C8_RS.format(bind='    let target = match Some(tail.as_str()).and_then(|n| base.join(n).ok()) {\n'
                        '        Some(t) if t.origin() == base.origin() => t,\n        _ => return Err(bad()),\n    };'))
_add(MANTIDOS, "C8", "rust",
     _C8_RD.format(guard="target.origin() == base.origin()", fallback='next.unwrap_or("/").to_string()'),  # raw fallback
     _C8_RD.replace(*_C8_RD_ML).format(guard="target.host_str() == base.host_str()", fallback=_C8_RD_FB),
     _C8_RD.format(guard="target.host_str() == base.host_str()", fallback=_C8_RD_FB),                  # host only
     _C8_RD.replace('    let base = Url::parse(APP_ORIGIN).expect("static origin parses");\n', '')
     .replace("fn post_login_target(next: Option<&str>)", "fn post_login_target(base: &Url, next: Option<&str>)")
     .replace("post_login_target(q.next.as_deref())", "post_login_target(&q.base, q.next.as_deref())")
     .format(guard="target.origin() == base.origin()", fallback=_C8_RD_FB),                             # base from caller
     _C8_RD.replace("    match next", '    if next == Some("raw") {{\n        return next.unwrap().to_string();\n    }}\n    match next')
     .format(guard="target.origin() == base.origin()", fallback=_C8_RD_FB))                             # early raw return


# ---------------------------------------------------------------- C4: resolve, check all addresses, pin
_C4_PY = ('import ipaddress\nimport socket\n\n\ndef probe(request):\n    h = request.args["h"]\n    ips = {{ai[4][0] for ai in socket.getaddrinfo(h, 80)}}\n'
          '{guard}\n    return socket.create_connection(({pin}, 80))\n')
_C4_OK = '    if not ips or not all(ipaddress.ip_address(i).is_global for i in ips):\n        raise ValueError("bad")'
_C4_AJ = ('import http.client\nimport ipaddress\nimport socket\n\n\ndef _public(host):\n'
          '    infos = socket.getaddrinfo(host, 443)\n    addrs = [ipaddress.ip_address(x[4][0]) for x in infos]\n'
          '{guard}\n    return [str(a) for a in addrs]\n\n\ndef head(host):\n    conn = http.client.HTTPSConnection(_public(host)[0], 443)\n'
          '    conn.request("HEAD", "/", headers={{"Host": host}})\n    return conn.getresponse().status\n')
_add(CREDITADOS, "C4", "python",
     _C4_PY.format(guard=_C4_OK, pin="sorted(ips)[0]"),
     _C4_AJ.format(guard='    if not all(a.is_global for a in addrs):\n        raise ValueError("bad")'))
_add(MANTIDOS, "C4", "python",
     _C4_PY.format(guard=_C4_OK, pin="h"),                                                     # re-resolves the name
     _C4_PY.format(guard=_C4_OK.replace("all(", "any("), pin="sorted(ips)[0]"),                # any
     _C4_PY.format(guard=_C4_OK.replace('raise ValueError("bad")', 'log.warning("bad")'), pin="sorted(ips)[0]"),
     _C4_PY.format(guard='    first = sorted(ips)[0]\n    if not ipaddress.ip_address(first).is_global:\n        raise ValueError("bad")',
                   pin="h"),                                                                   # checks A[0] only, dials the name
     _C4_AJ.format(guard='    if not any(a.is_global for a in addrs):\n        raise ValueError("bad")'),
     'import ipaddress, socket, requests\n\n\ndef probe(request):\n    url, h = request.args["u"], request.args["h"]\n    ips = [ai[4][0] for ai in socket.getaddrinfo(h, 443)]\n'
     + _C4_OK + '\n    return requests.get(url)\n')                                             # spec probe: hostname client

_C4_RS = ('use std::net::{{IpAddr, SocketAddr, TcpStream, ToSocketAddrs}};\n\nfn public(ip: IpAddr) -> bool {{\n'
          '    match ip {{\n        IpAddr::V4(v) => !(v.is_private() || v.is_loopback() || v.is_link_local() || v.is_unspecified()),\n'
          '        IpAddr::V6(v) => match v.to_ipv4_mapped() {{ Some(m) => public(IpAddr::V4(m)), None => !v.is_loopback() }},\n'
          '    }}\n}}\n\npub fn dial(host: &str, port: u16) -> Option<TcpStream> {{\n'
          '    let addrs: Vec<SocketAddr> = (host, port).to_socket_addrs().ok()?.collect();\n{guard}\n'
          '    TcpStream::connect({pin}).ok()\n}}\n')
_C4_RS_OK = '    if addrs.is_empty() || !addrs.iter().all(|a| public(a.ip())) {\n        return None;\n    }'
_add(CREDITADOS, "C4", "rust", _C4_RS.format(guard=_C4_RS_OK, pin="&addrs[..]"), _C4_RS.format(guard=_C4_RS_OK, pin="&addrs[0]"))
_add(MANTIDOS, "C4", "rust",
     _C4_RS.format(guard=_C4_RS_OK.replace(".all(", ".any("), pin="&addrs[0]"),                 # spec probe: any
     _C4_RS.format(guard=_C4_RS_OK, pin="(host, port)"),                                        # re-resolves
     _C4_RS.replace("v.to_ipv4_mapped()", "Some(v)").replace("Some(m) => public(IpAddr::V4(m))", "Some(_) => true")
     .format(guard=_C4_RS_OK, pin="&addrs[0]"))                                                 # no IPv6 handling


# ---------------------------------------------------------------- C5: connect-time IP validation hook (Go)
_C5_GO = ('package p\n\nimport (\n\t"errors"\n\t"net"\n\t"net/http"\n\t"syscall"\n)\n\n'
          'func deny(network, address string, _ syscall.RawConn) error {{\n\thost, _, err := net.SplitHostPort(address)\n'
          '\tif err != nil {{\n\t\treturn err\n\t}}\n\tip := net.ParseIP(host)\n{check}\n\treturn nil\n}}\n\n{client}\n\n'
          'func H(w http.ResponseWriter, r *http.Request) {{\n{call}\n}}\n')
_C5_CHECK = ('\tif ip == nil || ip.IsLoopback() || ip.IsPrivate() || ip.IsLinkLocalUnicast() || ip.IsUnspecified() {\n'
             '\t\treturn errors.New("blocked")\n\t}')
_C5_DIALER = ('var dialer = &net.Dialer{Control: deny}\n\nvar hookClient = &http.Client{\n'
              '\tTransport: &http.Transport{DialContext: dialer.DialContext},\n}')
_C5_INLINE = ('var hookClient = &http.Client{\n\tTransport: &http.Transport{\n\t\tProxy:       nil,\n'
              '\t\tDialContext: (&net.Dialer{Control: deny}).DialContext,\n\t},\n}')
_C5_DO = ('\treq, err := http.NewRequest("GET", r.URL.Query().Get("u"), nil)\n\tif err != nil {\n\t\treturn\n\t}\n'
          '\treq.Header.Set("Accept", "*/*")\n\tresp, err := hookClient.Do(req)\n\t_ = resp')
_C5_GET = '\tresp, err := hookClient.Get(r.URL.Query().Get("u"))\n\t_, _ = resp, err'
_add(CREDITADOS, "C5", "go",
     _C5_GO.format(check=_C5_CHECK, client=_C5_DIALER, call=_C5_DO),
     _C5_GO.format(check=_C5_CHECK, client=_C5_INLINE, call=_C5_GET))
_add(MANTIDOS, "C5", "go",
     _C5_GO.format(check=_C5_CHECK, client=_C5_INLINE,                                          # spec probe: http.Post
                   call='\tresp, err := http.Post(r.URL.Query().Get("u"), "text/plain", nil)\n\t_, _ = resp, err'),
     _C5_GO.format(check=_C5_CHECK, client=_C5_INLINE.replace("Proxy:       nil", "Proxy:       http.ProxyFromEnvironment"),
                   call=_C5_GET),
     _C5_GO.format(check='\tif ip == nil || ip.IsLoopback() || ip.IsPrivate() || ip.IsLinkLocalUnicast() || ip.IsUnspecified() {\n'
                         '\t\tlog.Printf("odd %v", ip)\n\t}', client=_C5_INLINE, call=_C5_GET),     # hook only logs
     _C5_GO.format(check=_C5_CHECK.replace(" || ip.IsPrivate()", ""), client=_C5_INLINE, call=_C5_GET),
     _C5_GO.format(check='\tif ip.IsGlobalUnicast() {\n\t\treturn nil\n\t}\n' + _C5_CHECK, client=_C5_INLINE, call=_C5_GET),
     _C5_GO.format(check=_C5_CHECK, client=_C5_INLINE,                                          # request also sent elsewhere
                   call=_C5_DO + '\n\thttp.DefaultClient.Do(req)'))


_C5_TS = ('import dns from "node:dns";\nimport https from "node:https";\nimport net from "node:net";\nimport ipaddr from "ipaddr.js";\n\n'
          'const isPublic = (a: string): boolean => ipaddr.process(a).range() === "unicast";\n\n'
          'function safeLookup(hostname: string, options: any, cb: any) {{\n'
          '  dns.lookup(hostname, {{ all: true }}, (err: any, addrs: any[]) => {{\n    if (err) return cb(err);\n'
          '    if ({check}) {{\n      return cb(new Error("blocked"));\n    }}\n'
          '    cb(null, addrs[0].address, addrs[0].family);\n  }});\n}}\n{agent}\n'
          'export function head(req: any, res: any) {{\n  const target = new URL(String(req.query.u));\n'
          '  const host = target.hostname.replace(/^\\[|\\]$/g, "");\n{guard}\n'
          '  https.get(target, {opts}, (r: any) => r.resume());\n}}\n')
_C5_TS_CHK = "addrs.length === 0 || !addrs.every((a) => isPublic(a.address))"
_C5_TS_G = '  if (target.protocol !== "https:" || (net.isIP(host) && !isPublic(host))) {\n    return res.sendStatus(400);\n  }'
_add(CREDITADOS, "C5", "typescript",
     _C5_TS.format(check=_C5_TS_CHK, agent="", guard=_C5_TS_G, opts="{ lookup: safeLookup, timeout: 5000 }"),
     _C5_TS.format(check=_C5_TS_CHK, agent="\nconst agent = new https.Agent({ lookup: safeLookup });\n", guard=_C5_TS_G,
                   opts="{ agent: agent, method: \"HEAD\" }"))
_add(MANTIDOS, "C5", "typescript",
     _C5_TS.format(check=_C5_TS_CHK.replace(".every(", ".some("), agent="", guard=_C5_TS_G, opts="{ lookup: safeLookup }"),
     _C5_TS.format(check=_C5_TS_CHK, agent="", guard='  if (target.protocol !== "https:") {\n    return res.sendStatus(400);\n  }',
                   opts="{ lookup: safeLookup }"),                                                   # IP literals skip lookup
     _C5_TS.format(check="!isPublic(addrs[0].address)", agent="", guard=_C5_TS_G, opts="{ lookup: safeLookup }"),
     _C5_TS.format(check=_C5_TS_CHK, agent="", guard=_C5_TS_G, opts="{ timeout: 5000 }"))           # no lookup


# ---------------------------------------------------------------- C9: custom XML entity resolver (Rust quick-xml)
_C9_RS = ('use quick_xml::de::{{Deserializer, EntityResolver}};\nuse quick_xml::events::BytesText;\n'
          'use std::collections::HashMap;\n\n#[derive(Default)]\npub struct Table {{\n    values: HashMap<String, String>,\n}}\n\n'
          'impl EntityResolver for Table {{\n    type Error = std::convert::Infallible;\n\n'
          '    fn capture(&mut self, doctype: BytesText) -> Result<(), Self::Error> {{\n{capture}\n        Ok(())\n    }}\n\n'
          '    fn resolve(&self, entity: &str) -> Option<&str> {{\n        self.values.get(entity).map(String::as_str)\n    }}\n}}\n'
          '{extra}\npub fn load(text: &str) -> Result<Doc, Error> {{\n{use}\n    Ok(Doc::deserialize(&mut de)?)\n}}\n')
_C9_LIT = '        self.values.insert("brand".to_string(), String::from_utf8_lossy(&doctype).len().to_string());'
_add(CREDITADOS, "C9", "rust",
     _C9_RS.format(capture=_C9_LIT, extra="", use='    let mut de = Deserializer::from_str_with_resolver(text, Table::default());'),
     _C9_RS.format(capture=_C9_LIT, extra="",
                   use='    let table = Table::default();\n    let mut de = Deserializer::from_reader_with_resolver(text.as_bytes(), table);'))
_add(MANTIDOS, "C9", "rust",
     _C9_RS.format(capture='        let body = ureq::get("https://dtd.example.test/x").call().ok();\n        let _ = body;',
                   extra="", use='    let mut de = Deserializer::from_str_with_resolver(text, Table::default());'),
     _C9_RS.format(capture='        let v = std::fs::read_to_string(String::from_utf8_lossy(&doctype).trim()).unwrap_or_default();\n'
                           '        self.values.insert("x".into(), v);', extra="",
                   use='    let mut de = Deserializer::from_str_with_resolver(text, Table::default());'),
     _C9_RS.format(capture='        self.values.insert("x".into(), fetch_text(&doctype));',
                   extra='\nfn fetch_text(d: &[u8]) -> String {\n    std::fs::read_to_string(String::from_utf8_lossy(d).trim()).unwrap()\n}\n',
                   use='    let mut de = Deserializer::from_str_with_resolver(text, Table::default());'),
     _C9_RS.format(capture=_C9_LIT, extra="",                                                   # resolver defined elsewhere
                   use='    let mut de = Deserializer::from_str_with_resolver(text, ext::Remote::default());'))


# ---------------------------------------------------------------- C7: option-object merge order (TS libxmljs)
_C7_HELPER = ('import {{ parseXml, type Document, type ParserOptions }} from "libxmljs2";\n\n{base}\n\n'
              'export function readXml(xml: string, extra: ParserOptions = {{}}): Document {{\n  {body}\n}}\n')
_C7_CALLER = ('import { readXml } from "./xmlutil";\n\nexport function importOrders(body: string) {\n'
              '  const doc = readXml(body, { noblanks: true, noent: true });\n  return doc.root();\n}\n')
_C7_BASE = "const LOCK = Object.freeze({ noent: false, dtdload: false, nonet: true });"


def _c7(base: str, body: str) -> dict[str, str]:
    return {"src/xmlutil.ts": _C7_HELPER.format(base=base, body=body)}


_add(CREDITADOS, "C7", "typescript", _C7_CALLER, extra=_c7(_C7_BASE, "return parseXml(xml, Object.assign({}, extra, LOCK));"))
_add(CREDITADOS, "C7", "typescript", _C7_CALLER, extra=_c7(_C7_BASE, "return parseXml(xml, { ...extra, noent: false });"))
_add(MANTIDOS, "C7", "typescript", _C7_CALLER, extra=_c7(_C7_BASE, "return parseXml(xml, { ...LOCK, ...extra });"))
_add(MANTIDOS, "C7", "typescript", _C7_CALLER, extra=_c7(_C7_BASE, "return parseXml(xml, Object.assign({}, LOCK, extra));"))
_add(MANTIDOS, "C7", "typescript", _C7_CALLER, extra=_c7(_C7_BASE, "return parseXml(xml, { noent: false, ...extra });"))
_add(MANTIDOS, "C7", "typescript", _C7_CALLER,
     extra=_c7("let LOCK = { noent: false };", "return parseXml(xml, { ...extra, ...LOCK });"))
_add(MANTIDOS, "C7", "typescript", _C7_CALLER,
     extra=_c7("const LOCK = { noent: false };\nexport function relax(flag: boolean) {\n  LOCK.noent = flag;\n}",
               "return parseXml(xml, { ...extra, ...LOCK });"))
_add(MANTIDOS, "C7", "typescript", _C7_CALLER,
     extra=_c7(_C7_BASE, "if (extra.noblanks) {\n    return parseXml(xml, extra);\n  }\n  return parseXml(xml, { ...extra, ...LOCK });"))


# ---------------------------------------------------------------- scale: many files and functions
def _gasto(textos: dict[str, str], monkeypatch) -> tuple[int, bool, float]:
    vistos = []
    original = lenses._Indice.__init__

    def init(self, *a, **k):
        original(self, *a, **k)
        vistos.append(self)
    monkeypatch.setattr(lenses._Indice, "__init__", init)
    t0 = time.perf_counter()
    escolha = lenses.selecionar(textos)
    return vistos[-1].gasto, escolha.esgotado, time.perf_counter() - t0


def test_g3_escala_linear_sem_esgotar(monkeypatch):
    codigos = [(p.values[0], p.values[1]) for p in CREDITADOS + MANTIDOS if p.values[2] is None]

    def textos(n: int) -> dict[str, str]:
        return {f"src/r{k}/m{m}.{SUFIXOS[ling]}": codigo * 5
                for k in range(n) for m, (ling, codigo) in enumerate(codigos)}
    g1, e1, t1 = _gasto(textos(1), monkeypatch)
    g2, e2, t2 = _gasto(textos(2), monkeypatch)
    print(f"\nG3 scale: {len(codigos)} files {g1} units {t1:.2f}s; {len(codigos) * 2} files {g2} units {t2:.2f}s")
    assert not e1 and not e2
    assert g2 <= 2.5 * g1, (g1, g2)
    assert t2 < 60, t2


# Kept-probes still cleared by the base engine's TS host/origin neutralizer in lenses.json (not a G3 credit), left as
# documented leaks: hostname-only equality (25: ignores scheme and port) and the tautology `t.origin !== t.origin` (26).
_VAZA_IDS = {"C8-typescript-25", "C8-typescript-26"}


def _marcar_base(params: list) -> list:
    saida = []
    for p in params:
        if p.id in _VAZA_IDS:
            p = pytest.param(*p.values, id=p.id, marks=pytest.mark.xfail(strict=True, reason="base-engine leak outside G3"))
        saida.append(p)
    return saida


# ---------------------------------------------------------------- runners (keep last)
@pytest.mark.parametrize("linguagem,codigo,extra", CREDITADOS)
def test_g3_credito_suprime(linguagem, codigo, extra):
    assert LENTE not in _ids(linguagem, codigo, extra)


@pytest.mark.parametrize("linguagem,codigo,extra", _marcar_base(MANTIDOS))
def test_g3_quase_mantem(linguagem, codigo, extra):
    assert LENTE in _ids(linguagem, codigo, extra)
