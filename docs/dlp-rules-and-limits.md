# Heuristic DLP Rules, Trade-Offs, and Known Limitations

ANACONDA runs local, heuristic checks on operator messages, Git sources, patches, formal review reports, checkpoints, and investigation metadata before sending data to a provider or persisting certain records. Checks remain active even when `--authorized` is set and when calling the Python client adapters directly.

For the full Portuguese user reference, see [docs/anaconda.md](anaconda.md#proteção-automática-de-entradas) and [docs/anaconda.md](anaconda.md#verificação-de-fontes).

## Implementation map

The heuristic checks are spread across dedicated modules in `anaconda_harness/`:

- `privacy.py` — source scanning, path redaction/hashing, and `private_span` detection in Git files.
- `prompt_privacy.py` — operator prompt validation, marker extraction/redaction, and repeated-phrase checks across public text.
- `structured_privacy.py` — structured checks for JSON, TOML, YAML, CSV/TSV, Markdown tables, XML/HTML, and tables embedded inside JSON logs.
- `credential_text.py`, `credential_fields.py`, `credential_records.py` — credential/PII patterns, field-name matching, and cross-field record pairing (e.g., `name: "API_KEY"` + literal `value: "..."`).
- `credential_commands.py` — CLI argument inspection (e.g., `docker login -p`, `redis-cli -a`, `curl -u`, `net use`) without executing commands.

## Key design choices

### 1. Operator text vs. Git sources

Operator prompts and selected Git sources are checked separately so that code referencing environment variable names or placeholders stays reviewable:

- Allowed in code/examples: `os.getenv("API_KEY")`, `os.environ["API_KEY"]`, `${DB_PASS}`, `$DB_PASSWORD`, `<redacted>`, `<senha>`, empty templates, and ellipsis examples.
- Blocked in Git sources: literal text wrapped in `[private]…[/private]` or `[privado]…[/privado]` (`private_span`), recognized tokens/private keys, embedded URL/DSN credentials (`postgres://user:pass@host`), `;Password=…` connection strings, and literal credential assignments across languages (`.env`, `.properties`, `.ini`, `.cfg`, `.conf`, Dockerfile `ENV`, Batch `set`, Makefile, Zsh, Fish).
- Allowed in comments: a sentence about a credential (`# If the token is not valid, ask again`) and the description of a parameter (`/// - password: The password of the account`). The words that can follow `the password is` form a closed list in `credential_text.py`. Any other word counts as the password.
- Allowed in code: a name or a type without quotes (`value=event.token`, `code_verifier: str`) and a header that the program completes (`Bearer ${token}`). The same text with a literal stays blocked, and so does an unquoted word in a file of settings.
- Allowed in a proposed patch: the texts and names of a sign-in screen (`errors["password"] = "Password is required"`, `AUTH_HEADER = "Authorization"`, `input("PIN: ")`), the same invented passwords that a test file can have, and a number of 12 or more digits whose check digits are not those of a card or a CNPJ (a time in milliseconds). An invented password in a program still refuses the patch.
- Files on disk are left unchanged when flagged.

### 2. Structured formats and CLI snippets

- Nested JSON/TOML lists, common YAML lists/records, and labelled columns in CSV, TSV, and Markdown tables (including tables encoded inside JSON log messages with `\t` / `\n`).
- For ordinary credential keys in JSON/TOML, bare integer checks start at **4 digits**. Quoted values and personal fields (such as PINs) have separate checks.
- Command parsing inspects context—for example, `docker run -p 8000:80` is treated as a port mapping, while `docker login -p <value>` is treated as a password flag.

### 3. Visual console masking

When the visual console detects potentially sensitive input, it masks the line and blocks submission, autocomplete, arrow-key history recall, internal copy, and Ctrl+R/Ctrl+S search recall. Press **Ctrl+C** to clear the line—removing only a label such as `password=` keeps the remaining value protected.

## Known false positives and false negatives

| Risk | Concrete examples |
| --- | --- |
| **False positives** | Test fixtures with realistic-looking dummy values; 4+ digit numeric IDs/ports under keys matching credential terms; single-letter `[private]` markers colliding with articles/prepositions in public text; `private_span` markers inside test files. |
| **False negatives** | Unknown/proprietary secret formats; encoded, obfuscated, split, or concatenated secrets (e.g., Base64, runtime string assembly); free-form confidential business context not wrapped in markers; short numeric codes under 4 digits on generic keys. |
| **Line-number omission** | When a secret is recognized only after parsing a structured file (e.g., JSON/TOML/YAML), the finding may omit the exact source line number. |
| **Pre-start exposure** | Shell arguments such as `--prompt` can be recorded in shell history or process listings before ANACONDA starts. |

## Maintenance trade-off & roadmap

Maintaining custom heuristic parsers across JSON/TOML/YAML/CSV/TSV/Markdown/XML/HTML and CLI snippets carries ongoing regression risk and can create a false sense of security if users rely on it instead of keeping secrets out of inputs.

Recommended directions to evaluate before expanding heuristics further:

1. **Corpus-backed regression gate:** track true-positive, false-positive, and false-negative rates explicitly in `tests/` (expanding on `test_privacy_of_every_prompt.py`, `test_privacy_source_types.py`, `test_structured_source_privacy.py`, and `test_private_source_spans.py`).
2. **Hybrid detector evaluation:** benchmark established secret-scanning engines or rule packs (such as `gitleaks` or `trufflehog` rule definitions) for format-based credential detection, keeping ANACONDA's core differentiators focused on operator-vs-Git separation, marker redaction, and path/policy gating.
3. **Keep limitations visible:** avoid implying complete DLP coverage—treat local checks as a safety net, never as a substitute for secret rotation or keeping credentials out of prompts and commits.
