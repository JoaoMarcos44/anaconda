"""Keep synthetic tests independent of the operator's environment."""
import os
import sys

import pytest


_INHERITED_PROVIDER_OVERRIDES = {
    "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_OAUTH_TOKEN",
    "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY",
    "CLAUDE_CODE_USE_MANTLE", "CLAUDE_CODE_USE_3P_AUTH", "ANACONDA_CLAUDE_AUTH_MODE",
    "ANACONDA_CLAUDE_CODE_SHA256", "ANACONDA_CODEX_SHA256", "OPENAI_API_KEY", "CODEX_API_KEY",
    "CODEX_ACCESS_TOKEN", "OPENAI_BASE_URL", "OPENAI_API_BASE", "CHATGPT_BASE_URL", "CODEX_CHATGPT_BASE_URL",
}


def pytest_make_parametrize_id(config, val, argname):
    """Keep large inputs out of test names and Windows' bounded PYTEST_CURRENT_TEST."""
    if isinstance(val, (str, bytes)) and len(val) > 2048:
        return f"{argname}-{len(val)}"
    return None


@pytest.fixture(scope="session", autouse=True)
def isolate_inherited_provider_overrides():
    # Inspect names only; explicit test overrides are applied after this fixture.
    for name in tuple(os.environ):
        if name.upper() in _INHERITED_PROVIDER_OVERRIDES:
            del os.environ[name]


@pytest.fixture(scope="session", autouse=True)
def isolate_git_environment():
    # Disposable repositories do not need background maintenance after each commit.
    with pytest.MonkeyPatch.context() as patch:
        for name in tuple(os.environ):
            if name.upper().startswith("GIT_"):
                patch.delenv(name)
        patch.setenv("GIT_CONFIG_NOSYSTEM", "1")
        patch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
        patch.setenv("GIT_TERMINAL_PROMPT", "0")
        patch.setenv("GIT_CONFIG_PARAMETERS", "'maintenance.auto=false'")  # also for Git before 2.31
        patch.setenv("GIT_CONFIG_COUNT", "1")
        patch.setenv("GIT_CONFIG_KEY_0", "maintenance.auto")
        patch.setenv("GIT_CONFIG_VALUE_0", "false")
        yield


@pytest.fixture(autouse=True)
def isolate_terminal_color_overrides(monkeypatch):
    # FORCE_COLOR/NO_COLOR from a dev shell or CI would flip theme.mode() and break plain-output tests.
    # Autouse fixtures also wrap unittest.TestCase methods under pytest.
    for name in ("FORCE_COLOR", "NO_COLOR"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def pin_interface_language(monkeypatch):
    # Assertions quote the source texts. The machine language must not change the result.
    monkeypatch.setenv("ANACONDA_LANG", "source")


@pytest.fixture(autouse=True)
def assume_provider_client_installed(monkeypatch):
    # Simulate an installed client to reach the confirmation step without depending on a local installation.
    monkeypatch.setattr("anaconda_harness.terminal.client_present", lambda provider: True)


@pytest.fixture(autouse=True)
def skip_when_bubblewrap_is_missing(monkeypatch):
    """Skip a test only when it starts the real Linux sandbox. CI installs Bubblewrap and stops if it is absent."""
    from anaconda_harness import sandbox_git

    program, command = sandbox_git._BWRAP, sandbox_git._linux_command
    if sys.platform != "linux" or os.path.lexists(program):
        return

    def linux_command(*args):
        if sandbox_git._BWRAP == program:  # a test about a missing or broken program sets another one
            pytest.skip(f"Install the bubblewrap package to run this test. {program} was not found.")
        return command(*args)

    monkeypatch.setattr(sandbox_git, "_linux_command", linux_command)


@pytest.fixture
def rich_tty(monkeypatch, request):
    """Make every stream look like a real terminal to ``theme.mode`` (rich mode, D1).

    Active as soon as it is requested: rich, no colour, 80 usable columns, Unicode glyphs.
    Call it to reconfigure (``rich_tty(color=True, width=40, unicode=False)``); the
    call returns the matching ``theme.Mode``. Indirect parametrization works too:
    ``@pytest.mark.parametrize("rich_tty", [{"width": 40}], indirect=True)``.
    With ``color=True`` the output is ANSI from prompt_toolkit's Vt100 writer.
    """
    from anaconda_harness import theme

    encodes_glyphs = theme._encodes_glyphs

    def activate(*, color: bool = False, width: int = 80, unicode: bool = True):
        monkeypatch.setattr(theme, "_is_tty", lambda stream: True)
        monkeypatch.setenv("TERM", "xterm")
        # The renderer leaves the last physical column unused on Windows.
        monkeypatch.setenv("COLUMNS", str(width + (sys.platform == "win32")))
        if color:
            monkeypatch.delenv("NO_COLOR", raising=False)
        else:
            monkeypatch.setenv("NO_COLOR", "1")
        # unicode=True keeps the real encoding check (capsys/StringIO accept every glyph).
        monkeypatch.setattr(theme, "_encodes_glyphs",
                            encodes_glyphs if unicode else (lambda stream: False))
        return theme.Mode(rich=True, color=color, unicode=unicode,
                          width=max(theme.MIN_WIDTH, min(width, theme.MAX_WIDTH)))

    activate(**getattr(request, "param", {}))
    return activate


@pytest.fixture(autouse=True)
def assume_npm_installed(monkeypatch, request):
    # The way to install a client starts with Node.js on a computer without npm.
    if request.module.__name__.rpartition(".")[2] != "test_first_run":
        monkeypatch.setattr("anaconda_harness.executables.node_step", lambda: "")
