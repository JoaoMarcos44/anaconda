"""Start the CLI, avoiding its full imports for the standalone version flag."""

import sys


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
