"""Focused development requests and their local preview share one parser and summary."""
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from anaconda_harness import cli, console_ui, implementation, patch_ui, terminal
from anaconda_harness.commands import parse_command
from anaconda_harness.experiment_data import fixture_repository


@pytest.fixture
def project(tmp_path, monkeypatch):
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    fixture_repository(repo, {
        "src/cart.py": "from .tax import due\ndef price(): return due(99)\n",
        "src/tax.py": "def due(value): return value * 2\n",
        "src/loja antiga.py": "name = 'arquivo para teste'\n",
        "src/tests/test_cart.py": "def test_cart(): pass\n",
        "other/outside.py": "value = 3\n",
    }, "Loja")

    def reject(*args, **kwargs):
        pytest.fail("preview should not confirm, contact a provider, run tests or apply a patch")

    monkeypatch.setattr(console_ui, "ask", reject)
    monkeypatch.setattr(implementation, "send", reject)
    monkeypatch.setattr(implementation, "implement", reject)
    monkeypatch.setattr(implementation, "execute", reject)
    monkeypatch.setattr("socket.socket", reject)
    return repo, profile


def command_options(project):
    repo, profile = project
    return ["--repo", str(repo), "--scope", "src", "--ledger-dir", str(profile)]


@pytest.mark.parametrize(("verb", "repair"), [("implementar", "--corrigir"), ("implement", "--repair")])
@pytest.mark.parametrize("retry", [False, True])
def test_explicit_shell_implementation_with_authorization_keeps_its_command(tmp_path, monkeypatch, verb, repair, retry):
    calls = []
    monkeypatch.setattr(terminal, "session", lambda **kwargs: calls.append(kwargs) or 0)
    options = [f"{repair}=12abcdef"] if retry else []
    prefix = "--corrigir=12abcdef " if retry else ""
    assert cli.main(["--repo", str(tmp_path), "--scope", "src", "--authorized", verb, *options,
                     "Corrigir o bug no carrinho"]) == 0
    assert calls[0]["command"] == ("/implementar", prefix + "Corrigir o bug no carrinho")
    assert calls[0]["authorized"] is True


@pytest.mark.parametrize("verb", ["buscar", "search"])
def test_explicit_shell_search_keeps_language_and_batch(tmp_path, monkeypatch, verb):
    calls = []
    monkeypatch.setattr(terminal, "session", lambda **kwargs: calls.append(kwargs) or 0)
    assert cli.main(["--repo", str(tmp_path), "--scope", "src", verb, "--language=Python", "--batch=2",
                     "files related to cart"]) == 0
    assert calls[0]["command"] == ("/buscar", "--linguagem=Python --lote=2 files related to cart")


@pytest.mark.parametrize("text", ["implementar um recurso em src/cart.py", "buscar arquivos do carrinho",
                                  "search files related to cart"])
def test_single_argument_natural_request_remains_inferred(tmp_path, monkeypatch, text):
    calls = []
    monkeypatch.setattr(terminal, "session", lambda **kwargs: calls.append(kwargs) or 0)
    monkeypatch.setattr(console_ui, "interactive_terminal", lambda: False)
    assert cli.main(["--repo", str(tmp_path), "--scope", "src", "--authorized", text]) == 0
    assert calls[0]["command"] == ("_development", text)


@pytest.mark.parametrize(("text", "action"), [
    ("implementar um recurso em src/cart.py", "implement"),
    ("buscar arquivos do carrinho", "explore"),
    ("search files related to cart", "explore"),
])
def test_interactive_natural_request_remains_inferred(tmp_path, monkeypatch, text, action):
    from anaconda_harness import development_flow

    calls = []
    monkeypatch.setattr(development_flow, "handle_request",
                        lambda session, request, intent: calls.append((request, intent.action)))
    terminal.Session(repo=tmp_path, data_dir=tmp_path / "profile").execute(text)
    assert calls == [(text, action)]


def test_authorized_inferred_implementation_stays_a_local_preview(project, monkeypatch, capsys):
    monkeypatch.setattr(console_ui, "interactive_terminal", lambda: False)
    assert cli.main([*command_options(project), "--authorized", "implementar um recurso em src/cart.py"]) == 0
    assert "Nothing was sent" in capsys.readouterr().out
    assert not project[1].exists()


@pytest.mark.parametrize("english", [False, True])
@pytest.mark.parametrize("text", ['"zero" com  espaços e --testes=literal', "Corrigir o bug no carrinho"])
def test_preview_binds_repeatable_options_without_changing_request(project, monkeypatch, capsys, english, text):
    repo, profile = project
    calls = []

    def prepare(location, scope, data_dir, request, tests, **options):
        calls.append((request, tests, options))
        return SimpleNamespace(root=repo, location=repo, commit="b" * 40, bytes=90, estimated_tokens=23,
                               preview=options["preview"], repair=None,
                               targets=options["target_paths"], new_files=options["new_files"],
                               neighbors=("src/tax.py",), suggested_tests=("src/tests/test_cart.py",), withheld=(), excerpts={}, kind="", has_python=True, out_of_reach=False,
                               tests=tests, mapping=("src/cart.py", "src/tax.py"), policy=SimpleNamespace(allow_send=True))

    monkeypatch.setattr(implementation, "prepare", prepare)
    verb, preview, target, new = (("implement", "--preview", "--target", "--new-file") if english
                                  else ("implementar", "--previa", "--alvo", "--novo"))
    assert cli.main([*command_options(project), verb, preview, target, "src/cart.py", new, "src/rate.py",
                     target, "src/loja antiga.py", "--tests", "src/tests/test_cart.py", text]) == 0
    assert calls == [(text, ("src/tests/test_cart.py",), {
        "target_paths": ("src/cart.py", "src/loja antiga.py"), "new_files": ("src/rate.py",),
        "preview": True, "include_config": False})]
    output = capsys.readouterr().out
    assert "Local implementation preview" in output and "Nothing was sent" in output
    assert "src/tax.py" in output and "src/rate.py" in output and not profile.exists()


@pytest.mark.parametrize("rich", [False, True])
def test_local_plan_lists_actual_dependencies_and_tests_without_disclosing_code(project, request, capsys, rich):
    if rich:
        request.getfixturevalue("rich_tty")(width=100)
    repo, profile = project
    session = terminal.Session(repo=repo, scope="src", data_dir=profile)
    session.execute("/implementar --previa --alvo=src/cart.py Somar a taxa uma vez")
    output = " ".join(capsys.readouterr().out.split())
    for part in ("Local implementation preview", "src/cart.py", "Supporting signatures", "src/tax.py", "Suggested tests",
                 "src/tests/test_cart.py", "Nothing was sent"):
        assert part in output
    assert "outside.py" not in output and "return due" not in output and "def due" not in output
    assert not profile.exists()


def test_preview_never_submits_even_with_authorized_and_explicit_new_module(project, capsys):
    repo, profile = project
    assert cli.main([*command_options(project), "--authorized", "implementar", "--previa",
                     "--novo=src/discount.py", "Calcular desconto por quantidade"]) == 0
    output = capsys.readouterr().out
    assert "src/discount.py" in output and "Nothing was sent" in output
    assert not (repo / "src/discount.py").exists() and not profile.exists()


@pytest.mark.parametrize("args", [
    ["--novo=src/x.py", "ajuda"], ["--alvo=src/cart.py", "modelos"], ["--previa", "texto"],
    ["implementar", "--novo=src/a.py", "incluir taxa"],
    ["implementar", "--alvo=src/cart.py", "incluir taxa"],
    ["implementar", "--previa", "--alvo=", "incluir taxa"],
    ["implementar", "--previa", "--alvo", 'src/cart.py" --novo=src/private.py', "incluir taxa"],
])
def test_invalid_or_unauthorized_options_fail_before_preparation(project, monkeypatch, capsys, args):
    monkeypatch.setattr(implementation, "prepare", lambda *a, **k: pytest.fail("unexpected prepare"))
    assert cli.main([*command_options(project), *args]) == 1
    assert capsys.readouterr().err and not project[1].exists()


@pytest.mark.parametrize("line", [
    "--previ --alvo=src/cart.py request", "--alvo= request", '--novo="src/broken.py request',
    "--alvo", "--alvo  ", '--alvo "src/broken.py request', "--previa", "--previa --novo=src/new.py", "--testes=src/test.py --novo= X",
])
def test_malformed_flags_cannot_become_a_prompt(line):
    with pytest.raises(ValueError):
        patch_ui._request_options(line)


def test_console_preserves_raw_request_and_quoted_targets():
    options = patch_ui._request_options(
        '--testes=src/tests/test_cart.py --alvo="src/loja antiga.py" --previa --novo=src/rate.py '
        '--tests=src/tests/test_tax.py   preserve  "a  b"\n  and --alvo=literal'
    )
    assert options.target_paths == ("src/loja antiga.py",) and options.new_files == ("src/rate.py",)
    assert options.tests == ("src/tests/test_cart.py", "src/tests/test_tax.py")
    assert options.preview and options.request == '  preserve  "a  b"\n  and --alvo=literal'


def test_windows_relative_paths_work_from_both_interfaces(project, capsys):
    request = r"Preserve o literal \n no texto."
    paths = patch_ui._request_options(
        r'--alvo=".\src\loja antiga.py" --novo=src\new.py --testes=.\src\tests\test_cart.py ' + request)
    assert paths.target_paths == ("src/loja antiga.py",)
    assert paths.new_files == ("src/new.py",)
    assert paths.tests == ("src/tests/test_cart.py",)
    assert paths.request == request
    assert cli.main([*command_options(project), "implementar", "--previa", "--alvo", r".\src\cart.py",
                     "--novo", r"src\new.py", "--testes", r".\src\tests\test_cart.py", request]) == 0
    output = capsys.readouterr().out
    assert all(path in output for path in ("src/cart.py", "src/new.py", "src/tests/test_cart.py"))


@pytest.mark.parametrize("path", [r"..\src\cart.py", r"src\..\src\cart.py", r"C:\src\cart.py", r"\src\cart.py"])
def test_windows_paths_do_not_allow_parent_or_root_paths(project, path):
    assert cli.main([*command_options(project), "implementar", "--previa", "--alvo", path, "Ajustar"]) != 0


@pytest.mark.parametrize("rich", [False, True])
def test_empty_patch_history_explains_how_to_request_a_patch_in_english(project, request, capsys, rich):
    if rich:
        request.getfixturevalue("rich_tty")(width=100)
    repo, profile = project
    terminal.Session(repo=repo, data_dir=profile).execute("/patches")
    output = " ".join(capsys.readouterr().out.split())
    assert "No patches" in output and "/implement TEXT" in output
    assert not profile.exists()


@pytest.mark.parametrize("answer", ["yes", "YES", "sim"])
@pytest.mark.parametrize("test_only", [False, True])
def test_patch_confirmation_requires_affirmative_and_exact_short_id(monkeypatch, answer, test_only):
    patch_id = "patch_" + "a" * 32
    prompts = []
    answers = iter([answer, implementation.short_id(patch_id)])
    monkeypatch.setattr(patch_ui, "_interactive", lambda: True)
    monkeypatch.setattr(console_ui, "ask", lambda prompt: prompts.append(prompt) or next(answers))

    patch_ui._confirm_application(SimpleNamespace(reviewed=None), patch_id, test_only=test_only)

    assert len(prompts) == 2
    assert "Review the diff above" in prompts[0] and "Enter cancels" in prompts[0]
    assert "disposable" in prompts[0] if test_only else "apply" in prompts[0]
    assert "short patch ID" in prompts[1]


@pytest.mark.parametrize("answer", ["", "y", "sure", "no", "não"])
def test_patch_confirmation_rejects_non_affirmative_answers(monkeypatch, answer):
    calls = []
    monkeypatch.setattr(patch_ui, "_interactive", lambda: True)
    monkeypatch.setattr(console_ui, "ask", lambda prompt: calls.append(prompt) or answer)
    with pytest.raises(patch_ui.Cancelled):
        patch_ui._confirm_application(SimpleNamespace(reviewed=None), "patch_" + "a" * 32)
    assert len(calls) == 1


def test_patch_confirmation_rejects_incorrect_short_id_after_yes(monkeypatch):
    answers = iter(["yes", "bbbbbbbb"])
    monkeypatch.setattr(patch_ui, "_interactive", lambda: True)
    monkeypatch.setattr(console_ui, "ask", lambda prompt: next(answers))
    with pytest.raises(ValueError, match="short patch ID"):
        patch_ui._confirm_application(SimpleNamespace(reviewed=None), "patch_" + "a" * 32)


@pytest.mark.parametrize("answer", ["yes", "sim"])
def test_send_confirmation_accepts_english_and_existing_affirmative(project, monkeypatch, answer):
    repo, profile = project
    preparation = SimpleNamespace(root=repo, location=repo, commit="b" * 40, bytes=90, estimated_tokens=23,
                                  preview=False, repair=None,
                                  targets=("src/cart.py",), new_files=(), neighbors=(), suggested_tests=(), withheld=(), excerpts={}, kind="", has_python=True, out_of_reach=False,
                                  tests=(), mapping=("src/cart.py",), policy=SimpleNamespace(allow_send=True))
    result = SimpleNamespace(patch_id="patch_" + "a" * 32, state="VALIDADO", response=None,
                             reasons=(), diff="", tests=None)
    sent, prompts = [], []
    monkeypatch.setattr(implementation, "prepare", lambda *a, **k: preparation)
    monkeypatch.setattr(implementation, "implement", lambda *a, **k: sent.append(a) or result)
    monkeypatch.setattr(patch_ui, "_working", lambda label: nullcontext())
    monkeypatch.setattr(console_ui, "ask", lambda prompt: prompts.append(prompt) or answer)

    session = terminal.Session(repo=repo, scope="src", data_dir=profile)
    session.execute("/implement --target=src/cart.py Handle empty orders")

    assert len(sent) == 1
    assert "Type yes" in prompts[0] and "Enter cancels" in prompts[0]


@pytest.mark.parametrize(("command", "canonical"), [
    ("/create shop", "/criar"), ("/implement request", "/implementar"),
    ("/test abcdef12", "/testar"), ("/apply abcdef12", "/aplicar"),
    ("/discard abcdef12", "/descartar"),
])
def test_english_actions_in_workflow_messages_are_valid_aliases(command, canonical):
    assert parse_command(command)[0] == canonical
