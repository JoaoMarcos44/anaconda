"""Look up the installed distribution version without loading the CLI."""

from importlib import metadata


def package_version() -> str | None:
    try:
        return metadata.version("anaconda-research-harness") or None
    except (metadata.PackageNotFoundError, UnicodeDecodeError):
        # An interrupted install may truncate a UTF-8 character anywhere in METADATA.
        return None
