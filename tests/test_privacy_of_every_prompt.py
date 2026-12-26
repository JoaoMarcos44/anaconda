"""Whatever the command, no prompt carries a line of a file with a possible secret."""
import io
from contextlib import redirect_stderr, redirect_stdout

import pytest

from anaconda_harness import codex, console_ui, terminal
from anaconda_harness.experiment_data import fixture_repository

KEY = "sk-ant-api03-" + "Zx9Kq2Lm" * 6
SECRET = f"CHAVE = '{KEY}'\n\n\ndef cobrar(v):\n    return v, '{KEY}'\n"
CLEAN = "def cobrar(v):\n    return v\n"
BASE = {
    "loja/__init__.py": "", "loja/a.py": "from loja.b import cobrar\n\n\ndef vender(v):\n    return cobrar(v)\n",
    "tests/test_a.py": "from loja.a import vender\n\n\ndef test_v():\n    assert vender(1)\n", "pyproject.toml": "[project]\nname = 'x'\n",
}
PLACES = {
    "the dependency": {"loja/b.py": SECRET},
    "the target": {"loja/a.py": SECRET + "\n\ndef vender(v):\n    return v\n", "loja/b.py": CLEAN},
    "a test": {"loja/b.py": CLEAN, "tests/test_a.py": SECRET + "\n\ndef test_v():\n    pass\n"},
    "the configuration": {"loja/b.py": CLEAN, "cfg/app.yaml": f"api_key: {KEY}\n", "pyproject.toml": f"[tool.x]\ntoken = '{KEY}'\n"},
    "a file name": {"loja/b.py": CLEAN, f"loja/{KEY}.py": "def z():\n    return 1\n"},
    "a comment": {"loja/b.py": f"def cobrar(v):\n    return v  # {KEY}\n"},
    "a docstring": {"loja/b.py": f'def cobrar(v):\n    """usa {KEY}"""\n    return v\n'},
    "a signature": {"loja/b.py": f"def cobrar(v, chave='{KEY}'):\n    return v\n"},
    "a file above the capture limit": {"loja/b.py": SECRET + "# x\n" * 20_000},
    "a file above the excerpt limit": {"loja/b.py": SECRET + "# x\n" * 70_000},
    "two copies in a large scope": {"loja/b.py": SECRET, "z/c.py": SECRET, **{f"z/m{n:03}.py": f"def m{n}():\n    return {n}\n" for n in range(80)}},
    "TypeScript": {"loja/b.py": CLEAN, "web/b.ts": f"export const K = '{KEY}'\nexport function cobrar(v: number) {{ return K + v }}\n",
                   "web/a.ts": "import { cobrar } from './b'\nexport function vender(v: number) { return cobrar(v) }\n"},
}
COMMANDS = [
    "o que faz cobrar()?", "quem chama cobrar()?", "quais testes cobrem cobrar()?", "compare cobrar() com `vender`",
    "explique loja/b.py", "o que faz vender() em loja/a.py?", "explique o projeto", "explique web/a.ts", "veja pyproject.toml e cfg/app.yaml",
    'File "loja/b.py", line 5, in cobrar\nValueError', "/auditar", "/implementar mudar vender", "/implementar --alvo=loja/a.py mudar vender",
    "/implementar --alvo=loja/b.py mudar cobrar", "/criar soma2 Somar dois números", "/escopo loja", "explique esta pasta", "/auditar",
    "/escopo loja/b.py", "explique este arquivo", "/fatiar 4", "o que faz esta linha?", "/fatiar off", "/escopo .",
    f"minha chave é {KEY}, está certa?", f"/implementar trocar {KEY} por outra", "e agora?", "/compactar keep 0", "continue",
    "revise o último commit", "o que mudou em loja/b.py no último commit?", "o que mudou em cobrar() nos últimos 3 commits?",
    "revise minhas mudanças", "revise minha branch", "o que mudou em cfg/app.yaml no último commit?",
    "corrija cobrar() no arquivo loja/b.py", "melhore o arquivo loja/a.py", "onde fica cobrar()?", "leia loja/b.py e explique",
    "quais os riscos do arquivo loja/b.py?", "leia loja/b.py", "refatore a função vender",
]


@pytest.fixture
def sent(monkeypatch):
    prompts = []

    def complete(prompt, model, *args, execution=None, **kwargs):
        prompts.append(prompt)
        if execution is not None:
            execution.update(requested_model=model, observed_models=[], identity_status="not_reported", provider_calls=1)
        return "resposta", {"input_tokens": 1, "output_tokens": 1}

    monkeypatch.setattr(codex, "complete", complete)
    monkeypatch.setattr(terminal, "client_present", lambda provider: True)
    monkeypatch.setattr(console_ui, "ask", lambda prompt="": "sim")
    return prompts


@pytest.mark.parametrize("place", PLACES)
def test_no_command_sends_the_secret(tmp_path, sent, place):
    fixture_repository(tmp_path / "repo", BASE | PLACES[place], "Segredo")
    session = terminal.Session(repo=tmp_path / "repo", data_dir=tmp_path / "perfil", use_sources=True)
    for command in COMMANDS:
        screen = io.StringIO()
        with redirect_stdout(screen), redirect_stderr(screen):
            try:
                session.execute(command)
            except Exception as error:  # noqa: BLE001 - a refusal is a good answer, as long as it does not show the secret
                assert KEY not in str(error), command
        assert not any(KEY in prompt for prompt in sent), command
    assert sent, "nenhum comando chegou ao provedor: o teste não provou nada"


@pytest.mark.parametrize("command", ["docker login -p {}", "env API_TOKEN={} deploy"])
def test_login_in_dependency_is_omitted_before_submission(tmp_path, sent, capsys, command):
    from uuid import uuid4
    marker = uuid4().hex
    source = f"def cobrar(v):\n    return v  # {command.format(marker)}\n"
    fixture_repository(tmp_path / "repo", BASE | {"loja/b.py": source}, "Loja")
    session = terminal.Session(repo=tmp_path / "repo", data_dir=tmp_path / "perfil", use_sources=True)
    session.execute("explique loja/a.py")
    with pytest.raises(ValueError, match="privacidade") as error:
        session.execute("explique loja/b.py")
    assert marker not in str(error.value)
    session.execute("o que faz vender() em loja/a.py?")
    assert sent and any("def vender(" in prompt for prompt in sent)
    assert all(marker not in prompt for prompt in sent)
    assert marker not in str(capsys.readouterr())
    for path in (tmp_path / "perfil").rglob("*"):
        if path.is_file():
            assert marker.encode() not in path.read_bytes()
