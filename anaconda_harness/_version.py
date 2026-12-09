"""Look up the installed distribution version without loading the CLI."""

from importlib import metadata


def package_version() -> str | None:
    try:
        return metadata.version("anaconda-research-harness")
    except metadata.PackageNotFoundError:
        return None
