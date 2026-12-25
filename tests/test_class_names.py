"""The names people use for the fault classes, in `/investigar`, `/classificar`, `/lentes` and `--lente`."""
from types import SimpleNamespace

import pytest

from anaconda_harness import classes, i18n, lens_ui, lenses, repository_actions


@pytest.mark.parametrize("written, target, lens", [
    ("sql injection", "CWE-89", "injecao"), ("SQL-Injection", "CWE-89", "injecao"), ("Injeção de SQL", "CWE-89", "injecao"),
    ("injeção", "injecao", "injecao"), ("SSRF", "CWE-918", "ssrf_xxe_redirect"), ("path traversal", "CWE-22", "caminho"),
    ("senhas", "segredos", "segredos"), ("Autenticação", "authn_sessao", None), ("csrf", "CWE-352", None),
    ("89", "CWE-89", "injecao"), ("cwe 89", "CWE-89", "injecao"), ("capec 66", "CAPEC-66", "injecao"), ("xss", "xss", None),
])
def test_common_names(written, target, lens):
    found = classes.resolver(written)
    assert (found.target, found.lens and found.lens.id) == (target, lens)


def test_every_name_is_plain_and_exists():
    for name, target in classes._NAMES.items():
        assert classes._plain(name) == name and classes.resolver(name).target == target, name


def test_catalog_ids_keep_their_meaning():
    for ident in classes._entries():
        assert classes.written(ident) == ident


@pytest.mark.parametrize("written", ["zzz", "a b c", "", " ", "sql injection now", "x" * 300, "\\x1b[31m"])
def test_unknown_names_are_refused(written):
    with pytest.raises(ValueError):
        classes.resolver(written)


def test_a_name_with_spaces_selects_the_lens(capsys):
    session = SimpleNamespace(lenses=())
    lens_ui.handle_investigate(session, "sql injection")
    assert session.lenses == ("injecao",) and "CWE-89" in capsys.readouterr().out
    lens_ui.handle_investigate(session, "path traversal detalhes")
    assert session.lenses == ("injecao",)  # reading a lens does not select it


def test_errors_say_what_to_do_next():
    session = SimpleNamespace(lenses=())
    with pytest.raises(ValueError, match="fora do catálogo: zzz. Use CWE-n.*sql injection.*família: authn_sessao"):
        lens_ui.handle_investigate(session, "zzz")
    with pytest.raises(ValueError, match="tem lente.*/investigar injeção. .*caso-criar"):
        lens_ui.handle_investigate(session, "injeção criar")
    with pytest.raises(ValueError, match="use /investigar ssrf"):
        lens_ui.handle_lenses(session, "ssrf")
    with pytest.raises(ValueError, match="Use /lentes, "):
        lens_ui.handle_lenses(session, "zzz")
    assert session.lenses == ()


def test_the_lens_option_takes_the_same_names():
    assert repository_actions._lens_ids(["sql injection", "89", "injecao", "ssrf"]) == ["injecao", "ssrf_xxe_redirect"]
    for value in ("xss", "zzz"):
        with pytest.raises(ValueError, match=f"Lente desconhecida: {value}. .*injecao, caminho"):
            repository_actions._lens_ids([value])


def test_english_shows_the_english_name_of_the_class(capsys):
    with i18n.using("en"):
        lens_ui.handle_investigate(SimpleNamespace(lenses=()), "CWE-89")
        assert all(i18n.tr(text) != text for item in lenses.load() for text in (item.title, item.summary))
    out = capsys.readouterr().out
    assert "SQL Command" in out and "Neutralização" not in out
