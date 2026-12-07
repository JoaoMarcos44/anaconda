"""Packaged synthetic inputs, separate scoring keys and deterministic Git fixtures."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess

from .local_tools import CORPUS, _read_json
from .snapshot import _git_executable


BASELINE = "2c0007a696e96576d6a0531c7712a424770b2e2f"
PROTOCOL = "anaconda-contracts-v1"
EVALUATION = Path(__file__).with_name("experiment-evaluation.json")
ORACLE = Path(__file__).with_name("experiment-oracle.json")
SCHEMA = Path(__file__).with_name("experiment-schema.json")
ENTRY = "calculo.py"
BACKGROUND = {
    "apoio.py": "def rotulo(numero):\n    return str(numero).rjust(3, '0')\n",
    "formatos.py": "def titulo(texto):\n    partes = texto.strip().split()\n    return ' '.join(partes)\n",
}
POSTLUDE = "\n\ndef nome_longo(texto):\n    palavras = texto.strip().split()\n    return ' '.join(palavras).upper()\n"


def digest(value):
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def cases(split):
    if split == "development":
        source = {
            key: {"function": key, "contract": row["contract"], "source": row["source"]}
            for key, row in _read_json(CORPUS)["cases"].items()
        }
    elif split == "evaluation":
        source = _read_json(EVALUATION)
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
    if split != "development":
        raise ValueError("Conjunto de casos desconhecido.")
    return {
        key: {"verdict": "violated" if row["expected_findings"] else "satisfied", "lines": [2]}
        for key, row in _read_json(CORPUS)["cases"].items()
    }


def fixture_repository(repo: Path, files: dict[str, str], message: str) -> str:
    """Commit only in-process fixture text, independent of global Git config and hooks."""
    repo.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_") and k.upper() != "EMAIL"}
    env.update(
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_TERMINAL_PROMPT="0",
        GIT_AUTHOR_DATE="2025-01-01T00:00:00Z",
        GIT_COMMITTER_DATE="2025-01-01T00:00:00Z",
    )

    def git(*args):
        try:
            return subprocess.check_output(
                [_git_executable(), "-C", str(repo), *args], env=env, text=True, timeout=30,
                stderr=subprocess.DEVNULL
            ).strip()
        except subprocess.SubprocessError:
            raise ValueError("O Git não concluiu a criação da fixture sintética.") from None

    git("init", "-q", "--template=", "--object-format=sha1")
    for name, source in files.items():
        path = repo / name
        if not path.resolve().is_relative_to(repo.resolve()):
            raise ValueError("Caminho fora da fixture.")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(source.encode("utf-8"))
    git("-c", "core.autocrlf=false", "add", "--", ".")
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
