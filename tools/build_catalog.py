"""Generate catalog-v1.json offline from the CWE, CAPEC and VRT Markdown source."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path


DEFAULT_OUTPUT = Path(__file__).resolve().parents[1] / "anaconda_harness" / "catalog-v1.json"
ORDER_SOURCES = {"cwe": 0, "capec": 1, "vrt": 2}
DEPRECATED = {"Deprecated", "Obsolete"}

# VRT categories with a fixed bucket take precedence over regular expressions.
BUCKET_BY_CATEGORY_VRT = {
    "active_directory": "dinamico",
    "algorithmic_biases": "nao_aplicavel",
    "automotive_security_misconfiguration": "nao_aplicavel",
    "cloud_security": "config",
    "data_biases": "nao_aplicavel",
    "developer_biases": "nao_aplicavel",
    "insecure_os_firmware": "nao_aplicavel",
    "misinterpretation_biases": "nao_aplicavel",
    "physical_security_issues": "nao_aplicavel",
    "smart_contract_misconfiguration": "estatico",
    "societal_biases": "nao_aplicavel",
}

# Classify the official English name or the VRT path without its category.
# Test buckets in order d, b, c, a. Bucket d covers topics outside software review.
NOT_APPLICABLE = (
    r"\bhardware\b", r"\bchip\b", r"\bSoC\b", r"silicon", r"\bfuses?\b", r"\bJTAG\b", r"debug and test",
    r"\bvoltage\b", r"\bclock\b", r"power (state|management|consumption|supply|-?on)", r"physical",
    r"processor", r"microarchitectur", r"speculative", r"transient (execution|instruction)",
    r"\bregisters?\b", r"\bfabric\b", r"lock bit", r"\bbus\b", r"memory address range", r"\bglitch",
    r"fault (injection|analysis)", r"electromagnetic", r"emanations", r"\bsensor", r"\bboot", r"\bfirmware\b",
    r"\bROM\b", r"\bBIOS\b", r"\bASIC\b", r"\bFPGA\b", r"motherboard", r"trusted execution",
    r"social engineering", r"phishing", r"pretext", r"\bbrib", r"\binfluence (perception|via)",
    r"target influence", r"manipulat\w+ human", r"information elicitation", r"dumpster", r"shoulder surf",
    r"tailgat", r"lock ?pick", r"\bbadge", r"\bRFID\b", r"magnetic strip", r"smudge", r"\bSIM cards?\b",
    r"\bjamming\b", r"\bcellular\b", r"\bradio\b", r"wireless", r"wi-?fi", r"bluetooth", r"\bBlueSmack",
    r"\bKNOB\b", r"\bGPS\b", r"thunderbolt", r"peripheral", r"\bmalicious (logic|hardware|software)",
    r"maliciously altered", r"\binfected\b", r"\bmalware\b", r"\brootkit\b", r"\bvirus\b",
    r"\bDLL\b", r"existing process", r"supply chain", r"manufactur", r"counterfeit", r"decommissioned",
    r"development environment", r"(design|documentation|development) alteration", r"during distribution",
    r"squatting", r"\bbias\b", r"misinformation", r"insider", r"\bterminal emulat",
)
# Bucket b covers configuration, stored secrets and dependency manifests.
CONFIG = (
    r"configuration", r"misconfiguration", r"\bconfig\b", r"hard-?coded", r"(?<!non-)\bdefault\b",
    r"password (in|aging|requirements|policy)", r"(storage|storing|stored|recoverable format).*passwords?",
    r"\bempty password", r"(protected|weak|shared) credentials", r"credentials? (storage|on storage)",
    r"\b(api|private|secret|cryptographic) keys?\b", r"key leak", r"\bsecrets?\b",
    r"cleartext storage", r"plaintext storage", r"storage of sensitive", r"sensitive data under",
    r"third[- ]party component", r"unmaintained", r"outdated", r"known vulnerabilit",
    r"vulnerable (component|librar|dependenc)", r"dependenc(y|ies) on", r"\bdependency\b",
    r"permissions?\b.*\b(file|directory|resource)", r"\bpermissive\b(?! list)", r"security headers?",
    r"missing .*header", r"\bcookie\b.*\b(flag|attribute|secure|httponly|samesite)", r"\bCORS\b",
    r"cross-origin resource", r"\bclickjacking\b", r"directory listing", r"\bTLS\b", r"\bSSL\b",
    r"\bHSTS\b", r"\bDNS\b.*\b(record|zone|takeover)", r"subdomain takeover", r"subresource integrity",
    r"\bbucket\b", r"\bdeployment\b", r"\bmanifest\b",
)
# Bucket c covers runtime observations.
DYNAMIC = (
    r"brute[- ]?forc", r"\bflood", r"\bfuzz", r"sniff", r"spoof", r"man[- ]in[- ]the[- ]middle",
    r"adversary in the middle", r"\breplay\b", r"\btiming\b", r"rate limit", r"\bfootprint",
    r"fingerprint", r"\bscan", r"\bprob(e|ing)\b", r"enumerat", r"\bexhaust", r"denial[- ]of[- ]service",
    r"\bDoS\b", r"\bamplification\b", r"\bsession (fixation|hijack|sidejack)", r"hijack",
    r"\breconnaissance\b", r"\binterception\b", r"\beavesdrop", r"traffic", r"\bharvest",
    r"password spraying", r"credential stuffing", r"guessing", r"dictionary-based", r"\bspam\b",
    r"excessive allocation", r"\bdowngrade\b", r"\bcache poisoning\b", r"stolen credentials",
    r"infrastructure manipulation", r"\bICMP\b", r"\bTCP\b", r"\bUDP\b", r"traceroute", r"\bping\b",
    r"host discovery", r"topology mapping", r"protocol analysis", r"fragmentation", r"\btracking\b",
    r"\bdiscovery\b", r"detect unpublicized", r"forceful browsing", r"\bexcavation\b",
)

# Match families against English names in priority order. First match wins.
FAMILIES = (
    ("xss", (r"cross[- ]site scripting", r"\bXSS\b", r"web page generation", r"script-related html",
             r"\bscript\b.*\b(tag|attribute|element|embedded|injection)", r"\bHTML\b.*injection",
             r"embedding scripts", r"\bDOM\b", r"cross[- ]?(zone|frame) scripting", r"cross[- ]site (tracing|flashing)")),
    ("desserializacao", (r"deserializ", r"serializ", r"\bunmarshal", r"object injection", r"\bpickle\b",
                         r"dynamically-determined object attributes")),
    ("ssrf_xxe_redirect", (r"server[- ]side request forgery", r"\bSSRF\b", r"XML external entit",
                           r"\bXXE\b", r"open redirect", r"url redirection", r"untrusted site",
                           r"\bXML entity expansion", r"external (entity|DTD)", r"\bDTDs?\b",
                           r"document type definition", r"unintended proxy", r"window\.opener", r"tabnabbing",
                           r"speed bump", r"\bredirect", r"DNS rebinding", r"routing detour")),
    ("injecao", (r"injection", r"\bSQL\b", r"\bLDAP\b", r"\bXPath\b", r"\bXQuery\b", r"\bOS command",
                 r"\bnull bytes?\b", r"schema poisoning", r"dynamically-identified variables",
                 r"dynamic variable evaluation", r"list of (allowed|disallowed) inputs",
                 r"inclusion of (web )?functionality", r"code inclusion", r"generation of code",
                 r"smuggling", r"splitting", r"(input|output) filters", r"removal of filters", r"\bneutraliz", r"special elements?",
                 r"\bprototype\b", r"object attributes", r"process control", r"environment variable",
                 r"user-controlled variables", r"hidden fields", r"equivalence in input")),
    ("caminho", (r"path traversal", r"directory traversal", r"\bpath\b", r"pathname", r"\bfilename",
                 r"file ?name", r"\blink (following|resolution)\b", r"symbolic link", r"\bsymlink",
                 r"\bhard link", r"\bupload", r"\bfiles? (or directory|inclusion|include|manipulation|discovery)",
                 r"(?<!active )director(y|ies)\b", r"\bUNC\b", r"\bwindows shortcut", r"\barchive",
                 r"device names", r"alternate data stream", r"junction", r"mount point", r"malicious files",
                 r"file extension", r"shared file", r"webroot", r"corrupted files", r"web shell")),
    ("segredos", (r"hard-?coded", r"credentials? (storage|on storage)", r"(protected|shared) credentials",
                  r"password (in|stored)", r"(storage|storing|plaintext|cleartext|recoverable).*password",
                  r"\bsecrets?\b", r"key leak", r"\b(api|private|secret) keys?\b",
                  r"cleartext (storage|transmission)", r"plaintext storage", r"sensitive (information|data)",
                  r"\bexposure\b", r"\bleak", r"\bdisclos", r"\breveal", r"\bprivacy\b", r"\bPII\b",
                  r"\bcomment", r"\bdiscrepancy", r"covert", r"sensitive constants", r"clipboard",
                  r"screen (capture|caching)", r"autocomplete", r"trace data", r"stolen credentials")),
    ("memoria", (r"buffer", r"out-of-bounds", r"\boverflow\b(?!.*integer)", r"\bunderflow\b(?!.*integer)",
                 r"use after free", r"double free", r"\bfree\b", r"\bpointer", r"\bmemory\b",
                 r"\bheap\b", r"\bstack\b", r"uninitialized", r"\bNULL\b", r"\bsizeof\b", r"\bindex\b",
                 r"array", r"\bmalloc", r"\brelease of\b", r"\bdangling", r"format string",
                 r"\bstrings?\b.*\bterminat", r"dangerous function", r"\bIOCTL\b", r"sentinel")),
    ("cripto", (r"crypt", r"\bhash", r"\bsalt\b", r"\bcipher", r"\bkeys?\b", r"random", r"\bentropy\b",
                r"\bseed\b", r"\bPRNG\b", r"\bnonce\b", r"\bIV\b", r"\bcertificate", r"signature",
                r"\bTLS\b", r"\bSSL\b", r"\bpadding\b", r"\bMAC\b", r"integrity", r"algorithm",
                r"\bRSA\b", r"predictable", r"invariant value", r"\bHTTPS\b", r"data authenticity",
                r"code-?sign", r"\bsigning\b")),
    ("concorrencia", (r"\brace\b", r"concurren(?!t sessions)", r"\bsynchroniz", r"\block(ing|s)?\b",
                      r"\bdeadlock", r"\bthread", r"\bTOCTOU\b", r"time-of-check", r"\batomic",
                      r"\bsignal handler", r"\bshared resource", r"\bmutex", r"reentran")),
    ("authz", (r"authoriz", r"access control", r"\bprivilege", r"\bpermission", r"\bIDOR\b",
               r"direct object reference", r"\bownership\b", r"\bACLs?\b", r"\bDACL\b", r"\bsandbox",
               r"\bescalat", r"\bcompartment", r"\bisolation\b", r"functionality not properly constrained",
               r"trust boundary", r"\bclickjacking", r"\bCSRF\b", r"request forgery", r"\bCORS\b",
               r"cross-origin", r"cross-domain", r"same origin", r"\bchannel\b.*\bendpoint",
               r"assumed-immutable", r"protection mechanism", r"security decision", r"direct request",
               r"unpublished interfaces", r"non-production interfaces", r"micro-services directly",
               r"functionality (bypass|misuse)", r"trust in client", r"client-side enforcement",
               r"intermediate forms", r"overlay", r"tapjacking", r"\bintent\b", r"broadcast receiver",
               r"incorrect group", r"user management", r"complete mediation", r"origin validation")),
    ("authn_sessao", (r"authenticat", r"\bsession", r"\blog(in|out|ging in|on)\b", r"\bsign[- ]?(in|on)\b",
                      r"\bidentity\b", r"\bidentifier", r"\bspoof", r"\bcookie", r"\bOAuth\b", r"\bSAML\b",
                      r"\bJWT\b", r"\bMFA\b", r"\b2FA\b", r"multi-factor", r"two-factor", r"\baccount",
                      r"\bremember", r"\breset\b", r"\bcaptcha", r"\bbrute", r"\bpassword", r"\bhijack",
                      r"\breplay", r"\bimpersonat", r"\btoken", r"\bcredential", r"\bticket", r"\bNTLM\b",
                      r"\brelay\b", r"\bKerberos", r"\bverif(y|ication)\b.*\b(origin|source|identity)")),
    ("recursos_dos", (r"resource", r"denial[- ]of[- ]service", r"\bDoS\b", r"\bexhaust", r"\bflood",
                      r"\bconsumption", r"\bloop\b", r"\brecursion", r"\bamplification", r"\bthrottl",
                      r"\bcrash", r"\blimit", r"\bquota", r"regular expression", r"\bReDoS", r"data expansion",
                      r"blowup", r"ping of (the )?death", r"algorithmic complexity", r"excessive (iteration|allocation)",
                      r"interaction frequency", r"inefficient", r"cleanup", r"file descriptor", r"\bhandles?\b",
                      r"inflate file sizes")),
    ("numerica_logica", (r"\binteger\b", r"\bnumeric", r"\bwraparound", r"\bsign(ed)?\b", r"\btruncat",
                         r"\bconversion", r"\bcast\b", r"\bdivide", r"\bdivision", r"\bcalculation",
                         r"\boff-by-one", r"\bcomparison", r"\bcomparing\b", r"\bassigning\b", r"\boperator",
                         r"\bexpression", r"\bprecedence", r"business logic", r"\blogic", r"\bworkflow",
                         r"\bstate\b", r"\bcondition", r"return value", r"\bexception", r"\berror",
                         r"\bunchecked", r"incorrect (type|calculation)", r"\bassignment", r"\bfloat",
                         r"\brounding", r"\bunit", r"radices", r"precision", r"byte ordering", r"\bswitch\b",
                         r"break statement", r"control flow", r"behavior order", r"initializ", r"short circuit",
                         r"assertion", r"\bfinally\b", r"\bvalues?\b", r"structural elements?", r"data type",
                         r"\bdecimals?\b")),
    ("config_deps", (r"configuration", r"\bconfig\b", r"\bdefault\b", r"\bdependenc", r"third[- ]party",
                     r"\bcomponent", r"\blibrar", r"unmaintained", r"outdated", r"\bstruts\b", r"\bEJB\b",
                     r"\bdebug\b", r"\bheaders?\b", r"\bdeployment", r"\bversion\b", r"\bupdate\b", r"\bpatch",
                     r"obsolete function", r"non-ubiquitous", r"\bSPF\b", r"\bDMARC\b", r"\bDKIM\b")),
)
# Only consider weak signals after all higher-priority families.
INJECTION_WEAK = (
    r"\bcommand\b", r"\bescap", r"\bdelimiter", r"\beval\b", r"code generation", r"dynamic(ally)?[- ]evaluated",
    r"\btemplate", r"expression language", r"\bCRLF\b", r"\bargument", r"\bparameter", r"\bencoding",
    r"\bdecoding", r"\bunicode", r"\bcanonical", r"\bcase sensitivity", r"\binput\b", r"\bvalidat",
    r"\bmetacharacter", r"\binterpret", r"\bquery", r"\bprompt", r"code execution", r"\bRCE\b",
)

PATTERN_VERSION = re.compile(r"^\| (CWE|CAPEC|Bugcrowd VRT) \| ([0-9.]+),", re.M)
PATTERN_CWE = re.compile(
    r"^### (CWE-\d+) — (.+?)\n+- Nome oficial: (.+?)\n- Nível: (\w+); estrutura: \w+; status: (\w+)\.", re.M)
PATTERN_CAPEC = re.compile(r"^- \*\*(CAPEC-\d+)\*\* — (.+)\. Nível: (\w+); status: (\w+)\. \[Fonte\]", re.M)
PATTERN_VRT = re.compile(
    r"^- \*\*([a-z0-9_]+(?:\.[a-z0-9_]+)*)\*\* — (.+)\. Tipo: (\w+); (folha|nó organizacional); prioridade: (.+)\.$",
    re.M)
PRIORITIES_VRT = {"não aplicável — nó organizacional": "nao_aplicavel", "varia conforme o contexto": "variavel"}


def _compile(patterns: tuple[str, ...]) -> re.Pattern[str]:
    return re.compile("|".join(f"(?:{pattern})" for pattern in patterns), re.I)


_NOT_APPLICABLE = _compile(NOT_APPLICABLE)
_CONFIG = _compile(CONFIG)
_DYNAMIC = _compile(DYNAMIC)
_FAMILIES = tuple((name, _compile(patterns)) for name, patterns in FAMILIES)
_INJECTION_WEAK = _compile(INJECTION_WEAK)


def family_of(name: str) -> str:
    family = next((family for family, pattern in _FAMILIES if pattern.search(name)), None)
    if family:
        return family
    return "injecao" if _INJECTION_WEAK.search(name) else "outros"


def _triage_text(source: str, name: str) -> str:
    if source != "vrt" or " > " not in name:
        return name
    return name.split(" > ", 1)[1]


def bucket_for(source: str, name: str, status: str, ident: str = "") -> str:
    if source == "vrt" and status == "organizacional":
        return "organizacional"
    if status in DEPRECATED:
        return "nao_aplicavel"
    if source == "vrt" and ident.split(".")[0] in BUCKET_BY_CATEGORY_VRT:
        return BUCKET_BY_CATEGORY_VRT[ident.split(".")[0]]
    text = _triage_text(source, name)
    for bucket, pattern in (("nao_aplicavel", _NOT_APPLICABLE), ("config", _CONFIG), ("dinamico", _DYNAMIC)):
        if pattern.search(text):
            return bucket
    return "estatico"


def triage(source: str, name: str, level: str, status: str, ident: str = "") -> tuple[str, str]:
    bucket = bucket_for(source, name, status, ident)
    if bucket in {"nao_aplicavel", "organizacional"}:
        return bucket, ""
    return bucket, family_of(_family_text(source, name))


def _family_text(source: str, name: str) -> str:
    category = name.split(" > ", 1)[0]
    return _triage_text(source, name) if "Misconfiguration" in category else name


def _entry(ident: str, source: str, name: str, title_pt: str | None, level: str, status: str) -> dict:
    bucket, family = triage(source, name, level, status, ident)
    return {"id": ident, "fonte": source, "nome": name, "titulo_pt": title_pt, "nivel": level,
            "status": status, "bucket": bucket, "familia": family}


def _entries_vrt(text: str) -> list[dict]:
    entries = []
    for ident, path, kind, role, priority in PATTERN_VRT.findall(text):
        status = "organizacional" if role == "nó organizacional" else "folha"
        entry = _entry(ident, "vrt", path, None, kind, status)
        entries.append({**entry, "prioridade": PRIORITIES_VRT.get(priority, priority)})
    return entries


def extract_entries(text: str) -> list[dict]:
    cwe = [_entry(i, "cwe", name, pt, level, st) for i, pt, name, level, st in PATTERN_CWE.findall(text)]
    capec = [_entry(i, "capec", name, None, level, st) for i, name, level, st in PATTERN_CAPEC.findall(text)]
    return sorted(cwe + capec + _entries_vrt(text), key=lambda e: sort_key((e["fonte"], e["id"])))


def sort_key(pair: tuple[str, str]) -> tuple[int, int, str]:
    source, ident = pair
    number = int(ident.split("-")[1]) if source in {"cwe", "capec"} else 0
    return ORDER_SOURCES[source], number, ident


def _versions(text: str) -> dict[str, str]:
    keys = {"CWE": "cwe", "CAPEC": "capec", "Bugcrowd VRT": "vrt"}
    return {keys[source]: version for source, version in PATTERN_VERSION.findall(text)}


def build_catalog(raw: bytes) -> dict:
    text = raw.decode("utf-8").replace("\r\n", "\n")
    sources = {**_versions(text), "md_sha256": hashlib.sha256(raw).hexdigest()}
    return {"versao": 1, "fontes": sources, "entradas": extract_entries(text)}


def generate_json(source_md: Path) -> str:
    catalog = build_catalog(Path(source_md).read_bytes())
    return json.dumps(catalog, ensure_ascii=False, separators=(",", ":")) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source_md", type=Path)
    parser.add_argument("--output", "--saida", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args(argv)
    args.output.write_text(generate_json(args.source_md), encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
