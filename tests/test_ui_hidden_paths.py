"""Localize hidden-path markers on screen without changing technical values."""
from types import SimpleNamespace

import pytest

from anaconda_harness import console_hints, console_ui, i18n, patch_kind, patch_ui, privacy, terminal_views, theme


_PRIVATE_PATH = "synthetic-opaque-path"
_PUBLIC_REPOSITORY = "Alvos"  # A public name that is also a translatable interface label.
_PUBLIC_SCOPE = "public/scope"
_TECHNICAL_MARKER = "[caminho oculto]"
_LANGUAGES = [("en", "[path hidden]"), ("pt", _TECHNICAL_MARKER), ("source", _TECHNICAL_MARKER)]


@pytest.fixture
def masked_path(monkeypatch):
    monkeypatch.setattr(privacy, "path_token", lambda path: path == _PRIVATE_PATH)


def _preparation(root, location):
    return SimpleNamespace(
        root=root, location=location, commit="synthetic-commit", targets=(), tests=(),
        suggested_tests=(), new_files=(), neighbors=(), excerpts={}, withheld=(), mapping=(),
        bytes=0, estimated_tokens=0, kind=patch_kind.CHANGE, has_python=True, preview=True,
        out_of_reach=False, repair=None, policy=SimpleNamespace(allow_send=True),
    )


@pytest.mark.parametrize("language,marker", _LANGUAGES)
@pytest.mark.parametrize("hidden_field", ["root", "location"])
@pytest.mark.parametrize("rich", [False, True], ids=["plain", "rich"])
def test_implementation_preview_localizes_only_the_hidden_path(
        masked_path, request, capsys, language, marker, hidden_field, rich):
    if rich:
        request.getfixturevalue("rich_tty")
    root = _PRIVATE_PATH if hidden_field == "root" else _PUBLIC_REPOSITORY
    location = _PRIVATE_PATH if hidden_field == "location" else _PUBLIC_SCOPE
    session = SimpleNamespace(provider="codex", model="synthetic-model", effort=None)

    with i18n.using(language):
        labels = {"root": i18n.tr("Repository"), "location": i18n.tr("Authorized directory")}
        assert patch_ui.offer_patch(session, _preparation(root, location)) is None
    output = capsys.readouterr().out

    hidden_line = next(line for line in output.splitlines() if labels[hidden_field] in line)
    other = "location" if hidden_field == "root" else "root"
    public_line = next(line for line in output.splitlines() if labels[other] in line)
    assert marker in hidden_line and output.count(marker) == 1
    assert (_PUBLIC_SCOPE if other == "location" else _PUBLIC_REPOSITORY) in public_line
    assert _PRIVATE_PATH not in output


@pytest.mark.parametrize("language,marker", _LANGUAGES)
@pytest.mark.parametrize("hidden_field", ["root", "scope"])
def test_tui_header_localizes_only_the_hidden_path(masked_path, language, marker, hidden_field):
    mode = theme.Mode(rich=True, color=False, unicode=True, width=120)
    output = SimpleNamespace(get_size=lambda: SimpleNamespace(rows=24))
    ui = SimpleNamespace(_mode=lambda: mode, _inset=lambda: "", _width=lambda: 120, _output=output)
    root = _PRIVATE_PATH if hidden_field == "root" else _PUBLIC_REPOSITORY
    scope = _PRIVATE_PATH if hidden_field == "scope" else _PUBLIC_SCOPE

    with i18n.using(language):
        context = console_ui._ConsoleUI._context_values(ui, root, scope, "synthetic-model", None)
        fragments = console_ui._ConsoleUI._context_header(ui, mode, context, None)
    shown = "".join(text for _, text in fragments)

    assert shown.count(marker) == 1 and _PRIVATE_PATH not in shown
    assert (_PUBLIC_SCOPE if hidden_field == "root" else _PUBLIC_REPOSITORY) in shown


@pytest.mark.parametrize("language,_marker", _LANGUAGES)
def test_welcome_and_scope_localize_the_marker_but_keep_literal_names(masked_path, language, _marker):
    mode = theme.Mode(rich=True, color=False, unicode=True, width=80)
    with i18n.using(language):
        assert console_hints.welcome_path(_PRIVATE_PATH, 40, mode) == _marker
        assert terminal_views._scope_field(_PRIVATE_PATH).value == _marker
        for path in (_PUBLIC_REPOSITORY, _TECHNICAL_MARKER, "Total"):
            assert console_hints.welcome_path(path, 40, mode) == path
            assert terminal_views._scope_field(path).value == path


@pytest.mark.parametrize("language,_marker", _LANGUAGES)
def test_technical_paths_stay_unchanged_by_interface_language(masked_path, language, _marker):
    original = {"repository": _PRIVATE_PATH, "paths": [_PUBLIC_REPOSITORY, {"scope": _PUBLIC_SCOPE}]}
    expected = {"repository": _TECHNICAL_MARKER, "paths": [_PUBLIC_REPOSITORY, {"scope": _PUBLIC_SCOPE}]}

    with i18n.using(language):
        assert privacy.display_path(_PRIVATE_PATH) == _TECHNICAL_MARKER
        assert privacy.display_path(_PUBLIC_REPOSITORY) == _PUBLIC_REPOSITORY
        assert privacy.display_path(_PUBLIC_SCOPE) == _PUBLIC_SCOPE
        assert privacy.public_preview(original) == expected
    assert original["repository"] == _PRIVATE_PATH
