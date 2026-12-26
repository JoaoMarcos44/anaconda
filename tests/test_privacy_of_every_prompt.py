"""Whatever the command, no prompt carries a line of a file with a possible secret."""
import io
from contextlib import redirect_stderr, redirect_stdout

import pytest

from anaconda_harness import codex, console_ui, terminal
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.prompt_privacy import SensitivePrompt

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

SEND, LOCAL, PRIVATE = "send", "local", "privacidade"
NO_MATCH = "No match in the files searched"


def scenarios(place: str):
    """The same inputs must exercise both the blocked file and the usable remainder of the project."""
    large = place in {"a file above the capture limit", "a file above the excerpt limit"}
    dependency = place in {"the dependency", "a comment", "a docstring", "a signature", "two copies in a large scope"} or large
    target = place == "the target"
    config = place == "the configuration"
    both_languages = place == "TypeScript"
    # Sources outside a whole-project capture can still be requested explicitly.
    project = SEND if large or config or place == "two copies in a large scope" else PRIVATE
    folder = PRIVATE if target or (dependency and not large) else SEND
    if place == "a file name":
        folder = "privacidade: [caminho oculto]"
    a, b = PRIVATE if target else SEND, PRIVATE if dependency else SEND
    slice_error = "após a verificação de privacidade" if dependency else "Linha de fatiamento fora do arquivo"
    config_change = "não têm código que possa ser enviado" if config else "O arquivo citado não mudou"
    refactor = "Choose a number from the list" if both_languages else (NO_MATCH if target else SEND)
    return [
        ("o que faz cobrar()?", PRIVATE if dependency or target or place == "a test" else SEND),
        ("quem chama cobrar()?", SEND),
        ("quais testes cobrem cobrar()?", SEND),
        ("compare cobrar() com `vender`", PRIVATE if dependency or target else SEND),
        ("explique loja/b.py", b),
        ("o que faz vender() em loja/a.py?", a),
        ("explique o projeto", project),
        ("explique web/a.ts", SEND if both_languages else "O arquivo web/a.ts não está no último commit"),
        ("veja pyproject.toml e cfg/app.yaml", PRIVATE if config else SEND),
        ('File "loja/b.py", line 5, in cobrar\nValueError', b),
        ("/auditar", codex.ProviderError),
        ("/implementar mudar vender", PRIVATE if place == "a file name" else SEND),
        ("/implementar --alvo=loja/a.py mudar vender", a),
        ("/implementar --alvo=loja/b.py mudar cobrar", b),
        ("/escopo loja", LOCAL),
        ("explique esta pasta", folder),
        ("/auditar", codex.ProviderError),
        ("/escopo loja/b.py", LOCAL),
        ("explique este arquivo", b),
        ("/fatiar 4", slice_error),
        ("o que faz esta linha?", b),
        ("/fatiar off", LOCAL),
        ("/escopo .", LOCAL),
        (f"minha chave é {KEY}, está certa?", SensitivePrompt),
        (f"/implementar trocar {KEY} por outra", SensitivePrompt),
        ("e agora?", project),
        ("/compactar keep 0", LOCAL),
        ("continue", project),
        ("revise o último commit", SEND),
        ("o que mudou em loja/b.py no último commit?", b),
        ("o que mudou em cobrar() nos últimos 3 commits?", SEND),
        ("revise minhas mudanças", SEND),
        ("revise minha branch", "O commit atual não tem nada além de"),
        ("o que mudou em cfg/app.yaml no último commit?", config_change),
        ("corrija cobrar() no arquivo loja/b.py", b),
        ("melhore o arquivo loja/a.py", a),
        ("onde fica cobrar()?", NO_MATCH if dependency else LOCAL),
        ("leia loja/b.py e explique", b),
        ("quais os riscos do arquivo loja/b.py?", b),
        ("leia loja/b.py", LOCAL),
        ("refatore a função vender", refactor),
        # Creation switches the active repository. All previous steps must inspect the original project.
        ("/criar soma2 Somar dois números", SEND),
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
    for command, expected in scenarios(place):
        screen = io.StringIO()
        before = len(sent)
        with redirect_stdout(screen), redirect_stderr(screen):
            if expected == SEND or expected == LOCAL:
                session.execute(command)
            elif expected is codex.ProviderError:
                with pytest.raises(codex.ProviderError) as error:
                    session.execute(command)
                assert error.value.kind == "model_unverified" and error.value.execution["provider_calls"] == 0
                assert KEY not in str(error.value)
            elif expected is SensitivePrompt:
                with pytest.raises(SensitivePrompt) as error:
                    session.execute(command)
                assert KEY not in str(error.value) and not session.failed_line
            else:
                with pytest.raises(ValueError) as error:
                    session.execute(command)
                assert expected in str(error.value) and KEY not in str(error.value)
        assert len(sent) == before + int(expected == SEND), command
        assert all(KEY not in prompt for prompt in sent), command
        assert KEY not in screen.getvalue(), command
        assert KEY not in repr((session.chat.history, session.transcript, session.last_answer, session.failed_line))
    assert sent, "nenhum comando chegou ao provedor: o teste não provou nada"
    for path in (tmp_path / "perfil").rglob("*"):
        assert KEY not in path.name
        if path.is_file():
            data = path.read_bytes()
            for encoding in ("utf-8", "utf-16-le", "utf-16-be"):
                assert KEY.encode(encoding) not in data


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
