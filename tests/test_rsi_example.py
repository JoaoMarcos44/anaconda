"""The editable RSI example is a small, safe-to-create benchmark dataset."""
import ast
import importlib.util
import json
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

import pytest

from anaconda_harness import rsi_example


SCRIPT = Path(__file__).resolve().parents[1] / "benchmarks" / "ab_contexto.py"
_SPEC = importlib.util.spec_from_file_location("ab_contexto_example", SCRIPT)
ab = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(ab)

ERROR = "Não foi possível criar o exemplo. Escolha uma pasta nova com pai existente."


@pytest.mark.parametrize("name", ["conjunto com espaços", "exemplo ação 漢字"])
def test_example_loads_with_a_function_and_dependency(tmp_path, name):
    parent = tmp_path / "pasta com acentos ç"
    parent.mkdir()
    folder = parent / name

    assert rsi_example.create_example(folder) is None
    for filename in ("casos.jsonl", "gabarito.jsonl"):
        raw = (folder / filename).read_bytes()
        assert raw.endswith(b"\n") and not raw.endswith((b"\n\n", b"\r\n"))
        assert len(raw.splitlines()) == 1
        assert isinstance(json.loads(raw.decode("utf-8")), dict)

    case, = ab.load_cases(folder)
    assert case.language == "python" and len(case.files) == 2
    assert case.target_file in case.files and case.target_symbol and case.defect and case.relevant
    assert any(ord(character) > 127 for character in case.query)
    for filename, source in case.files.items():
        portable = PurePosixPath(filename)
        assert not portable.is_absolute() and "\\" not in filename and ".." not in portable.parts
        assert filename.endswith(".py")
        ast.parse(source)
    target = ast.parse(case.files[case.target_file])
    assert any(isinstance(node, ast.FunctionDef) and node.name == case.target_symbol for node in target.body)
    imports = [node for node in target.body if isinstance(node, ast.ImportFrom)]
    assert any(
        f"{node.module}.py" in case.files
        and any(isinstance(other, ast.FunctionDef) and other.name == alias.name
                for alias in node.names for other in ast.parse(case.files[f"{node.module}.py"]).body)
        for node in imports
    )
    assert {filename for filename, _ in case.essential} == set(case.files)
    for filename, number in case.essential | case.relevant:
        lines = case.files[filename].splitlines()
        assert 1 <= number <= len(lines) and lines[number - 1].strip()
    expected = {folder / "casos.jsonl", folder / "gabarito.jsonl"}
    expected.update(folder / "casos" / case.id / filename for filename in case.files)
    assert {path for path in folder.rglob("*") if path.is_file()} == expected


@pytest.mark.parametrize("kind", ["empty", "filled", "file"])
def test_existing_destination_is_never_modified(tmp_path, kind):
    folder = tmp_path / "nome privado"
    if kind == "file":
        folder.write_bytes(b"arquivo de outra pessoa")
    else:
        folder.mkdir()
        if kind == "filled":
            (folder / "existente.txt").write_bytes(b"conteudo de outra pessoa")
    before = folder.read_bytes() if kind == "file" else {p.name: p.read_bytes() for p in folder.iterdir()}

    with pytest.raises(ValueError) as caught:
        rsi_example.create_example(folder)
    assert str(caught.value) == ERROR
    after = folder.read_bytes() if kind == "file" else {p.name: p.read_bytes() for p in folder.iterdir()}
    assert after == before


@pytest.mark.parametrize("dangling", [False, True])
def test_existing_link_is_never_replaced(tmp_path, dangling):
    target = tmp_path / "other"
    if not dangling:
        target.mkdir()
        (target / "existing.txt").write_bytes(b"other")
    folder = tmp_path / "link"
    try:
        folder.symlink_to(target, target_is_directory=True)
    except (NotImplementedError, OSError):
        pytest.skip("creating symlinks is not permitted on this system")
    with pytest.raises(ValueError) as caught:
        rsi_example.create_example(folder)
    assert str(caught.value) == ERROR and folder.is_symlink()
    assert not target.exists() if dangling else (target / "existing.txt").read_bytes() == b"other"


def test_missing_parent_is_not_created_or_exposed(tmp_path):
    parent = tmp_path / "nome privado"
    with pytest.raises(ValueError) as caught:
        rsi_example.create_example(parent / "exemplo")
    assert str(caught.value) == ERROR and not parent.exists()


def test_reparse_directory_is_refused_before_creating_contents(tmp_path, monkeypatch):
    folder = tmp_path / "example"
    original_lstat = Path.lstat

    def reparse(path):
        info = original_lstat(path)
        if path == folder:
            return SimpleNamespace(st_mode=info.st_mode, st_dev=info.st_dev, st_ino=info.st_ino,
                                   st_file_attributes=getattr(info, "st_file_attributes", 0) | 0x400)
        return info

    with monkeypatch.context() as patch:
        patch.setattr(Path, "lstat", reparse)
        with pytest.raises(ValueError) as caught:
            rsi_example.create_example(folder)
    assert str(caught.value) == ERROR
    assert folder.is_dir() and not list(folder.iterdir())


def test_directory_replacement_stops_before_creating_more_contents(tmp_path, monkeypatch):
    folder, moved = tmp_path / "example", tmp_path / "moved"
    original_mkdir = Path.mkdir

    def replace(path, *args, **kwargs):
        original_mkdir(path, *args, **kwargs)
        if path == folder / "casos":
            folder.rename(moved)
            original_mkdir(folder)
            original_mkdir(folder / "casos")
            (folder / "foreign.txt").write_text("conteúdo alheio", encoding="utf-8")

    monkeypatch.setattr(Path, "mkdir", replace)
    with pytest.raises(ValueError) as caught:
        rsi_example.create_example(folder)
    assert str(caught.value) == ERROR
    assert {path.name for path in folder.iterdir()} == {"casos", "foreign.txt"}
    assert not list((folder / "casos").iterdir())
    assert (folder / "foreign.txt").read_text(encoding="utf-8") == "conteúdo alheio"
    assert moved.is_dir()


@pytest.mark.parametrize("interrupted", [False, True])
def test_failed_write_cleans_only_the_new_example(tmp_path, monkeypatch, interrupted):
    folder = tmp_path / "nome privado"
    original_open = Path.open

    class FailingStream:
        def __init__(self, stream):
            self.stream = stream

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return self.stream.__exit__(*args)

        def fileno(self):
            return self.stream.fileno()

        def write(self, _text):
            if interrupted:
                raise KeyboardInterrupt()
            raise OSError("nome privado em erro sintético")

    def fail(path, mode="r", *args, **kwargs):
        stream = original_open(path, mode, *args, **kwargs)
        return FailingStream(stream) if path.name == "gabarito.jsonl" and mode == "x" else stream

    monkeypatch.setattr(Path, "open", fail)
    with pytest.raises(KeyboardInterrupt if interrupted else ValueError) as caught:
        rsi_example.create_example(folder)
    if not interrupted:
        assert str(caught.value) == ERROR
    assert not folder.exists()


def test_concurrent_file_collision_keeps_the_other_file(tmp_path, monkeypatch):
    folder = tmp_path / "example"
    original_open = Path.open

    def collide(path, mode="r", *args, **kwargs):
        if path.name == "gabarito.jsonl" and mode == "x":
            with original_open(path, "x", encoding="utf-8") as stream:
                stream.write("conteúdo alheio")
        return original_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", collide)
    with pytest.raises(ValueError) as caught:
        rsi_example.create_example(folder)
    assert str(caught.value) == ERROR
    assert {path.name for path in folder.iterdir()} == {"gabarito.jsonl"}
    assert (folder / "gabarito.jsonl").read_text(encoding="utf-8") == "conteúdo alheio"


def test_concurrent_replacement_of_a_created_file_is_not_deleted(tmp_path, monkeypatch):
    folder = tmp_path / "example"
    original_open = Path.open

    def replace(path, mode="r", *args, **kwargs):
        if path.name == "gabarito.jsonl" and mode == "x":
            replacement = folder / "foreign.tmp"
            replacement.write_text("conteúdo alheio", encoding="utf-8")
            replacement.replace(folder / "casos.jsonl")
            raise OSError("nome privado em erro sintético")
        return original_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", replace)
    with pytest.raises(ValueError) as caught:
        rsi_example.create_example(folder)
    assert str(caught.value) == ERROR
    assert {path.name for path in folder.iterdir()} == {"casos.jsonl"}
    assert (folder / "casos.jsonl").read_text(encoding="utf-8") == "conteúdo alheio"


def test_concurrent_replacement_of_the_directory_is_not_deleted(tmp_path, monkeypatch):
    folder = tmp_path / "example"
    moved = tmp_path / "moved"
    original_open = Path.open

    def replace(path, mode="r", *args, **kwargs):
        if path.name == "gabarito.jsonl" and mode == "x":
            folder.rename(moved)
            folder.mkdir()
            (folder / "foreign.txt").write_text("conteúdo alheio", encoding="utf-8")
            raise OSError("nome privado em erro sintético")
        return original_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", replace)
    with pytest.raises(ValueError) as caught:
        rsi_example.create_example(folder)
    assert str(caught.value) == ERROR
    assert (folder / "foreign.txt").read_text(encoding="utf-8") == "conteúdo alheio"
    assert moved.is_dir()
