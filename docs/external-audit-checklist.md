# External Security & Reliability Audit Checklist

Use this checklist to scope an independent review of ANACONDA's highest-risk local code paths. Each item maps to the actual modules in `anaconda_harness/` and `.github/workflows/`.

## 1. Encryption conversion atomicity & failure recovery

Modules: `anaconda_harness/profile_conversion.py`, `anaconda_harness/encrypted_profile.py`, `anaconda_harness/encrypted_journal.py`, `anaconda_harness/profile_cli.py`, `anaconda_harness/locking.py`.

- [ ] Kill/crash-test `anaconda --encrypt-profile` at every phase: during SQLCipher export, during `encrypted_fields.initialize`, during `encrypted_journal.migrate`, immediately before database swap, immediately after swap before marker/JSONL cleanup.
- [ ] Verify that `interrupted()` detects partial conversion reliably and that re-running `--encrypt-profile` recovers cleanly without duplicating journal entries or double-wrapping keys.
- [ ] Confirm `_stamp()` catches concurrent SQLite sidecars (`-journal`, `-wal`, `-shm`) and inode/size/mtime/header changes before swapping.
- [ ] Confirm `regular_file(..., single_link=True)` blocks symlink and hardlink attacks inside `.anaconda` and `--ledger-dir`.
- [ ] Verify single-layer → two-layer upgrade (`_upgrade()`) never mutates the original file on verification failure or double-seals already-encrypted payloads.
- [ ] Verify leftover `rsi/diario.jsonl` handling if it changes during migration.

## 2. Cryptography & key management

Modules: `anaconda_harness/encrypted_profile.py`, `anaconda_harness/encrypted_fields.py`, `anaconda_harness/vault_store.py`.

- [ ] Confirm SQLCipher 4 settings (AES-256-CBC, HMAC-SHA512 per page, PBKDF2-HMAC-SHA512 with 256,000 iterations, random per-DB salt) and that passphrases are passed natively without SQL string interpolation.
- [ ] Review key-wrapping design in `encrypted_fields.py`: Argon2id (`opslimit=3`, `memlimit=64 MiB`, independent salt), random 256-bit data key, `XChaCha20-Poly1305` with fresh 24-byte nonce per write.
- [ ] Verify associated-data (`context`) binding for every table in `_PAYLOADS` (preventing ciphertext swapping across rows, columns, journal positions, or vault IDs) and confirm mutating repo paths don't break decryption when moving a profile.
- [ ] Review Python memory handling of `bytearray` secrets (best-effort zeroization, avoiding accidental copies to `str`, tracebacks, or logs).
- [ ] Evaluate the single-passphrase / dual-KDF trade-off vs. OS keychain integration or explicit error messages when Argon2id hits memory limits (`profile_resources`).

## 3. Hidden input & terminal state

Modules: `anaconda_harness/private_prompt.py`, `anaconda_harness/local_vault.py`, `anaconda_harness/windows_input.py`, `anaconda_harness/stray_input.py`.

- [ ] Confirm queued input flushing (`_finish_paste`, `_finish_windows_paste`) handles multiline pastes, Ctrl+C cancellation, timeouts, and EOF across Linux, macOS, and Windows terminals.
- [ ] Verify Linux 4,094-byte UTF-8 canonical tty line check rejects truncated lines rather than silently accepting partial markers.
- [ ] Confirm `/private` never writes prompt/reply to disk, `/copy`, compaction history, or retry buffers (`retry_line.py`).
- [ ] Confirm `/vault` option **4** enforces alternate-screen / 30-second auto-hide cleanly and handles terminal resize/SIGWINCH/Ctrl+C without leaving text visible.

## 4. Provider & session isolation

Modules: `anaconda_harness/providers.py`, `anaconda_harness/codex.py`, `anaconda_harness/claude_code.py`, `anaconda_harness/conversation.py`, `anaconda_harness/sandbox_git.py`, `anaconda_harness/ledger_attempts.py`.

- [ ] Verify private turns cannot leak Git sources, prior conversation turns, or prior tool outputs to either Codex or Claude Code.
- [ ] Verify Codex private reply streaming runs strictly in memory (no temp files). Check parity and temp-file hygiene for Claude Code.
- [ ] Review identity verification guarantees in `docs/identidade.md` and confirm model-identity checks cannot be bypassed by malformed provider output or stale cache entries.
- [ ] Audit `sandbox_git.py` and `bubblewrap` invocation on Linux for mount/namespace/env isolation when executing reviewed patches and tests.
- [ ] Audit concurrent access and `started` attempt reconciliation in `ledger_attempts.py` after hard process termination.

## 5. DLP regression & bypass testing

Modules: `anaconda_harness/privacy.py`, `anaconda_harness/prompt_privacy.py`, `anaconda_harness/structured_privacy.py`, `anaconda_harness/credential_text.py`, `anaconda_harness/credential_fields.py`, `anaconda_harness/credential_records.py`, `anaconda_harness/credential_commands.py`.

- [ ] Confirm direct calls to Python provider clients enforce the same prompt checks as the CLI/console even when `--authorized` is set.
- [ ] Test marker redaction edge cases: Unicode normalization (NFC/NFD), zero-width chars, accents, mixed case, repeated occurrences, overlapping/unclosed/nested markers, and single-letter collisions.
- [ ] Test structured parsers (JSON, TOML, YAML, CSV/TSV, Markdown tables, tables inside JSON logs, XML/HTML) for parser differentials and ReDoS / algorithmic complexity issues on adversarial inputs.
- [ ] Test CLI argument inspection (`credential_commands.py`) for quoting/escaping differentials and false positives on benign commands.
- [ ] Verify `private_span` flags in Git sources never alter local files and cannot be bypassed via encoding tricks within supported UTF-8 files.

## 6. Supply chain, packaging & CI hygiene

Files: `pyproject.toml`, `THIRD_PARTY_NOTICES.md`, `MANIFEST.in`, `.github/workflows/tests.yml`.

- [ ] Review pinned direct Git dependency `hermes-review-ledger @ git+https://github.com/JoaoMarcos44/hermes-review-ledger.git@ad1b1069508a13a63e68a4809215fe79ad024b9a` and native wheel pins (`sqlcipher3==0.7.0`, `PyNaCl==1.6.2`, `tree-sitter*`).
- [ ] Review `.github/workflows/tests.yml` permissions (`contents: read` default, `contents: write` scoped to `promover` job), action pinning, Java parser compilation (`JavaScope.java` → `JavaScope.jar`), and wheel SHA-256 verification across the 3-OS × Python 3.12–3.14 matrix.
- [ ] Note that `tests.yml` currently triggers only on `workflow_dispatch`; confirm whether PR/push CI checks are desired before accepting external contributions.
