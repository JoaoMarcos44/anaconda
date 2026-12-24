"""A damaged database, a first use without the lock and look-alike names must not weaken local protections."""
import sqlite3
import subprocess
import unicodedata

import pytest
from review_ledger.models import LedgerError

from anaconda_harness import cli, ledger, snapshot, terminal
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.ledger_store import _store, damaged_database
from anaconda_harness.policy import ScopePolicy, policy_for, set_policy
from anaconda_harness.session_state import resume

DATABASE = "review-ledger.sqlite3"


@pytest.fixture
def project(tmp_path):
    repo = tmp_path / "projeto"
    fixture_repository(repo, {"src/a.py": "def soma(a, b):\n    return a + b\n"}, "base")
    return repo


def _status(repo):
    return subprocess.run(["git", "-C", str(repo), "status", "--short"], capture_output=True, text=True, check=True).stdout


def _damage(profile, kind):
    path = profile / DATABASE
    if kind == "text":
        path.write_text("isto não é um banco de dados", encoding="utf-8")
    elif kind == "truncated":
        path.write_bytes(path.read_bytes()[:6000])
    else:  # Keep the SQLite header and destroy the schema page.
        path.write_bytes(path.read_bytes()[:100] + b"\xff" * (path.stat().st_size - 100))


@pytest.mark.parametrize("kind", ["text", "truncated", "pages"])
def test_damaged_history_is_an_error_that_never_becomes_a_default_policy(project, tmp_path, kind):
    profile = tmp_path / "perfil"
    set_policy(profile, project, ["src"], ["src/a.py"], False)
    _damage(profile, kind)
    before = (profile / DATABASE).read_bytes()
    for read in (lambda: policy_for(profile, project), lambda: ledger.load(profile, "audit_" + "0" * 32),
                 lambda: resume(profile, project), lambda: set_policy(profile, project, ["."], [], True)):
        with pytest.raises(LedgerError) as caught:
            read()
        assert caught.value.code == "storage_corrupt" and DATABASE in str(caught.value)
    assert (profile / DATABASE).read_bytes() == before


def test_console_and_shell_report_a_damaged_history(project, tmp_path, monkeypatch, capsys):
    profile = tmp_path / "perfil"
    set_policy(profile, project, ["src"], [], True)
    _damage(profile, "text")
    state = terminal.Session(data_dir=profile, repo=project)
    for line in ("/historico", "/politica", "/analisar src"):
        with pytest.raises((LedgerError, ValueError), match="history is damaged"):
            state.execute(line)
    monkeypatch.chdir(project)
    (project / ".anaconda").mkdir()
    (project / ".anaconda" / DATABASE).write_text("lixo", encoding="utf-8")
    assert cli.main(["historico"]) == 1
    assert "history is damaged" in capsys.readouterr().err


def test_only_corruption_is_translated(tmp_path):
    for error in (sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.ProgrammingError):
        with pytest.raises(error), damaged_database(tmp_path):
            raise error("outro problema")


def test_first_store_use_keeps_the_default_folder_out_of_git(project):
    profile = project / ".anaconda"
    set_policy(profile, project, ["src"], [], False)
    assert (profile / ".gitignore").read_text("utf-8") == "*\n" and (profile / DATABASE).is_file()
    assert _status(project) == ""


def test_store_keeps_an_existing_gitignore(project):
    profile = project / ".anaconda"
    profile.mkdir()
    (profile / ".gitignore").write_text("# meu\n*\n", encoding="utf-8")
    with _store(profile).connect():
        pass
    assert (profile / ".gitignore").read_text("utf-8") == "# meu\n*\n"


@pytest.mark.parametrize("rule, path", [
    ("src/configuração", "src/configuração/x.py"), ("src/Privado", "src/privado/x.py"), ("SRC/A.PY", "src/a.py"),
    ("src/straße", "src/STRASSE/x.py"),
])
@pytest.mark.parametrize("form", ["NFC", "NFD"])
def test_a_denied_name_covers_its_other_spellings(rule, path, form):
    other = {"NFC": "NFD", "NFD": "NFC"}[form]
    policy = ScopePolicy(deny=(unicodedata.normalize(form, rule),))
    assert not policy.includes(unicodedata.normalize(other, path))
    assert not policy.includes(unicodedata.normalize(form, path))
    assert policy.includes("src/configuracao/x.py") and policy.includes("src/privados/x.py")


def test_an_allowed_name_stays_exact():
    policy = ScopePolicy(allow=("src/Aberto",))
    assert policy.includes("src/Aberto/x.py") and not policy.includes("src/aberto/x.py")


def test_denied_decomposed_directory_never_enters_the_inventory(tmp_path):
    repo = tmp_path / "repo"
    folder = unicodedata.normalize("NFD", "configuração")
    fixture_repository(repo, {f"{folder}/interno.py": "a = 1\n", "livre.py": "b = 2\n"}, "macOS")
    policy = ScopePolicy(deny=(unicodedata.normalize("NFC", folder),))
    index = snapshot.inventory(repo, ".", permits=policy.includes)
    assert list(index.entries) == ["livre.py"] and index.skipped["policy"] == 1


def test_portuguese_secret_files_are_skipped_like_the_english_ones(tmp_path):
    repo = tmp_path / "repo"
    hidden = ["senhas.py", "credenciais.py", "segredos/a.py", "app/chave_privada.py", "passwords.py"]
    visible = ["resenha.py", "chave.py", "validador_de_senha.py"]
    fixture_repository(repo, {path: "a = 1\n" for path in [*hidden, *visible]}, "nomes")
    index = snapshot.inventory(repo, ".")
    assert sorted(index.entries) == sorted(visible)
    assert index.skipped[snapshot.SECRET_NAME_SKIP] == len(hidden)


@pytest.mark.parametrize("name", ["senhas.yaml", "prod-senhas.json", "db_passwords.yaml", "api-keys.json", "chaves.toml"])
def test_secret_labels_block_a_cited_data_file(name):
    assert not snapshot._cited_data_path(name, [name], name)
    assert not snapshot._config_path(name, [name], name)
