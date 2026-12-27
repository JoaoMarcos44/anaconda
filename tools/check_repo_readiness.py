#!/usr/bin/env python3
"""Read-only repository readiness checker for ANACONDA docs, links, and metadata."""
from __future__ import annotations

import re
import sys
from pathlib import Path
from urllib.parse import unquote

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - fallback for Python < 3.11
    tomllib = None

LINK_RE = re.compile(r"\[[^\]]+\]\(([^)]+)\)")
FENCE_RE = re.compile(r"^(?:```|~~~)")
REQUIRED_FILES = ("README.md", "LICENSE", "SECURITY.md", "THIRD_PARTY_NOTICES.md")
AUDIT_TERMS = ("code-review", "evidence", "benchmark", "analyze", "audit")
LOW_LEVEL_CRYPTO_TERMS = (
    "pbkdf2",
    "argon2id",
    "xchacha20",
    "sqlcipher 4",
    "4,094",
    "4.094",
)


def _strip_code_fences(text: str) -> str:
    """Drop fenced code blocks so example syntax is not parsed as Markdown links."""
    kept: list[str] = []
    in_fence = False
    for line in text.splitlines():
        if FENCE_RE.match(line.lstrip()):
            in_fence = not in_fence
            continue
        if not in_fence:
            kept.append(line)
    return "\n".join(kept)


def _check_relative_links(root: Path, md_files: list[Path]) -> list[str]:
    broken: list[str] = []
    for path in md_files:
        content = _strip_code_fences(path.read_text(encoding="utf-8"))
        for raw_target in LINK_RE.findall(content):
            target = raw_target.strip().split()[0]
            if not target or target.startswith(("#", "http://", "https://", "mailto:")):
                continue
            rel_path = unquote(target.split("#", 1)[0])
            if not rel_path:
                continue
            resolved = (path.parent / rel_path).resolve()
            if not resolved.exists():
                broken.append(f"{path.relative_to(root)} -> {target}")
    return broken


def _check_pyproject(root: Path) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    notes: list[str] = []
    pyproject = root / "pyproject.toml"
    if not pyproject.exists():
        errors.append("Missing pyproject.toml")
        return errors, notes
    if tomllib is None:
        notes.append("Python < 3.11: skipping tomllib parsing of pyproject.toml")
        return errors, notes

    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    project = data.get("project", {})
    name = project.get("name")
    requires_python = project.get("requires-python")
    license_field = project.get("license")
    scripts = project.get("scripts", {})

    notes.append(f"project.name = {name!r}")
    notes.append(f"requires-python = {requires_python!r}")
    notes.append(f"scripts = {sorted(scripts.keys())}")

    if name == "anaconda":
        notes.append("Warning: project.name collides with the Anaconda distribution on PyPI.")
    if "anaconda" in scripts and not any(alias != "anaconda" and alias != "anaconda-experiment" for alias in scripts):
        notes.append("Note: consider adding a collision-free CLI alias such as 'anaconda-audit'.")
    elif "anaconda-audit" in scripts:
        notes.append("OK: collision-free CLI alias 'anaconda-audit' is registered.")
    if not license_field:
        errors.append("pyproject.toml is missing [project] license metadata.")
    if requires_python and "3.12" in str(requires_python) and "3.11" not in str(requires_python):
        notes.append("Note: requires-python excludes Python 3.11 LTS (intentional if CI targets 3.12–3.14).")
    return errors, notes


def main(argv: list[str]) -> int:
    allow_pending_license = "--allow-pending-license" in argv[1:]
    positional = [arg for arg in argv[1:] if not arg.startswith("--")]
    root = Path(positional[0] if positional else ".").resolve()
    errors: list[str] = []
    notes: list[str] = []

    print(f"Checking repository readiness: {root}")
    for rel in REQUIRED_FILES:
        exists = (root / rel).exists()
        status = "OK" if exists else ("PENDING" if rel == "LICENSE" and allow_pending_license else "MISSING")
        print(f"  [{status}] {rel}")
        if not exists:
            if rel == "LICENSE" and allow_pending_license:
                notes.append("Pending root LICENSE (allowed by --allow-pending-license).")
            else:
                errors.append(f"Missing required root file: {rel}")

    readme = root / "README.md"
    if readme.exists():
        head = "\n".join(readme.read_text(encoding="utf-8").splitlines()[:60]).lower()
        found_audit = [term for term in AUDIT_TERMS if term in head]
        found_crypto = [term for term in LOW_LEVEL_CRYPTO_TERMS if term in head]
        notes.append(f"README top 60 lines mention core audit terms: {found_audit}")
        if found_crypto:
            notes.append(
                f"Note: README top 60 lines still include low-level encryption details: {found_crypto}"
            )
        else:
            notes.append("OK: README top 60 lines keep low-level encryption specs in docs/.")

    md_files: list[Path] = []
    if readme.exists():
        md_files.append(readme)
    security = root / "SECURITY.md"
    if security.exists():
        md_files.append(security)
    docs_dir = root / "docs"
    if docs_dir.is_dir():
        md_files.extend(sorted(docs_dir.rglob("*.md")))

    broken = _check_relative_links(root, md_files)
    if broken:
        for item in broken:
            errors.append(f"Broken relative link: {item}")
    else:
        print(f"  [OK] Verified relative links across {len(md_files)} Markdown files")

    py_errors, py_notes = _check_pyproject(root)
    if allow_pending_license:
        py_errors = [err for err in py_errors if "missing [project] license" not in err]
    errors.extend(py_errors)
    notes.extend(py_notes)

    for folder in ("docs", "benchmarks", "tests", ".github/workflows"):
        path = root / folder
        count = sum(1 for p in path.rglob("*") if p.is_file()) if path.is_dir() else 0
        print(f"  [INFO] {folder}: {count} files")

    if notes:
        print("\nNotes:")
        for note in notes:
            print(f"  - {note}")

    if errors:
        print("\nGaps to resolve:")
        for err in errors:
            print(f"  - {err}")
        return 1

    print("\nReadiness check PASSED.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
