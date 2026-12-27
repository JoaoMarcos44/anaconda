"""Check that the base installation includes a working SQLCipher driver."""
from contextlib import closing
from importlib.metadata import version
from pathlib import Path
import tomllib

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name


def test_sqlcipher_is_pinned_for_every_base_installation():
    path = Path(__file__).resolve().parents[1] / "pyproject.toml"
    project = tomllib.loads(path.read_text(encoding="utf-8"))["project"]
    dependencies = map(Requirement, project["dependencies"])
    drivers = [item for item in dependencies if canonicalize_name(item.name) == "sqlcipher3"]
    assert drivers == [Requirement("sqlcipher3==0.7.0")]
    crypto = [Requirement(dep) for dep in project["dependencies"] if canonicalize_name(Requirement(dep).name) == "pynacl"]
    assert crypto == [Requirement("PyNaCl==1.6.2")]


def test_installed_driver_reports_sqlcipher():
    from sqlcipher3 import dbapi2

    assert version("sqlcipher3") == "0.7.0"
    assert version("PyNaCl") == "1.6.2"
    with closing(dbapi2.connect(":memory:")) as db:
        engine, = db.execute("PRAGMA cipher_version").fetchone()
        assert engine.startswith("4.")
