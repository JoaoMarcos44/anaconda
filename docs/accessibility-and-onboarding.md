# Accessibility, Onboarding, and Low-Friction Usage

ANACONDA is designed to work across interactive terminals, screen-reader/plain-text environments, narrow viewports, and Conda/virtual-environment setups without requiring API keys or encryption up front.

## 1. Start without an API key or encryption

You do **not** need an OpenAI/Anthropic login, `OPENAI_API_KEY`, or `--encrypt-profile` to inspect code locally:

- **Avoid `PATH` collision with Conda:** if you also use the Anaconda Python distribution, run **`anaconda-audit`** instead of `anaconda`. Both invoke the exact same CLI (`anaconda_harness.launcher:main`).
- **Offline static analysis & forensics:**
  ```sh
  anaconda-audit --repo . --scope src --authorized --analyze
  anaconda-audit --repo . --scope src --authorized --forensics --language=Python,TypeScript
  anaconda-audit --repo . --scope src --authorized --search defs:main
  ```
- **Offline context & token previews (inside the console):**
  - `/context-window` — inspect local UTF-8 byte budget and token estimate.
  - `/budget preview TEXT` — check what fits before contacting any provider.
  - `/compact preview` — measure history savings without modifying turns.

## 2. Accessibility & terminal environment controls

| Need | Setting / Command | Behavior |
| --- | --- | --- |
| **Disable animations** (screen readers, vestibular comfort) | `ANACONDA_REDUCED_MOTION=1` or `ANACONDA_NO_ANIMATION=1` | Replaces snake animations with a single static progress line. |
| **Disable ANSI colors** | `NO_COLOR=1` | Keeps the structured layout without color escape codes. |
| **Plain text / screen-reader friendly output** | `TERM=dumb` (or pipe output) | Disables rich TUI, cursor movement, and ANSI formatting; outputs clean linear text. |
| **Switch UI language** | `/language en`, `/language pt`, `/language auto`, or `ANACONDA_LANG=en\|pt\|auto` | Switches console, help, and errors without altering JSON/SARIF output. |
| **Windows / Git Bash UTF-8** | `PYTHONIOENCODING=utf-8` (optional override) | ANACONDA defaults redirected output on Windows/Git Bash to UTF-8. |
| **Keyboard shortcuts** | `/help keys` (or `/ajuda teclas`) | `Tab` completes commands/paths, `↑/↓` recalls history, `Ctrl+C` clears/cancels, `Ctrl+D` exits, `Ctrl+L` clears screen. |
| **Narrow terminals** | Any width down to 40 columns (rich layout wraps down to 8) | `--help` and console tables automatically stack descriptions below commands instead of truncating text. |

## 3. Simple 3-step privacy mental model

You only need the privacy features that match your situation:

1. **Normal repository review (`/code-review`, `--analyze`):** keep secrets out of commits and prompts. Local DLP checks run automatically as a safety net.
2. **One-off sensitive question (`/private` or `anaconda-audit private`):**
   - Run `/private` with **no arguments** and wait for the hidden prompt.
   - Put sensitive parts inside `[private]…[/private]` on a single line (max 4,094 UTF-8 bytes on Linux).
   - Only `<redacted>` goes to the provider; nothing is saved to chat history or `/copy`.
   - If you cancel or hit an issue, type `try again` (`tente de novo` in Portuguese) to retry.
3. **Saving local secret notes (`/vault` or `anaconda-audit vault`):**
   - Only needed if you want to store confidential text locally at rest.
   - Requires opting into `--encrypt-profile` first (15+ character passphrase stored in a password manager).

For full details and edge cases, see [Privacy, Local Profile Encryption, and Vault](privacy-and-encryption.md).
