"""Start the CLI without loading runtime dependencies for version checks or package repairs."""

import os
import sys


def utf8_for_msys(*streams) -> None:
    """Use UTF-8 for Windows and MSYS pipes, respecting TTYs and PYTHONIOENCODING."""
    if (sys.platform != "win32" and not os.environ.get("MSYSTEM")) or os.environ.get("PYTHONIOENCODING"):
        return
    for stream in streams or (sys.stdout, sys.stderr):
        try:
            if not stream.isatty() and hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8")
        except (AttributeError, OSError, ValueError):
            continue


def main() -> int:
    if sys.argv[1:] == ["--version"]:
        from argparse import HelpFormatter

        from ._version import package_version

        formatter = HelpFormatter(prog="anaconda")
        formatter.add_text("%(prog)s " + (package_version() or "(checkout local)"))
        sys.stdout.write(formatter.format_help())
        return 0

    words = [word.casefold() for word in sys.argv[1:]]
    if words in (["update"], ["/update"], ["update", "main"], ["/update", "main"]):
        # An incomplete installation may not be able to import the full console yet.
        from .display import safe_text
        from .i18n import tr
        from .updater import update_package

        utf8_for_msys()
        try:
            return update_package(*words[1:])
        except (ValueError, OSError, RuntimeError) as exc:
            print(f"ANACONDA: {tr(safe_text(exc))}", file=sys.stderr)
            return 1
        except KeyboardInterrupt:
            print(tr("ANACONDA: atualização interrompida."), file=sys.stderr)
            return 130

    from .cli import main as cli_main

    return cli_main()
