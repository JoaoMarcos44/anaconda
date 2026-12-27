"""Look up the installed distribution version without loading the CLI."""

from importlib import metadata


def package_version() -> str | None:
    try:
        return metadata.version("anaconda-research-harness") or None
    except (metadata.PackageNotFoundError, UnicodeDecodeError):
        # An interrupted install may truncate a UTF-8 character anywhere in METADATA.
        return None


def version_label() -> str:
    """Keep the launcher's fast path and the argument parser in the same language."""
    if version := package_version():
        return version
    from .i18n import tr

    return tr("(checkout local)")
