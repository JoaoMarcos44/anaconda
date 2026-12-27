"""Validate the new Python modules in an implementation request."""
from __future__ import annotations

from contextlib import closing
import keyword
from pathlib import Path
import unicodedata

from . import engineering_context, lazy_re as re, snapshot
from .patching import Limits, _invalid_path, _protected
from .policy import ScopePolicy


def _module_names(paths: tuple[str, ...], *, existing: tuple[str, ...] = (),
                  required_targets: int = 0) -> tuple[set[str], set[str]]:
    """Check names and the test slot before touching either a new or an existing repository."""
    if len(paths) + required_targets >= Limits().max_files:
        raise ValueError("Módulos novos excedem o limite do patch, que também deve incluir um teste novo.")
    folded, uppercase = {p.casefold() for p in existing}, {p.upper() for p in existing}
    for path in paths:
        parts = path.split("/")
        name = parts[-1]
        stem = name[:-3] if name.endswith(".py") else ""
        invalid_chars = any(char in '<>|?*' or unicodedata.category(char) in {"Cc", "Cf", "Cs"} for char in path)
        reserved = any(re.fullmatch(r"(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", part)
                       for part in parts)
        if (_invalid_path(path) or invalid_chars or reserved or len(parts) < 2
                or any(part.startswith(".") for part in parts)
                or not stem.isidentifier() or keyword.iskeyword(stem) or engineering_context.is_test_path(path)
                or name.casefold() in {"test.py", "conftest.py"} or _protected(path)):
            raise ValueError(f"Módulo novo inválido ou protegido: {path!r}. Ele deve ser um arquivo .py em uma pasta do projeto, como src/desconto.py, e não pode ser um teste.")
        key, upper = path.casefold(), path.upper()
        if key in folded or upper in uppercase:
            raise ValueError(f"Módulo novo já existe ou colide com outro caminho: {path!r}.")
        folded.add(key)
        uppercase.add(upper)
    return folded, uppercase


def initial_modules(name: str, files: tuple[str, ...], paths: tuple[str, ...]) -> tuple[str, ...]:
    _module_names(paths, existing=files, required_targets=1)
    if any(path.rpartition("/")[0] != name for path in paths):
        raise ValueError(f"Crie os módulos adicionais diretamente em {name}/.")
    return tuple(sorted(paths))


def _new_modules(root: Path, location: Path, index: snapshot.Inventory, policy: ScopePolicy,
                 paths: tuple[str, ...]) -> tuple[str, ...]:
    if not paths:
        return ()
    folded, uppercase = _module_names(paths)
    for path in paths:
        parts = path.split("/")
        if index.scope != "." and not path.startswith(index.scope + "/"):
            raise ValueError(f"Módulo novo fora do escopo autorizado: {path!r}.")
        parent = path.rpartition("/")[0]
        if not policy.includes(path) or not any(item.startswith(parent + "/") for item in index.entries):
            raise ValueError(f"Diretório do módulo novo não está autorizado: {path!r}. Use uma pasta que já tem arquivos no último commit.")
        candidate = root / path
        try:
            resolved = candidate.resolve()
            parents = (root.joinpath(*parts[:i]) for i in range(1, len(parts)))
            linked = any(parent.is_symlink() or parent.is_junction() for parent in parents)
        except (OSError, RuntimeError):
            raise ValueError(f"Não foi possível verificar o módulo novo: {path!r}.") from None
        if (not resolved.is_relative_to(location) or linked or not candidate.parent.is_dir()
                or candidate.exists() or candidate.is_symlink()):
            raise ValueError(f"Módulo novo já existe ou está fora do diretório autorizado: {path!r}.")
    # HEAD can contain deleted, filtered or differently cased paths. Retain only the requested names.
    with closing(snapshot.tree_paths(root, index.commit, include_directories=True)) as names:
        for name in names:
            if name.casefold() in folded or name.upper() in uppercase:
                raise ValueError("Módulo novo já existe ou colide com outro caminho no commit base.")
    return tuple(sorted(paths))
