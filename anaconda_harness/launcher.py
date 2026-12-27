"""Start the CLI with lightweight paths for help, version checks and package repairs."""

from contextlib import redirect_stdout
import errno
import io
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
    """Escape unrepresentable text in a file, a pipe or a terminal without changing its code page."""
    try:
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    except (AttributeError, OSError, ValueError):
        pass


def _discard_output() -> None:
    """Keep Python from retrying a failed buffered write at shutdown."""
    with open(os.devnull, "wb") as sink:
        os.dup2(sink.fileno(), sys.stdout.fileno())


def reader_left() -> bool:
    """Distinguish a broken stdout pipe from a failed write to another program."""
    try:
        sys.stdout.flush()
        from select import POLLERR, POLLHUP, POLLOUT, poll  # Windows has none and keeps the usual error
        state = poll()
        # Linux reports an error for any request. macOS answers only a request to write, and reports that the other end hung up.
        state.register(sys.stdout.fileno(), POLLOUT)
        if not any(event & (POLLERR | POLLHUP) for _, event in state.poll(0)):
            return False
    except BrokenPipeError:
        pass
    except (ImportError, AttributeError, OSError, ValueError):
        return False
    _discard_output()
    return True


def main() -> int:
    return run_cli(_run)


def io_error(exc: OSError) -> int:
    """Use the same exit status and message for buffered and direct output failures."""
    if isinstance(exc, BrokenPipeError) and reader_left():
        return PIPE_CLOSED
    from .display import human_error, safe_text
    print(f"ANACONDA: {human_error(safe_text(exc), console=False)}", file=sys.stderr)
    return 1


class _DirectOutput(io.FileIO):
    """With -u, TextIOWrapper ignores short writes and would-block returns from FileIO."""

    def write(self, data):
        remaining = memoryview(data).cast("B")
        size = len(remaining)
        while remaining:
            written = super().write(remaining)
            if not written:
                raise BlockingIOError(errno.EAGAIN, os.strerror(errno.EAGAIN))
            remaining = remaining[written:]
        return size


def run_cli(command) -> int:
    stream = sys.stdout
    if stream is sys.__stdout__ and isinstance(getattr(stream, "buffer", None), io.FileIO) and not stream.isatty():
        raw = _DirectOutput(stream.fileno(), "wb", closefd=False)
        with io.TextIOWrapper(raw, encoding=stream.encoding, errors=stream.errors, write_through=True) as output:
            with redirect_stdout(output):
                return _run_cli(command)
    return _run_cli(command)


def _run_cli(command) -> int:
    code = 0
    try:
        try:
            code = command()
        except SystemExit as exc:
            # argparse exits directly after writing help. It can still be buffered.
            if exc.code not in (None, 0):
                raise
        sys.stdout.flush()
    except BrokenPipeError:
        if not reader_left():
            raise
        return PIPE_CLOSED
    except OSError as exc:
        _discard_output()
        return code or io_error(exc)
    except KeyboardInterrupt:  # while the program still starts, or in a command that does not report it
        from .i18n import tr
        print(tr("ANACONDA: comando interrompido."), file=sys.stderr)
        return 130
    return code


def _run() -> int:
    if sys.argv[1:] in (["-h"], ["--help"]):
        # Leave help following a command or another option to the ordinary argument routing.
        from .cli_arguments import _build_parser

        utf8_for_msys()
        replace_what_the_encoding_lacks(sys.stdout)
        _build_parser().print_help()
        return 0

    if sys.argv[1:] == ["--version"]:
        from argparse import HelpFormatter

        from ._version import version_label

        formatter = HelpFormatter(prog="anaconda")
        formatter.add_text("%(prog)s " + version_label())
        sys.stdout.write(formatter.format_help())
        return 0

    words = [word.casefold() for word in sys.argv[1:]]
    if words in (["update"], ["/update"], ["update", "main"], ["/update", "main"]):
        # An incomplete installation may not be able to import the full console yet.
        from .display import safe_text
        from .i18n import tr
        from .updater import update_package

        utf8_for_msys()
        replace_what_the_encoding_lacks(sys.stdout)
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
