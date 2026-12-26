"""One interface for the official clients that answer a prompt.

The isolation, the login, the event checks and the model identity stay in the module of each client. Here both clients
offer the same calls, so a caller picks one by name and does not need to know which one it got. Consent to send a
repository is checked by the caller, before any of these calls.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, ClassVar

from . import claude_code, codex
from .provenance import Reply, finish, invalid_reply
from .review import AUDIT_PROVIDERS, DESTINATIONS, checked_prompt, render_prompt


class Provider(ABC):
    name: ClassVar[str]
    label: ClassVar[str]
    needs_consent: ClassVar[bool]  # a question without any source also asks before it is sent
    reports_model: ClassVar[bool]  # an answer can name the model that produced it

    @property
    def destination(self) -> str:
        return DESTINATIONS[self.name]

    @property
    def client(self) -> str:
        """The name recorded in receipts and reports."""
        return AUDIT_PROVIDERS[self.name]

    @abstractmethod
    def installed_path(self) -> str | None:
        """Presence only. Each client checks its executable before a call."""

    @abstractmethod
    def capabilities(self) -> dict:
        """Describe transport behavior, independent of installation or account access."""

    @abstractmethod
    def require_audit(self) -> None:
        """Stop before sending when this client can never confirm the identity a formal audit needs."""

    def complete(self, prompt: str, model: str, *, authorized: bool, blue: bool = False, effort: str | None = None,
                 deadline: float | None = None, schema: Path | None = None) -> Reply:
        """Send one prompt and return a checked reply. The settings were validated by the caller."""
        prompt = checked_prompt(prompt)
        return finish(self._complete(prompt, model, authorized=authorized, blue=blue, effort=effort,
                                     deadline=deadline, schema=schema), model)

    def audit(self, files: dict[str, str], model: str, *, authorized: bool, blue: bool = False, **focus) -> Reply:
        """Send a formal audit. `focus` is what `audit_prompt` also receives."""
        return finish(self._audit(files, model, authorized=authorized, blue=blue, **focus), model)

    @abstractmethod
    def audit_prompt(self, files: dict[str, str], **focus) -> str:
        """The text that `audit` sends for these files."""

    @abstractmethod
    def _complete(self, prompt, model, *, authorized, blue, effort, deadline, schema) -> Reply: ...

    @abstractmethod
    def _audit(self, files, model, *, authorized, blue, **focus) -> Reply: ...


class Codex(Provider):
    name, label, needs_consent, reports_model = "codex", "Codex CLI", False, False

    def installed_path(self):
        return codex.installed_path()

    def capabilities(self):
        return {
            "conversation": {"supported": True, "identity_check": "unavailable",
                             "reason": "Codex does not confirm which model produced the answer."},
            "formal_audit": {"supported": False, "identity_check": "preflight",
                             "reason": "ANACONDA stops before sending because codex exec --json cannot verify model identity."},
        }

    def require_audit(self):
        codex.require_identity_transport()

    def audit_prompt(self, files, **focus):
        return render_prompt(files, **focus)

    def _complete(self, prompt, model, *, authorized, blue, effort, deadline, schema):
        execution: dict = {}
        chosen: dict[str, Any] = {"effort": effort, "deadline": deadline, "schema": schema}
        response = codex.complete(prompt, model, blue, execution=execution,
                                  **{key: value for key, value in chosen.items() if value is not None})
        if not isinstance(response, (tuple, list)) or len(response) != 2:
            raise invalid_reply(Reply(execution=execution))
        return Reply(*response, execution=execution)

    def _audit(self, files, model, *, authorized, blue, **focus):
        return codex.review(files, model, blue, **focus)


class ClaudeCode(Provider):
    """The caller checks the text because this client has no reply schema."""
    name, label, needs_consent, reports_model = "claude-code", "Claude Code", True, True

    def installed_path(self):
        return claude_code.installed_path()

    def capabilities(self):
        return {
            "conversation": {"supported": True, "identity_check": "response",
                             "reason": "ANACONDA checks model identity when the response includes it."},
            "formal_audit": {"supported": True, "identity_check": "response",
                             "reason": "The response must match the requested model and pass all review checks."},
        }

    def require_audit(self):
        return None

    def audit_prompt(self, files, **focus):
        return claude_code.audit_prompt(files, **focus)

    def _complete(self, prompt, model, *, authorized, blue, effort, deadline, schema):
        self._refuse(blue, effort)
        options = {} if deadline is None else {"deadline": deadline}
        return claude_code.complete(prompt, model, authorized=authorized, retries=claude_code.CHAT_RETRIES, **options)

    def _audit(self, files, model, *, authorized, blue, **focus):
        self._refuse(blue)
        return claude_code.review(files, model, authorized=authorized, **focus)

    @staticmethod
    def _refuse(blue, effort=None):
        if blue or effort is not None:  # never drop a choice of the user in silence
            raise ValueError("Claude Code does not take a reasoning level or a Codex access program.")


PROVIDERS: dict[str, Provider] = {provider.name: provider for provider in (Codex(), ClaudeCode())}


def get(name: str) -> Provider:
    try:
        return PROVIDERS[name]
    except KeyError:
        raise ValueError("Choose a provider from " + ", ".join(PROVIDERS) + ".") from None
