"""Gera anaconda_harness/catalog-v1.json a partir da lista CWE/CAPEC/VRT em Markdown (sem rede)."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path


SAIDA_PADRAO = Path(__file__).resolve().parents[1] / "anaconda_harness" / "catalog-v1.json"
ORDEM_FONTES = {"cwe": 0, "capec": 1, "vrt": 2}
DESCONTINUADOS = {"Deprecated", "Obsolete"}

# Categorias VRT cujo bucket é decidido pela própria categoria (antes de qualquer regex).
BUCKET_POR_CATEGORIA_VRT = {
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

# Triagem por bucket, nesta ordem, sobre o nome oficial em inglês (no VRT, o caminho sem a categoria):
# d -> b -> c -> a. d: fora do alcance de revisão de software (hardware, físico, humano, malware, cadeia).
NAO_APLICAVEL = (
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
# b: configuração, segredos armazenados e dependências (arquivos de configuração e manifestos).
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
# c: só observável em execução (abuso de volume, rede, tempo, reconhecimento ativo).
DINAMICO = (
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

# Famílias por regex sobre o nome em inglês, em ordem de prioridade (a primeira que casar vence).
FAMILIAS = (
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
# Sinais fracos de injeção: só valem quando nenhuma família anterior casou.
INJECAO_FRACA = (
    r"\bcommand\b", r"\bescap", r"\bdelimiter", r"\beval\b", r"code generation", r"dynamic(ally)?[- ]evaluated",
    r"\btemplate", r"expression language", r"\bCRLF\b", r"\bargument", r"\bparameter", r"\bencoding",
    r"\bdecoding", r"\bunicode", r"\bcanonical", r"\bcase sensitivity", r"\binput\b", r"\bvalidat",
    r"\bmetacharacter", r"\binterpret", r"\bquery", r"\bprompt", r"code execution", r"\bRCE\b",
)

PADRAO_VERSAO = re.compile(r"^\| (CWE|CAPEC|Bugcrowd VRT) \| ([0-9.]+),", re.M)
PADRAO_CWE = re.compile(
    r"^### (CWE-\d+) — (.+?)\n+- Nome oficial: (.+?)\n- Nível: (\w+); estrutura: \w+; status: (\w+)\.", re.M)
PADRAO_CAPEC = re.compile(r"^- \*\*(CAPEC-\d+)\*\* — (.+)\. Nível: (\w+); status: (\w+)\. \[Fonte\]", re.M)
PADRAO_VRT = re.compile(
    r"^- \*\*([a-z0-9_]+(?:\.[a-z0-9_]+)*)\*\* — (.+)\. Tipo: (\w+); (folha|nó organizacional); prioridade: (.+)\.$",
    re.M)
PRIORIDADES_VRT = {"não aplicável — nó organizacional": "nao_aplicavel", "varia conforme o contexto": "variavel"}


def _compilar(padroes: tuple[str, ...]) -> re.Pattern[str]:
    return re.compile("|".join(f"(?:{padrao})" for padrao in padroes), re.I)


_NAO_APLICAVEL = _compilar(NAO_APLICAVEL)
_CONFIG = _compilar(CONFIG)
_DINAMICO = _compilar(DINAMICO)
_FAMILIAS = tuple((nome, _compilar(padroes)) for nome, padroes in FAMILIAS)
_INJECAO_FRACA = _compilar(INJECAO_FRACA)


def familia_de(nome: str) -> str:
    familia = next((familia for familia, padrao in _FAMILIAS if padrao.search(nome)), None)
    if familia:
        return familia
    return "injecao" if _INJECAO_FRACA.search(nome) else "outros"


def _texto_de_triagem(fonte: str, nome: str) -> str:
    if fonte != "vrt" or " > " not in nome:
        return nome
    return nome.split(" > ", 1)[1]


def bucket_de(fonte: str, nome: str, status: str, ident: str = "") -> str:
    if fonte == "vrt" and status == "organizacional":
        return "organizacional"
    if status in DESCONTINUADOS:
        return "nao_aplicavel"
    if fonte == "vrt" and ident.split(".")[0] in BUCKET_POR_CATEGORIA_VRT:
        return BUCKET_POR_CATEGORIA_VRT[ident.split(".")[0]]
    texto = _texto_de_triagem(fonte, nome)
    for bucket, padrao in (("nao_aplicavel", _NAO_APLICAVEL), ("config", _CONFIG), ("dinamico", _DINAMICO)):
        if padrao.search(texto):
            return bucket
    return "estatico"


def triar(fonte: str, nome: str, nivel: str, status: str, ident: str = "") -> tuple[str, str]:
    bucket = bucket_de(fonte, nome, status, ident)
    if bucket in {"nao_aplicavel", "organizacional"}:
        return bucket, ""
    return bucket, familia_de(_texto_de_familia(fonte, nome))


def _texto_de_familia(fonte: str, nome: str) -> str:
    categoria = nome.split(" > ", 1)[0]
    return _texto_de_triagem(fonte, nome) if "Misconfiguration" in categoria else nome


def _entrada(ident: str, fonte: str, nome: str, titulo_pt: str | None, nivel: str, status: str) -> dict:
    bucket, familia = triar(fonte, nome, nivel, status, ident)
    return {"id": ident, "fonte": fonte, "nome": nome, "titulo_pt": titulo_pt, "nivel": nivel,
            "status": status, "bucket": bucket, "familia": familia}


def _entradas_vrt(texto: str) -> list[dict]:
    entradas = []
    for ident, caminho, tipo, papel, prioridade in PADRAO_VRT.findall(texto):
        status = "organizacional" if papel == "nó organizacional" else "folha"
        entrada = _entrada(ident, "vrt", caminho, None, tipo, status)
        entradas.append({**entrada, "prioridade": PRIORIDADES_VRT.get(prioridade, prioridade)})
    return entradas


def extrair_entradas(texto: str) -> list[dict]:
    cwe = [_entrada(i, "cwe", nome, pt, nivel, st) for i, pt, nome, nivel, st in PADRAO_CWE.findall(texto)]
    capec = [_entrada(i, "capec", nome, None, nivel, st) for i, nome, nivel, st in PADRAO_CAPEC.findall(texto)]
    return sorted(cwe + capec + _entradas_vrt(texto), key=lambda e: chave_ordenacao((e["fonte"], e["id"])))


def chave_ordenacao(par: tuple[str, str]) -> tuple[int, int, str]:
    fonte, ident = par
    numero = int(ident.split("-")[1]) if fonte in {"cwe", "capec"} else 0
    return ORDEM_FONTES[fonte], numero, ident


def _versoes(texto: str) -> dict[str, str]:
    chaves = {"CWE": "cwe", "CAPEC": "capec", "Bugcrowd VRT": "vrt"}
    return {chaves[fonte]: versao for fonte, versao in PADRAO_VERSAO.findall(texto)}


def montar_catalogo(bruto: bytes) -> dict:
    texto = bruto.decode("utf-8").replace("\r\n", "\n")
    fontes = {**_versoes(texto), "md_sha256": hashlib.sha256(bruto).hexdigest()}
    return {"versao": 1, "fontes": fontes, "entradas": extrair_entradas(texto)}


def gerar_json(fonte_md: Path) -> str:
    catalogo = montar_catalogo(Path(fonte_md).read_bytes())
    return json.dumps(catalogo, ensure_ascii=False, separators=(",", ":")) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fonte_md", type=Path)
    parser.add_argument("--saida", type=Path, default=SAIDA_PADRAO)
    args = parser.parse_args(argv)
    args.saida.write_text(gerar_json(args.fonte_md), encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
