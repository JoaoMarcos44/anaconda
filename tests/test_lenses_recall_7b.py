"""Exercise cycle 7b recall cases R1 through R8 with synthetic inputs."""
import time

import pytest

from anaconda_harness import lenses
from anaconda_harness._lenses import prefilter, scan

from tests._lens_cases.recall import (
    R1_NEGATIVES, R1_POSITIVES, R2_NEGATIVES, R2_POSITIVES, R3_NEGATIVES, R3_POSITIVES, R5_NEGATIVES,
    R5_POSITIVES, R6_NEGATIVES, R6_POSITIVES, R7_NEGATIVES, R7_POSITIVES, R8_NEGATIVES, R8_POSITIVES,
    V2_NEGATIVES, V2_POSITIVES,
)
from tests._lens_cases.recall_extended import (
    R6B_KEPT, R6B_NEGATIVES, R6B_POSITIVES, R8B_CASES, R8B_MULTIPLE, R9_NEGATIVES, R9_POSITIVES,
)


SUFFIXES = {"python": "py", "java": "java", "typescript": "ts", "rust": "rs", "go": "go"}


def _cases(sequence):
    return [pytest.param(l, c, id=f"{n}-{l}") for n, (l, c) in enumerate(sequence)]


def _ids(language: str, code: str, path: str = "src/caso") -> list[str]:
    return [l.id for l in lenses.select({f"{path}.{SUFFIXES[language]}": code}).lenses]


def _ids_multiple(files: dict[str, str]) -> list[str]:
    return [l.id for l in lenses.select(files).lenses]


@pytest.mark.parametrize("language,code", _cases(R1_POSITIVES))
def test_r1_text_template_selects_injection(language, code):
    assert "injecao" in _ids(language, code)


@pytest.mark.parametrize("language,code", _cases(R1_NEGATIVES))
def test_r1_file_or_literal_template_excluded(language, code):
    assert "injecao" not in _ids(language, code)


@pytest.mark.parametrize("language,code", _cases(R3_POSITIVES))
def test_r3_logged_full_request_selects_secrets(language, code):
    assert "segredos" in _ids(language, code)


@pytest.mark.parametrize("language,code", _cases(R3_NEGATIVES))
def test_r3_named_or_masked_header_excluded(language, code):
    assert "segredos" not in _ids(language, code)


@pytest.mark.parametrize("language,code", _cases(R6_POSITIVES))
def test_r6_dynamic_framework_redirect_selected(language, code):
    assert "ssrf_xxe_redirect" in _ids(language, code)


@pytest.mark.parametrize("language,code", _cases(R6_NEGATIVES))
def test_r6_literal_redirect_excluded(language, code):
    assert "ssrf_xxe_redirect" not in _ids(language, code)


@pytest.mark.parametrize("language,code", _cases(R7_POSITIVES))
def test_r7_formatted_sql_fragment_selects_injection(language, code):
    assert "injecao" in _ids(language, code)


@pytest.mark.parametrize("language,code", _cases(R7_NEGATIVES))
def test_r7_literal_fragment_with_placeholder_excluded(language, code):
    assert "injecao" not in _ids(language, code)


@pytest.mark.parametrize("language,code", _cases(R2_POSITIVES))
def test_r2_request_nosql_operator_selects_injection(language, code):
    assert "injecao" in _ids(language, code)


@pytest.mark.parametrize("language,code", _cases(R2_NEGATIVES))
def test_r2_coerced_or_guarded_value_excluded(language, code):
    assert "injecao" not in _ids(language, code)


def test_r2_repository_without_request_data_caller_excluded():
    repo = 'export async function porToken(email: string, token: string) {\n  return User.findOne({ email, token });\n}\n'
    handler = ('import { porToken } from "./repo";\n\nexport async function entrar(req, res) {\n'
               '  const u = await porToken(String(req.body.email), String(req.body.token));\n  res.json({ ok: !!u });\n}\n')
    assert "injecao" not in _ids_multiple({"src/repo.ts": repo, "src/handler.ts": handler})


def test_r2_cross_file_repository_with_request_data_selected():
    repo = 'export async function porToken(email: string, token: string) {\n  return User.findOne({ email, token });\n}\n'
    handler = ('import { porToken } from "./repo";\n\nexport async function entrar(req, res) {\n'
               '  const { email, token } = req.body;\n  const u = await porToken(email, token);\n'
               '  res.json({ ok: !!u });\n}\n')
    assert "injecao" in _ids_multiple({"src/repo.ts": repo, "src/handler.ts": handler})


# R4. Struct fields serialized in a response.

R4_RUST_CONFIG = ('use serde::Serialize;\n\n#[derive(Serialize, Clone)]\npub struct Smtp {\n    pub host: String,\n'
                  '    pub smtp_password: String,\n}\n\n#[derive(Serialize)]\npub struct Status {\n'
                  '    pub versao: String,\n    pub smtp: Smtp,\n}\n')


def test_r4_nested_type_with_cross_file_secret_selected():
    handler = ('use axum::Json;\nuse crate::config::Status;\n\npub async fn status(st: State<App>) -> Json<Status> {\n'
               '    let s: Status = st.status.clone();\n    Json(s)\n}\n')
    assert "segredos" in _ids_multiple({"src/config.rs": R4_RUST_CONFIG, "src/handlers.rs": handler})


def test_r4_type_with_skipped_secret_field_excluded():
    config = R4_RUST_CONFIG.replace("    pub smtp_password", "    #[serde(skip_serializing)]\n    pub smtp_password")
    handler = ('use axum::Json;\nuse crate::config::Status;\n\npub async fn status(st: State<App>) -> Json<Status> {\n'
               '    let s: Status = st.status.clone();\n    Json(s)\n}\n')
    assert "segredos" not in _ids_multiple({"src/config.rs": config, "src/handlers.rs": handler})


def test_r4_token_type_field_is_not_secret():
    code = ('use serde::Serialize;\n\n#[derive(Serialize)]\npub struct Tok {\n    pub token_type: String,\n'
              '    pub nome: String,\n}\n\npub async fn h() -> Json<Tok> {\n'
              '    let t = Tok { token_type: "x".into(), nome: "y".into() };\n    Json(t)\n}\n')
    assert "segredos" not in _ids("rust", code)


def test_r4_projection_without_secret_field_excluded():
    models = ('use serde::Serialize;\n\n#[derive(Serialize)]\npub struct User {\n    pub nome: String,\n'
               '    pub password_hash: String,\n}\n\n#[derive(Serialize)]\npub struct UserView {\n    pub nome: String,\n}\n')
    handler = ('use axum::Json;\nuse crate::modelos::UserView;\n\npub async fn eu(u: User) -> Json<UserView> {\n'
               '    Json(UserView { nome: u.nome })\n}\n')
    assert "segredos" not in _ids_multiple({"src/modelos.rs": models, "src/handlers.rs": handler})


def test_r4_go_struct_with_secret_serialized_in_another_file_selected():
    models = ('package app\n\ntype Conta struct {\n\tNome  string `json:"nome"`\n\tSenhaHash string `json:"senha_hash"`\n'
               '\tAPIKey string\n}\n')
    handler = ('package app\n\nfunc conta(c *gin.Context) {\n\tvar conta Conta\n\tcarregar(&conta)\n'
               '\tc.JSON(http.StatusOK, conta)\n}\n')
    assert "segredos" in _ids_multiple({"src/modelos.go": models, "src/handler.go": handler})


def test_r4_go_secret_field_with_json_dash_excluded():
    models = 'package app\n\ntype Conta struct {\n\tNome  string `json:"nome"`\n\tAPIKey string `json:"-"`\n}\n'
    handler = ('package app\n\nfunc conta(c *gin.Context) {\n\tvar conta Conta\n\tcarregar(&conta)\n'
               '\tc.JSON(http.StatusOK, conta)\n}\n')
    assert "segredos" not in _ids_multiple({"src/modelos.go": models, "src/handler.go": handler})


def test_r4_java_jsonignore_and_python_exclude():
    java_model = ('public class Conta {\n    private String nome;\n    @JsonIgnore\n    private String apiKey;\n'
                   '    public String getNome() { return nome; }\n    @JsonIgnore\n    public String getApiKey() { return apiKey; }\n}\n')
    java_handler = ('public class ContaController {\n    public ResponseEntity<Conta> conta() {\n'
                    '        Conta conta = servico.atual();\n        return ResponseEntity.ok(conta);\n    }\n}\n')
    assert "segredos" not in _ids_multiple({"src/Conta.java": java_model, "src/ContaController.java": java_handler})
    py_model = ('from pydantic import BaseModel, Field\n\n\nclass Conta(BaseModel):\n    nome: str\n'
                 '    api_key: str = Field(exclude=True)\n')
    py_handler = 'from modelos import Conta\n\n\ndef conta():\n    c = Conta(nome="x", api_key=carregar())\n    return jsonify(c)\n'
    assert "segredos" not in _ids_multiple({"src/modelos.py": py_model, "src/handler.py": py_handler})


def test_r4_java_and_python_with_secret_selected():
    java_model = ('public class Conta {\n    private String nome;\n    private String apiKey;\n'
                   '    public String getNome() { return nome; }\n    public String getApiKey() { return apiKey; }\n}\n')
    java_handler = ('public class ContaController {\n    public ResponseEntity<Conta> conta() {\n'
                    '        Conta conta = servico.atual();\n        return ResponseEntity.ok(conta);\n    }\n}\n')
    assert "segredos" in _ids_multiple({"src/Conta.java": java_model, "src/ContaController.java": java_handler})
    py_model = 'from dataclasses import dataclass\n\n\n@dataclass\nclass Conta:\n    nome: str\n    api_key: str\n'
    py_handler = 'from modelos import Conta\n\n\ndef conta():\n    c = Conta(nome="x", api_key=carregar())\n    return jsonify(c)\n'
    assert "segredos" in _ids_multiple({"src/modelos.py": py_model, "src/handler.py": py_handler})


@pytest.mark.parametrize("language,code", _cases(R5_POSITIVES))
def test_r5_query_secret_selects_secrets(language, code):
    assert "segredos" in _ids(language, code)


@pytest.mark.parametrize("language,code", _cases(R5_NEGATIVES))
def test_r5_header_secret_or_common_parameter_excluded(language, code):
    assert "segredos" not in _ids(language, code)


@pytest.mark.parametrize("language,code", _cases(R8_POSITIVES))
def test_r8_decoded_unsigned_cookie_selects_deserialization(language, code):
    assert "desserializacao" in _ids(language, code)


@pytest.mark.parametrize("language,code", _cases(R8_NEGATIVES))
def test_r8_signed_or_verified_cookie_excluded(language, code):
    assert "desserializacao" not in _ids(language, code)


def test_r8_scan_charges_budget():
    code = 'def estado():\n    raw = request.cookies.get("session")\n    return json.loads(raw)\n'
    index = lenses._Index({"src/caso.py": ("python", code.splitlines())})
    before = index.spent
    lenses._recall_7b_sinks(lenses.lens("desserializacao"), "python", "src/caso.py", code.splitlines(), index)
    middle = index.spent
    lenses._recall_7b_sinks(lenses.lens("desserializacao"), "python", "src/caso.py", code.splitlines(), index)
    assert middle > before and index.spent == middle  # charged once, then cached per file


@pytest.mark.parametrize("lens,language,code",
                         [pytest.param(a, l, c, id=f"{n}-{a}-{l}") for n, (a, l, c) in enumerate(V2_POSITIVES)])
def test_v2_positives_selected(lens, language, code):
    assert lens in _ids(language, code)


@pytest.mark.parametrize("lens,language,code",
                         [pytest.param(a, l, c, id=f"{n}-{a}-{l}") for n, (a, l, c) in enumerate(V2_NEGATIVES)])
def test_v2_negatives_excluded(lens, language, code):
    assert lens not in _ids(language, code)


JAVA_CONTROLLER = ('public class ContaController {\n    public ResponseEntity<Conta> conta() {\n'
                   '        Conta conta = servico.atual();\n        return ResponseEntity.ok(conta);\n    }\n}\n')


def test_r4_java_class_jsonignoreproperties_does_not_credit_field():
    model = ('@Data\n@JsonIgnoreProperties(ignoreUnknown = true)\npublic class Conta {\n'
              '    private String nome;\n    private String apiKey;\n}\n')
    assert "segredos" in _ids_multiple({"src/Conta.java": model, "src/ContaController.java": JAVA_CONTROLLER})


def test_r4_java_previous_field_jsonignore_not_credited():
    model = '@Data\npublic class Conta {\n    @JsonIgnore\n    private String interno;\n    private String apiKey;\n}\n'
    assert "segredos" in _ids_multiple({"src/Conta.java": model, "src/ContaController.java": JAVA_CONTROLLER})


def test_r4_java_jsonignoreproperties_naming_field_credited():
    model = '@Data\n@JsonIgnoreProperties({"apiKey"})\npublic class Conta {\n    private String nome;\n    private String apiKey;\n}\n'
    assert "segredos" not in _ids_multiple({"src/Conta.java": model, "src/ContaController.java": JAVA_CONTROLLER})


def test_r4_java_char_array_and_instant():
    with_password = '@Data\npublic class Conta {\n    private String nome;\n    private char[] password;\n}\n'
    without_password = '@Data\npublic class Conta {\n    private String nome;\n    private Instant passwordChangedAt;\n    private boolean passwordExpired;\n}\n'
    assert "segredos" in _ids_multiple({"src/Conta.java": with_password, "src/ContaController.java": JAVA_CONTROLLER})
    assert "segredos" not in _ids_multiple({"src/Conta.java": without_password, "src/ContaController.java": JAVA_CONTROLLER})


GO_MODELS = 'package models\n\ntype User struct {\n\tNome string\n\tPassword string\n}\n'
GO_API = 'package api\n\ntype User struct {\n\tNome string\n}\n'


def test_r4_go_type_does_not_inherit_secret_from_other_package():
    handler = 'package api\n\nfunc eu(c *gin.Context) {\n\tvar u User\n\tc.JSON(http.StatusOK, u)\n}\n'
    files = {"src/models/user.go": GO_MODELS, "src/api/user.go": GO_API, "src/api/handler.go": handler}
    assert "segredos" not in _ids_multiple(files)


def test_r4_go_explicit_qualifier_resolves_package():
    handler = 'package api\n\nfunc eu(c *gin.Context) {\n\tvar u models.User\n\tc.JSON(http.StatusOK, u)\n}\n'
    files = {"src/models/user.go": GO_MODELS, "src/api/user.go": GO_API, "src/api/handler.go": handler}
    assert "segredos" in _ids_multiple(files)


JAVA_DOMAIN = 'package app.domain;\n\n@Data\npublic class User {\n    private String nome;\n    private String password;\n}\n'
JAVA_API = 'package app.api;\n\n@Data\npublic class User {\n    private String nome;\n}\n'


def _java_handler(imported: str) -> str:
    return (f'package app.api;\n\n{imported}public class EuController {{\n    public ResponseEntity<User> eu() {{\n'
            '        User u = servico.atual();\n        return ResponseEntity.ok(u);\n    }\n}\n')


def test_r4_java_resolves_same_package_and_import():
    base = {"src/app/domain/User.java": JAVA_DOMAIN, "src/app/api/User.java": JAVA_API}
    assert "segredos" not in _ids_multiple({**base, "src/app/api/EuController.java": _java_handler("")})
    assert "segredos" in _ids_multiple({**base, "src/app/api/EuController.java": _java_handler("import app.domain.User;\n\n")})


def _repro_ts(n: int) -> dict[str, str]:
    parts = []
    for k in range(n):
        parts.append(f"function redact{k}(x) {{\n  return x;\n}}\n\nexport async function h{k}(req, res, u{k}) {{\n"
                      f"  logger.info({{ body: redact{k}(req.body) }});\n  const r = await Items.find({{ user: u{k} }});\n"
                      "  res.json(r);\n}\n")
    return {"src/grande.ts": "\n".join(parts)}


def _units_r2(n: int) -> tuple[int, float]:
    code = _repro_ts(n)["src/grande.ts"].splitlines()
    index = lenses._Index({"src/grande.ts": ("typescript", code)})
    start = time.perf_counter()
    lenses._recall_7b_sinks(lenses.lens("injecao"), "typescript", "src/grande.ts", code, index)
    return index.spent, time.perf_counter() - start


def test_r2_repositories_scale_linearly_within_budget():
    """Scaled-down budget repro: many handlers calling many one-parameter repositories. Units and time must grow
    ~linearly (v1 rescanned every file per caller: quadratic time with almost no units charged)."""
    (u1, t1), (u4, t4) = _units_r2(60), _units_r2(240)
    assert u4 <= 5 * u1  # linear: 4x the code -> ~4x the units
    assert t4 <= 8 * t1 + 0.5
    assert not lenses.select(_repro_ts(240)).exhausted


def _roles(lens: str, language: str, code: str) -> dict[int, str]:
    path, lines = f"src/caso.{SUFFIXES[language]}", code.splitlines()
    index = lenses._Index({path: (language, lines)})
    logical = [lenses._logic(lines, i) for i in range(len(lines))]
    roles: dict[int, str] = {}
    for s in lenses._findings(lenses.lens(lens), language, path, lines, logical, index):
        if roles.get(s.line) != "sink":  # a line can also carry a 'source' signal: the sink role wins
            roles[s.line] = s.role
    return roles


JAVA_TERNARY = (
    'public class Repo {\n    private static final Set<String> ALLOWED = Set.of("id", "nome");\n\n'
    '    public List<Item> listar(Connection conn, String c, String v) throws SQLException {\n'
    '        StringBuilder sb = new StringBuilder("SELECT id FROM itens WHERE ativo");\n'
    '        String col = ALLOWED.contains(c) ? c : "id";\n        sb.append(String.format(" AND %s = ?", col));\n'
    '        PreparedStatement ps = conn.prepareStatement(sb.toString());\n        ps.setString(1, v);\n'
    '        return mapear(ps.executeQuery());\n    }\n}\n')


def test_r7_java_allowlisted_ternary_column_credits_fragment():
    # only the R7 line (7) is judged: the base prepareStatement(sb.toString()) sink is unchanged by cycle 7b
    assert _roles("injecao", "java", JAVA_TERNARY).get(7) != "sink"
    assert _roles("injecao", "java", JAVA_TERNARY.replace('ALLOWED.contains(c) ? c : "id"', "c")).get(7) == "sink"


def test_r4_inert_fields_do_not_count_as_secrets():
    # judged at the R4 level: a pre-existing base sink matches `Password...` names on its own
    code = ('package app\n\ntype Conta struct {\n\tNome string\n\tPasswordSet bool\n\tTokenCount int\n'
              '\tPasswordChangedAt time.Time\n}\n\nfunc conta(c *gin.Context) {\n\tvar conta Conta\n'
              '\tc.JSON(http.StatusOK, conta)\n}\n')
    lines = code.splitlines()
    index = lenses._Index({"src/caso.go": ("go", lines)})
    assert lenses._recall_7b_sinks(lenses.lens("segredos"), "go", "src/caso.go", lines, index) == {}
    with_token = code.replace("\tTokenCount int\n", "\tAPIToken string\n")
    index = lenses._Index({"src/caso.go": ("go", with_token.splitlines())})
    assert lenses._recall_7b_sinks(lenses.lens("segredos"), "go", "src/caso.go", with_token.splitlines(), index) != {}


@pytest.mark.parametrize("language,code", _cases(R6B_POSITIVES))
def test_r6b_raw_redirect_selected(language, code):
    assert "ssrf_xxe_redirect" in _ids(language, code)


@pytest.mark.parametrize("language,code", _cases(R6B_NEGATIVES))
def test_r6b_raw_literal_redirect_excluded(language, code):
    assert "ssrf_xxe_redirect" not in _ids(language, code)


def test_r6b_weak_includes_check_keeps_multiline_location():
    assert _roles("ssrf_xxe_redirect", "typescript", R6B_KEPT).get(9) == "sink"


def test_r5_compound_keys_select_secrets_only():
    code = ('async fn cotar(&self, base: &str) -> Result<String> {\n'
              '    Ok(self.c.get("https://api.example.test/v1/latest")\n'
              '        .query(&[("access_key", self.access_key.as_str()), ("base", base)])\n'
              '        .send().await?.text().await?)\n}\n')
    ids = _ids("rust", code)
    assert "segredos" in ids and "ssrf_xxe_redirect" not in ids
    for name in ("secret_key", "private_key", "api_secret", "auth_token"):
        assert "segredos" in _ids("rust", code.replace('"access_key"', f'"{name}"'))


@pytest.mark.parametrize("language,code", _cases(R9_POSITIVES))
def test_r9_query_or_program_text_as_data_selects_injection(language, code):
    assert "injecao" in _ids(language, code)


@pytest.mark.parametrize("language,code", _cases(R9_NEGATIVES))
def test_r9_parameterized_query_or_literal_program_excluded(language, code):
    assert "injecao" not in _ids(language, code)


R5_EXTRAS = [
    ("typescript", 'export function cotar(k: string) {\n  const q = new URLSearchParams({ "api-key": k });\n'
                   '  return fetch("https://api.example.test/v1?" + q);\n}\n'),
    ("typescript", 'export function cotar(u: URL, k: string) {\n  u.searchParams.append("access_token", k);\n'
                   '  return fetch(u);\n}\n'),
    ("python", 'def cotar(k):\n    return requests.get("https://api.example.test/v1", params={"api_key": k}, timeout=5).json()\n'),
    ("go", 'func cotar(k string) (*http.Response, error) {\n\tq := url.Values{}\n\tq.Set("api_key", k)\n'
           '\treturn http.Get("https://api.example.test/v1?" + q.Encode())\n}\n'),
]


@pytest.mark.parametrize("language,code", _cases(R5_EXTRAS))
def test_r5_additional_names_select_secrets(language, code):
    assert "segredos" in _ids(language, code)


# --- v2.1: R9.2 helper parameters; R2 route-schema credits (F-027/028); Go decoded maps (F-021/022) ---

PY_HELPER = 'def run(cur, q, params):\n    cur.execute(q, params)\n    return cur.fetchall()\n'
TS_HELPER = 'export async function run(pool, q: string, params: unknown[]) {\n  return pool.query(q, params);\n}\n'


def test_r92_standalone_helper_excluded():
    assert "injecao" not in _ids("python", PY_HELPER)
    assert "injecao" not in _ids("typescript", TS_HELPER)


def test_r92_helper_with_text_building_caller_selected():
    caller = ('from repo import run\n\n\ndef listar(cur):\n'
                '    return run(cur, "SELECT id FROM itens WHERE ativo ORDER BY " + request.args["x"], ())\n')
    assert "injecao" in _ids_multiple({"src/repo.py": PY_HELPER, "src/rotas.py": caller})


def test_r92_helper_with_literal_callers_excluded():
    caller = ('from repo import run\n\nPOR_ID = "SELECT id FROM itens WHERE id = ?"\n\n\ndef um(cur, i):\n'
                '    return run(cur, POR_ID, (i,))\n\n\ndef todos(cur):\n'
                '    return run(cur, "SELECT id FROM itens WHERE ativo = ?", (1,))\n')
    assert "injecao" not in _ids_multiple({"src/repo.py": PY_HELPER, "src/rotas.py": caller})


def test_r92_parameter_reassigned_to_data_selected():
    code = ('def run(cur, q, params):\n    q = q + " ORDER BY " + request.args["s"]\n    cur.execute(q, params)\n')
    assert "injecao" in _ids("python", code)


FASTIFY = (
    "import type { FastifyInstance } from 'fastify';\n\nexport default async function rotas(app: FastifyInstance) {\n"
    "  const invites = app.mongo.db!.collection('invites');\n  app.post<{ Body: { code: string } }>(\n"
    "    '/invites/accept',\n    {\n      schema: {\n        body: {\n          type: 'object',\n"
    "          required: ['code'],\n          properties: {\n            code: CAMPO,\n          },\n        },\n"
    "      },\n    },\n    async (request, reply) => {\n"
    "      const invite = await invites.findOne({ code: request.body.code, usedAt: null });\n"
    "      return { ok: !!invite };\n    },\n  );\n}\n")


@pytest.mark.parametrize("field,selects", [
    ("{ type: 'string', minLength: 16, maxLength: 64 }", False),
    ("{ type: 'integer' }", False),
    ("{ enum: ['a', 'b'] }", False),
    ("{ type: ['string', 'null'] }", False),
    ("{ minLength: 16, maxLength: 64 }", True),
    ("{ type: ['string', 'object'] }", True),
    ("{ additionalProperties: false }", True),
], ids=["string", "integer", "enum", "lista-escalar", "sem-type", "lista-com-object", "so-additionalProperties"])
def test_r2_fastify_route_schema(field, selects):
    assert ("injecao" in _ids("typescript", FASTIFY.replace("CAMPO", field))) is selects


def test_r2_other_route_schema_not_credited():
    other = FASTIFY.replace("CAMPO", "{ type: 'string' }").replace(
        "    async (request, reply) => {\n",
        "    async () => ({}),\n  );\n  app.post('/x', async (request, reply) => {\n").replace(
        "      return { ok: !!invite };\n    },\n  );\n}\n", "      return { ok: !!invite };\n  });\n}\n")
    assert "injecao" in _ids("typescript", other)


EXPRESS_VALIDATOR = (
    "import { body, validationResult } from 'express-validator';\n\n"
    "router.post('/entrar', body('email').isString(), async (req, res) => {\n"
    "  const erros = validationResult(req);\nABORTA"
    "  const u = await User.findOne({ email: req.body.email });\n  res.json({ ok: !!u });\n});\n")


def test_r2_express_validator_with_abort_credited():
    with_return = EXPRESS_VALIDATOR.replace("ABORTA", "  if (!erros.isEmpty()) {\n    return res.status(400).end();\n  }\n")
    assert "injecao" not in _ids("typescript", with_return)
    assert "injecao" in _ids("typescript", EXPRESS_VALIDATOR.replace("ABORTA", ""))


GO_MAPPING = ('package rewards\n\nfunc (s *Server) redeem(w http.ResponseWriter, r *http.Request) {\n'
           '\tvar req map[string]any\n\tif err := json.NewDecoder(r.Body).Decode(&req); err != nil {\n\t\treturn\n\t}\n'
           '\tcode, ok := req["code"]\n\tif !ok || code == "" {\n\t\treturn\n\t}\n'
           '\tfilter := bson.M{"code": code, "redeemed": false}\n\ts.Vouchers.FindOne(r.Context(), filter)\n}\n')


def test_r2_go_decoded_map_selected_and_typed_struct_excluded():
    assert "injecao" in _ids("go", GO_MAPPING)
    typed = ('package rewards\n\ntype redeemRequest struct {\n\tCode string `json:"code"`\n}\n\n'
              'func (s *Server) redeem(w http.ResponseWriter, r *http.Request) {\n\tvar req redeemRequest\n'
              '\tif err := json.NewDecoder(r.Body).Decode(&req); err != nil {\n\t\treturn\n\t}\n'
              '\tfilter := bson.M{"code": req.Code, "redeemed": false}\n\ts.Vouchers.FindOne(r.Context(), filter)\n}\n')
    assert "injecao" not in _ids("go", typed)


def probes_7b() -> list[dict[str, str]]:
    """Every `select` input of this module's probes (each test run once with a recording `select`), for the
    C7-1 prefilter equivalence test in test_lenses_controls.py."""
    import inspect
    saved, original = [], lenses.select

    def save(files, *a, **k):
        saved.append(dict(files))
        return original(files, *a, **k)
    lenses.select = save
    try:
        for name, f in sorted(globals().items()):
            if not name.startswith("test_") or not callable(f) or name == "test_r2_repositorios_custam_linear_e_nao_esgotam":
                continue
            marks = [m for m in getattr(f, "pytestmark", []) if m.name == "parametrize"]
            cases = [tuple(getattr(p, "values", p)) if isinstance(getattr(p, "values", p), tuple) else (p,)
                     for p in marks[0].args[1]] if marks else [()]
            for values in cases:
                if len(inspect.signature(f).parameters) != len(values):
                    continue
                try:
                    f(*values)
                except AssertionError:
                    pass
    finally:
        lenses.select = original
    unique = []
    for a in saved:
        if a not in unique:
            unique.append(a)
    return unique


def test_c7_prefilter_preserves_cycle7b_sinks(monkeypatch):
    """C7-1 skips a (file, lens) scan when nothing can signal: the code-defined 7b classes are wired in as extra
    triggers, so turning the whole-file prefilter off changes no selection and no signal on any probe here."""
    entries = probes_7b()

    def summary(files):
        s = lenses.select(files)
        return [l.id for l in s.lenses], {k: sorted(map(repr, v)) for k, v in s.signals_by_lens.items()}, s.exhausted
    with_prefilter = [summary(a) for a in entries]
    monkeypatch.setattr(scan, "_no_possible_signal", lambda *a, **k: False)
    monkeypatch.setattr(prefilter, "_can_match", lambda *a, **k: True)
    assert [summary(a) for a in entries] == with_prefilter


def _units_selection(files: dict[str, str], monkeypatch) -> tuple[int, bool]:
    total = [0]
    original = lenses._Index.spend

    def spend(self, units, *a, **k):
        total[0] += units
        return original(self, units, *a, **k)
    monkeypatch.setattr(lenses._Index, "spend", spend)
    s = lenses.select(files)
    monkeypatch.setattr(lenses._Index, "spend", original)
    return total[0], s.exhausted


def test_r3_k12_budget_grows_linearly(monkeypatch):
    """Budget regression (r8b): every handler logs a body through its own one-line helper (K12 lookup per log line)
    and queries Mongo by a parameter (R2 repository callers). 4x the code costs at most 5x the units."""
    u1, e1 = _units_selection(_repro_ts(250), monkeypatch)
    u4, e4 = _units_selection(_repro_ts(1000), monkeypatch)
    assert not e1 and not e4
    assert u4 <= 5 * u1, (u1, u4)


@pytest.mark.parametrize("ident,lens,language,code,expected", R8B_CASES, ids=[c[0] for c in R8B_CASES])
def test_r8b_probes(ident, lens, language, code, expected):
    assert (lens in _ids(language, code)) is expected


@pytest.mark.parametrize("ident,files,expected", R8B_MULTIPLE, ids=[c[0] for c in R8B_MULTIPLE])
def test_r8b_r4_cases(ident, files, expected):
    assert ("segredos" in _ids_multiple(files)) is expected
