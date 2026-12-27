# Security Policy

## Supported versions

Security fixes target the `main` branch (and `stable` when promoted by the test matrix) of `https://github.com/JoaoMarcos44/anaconda`.

## Reporting a vulnerability

Please **do not** open a public GitHub issue for security vulnerabilities.

Use GitHub **Private Vulnerability Reporting** on this repository (`Security` → `Report a vulnerability`). Maintainer: João Marcos Dias Barros (`@JoaoMarcos44`).

If private reporting is not yet enabled on the repository settings, contact the maintainer through GitHub before disclosing technical details publicly.

### What to include

- Affected commit SHA (and Python/OS versions).
- Affected area (e.g., `--encrypt-profile` conversion, `encrypted_fields.py`, `/vault`, `/private`, DLP filtering, `sandbox_git.py`, provider isolation).
- Minimal synthetic reproduction steps (**never** include real credentials, secrets, or private repository data).
- Observed vs. expected security property and estimated impact.

## Explicit threat-model boundaries

The following are documented limitations rather than unexpected bypasses (see [docs/privacy-and-encryption.md](docs/privacy-and-encryption.md) and [docs/dlp-rules-and-limits.md](docs/dlp-rules-and-limits.md)):

- Automatic secret detection is heuristic and cannot catch arbitrary unknown, obfuscated, or encoded formats.
- Profile encryption covers selected local files at rest only—not exports, Git history, shell history, terminal scrollback, screen recordings, provider retention, old backups, or filesystem snapshots.
- Replacing a file cannot guarantee physical erasure of prior disk blocks; use full-disk encryption for remnants and swap.
- Secrets passed via shell arguments (such as `--prompt`) can be logged by the shell or OS before ANACONDA starts.

Reports showing genuine failures *within* the claimed boundaries—for example, corruption during `--encrypt-profile` recovery, ciphertext swapping across records, hidden-input leakage to disk/history, sandbox escapes in `sandbox_git.py`, or bypassing provider/session isolation—are in scope and prioritized.

## Coordinated disclosure

Please allow time to verify, patch, and add regression tests before publishing details. Credit will be given unless you prefer to remain anonymous.
