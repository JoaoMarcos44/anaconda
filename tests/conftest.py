"""Keep synthetic provider tests independent of the operator's environment."""
import os

import pytest


_INHERITED_PROVIDER_OVERRIDES = {
    "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_OAUTH_TOKEN",
    "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY",
    "CLAUDE_CODE_USE_MANTLE", "CLAUDE_CODE_USE_3P_AUTH", "ANACONDA_CLAUDE_AUTH_MODE",
    "ANACONDA_CLAUDE_CODE_SHA256", "ANACONDA_CODEX_SHA256", "OPENAI_API_KEY", "CODEX_API_KEY",
    "CODEX_ACCESS_TOKEN", "OPENAI_BASE_URL", "OPENAI_API_BASE", "CHATGPT_BASE_URL", "CODEX_CHATGPT_BASE_URL",
}


@pytest.fixture(scope="session", autouse=True)
def isolate_inherited_provider_overrides():
    # Inspect names only; explicit test overrides are applied after this fixture.
    for name in tuple(os.environ):
        if name.upper() in _INHERITED_PROVIDER_OVERRIDES:
            del os.environ[name]
