# Privacy, Local Profile Encryption, and Vault

This guide holds the detailed operational rules for ANACONDA's opt-in privacy features so the root [README](../README.md) can stay focused on the core defensive code review workflow. For the authoritative Portuguese reference, see [docs/anaconda.md](anaconda.md#criptografia-do-perfil).

## Quick decision matrix

| Need | Command | Leaves machine? | Stored in chat history? |
| --- | --- | --- | --- |
| Review repository code with evidence | `/code-review` or `anaconda --console --skill code-review` | Only approved Git context | Session memory only |
| One-line sensitive question isolated from chat/Git | `anaconda private` or `/private` | Filtered question only (`<redacted>`) | No (receipt metadata only) |
| Save confidential text locally (no model) | `anaconda vault` or `/vault` → option **1** | No | No |
| Save marked passages and optionally send filtered question | `anaconda vault` or `/vault` → option **2** | Only after separate second confirmation | No |
| Encrypt Ledger database, RSI journal, and selected fields at rest | `anaconda --encrypt-profile` | No | N/A |

## 1. Encrypting a local profile (opt-in)

To create an encrypted profile or convert the current project's `.anaconda` folder:

1. Close other windows/processes using the profile and **back up the whole folder to protected storage**. Reserve disk space for the temporary encrypted copy.
2. Run in the project directory (or pass `--ledger-dir PATH` here and on subsequent commands):

```sh
anaconda --encrypt-profile
```

3. Verify the displayed folder path, confirm (`yes` in English / `sim` in Portuguese), and enter a unique passphrase of at least **15 characters** twice at the hidden prompt. Store it in a password manager. Avoid the reserved `x'` prefix. **There is no password reset or recovery key.**
4. Never pass the passphrase via CLI arguments, prompts, files, environment variables, or pipes (piped input is rejected).
5. Run `anaconda rsi status` to verify the migrated journal chain. Commands such as `anaconda --help` and `anaconda --version` remain available without unlocking the profile. The console prompts for the passphrase once per session.

### Cryptographic design (two layers)

- **Layer 1 — SQLCipher 4 (`sqlcipher3==0.7.0`):** protects `review-ledger.sqlite3` and the migrated RSI journal with AES-256-CBC, per-page HMAC-SHA512, and PBKDF2-HMAC-SHA512 (256,000 iterations, random database salt). The native driver receives the secret in memory rather than interpolated into SQL. Conversion checks integrity and foreign keys before replacing the original database, moves `rsi/diario.jsonl` into `anaconda_encrypted_journal`, and removes the plaintext JSONL only after the swap if unchanged.
- **Layer 2 — XChaCha20-Poly1305 (`PyNaCl==1.6.2` / libsodium):** encrypts vault entries, journal entries, and selected fields across audits, receipts, findings, patches, claims, investigations, scope policies, and session state (`anaconda_harness/encrypted_fields.py`). Each record uses a fresh 24-byte nonce bound to field/record associated data (`ACF1:` prefix). A random 256-bit profile key is wrapped with a key derived from the same passphrase via **Argon2id** (`opslimit=3`, `memlimit=64 MiB`) using an independent salt.
- **Upgrading a single-layer profile:** back up the profile, close other sessions, run `anaconda --encrypt-profile`, confirm, and enter the current passphrase once. Keep the upgraded profile with this version of ANACONDA.

### Backups, moving folders, and interruption

- Always keep the marker file `.anaconda-sqlcipher` together with `review-ledger.sqlite3` when backing up or moving a profile. After moving a project, open the console, enter the passphrase, and verify the origin before accepting the move.
- If conversion was interrupted before swapping the database, close other processes and re-run `anaconda --encrypt-profile` on the same folder.
- If an external `rsi/diario.jsonl` still remains after the swap, preserve it securely outside the profile before continuing so newer entries can be compared against the database chain.
- If authentication fails, verify the profile path and passphrase. If the database or marker is missing or damaged, restore the whole folder from a protected backup—do not delete files to try to unlock access.

## 2. Local confidential vault (`anaconda vault` / `/vault`)

The vault requires **both encryption layers**. Never pass sensitive text as a command argument; enter it only at the hidden prompt.

| Option | Behavior |
| --- | --- |
| **1** | Saves one line locally (including spaces) after confirmation. No model is involved. |
| **2** | Saves each passage inside paired markers (`[confidential]…[/confidential]`, `[confidencial]…[/confidencial]`, `[private]…[/private]`, `[privado]…[/privado]`) from a one-line question. A separate confirmation decides whether to send the remaining question with `<redacted>` placeholders (no Git sources, no prior chat). Pressing Enter keeps the vault entries and sends nothing. Even `--authorized` requires both decisions. |
| **3** | Lists entry IDs and UTC timestamps (newest first). |
| **4** | Requires confirmation to display one text locally. Press Enter to hide it, or it closes after 30 seconds. Screen sharing and terminal recordings can capture it. |
| **5** | Asks before deleting an entry from the active profile (backups remain unchanged). |

Ordinary questions and `/private` never create vault entries. Use matching opening and closing marker names, avoid nesting or empty markers, and keep every occurrence of a confidential phrase inside markers. Maximum stored entry size is 64 KiB UTF-8, though Linux's canonical tty limit (4,094 bytes UTF-8 per single line) prevails on input.

## 3. Private questions (`anaconda private` / `/private`)

1. Run `anaconda private` in the shell or enter `/private` alone in an interactive console. Wait for the hidden input prompt.
2. ANACONDA clears queued terminal input when entering and leaving hidden mode (including on cancellation) to guard against stray paste continuation.
3. Wrap confidential parts on a single line, e.g.: `How do I change the account [private]demo[/private]?` → sent as `How do I change the account <redacted>?`.
4. On Linux, keep the entire line—including markers and their contents—within **4,094 UTF-8 bytes**. Press Enter to submit or Ctrl+C to cancel. Wait for the next prompt before typing confirmation.
5. Private questions never include Git sources, prior messages, or `/copy` history. With Codex, the harness reads the private reply from the event stream in memory without requesting a temporary answer file. A local receipt stores execution metadata only.

### Known UX edge cases

- **Repeat markers on every occurrence:** the filter checks for repeated marked phrases in public text, including case, accent, and spacing variants.
- **Avoid single-letter markers:** marking a single letter can collide with standalone words (such as an article) in the public question.
- **Retry after cancellation:** if a private request remains pending after cancellation, typing `try again` (`tente de novo` in Portuguese) reopens hidden input without keeping the cancelled text. A separate successful private question can leave an earlier public question pending.

## 4. Explicit threat-model boundaries

- Profile encryption protects **selected local files at rest** only. It does not include a second authentication factor.
- Keep exports, Git history, shell history, provider logs/retention, older backups, and filesystem snapshots secured separately.
- Replacing a file cannot guarantee physical erasure of old disk blocks—use full-disk encryption to protect remnants and swap.
- Terminal scrollback, screen recording, and screen sharing are outside ANACONDA's control.
- Automatic secret detection is heuristic; see [DLP rules and limits](dlp-rules-and-limits.md).
- If a real credential is exposed, **revoke or rotate it**.

## Related documentation

- [Portuguese privacy & encryption reference](anaconda.md#criptografia-do-perfil)
- [Portuguese vault reference](anaconda.md#cofre-local)
- [Portuguese private question reference](anaconda.md#pergunta-privada)
- [Heuristic DLP rules and limits](dlp-rules-and-limits.md)
- [External security audit checklist](external-audit-checklist.md)
- [Security policy](../SECURITY.md)
