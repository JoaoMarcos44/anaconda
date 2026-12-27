"""Create a small editable example for the offline context benchmark."""
import json
import os
from pathlib import Path
import stat


_ERROR = "Não foi possível criar o exemplo. Escolha uma pasta nova com pai existente."
_ID = "exemplo-python"
_SOURCES = {
    "calculo.py": "from desconto import aplicar_desconto\n\n\ndef calcular_total(valor):\n    return aplicar_desconto(valor)\n",
    "desconto.py": "def aplicar_desconto(valor):\n    return valor * 0.9\n",
}
_CASE = {
    "id": _ID,
    "language": "python",
    "files": list(_SOURCES),
    "query": "Por que a função calcular_total em calculo.py aplica desconto a valores negativos?",
    "target": {"file": "calculo.py", "symbol": "calcular_total"},
}
_ORACLE = {
    "id": _ID,
    "defeito": "O desconto é aplicado mesmo quando o valor é negativo.",
    "essenciais": {"calculo.py": [1, 4, 5], "desconto.py": [1, 2]},
    "relevantes": {"calculo.py": [1, 4, 5], "desconto.py": [1, 2]},
}


def _identity(info):
    return info.st_dev, info.st_ino


def _same(path, identity):
    try:
        return _identity(path.lstat()) == identity
    except OSError:
        return False


def _plain_directory(info):
    return stat.S_ISDIR(info.st_mode) and not (
        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    )


def _owned_parents(path, directories):
    for parent, identity in directories:
        if path.is_relative_to(parent):
            try:
                info = parent.lstat()
            except OSError:
                return False
            if not _plain_directory(info) or _identity(info) != identity:
                return False
    return True


def _cleanup(files, directories):
    for path, identity in reversed(files):
        try:
            if _owned_parents(path, directories) and _same(path, identity):
                path.unlink()
        except OSError:
            pass
    for path, identity in reversed(directories):
        try:
            if _owned_parents(path, directories):
                path.rmdir()
        except OSError:
            pass


def create_example(folder: Path) -> None:
    """Create an example only at a new path whose parent already exists."""
    data = {f"casos/{_ID}/{name}": text for name, text in _SOURCES.items()}
    data["casos.jsonl"] = json.dumps(_CASE, ensure_ascii=False) + "\n"
    data["gabarito.jsonl"] = json.dumps(_ORACLE, ensure_ascii=False) + "\n"
    _write_dataset(folder, data)


def _write_dataset(folder: Path, data: dict[str, str]) -> None:
    """Write built-in examples exclusively, tracking each new directory and file for cleanup."""
    from .rsi_cases import _portable

    if not data or not all(_portable(name) for name in data):
        raise ValueError(_ERROR)
    parents = {folder / parent for name in data for parent in Path(name).parents}
    directories, files = [], []
    try:
        for directory in sorted(parents, key=lambda path: (len(path.parts), path)):
            if not _owned_parents(directory, directories):
                raise OSError
            directory.mkdir(mode=0o700)
            info = directory.lstat()
            if not _plain_directory(info):
                raise OSError
            directories.append((directory, _identity(info)))
            if not _owned_parents(directory, directories):
                raise OSError

        for name, text in data.items():
            path = folder / name
            if not _owned_parents(path, directories):
                raise OSError
            with path.open("x", encoding="utf-8", newline="\n") as stream:
                identity = _identity(os.fstat(stream.fileno()))
                files.append((path, identity))
                if not _owned_parents(path, directories):
                    raise OSError
                stream.write(text)
            if not _owned_parents(path, directories) or not _same(path, identity):
                raise OSError
    except BaseException as error:
        _cleanup(files, directories)
        if isinstance(error, OSError):
            raise ValueError(_ERROR) from None
        raise
