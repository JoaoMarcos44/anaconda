"""Outside the console, a message names the step as the shell takes it."""
from types import SimpleNamespace

import pytest

from anaconda_harness import cli, i18n, shell_hints
from anaconda_harness.commands import COMMANDS, ENGLISH_HELP, PORTUGUESE_NAMES, command_name, parse_command
from anaconda_harness.display import human_error
from anaconda_harness.experiment_data import fixture_repository


@pytest.mark.parametrize("text, shown", [
    ("Próximo passo: /testar 130cb45d, /aplicar 130cb45d ou /descartar 130cb45d", "Próximo passo: anaconda testar 130cb45d, anaconda aplicar 130cb45d ou anaconda descartar 130cb45d"),
    ("Consulte /patches.", "Consulte anaconda patches."), ("Use /read PATH to inspect a file.", "Use anaconda read PATH to inspect a file."), ("(ou /historico)", "(ou anaconda historico)"),
    ("Use /escopo . e pergunte de novo.", "Use --scope . e pergunte de novo."), ("Confira /indexar e /escopo.", "Confira anaconda indexar e --scope."), ("Ajuste /orcamento antes de enviar.", "Ajuste --budget-bytes antes de enviar."),
    ("Use /orcamento prever TEXTO.", "Use anaconda orcamento prever TEXTO."), ("Use /budget tokens TEXT.", "Use anaconda budget tokens TEXT."), ("selecione com /modelo ID", "selecione com --model ID"),
])
def test_a_command_of_the_console_becomes_what_the_shell_takes(text, shown):
    assert shell_hints.spelled(text) == shown and shell_hints.shown(text) == text
    with shell_hints.active():
        assert shell_hints.shown(text) == shown
    assert shell_hints.shown(text) == text


@pytest.mark.parametrize("text", [
    "Use /clear keep N in the interactive console.", "No console, digite /ler.", "Digite /mais.", "veja https://site.org/ler", "src/ler e ./ler", "/ler/x.py", "C:/ler", "/nada", "a/ler", "/ler.py", "<b>x</ler>", "", "/", "sem barra", "~/repo",
])
def test_anything_else_stays_as_it_is(text):
    assert shell_hints.spelled(text) == text


@pytest.mark.parametrize("in_arguments", [True, False])
def test_a_folder_with_the_name_of_a_command_is_a_folder(monkeypatch, in_arguments):
    # Changing the process-wide os.name breaks pathlib and the test runner on Windows.
    path = SimpleNamespace(exists=lambda value: not in_arguments and value == "/repo")
    argv = ["anaconda", "--repo", "/repo", "indexar"] if in_arguments else ["anaconda", "indexar"]
    monkeypatch.setattr(shell_hints, "os", SimpleNamespace(name="posix", path=path))
    monkeypatch.setattr(shell_hints, "sys", SimpleNamespace(argv=argv))
    assert shell_hints.spelled("Repositório: /repo. Consulte /patches.") == "Repositório: /repo. Consulte anaconda patches."


def test_every_name_that_is_shown_works_in_the_shell():
    for name in {*COMMANDS, *PORTUGUESE_NAMES.values(), *ENGLISH_HELP}:
        spelled = shell_hints.spelled(f"Use {name}")
        if spelled.startswith("Use anaconda "):
            assert (parse_command(spelled.removeprefix("Use anaconda ")) or ("",))[0] == command_name(name), name


@pytest.mark.parametrize("words, expected", [
    (["effort", "invalid"], "anaconda effort ID [LEVEL] or anaconda effort N [LEVEL]"),
    (["effort", "2", "high", "extra"], "anaconda effort ID [LEVEL] or anaconda effort N [LEVEL]"),
    (["model", "gpt-example", "high", "extra"], "anaconda --console --model ID [--effort LEVEL]"),
    (["model", "2"], "anaconda --console models"),
])
def test_one_shot_model_errors_suggest_a_command_that_can_use_the_selection(
        words, expected, tmp_path, monkeypatch, capsys):
    from anaconda_harness import codex_models, terminal

    monkeypatch.setenv(i18n.ENVIRONMENT, "en")
    monkeypatch.setattr(codex_models, "catalog", lambda: pytest.fail("unexpected model lookup"))
    monkeypatch.setattr(terminal.Session, "ask", lambda *_: pytest.fail("unexpected question"))
    profile = tmp_path / "profile"
    assert cli.main(["--ledger-dir", str(profile), "--format", "text", *words]) == 1
    error = capsys.readouterr().err
    assert expected in error
    assert "--effort ID" not in error and "--effort N" not in error and "--model N" not in error
    assert not profile.exists()


def test_long_text_is_fast():
    import time
    start = time.perf_counter()
    for text in ("/" * 200_000, "/a" * 100_000, " /ler" * 40_000, "/ler " * 40_000, "/" + "a" * 200_000, "/ler" + "-" * 200_000):
        shell_hints.spelled(text)
    assert time.perf_counter() - start < 2


@pytest.mark.parametrize("language, words, message", [
    ("pt", ["ler", "nada.py"], "Arquivo indisponível no escopo permitido. Use anaconda indexar para listar os arquivos."),
    ("pt", ["ler", "src"], "src/ é uma pasta. Arquivos dela: src/a.py, src/b.py. Abra um com anaconda ler CAMINHO."),
    ("en", ["read", "src"], "src/ is a folder. Its files: src/a.py, src/b.py. Open one with anaconda read PATH."),
    ("pt", ["ler", "src/novo.py"], "O arquivo src/novo.py está na pasta, mas não no último commit, de onde sai a leitura. Faça o commit dele e tente de novo."),
    ("pt", ["ler", "src/foto.png"], "Arquivo indisponível no escopo permitido. Use anaconda indexar para listar os arquivos."),
    ("pt", ["ler", "src/a.py:90"], "A linha 90 passa do fim do arquivo: a última é a 1."), ("pt", ["status"], "Use anaconda estado ID_DO_ACHADO. Veja anaconda achados."),
    ("en", ["status"], "Use anaconda status FINDING_ID. See anaconda findings."), ("pt", ["escopo", "nada"], "O caminho nada não existe no último commit. Use anaconda indexar para listar os arquivos."),
    ("pt", ["orcamento", "prever"], "Use anaconda orcamento prever TEXTO."), ("pt", ["--plan", "--authorized"], "A operação solicitada exige --repo. Na pasta do projeto, acrescente --repo . --scope . --authorized."),
])
def test_the_errors_of_one_command(tmp_path, monkeypatch, capsys, language, words, message):
    fixture_repository(tmp_path / "repo", {"src/a.py": "x = 1\n", "src/b.py": "y = 1\n"}, "Base")
    (tmp_path / "repo/src/novo.py").write_text("z = 1\n", encoding="utf-8")
    (tmp_path / "repo/src/foto.png").write_bytes(b"\x89PNG")
    monkeypatch.chdir(tmp_path / "repo")
    monkeypatch.setenv(i18n.ENVIRONMENT, language)
    assert cli.main(words) == 1
    assert capsys.readouterr().err.strip() == f"ANACONDA: {message}"


def test_the_notes_of_one_command(tmp_path, monkeypatch, capsys):
    fixture_repository(tmp_path / "repo", {"src/a.py": "x = 1\n"}, "Base")
    monkeypatch.chdir(tmp_path / "repo")
    monkeypatch.setenv(i18n.ENVIRONMENT, "pt")
    assert cli.main(["casos"]) == 0 and "Crie um com anaconda investigar CLASSE criar ou anaconda caso-criar ARQUIVO_JSON." in capsys.readouterr().out
    assert cli.main(["ajuda", "patches"]) == 0 and "Exemplo: /patches PATCH_ID (no terminal: anaconda patches PATCH_ID)" in capsys.readouterr().out
    assert "Use /ler" in human_error("Use /ler CAMINHO.", console=True)
