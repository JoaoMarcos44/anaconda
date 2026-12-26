"""Start the CLI without loading runtime dependencies for version checks or package repairs."""

import os
import sys


PIPE_CLOSED = 141  # what a shell reports for a command that SIGPIPE stopped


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


def replace_what_the_encoding_lacks(stream) -> None:
    """A file or a pipe with an old code page chosen by the person gets `\\u2713` instead of an error in the middle of the text."""
    try:
        if not stream.isatty() and hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    except (AttributeError, OSError, ValueError):
        pass


def reader_left(*, failed: bool = True) -> bool:
    """Whether the program that read the output has closed it, as `| head` does. The rest of the output is dropped.

    `failed` says that a write already raised, so an open pipe means that another one was broken.
    """
    try:
        sys.stdout.flush()
        if not failed:
            return False
        from select import POLLERR, poll  # Windows has none and keeps the usual error
        state = poll()
        state.register(sys.stdout.fileno(), 0)
        if not any(event & POLLERR for _, event in state.poll(0)):
            return False
    except BrokenPipeError:
        pass
    except (ImportError, AttributeError, OSError, ValueError):
        return False
    # Python writes what is left once more when it exits, so the output needs another place to go.
    os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
    return True


def main() -> int:
    try:
        code = _run()
    except BrokenPipeError:
        if not reader_left():
            raise
        return PIPE_CLOSED
    except KeyboardInterrupt:  # while the program still starts, or in a command that does not report it
        from .i18n import tr
        print(tr("ANACONDA: comando interrompido."), file=sys.stderr)
        return 130
    return PIPE_CLOSED if reader_left(failed=False) else code


def _run() -> int:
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
