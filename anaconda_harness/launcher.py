"""Start the CLI, avoiding its full imports for the standalone version flag."""

import os
import sys


def utf8_for_msys(*streams) -> None:
    """Git Bash/mintty gives Python pipes, not a console: the legacy code page would garble accents.

    Only under MSYS (``MSYSTEM`` set), only for streams that are not a TTY and never over an explicit
    ``PYTHONIOENCODING``; elsewhere nothing changes.
    """
    if not os.environ.get("MSYSTEM") or os.environ.get("PYTHONIOENCODING"):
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

    from .cli import main as cli_main

    return cli_main()
