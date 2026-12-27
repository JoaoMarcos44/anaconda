# Defensive Code Review Benchmarks — Results & Protocol

This page summarizes the **reproducible benchmark results currently recorded in this repository** and clarifies what is measured versus what remains open. Every number below comes from files in `benchmarks/` and [docs/experimentos.md](experimentos.md).

## Current recorded results (offline & pilot)

### 1. Static rules (`ANA101`–`ANA104`) — 1.3 vs 1.4

Reproduce with `python -m benchmarks.medir_estatica`. Source data: [benchmarks/resultados-1.3/regras.json](../benchmarks/resultados-1.3/regras.json) and [docs/experimentos.md](experimentos.md#regras-estáticas-na-14).

| Cohort / Version | TP | FP | FN | Precision | Recall | F1 | Literal quotes | Provider calls |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 8-file fixture (`1.3.0`, 32,000 B budget, cold/warm) | 4 | 1 | 1 | 0.80 | 0.80 | 0.80 | 5 / 5 | 0 |
| 8-file fixture (`1.3.0`, 120 B budget, limited) | 3 | 0 | 2 | 1.00 | 0.60 | 0.75 | 3 / 3 | 0 |
| 8-file fixture (`1.4`, updated `ANA104`) | 4 | 0 | 1 | 1.00 | 0.80 | 0.89 | 4 / 4 | 0 |

*Note:* The 8-file fixture is a known development set. Cold/warm timings in `1.3.0` on Linux Python 3.12.14 were 46.2 ms (8 AST parses) and 22.0 ms (0 parses, 8 cache hits) with ~21.1 MiB peak process RSS. The off-by-one inclusive boundary bug in `intervalo.py` remains outside the rule catalog.

### 2. Precision and context controls — revision `0834efbe` (123 cases)

Source data: [docs/experimentos.md](experimentos.md#precisão-e-evidências-na-revisão-0834efbe) and [experiments/rsi-precisao-0834efbe.csv](experiments/rsi-precisao-0834efbe.csv).

| Case set | Metric | Baseline (`7aa03306`) | Candidate (`0834efbe`) |
| --- | --- | ---: | ---: |
| 24 assertion cases (`ANA104`) | TP / FP / FN | 15 / 8 / 0 | 15 / 0 / 0 |
| 8 benchmark files | TP / FP / FN | 4 / 1 / 1 | 4 / 0 / 1 |
| 19 augmented assignment cases | Exact external-name set match | 10 / 19 | 19 / 19 |
| 72 prior scope controls | Exact external-name set match | 37 / 72 | 37 / 72 |

### 3. Offline context slicing, storage, and capture (`1.3.0`)

Source data: [benchmarks/resultados-1.3/offline.json](../benchmarks/resultados-1.3/offline.json) and [docs/experimentos.md](experimentos.md#resultados-históricos-do-desenho-anterior).

- **Slicing byte savings (6 dev cases, 320 B source budget):** 6,076 B (whole files) → 5,296 B (sliced), a **12.84%** reduction while keeping all 6 reference lines visible. Weighted planning produced the same prompt hashes as alphabetical ordering on that small sample.
- **Storage & evidence graph (small Linux fixture):** median cold/warm parse 5.56 ms / 6.13 ms; in-memory evidence read 0.002 ms; Hermes save+reload 20.67 ms (integrity `verified`); flat audit read 5.90 ms vs. evidence graph read 12.05 ms (recovered the 1 recorded contradiction edge).
- **Capture policy:** 41 eligible files → 32 captured under the 32-file / 48 KiB-file / 96 KiB-batch cap; denied and external paths excluded; targeted privacy control withheld.

### 4. Python caller & binding selection (`context-check`)

Source data: [docs/experimentos.md](experimentos.md#chamadores-python-na-busca-e-na-prévia).

- **Callers suite (10 pairs / 20 synthetic commits, 3,200 B budget):**
  - Search: TP 6→10, FP 2→0, FN 4→0 (precision 75%→100%, recall 60%→100%).
  - Prompt preview: TP 10→10, FP 2→0, FN 0→0 (precision 83.3%→100%, recall 100%).
  - Total preview size: 39,455 → 39,057 UTF-8 bytes.
- **Bindings suite (10 pairs / 20 synthetic commits, 3,200 B budget):**
  - All four groups (`search`, `calls`, `callers`, `prompt`): TP 6→10, FN 4→0, FP 0 (10/10 TN kept).
  - Local `cl100k_base` tokens: 12,448 → 12,756 (the +308 reflects the 4 recovered callers).

### 5. Local Purple Team suite (96 pairs)

See [docs/purple-team.md](purple-team.md) and [docs/purple-scenarios.md](purple-scenarios.md).

```sh
anaconda-experiment purple-team --suite all --list --format text
anaconda-experiment purple-team --suite all --strict --count-tokens --format text
```

Covers imports, scopes, writes, budgets, regressions, aliases, labels, exports, lifetimes, locals, spacing, chains, returns, facades, reimports, branches, and block headers without calling external providers.

### 6. Real-model pilot (discount fixture, `1.4.0`)

Source data: [docs/experimentos.md](experimentos.md#execução-real-na-fixture-de-desconto).

- Executed with official Claude Code `2.1.337` on Windows (`claude-sonnet-4-6`) across 3 reproducible commits (`discount_bug`, `discount_fixed`, `discount_control`).
- **Evidence traceability:** 3/5 attempts produced sealed reports; all **26 citations** (including additional references) matched the exact Git blobs on independent re-verification. One attempt failed on temp directory cleanup and one stopped locally in `started` (unknown outcome).
- **Observed usage (4 receipts with telemetry):** 342,264 ms, 12 input tokens, 22,110 output tokens, 0 cache read, 82,886 cache creation (complete totals remain `null` because 1 attempt lacked a receipt).
- **Open gap:** semantic human judgment of the secondary observations on `discount_fixed` and `discount_control` (false positives vs. useful notes) and comparative quality across models remain open.

### 7. External Python holdout manifest

See [benchmarks/holdout_python.md](../benchmarks/holdout_python.md) and [benchmarks/holdout_python.json](../benchmarks/holdout_python.json) for the offline 10-function holdout protocol over pinned commits of Click, Requests, ItsDangerous, and packaging.

## What is still unmeasured

- **Model-to-model comparative quality:** `provider_usage` / `model_quality` remain `null` in `benchmarks/resultados-1.3/offline.json`. There is not yet sufficient independent evidence to claim higher bug-finding quality than using Codex/Claude directly on arbitrary real-world repositories.
- **DLP precision/recall corpus:** formal precision/recall metrics for the heuristic DLP across a balanced labeled corpus are not yet published in `benchmarks/`.
- **Compaction information loss:** measuring how often `/compact` drops security-relevant premises during multi-turn reviews remains open.

## Evaluation dimensions for future runs

| Dimension | Definition | Suggested baseline |
| --- | --- | --- |
| **Precision / Recall / F1** | TP, FP, FN, TN over labeled positive cases and negative controls | Direct Codex/Claude run vs. ANACONDA base vs. `.[forensics]` |
| **Citation traceability** | Fraction of citations matching exact path, line, and blob content | Same committed snapshot |
| **DLP precision / recall** | True secret blocks vs. false blocks on benign fixtures | Same corpus across heuristic revisions |
| **Token/byte estimation error** | Difference between `bytes/4`, cached `cl100k_base`, and provider-reported usage | Per language (Python, TS/JS, Rust, Go, JSON, PT prose) |
| **Cost & latency per review** | Elapsed time, local RSS, and provider-reported token/USD usage | Same model and budget |
| **Compaction loss** | Rate at which key assumptions vanish after `/compact keep N` | Uncompacted vs. compacted multi-turn reviews |

Record commit SHA, harness version, Python/OS version, suite/manifest SHA-256, provider/CLI version, budget bytes, and token counting method for every published run.
