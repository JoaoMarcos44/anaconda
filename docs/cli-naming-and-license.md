# CLI Naming, Python Version Range, and Licensing Guide

This document tracks the current repository status and remaining maintainer decisions for open-source adoption of `JoaoMarcos44/anaconda`.

## 1. Publishing a root `LICENSE` (decision pending)

Currently, GitHub detects **no license** on this repository: there is no root `LICENSE` file, and `pyproject.toml` sets `license-files = ["THIRD_PARTY_NOTICES.md"]` without a `[project] license` field. Without an explicit root license, third parties do not have legal permission to use, modify, or redistribute the code.

A draft MIT file is staged at [licenses/LICENSE.MIT.draft](../licenses/LICENSE.MIT.draft) so no legal terms are activated without maintainer approval.

### Third-party compatibility review (`THIRD_PARTY_NOTICES.md`)

All third-party notices currently recorded in [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md) are permissive, with one pending verification note:

| Component | License / Terms | Notes |
| --- | --- | --- |
| CWE™ 5.0 | MITRE Terms of Use | Line 5 of `THIRD_PARTY_NOTICES.md` flags pending human confirmation of copyright year and current terms. |
| CAPEC™ 3.9 | MITRE Terms of Use | Same pending human confirmation note. |
| Bugcrowd VRT 1.19 | Apache-2.0 | Modified hierarchy documented per Section 4(b). |
| SQLCipher Community Edition | BSD-style (ZETETIC, LLC) | Bundles SQLite (public domain) and OpenSSL 3 (Apache-2.0). |
| `sqlcipher3==0.7.0` | zlib-like permissive | Attribution notice required in source distributions. |
| `PyNaCl==1.6.2` / libsodium | Apache-2.0 / ISC | Notice reproduced in `THIRD_PARTY_NOTICES.md`. |
| `hermes-review-ledger` | Separate repository (`JoaoMarcos44/hermes-review-ledger`) | Pinned at commit `ad1b1069508a13a63e68a4809215fe79ad024b9a`; verify its license aligns with the chosen root license. |

### License options

| License | Best fit | Notes |
| --- | --- | --- |
| **MIT** ([draft](../licenses/LICENSE.MIT.draft)) | Broadest adoption, minimal friction | Keep `THIRD_PARTY_NOTICES.md` alongside `LICENSE`. |
| **Apache-2.0** | Enterprise adoption with explicit patent grant | Matches Bugcrowd VRT, OpenSSL 3, and PyNaCl; keep `THIRD_PARTY_NOTICES.md` as notice companion. |
| **AGPL-3.0-only** | Strong copyleft for modified forks/services | Verify compatibility across all bundled components and `hermes-review-ledger`. |

To finalize:

1. Confirm the CWE/CAPEC terms note in `THIRD_PARTY_NOTICES.md` and check `hermes-review-ledger`'s license.
2. Move your chosen license text to `LICENSE` at the repository root (and remove `licenses/LICENSE.MIT.draft`).
3. Set `license = "MIT"` (or `"Apache-2.0"` / `"AGPL-3.0-only"`) and `license-files = ["LICENSE", "THIRD_PARTY_NOTICES.md"]` in `pyproject.toml`.

## 2. Package and CLI naming collision

Good news from inspecting `pyproject.toml`:

- **Distribution name:** already `anaconda-research-harness` (does **not** collide with the `anaconda` distribution name on PyPI).
- **Collision-free CLI alias:** `anaconda-audit` is **already registered** alongside `anaconda` in `[project.scripts]`:

```toml
[project.scripts]
anaconda = "anaconda_harness.launcher:main"
anaconda-audit = "anaconda_harness.launcher:main"
anaconda-experiment = "anaconda_harness.experiment:main"
```

Remaining adoption polish:

- Prefer `anaconda-audit` in public tutorials, CI snippets, and external outreach so users who also have the Anaconda/Conda distribution installed do not hit `PATH` shadowing.
- Keep `anaconda` working for backwards compatibility with existing scripts and muscle memory.

## 3. Python version range (`>=3.12,<3.15`)

`pyproject.toml` requires Python 3.12–3.14, and `.github/workflows/tests.yml` tests that matrix across Linux, Windows, and macOS.

- **Trade-off on Python 3.11:** some corporate/LTS environments still standardize on Python 3.11. Supporting 3.11 would require verifying `tomllib`, typing syntax, and native wheels (`sqlcipher3`, `PyNaCl`, `tree-sitter*`) in CI.
- **Trade-off on Python 3.14:** newer native wheels can lag on some platforms; keeping pinned versions tested in the CI matrix (and documenting any fallback) limits surprises.
- **Recommended stance:** keep `>=3.12,<3.15` explicit until there is concrete demand and CI budget to add Python 3.11.
