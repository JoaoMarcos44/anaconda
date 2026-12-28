"""Packaged synthetic inputs, separate scoring keys and deterministic Git fixtures."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
from unicodedata import normalize

from .integrity import digest as digest
from .local_tools import CORPUS, _read_json
from .snapshot import _RAW_PATHS, _environment, _git_executable


BASELINE = "2c0007a696e96576d6a0531c7712a424770b2e2f"
PROTOCOL = "anaconda-contracts-v2-native"
EVALUATION = Path(__file__).with_name("experiment-evaluation.json")
ORACLE = Path(__file__).with_name("experiment-oracle.json")
SCHEMA = Path(__file__).with_name("experiment-schema.json")
ENTRY = "calculo.py"
BACKGROUND = {
    "apoio.py": "def rotulo(numero):\n    return str(numero).rjust(3, '0')\n",
    "formatos.py": "def titulo(texto):\n    partes = texto.strip().split()\n    return ' '.join(partes)\n",
}
POSTLUDE = "\n\ndef nome_longo(texto):\n    palavras = texto.strip().split()\n    return ' '.join(palavras).upper()\n"


def cases(split):
    if split == "development":
        source = {
            key: {"function": key, "contract": row["contract"], "source": row["source"]}
            for key, row in _read_json(CORPUS)["cases"].items()
        }
    elif split in {"evaluation", "controls"}:
        source = _read_json(EVALUATION if split == "evaluation" else Path(__file__).with_name("experiment-controls.json"))
    else:
        raise ValueError("Conjunto de casos desconhecido.")
    return {
        key: {
            "function": row["function"],
            "contract": row["contract"],
            "files": {**BACKGROUND, ENTRY: row["source"] + POSTLUDE},
        }
        for key, row in source.items()
    }


def labels(split):
    if split == "evaluation":
        return _read_json(ORACLE)
    if split == "controls":
        return _read_json(Path(__file__).with_name("experiment-control-oracle.json"))
    if split != "development":
        raise ValueError("Conjunto de casos desconhecido.")
    return {
        key: {"verdict": "violated" if row["expected_findings"] else "satisfied", "lines": [2]}
        for key, row in _read_json(CORPUS)["cases"].items()
    }


def fixture_repository(repo: Path, files: dict[str, str], message: str) -> str:
    """Commit only in-process fixture text, independent of global Git config and hooks."""
    root = repo.resolve()
    paths = {}
    for name in files:
        path = (repo / name).resolve()
        if not path.is_relative_to(root):
            raise ValueError("Caminho fora da fixture.")
        if ".git" in (part.casefold() for part in path.relative_to(root).parts):
            raise ValueError("Caminho dentro de .git recusado.")
        paths[name] = path

    repo.mkdir()
    env = _environment()
    env.update(
        GIT_AUTHOR_DATE="2025-01-01T00:00:00Z",
        GIT_COMMITTER_DATE="2025-01-01T00:00:00Z",
    )

    executable = _git_executable()

    def git(*args, stdin=None):
        try:
            output = subprocess.check_output(
                [executable, "-C", str(repo), *args], env=env, input=stdin, timeout=30,
                stderr=subprocess.STDOUT if stdin is not None else subprocess.DEVNULL,
            )
            # update-index can report an ignored path and still exit successfully.
            # Without a silent staging step there is no proof of a complete index.
            if stdin is not None and output:
                raise ValueError("O Git não indexou todos os arquivos da fixture sintética.")
            return output.decode("utf-8").strip()
        except subprocess.SubprocessError:
            raise ValueError("O Git não concluiu a criação da fixture sintética.") from None

    git("init", "-q", "--template=", "--object-format=sha1")
    for name, source in files.items():
        path = paths[name]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(source.encode("utf-8"))
    # A fresh fixture already knows every path. Let Git rediscover names when
    # the volume might have folded their spelling, or a file sets Git rules.
    relative = [path.relative_to(root) for path in paths.values()]
    parts = {part for path in relative for part in path.parts}
    folded = {normalize("NFC", part).casefold() for part in parts}
    if len(folded) != len(parts):
        git("-c", "core.autocrlf=false", "add", "--", ".")
    elif folded & {".gitignore", ".gitattributes"}:
        literal = _RAW_PATHS if any(normalize("NFC", part) != part for part in parts) else ()
        git("-c", "core.autocrlf=false", *literal, "add", "--", ".")
    else:
        names = b"".join(os.fsencode(path.as_posix()) + b"\0" for path in relative)
        git("-c", "core.autocrlf=false", *_RAW_PATHS, "update-index", "--add", "-z", "--stdin", stdin=names)
    git(
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "-c",
        "core.hooksPath=",
        "commit",
        "-qm",
        message,
    )
    return git("rev-parse", "HEAD")


def case_repository(repo, inputs):
    return fixture_repository(
        repo, {f"{key}/{p}": s for key, case in inputs.items() for p, s in case["files"].items()}, PROTOCOL
    )
