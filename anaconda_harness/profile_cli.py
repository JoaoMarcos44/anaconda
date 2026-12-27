"""Interactive profile management. Passwords never enter argparse or the conversation."""
from __future__ import annotations

from contextlib import nullcontext
from pathlib import Path
import sys

from .i18n import say, tr


USAGE = "Use --encrypt-profile alone or with --ledger-dir DIRECTORY. Enter passwords only at the hidden prompt."


def invalid_options(argv) -> bool:
    """Reject extra values before argparse can quote them in diagnostics."""
    # A shell may quote a flag and a value together as a single positional argument.
    names = {word.split(maxsplit=1)[0].partition("=")[0].casefold() for word in argv if word.startswith("--")}
    if names & {"--password", "--passphrase", "--profile-password", "--profile-passphrase", "--ledger-password", "--senha"}:
        return True
    if "--encrypt-profile" not in names:
        return False
    if argv.count("--encrypt-profile") != 1:
        return True
    others = [word for word in argv if word not in {"--encrypt-profile", "-h", "--help", "--version"}]
    match others:
        case []:
            return False
        case [word]:
            return not word.startswith("--ledger-dir=") or word == "--ledger-dir="
        case ["--ledger-dir", path]:
            return not path or path.startswith("-")
        case _:
            return True


def _password(prompt: str) -> str:
    from .display import whole_characters
    from .private_prompt import read_hidden

    try:
        # Keep stdout usable for JSON, Markdown and other redirected results.
        return whole_characters(read_hidden(prompt, stream=sys.stderr), strict=True)
    except EOFError:
        raise ValueError("Profile password entry cancelled.") from None
    except ValueError:
        raise ValueError("Cannot read the profile password. Use an interactive terminal with echo disabled.") from None


def unlocked(data_dir: Path):
    """Return the backend context directly, without suspending a frame holding the password."""
    from . import encrypted_profile

    if not encrypted_profile.protected(data_dir):
        return nullcontext()
    return encrypted_profile.unlock(data_dir, _password("Profile password (hidden): "))


def _new_password() -> str:
    password = _password("New profile password (hidden, at least 15 characters): ")
    if password != _password("Repeat the profile password (hidden): "):
        raise ValueError("The passwords do not match. The profile was not changed.")
    return password


def protect(data_dir: Path) -> int:
    from . import console_ui, encrypted_profile
    from .display import safe_text
    from .privacy import display_path
    from .profile_conversion import interrupted

    from .encrypted_profile import single_layer
    existing = encrypted_profile.protected(data_dir) and not interrupted(data_dir)
    upgrade = existing and single_layer(data_dir)
    if existing and not upgrade:
        raise ValueError("This profile database is already encrypted.")
    if not console_ui.interactive_terminal():
        raise ValueError("Encrypting a profile requires an interactive terminal.")
    print(tr("Profile directory"), safe_text(display_path(str(data_dir.absolute()))))
    say("Before encrypting this database, close other windows using the profile and back up your data.")
    say("Keep your password safe. ANACONDA cannot recover a forgotten password.")
    console_ui.discard_pending_input()
    try:
        if not console_ui.agreed("Type yes to encrypt the profile database (Enter cancels): "):
            raise ValueError("Profile encryption cancelled.")
    except EOFError:
        raise ValueError("Profile encryption cancelled.") from None
    finally:
        console_ui.discard_pending_input()
    password = _password("Current profile password (hidden): ") if upgrade else _new_password()
    try:
        encrypted_profile.protect(data_dir, password)
    finally:
        del password
    say("Profile database encrypted.")
    return 0
