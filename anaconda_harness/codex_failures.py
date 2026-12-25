"""Why the Codex client failed, from the messages that it writes.

The messages were collected from codex-cli 0.180.0 with a local server that failed on purpose. The text of the provider can have
account data, so it is only compared here: neither the screen nor the records receive it.
"""
from __future__ import annotations

import re

from .executables import crashed, install_command
from .review import ProviderError

_KEPT = 16 * 1024
# `error` events with this text only say that the client is trying again, and the turn goes on.
RECONNECTING = re.compile(r"\s*reconnecting\b.{0,20}?\b(\d{1,3})\s*/\s*(\d{1,3})\b", re.IGNORECASE)
# "try again at 11:20 PM." and "try again at Dec 30th, 2026 12:25 PM."
_RESET = re.compile(r"try again at (?:([a-z]{3}) (\d{1,2})(?:st|nd|rd|th), (\d{4}) )?(\d{1,2}):(\d{2}) ([ap])m\b")
_MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
_REASONS = tuple((re.compile(pattern), kind, message) for pattern, kind, message in (
    (r"quota exceeded|insufficient_quota|billing_hard_limit", "usage_limit", "A cota da conta do Codex acabou. Confira o plano e os créditos da conta."),
    (r"401 unauthorized|(?:http|status) 401|invalid_api_key|token_expired|token_invalidated|refresh token|not logged in|sign in again|failed to deserialize cli auth", "authentication_rejected",
     "O provedor recusou a autenticação. Use /login entrar para renovar o login do Codex."),
    (r"model\b.{0,200}\b(?:is not supported|does not exist|not found|not available)|model_not_found|do(?:es)? not have access|403 forbidden|(?:http|status) 403|permission_denied", "access_rejected",
     "A conta não tem acesso a este modelo, ou ele não existe mais. Use /modelos para escolher outro."),
    (r"429 too many requests|(?:http|status) 429|rate_limit_exceeded|rate limit", "rate_limited", "O Codex recebeu pedidos demais em pouco tempo. Espere alguns minutos e tente de novo."),
    (r"safety[ _]refusal|content_policy_violation|safety_violation|request refused|request was blocked|flagged for possible|cyber_policy", "provider_refusal", "O provedor recusou este pedido por uma regra de segurança dele."),
    (r"context window|context_length_exceeded|ran out of room", "context_incomplete", "O pedido não coube na janela do modelo. Use /limpar para recomeçar a conversa ou diminua /orcamento."),
    (r"\b(?:http|status)\s*[:=]?\s*5\d\d\b|\b5\d\d\s+(?:internal server error|bad gateway|service unavailable|gateway timeout)\b|high demand|overloaded|at capacity|temporarily unavailable", "service_unavailable",
     "O serviço do Codex está sobrecarregado ou fora do ar. Espere alguns minutos e tente de novo."),
    (r"certificate|\btls\b|self[- ]signed", "network_error", "A conexão com o Codex falhou na conferência do certificado. Um antivírus ou o proxy da rede pode causar isso."),
    (r"stream disconnected|error sending request|connection (?:timed out|reset|refused|closed)|network is unreachable|name resolution|dns error|timed? ?out|failed to lookup|proxy", "network_error",
     "A conexão com o Codex caiu e não voltou. Confira a internet e tente de novo."),
))


def _reset_time(details: str) -> str:
    """`23:20`, or `2026-12-30 12:25` for another day, in the time of this computer. Nothing else of the message is kept."""
    if (match := _RESET.search(details)) is None:
        return ""
    month, day, year, hour, minute, half = match.groups()
    if int(hour) > 12 or int(minute) > 59 or month and month not in _MONTHS:
        return ""
    time = f"{int(hour) % 12 + (12 if half == 'p' else 0):02}:{minute}"
    return f"{year}-{_MONTHS.index(month) + 1:02}-{int(day):02} {time}" if month else time


def of_message(details: str, fallback: str) -> ProviderError:
    """The error for a message of the client. `fallback` starts the text when the reason is unknown."""
    details = " ".join(details[:_KEPT].casefold().replace("’", "'").split())
    if "usage limit" in details:
        when = _reset_time(details)
        if len(when) == 5:
            return ProviderError("usage_limit", f"Você atingiu o limite de uso do seu plano no Codex. Ele volta às {when}. Para continuar agora, use /provedor claude-code.")
        if when:
            return ProviderError("usage_limit", f"Você atingiu o limite de uso do seu plano no Codex. Ele volta em {when}. Para continuar agora, use /provedor claude-code.")
        return ProviderError("usage_limit", "Você atingiu o limite de uso do seu plano no Codex. Para continuar agora, use /provedor claude-code.")
    for pattern, kind, message in _REASONS:
        if pattern.search(details):
            return ProviderError(kind, message)
    return ProviderError("provider_error", fallback + " Confira codex --version, codex login status e o acesso ao modelo solicitado.")


def of_exit(code: int, output: str, newest: str = "") -> ProviderError:
    """The error for a client that ended before any answer, from what it wrote for the terminal."""
    details = output[-_KEPT:].casefold()
    if match := re.search(r"error loading config(?:uration|\.toml).{0,600}?config\.toml:(\d{1,7})", details, re.DOTALL):
        return ProviderError("client_config", f"O arquivo config.toml do Codex tem um erro na linha {match[1]}. Corrija esse arquivo e tente de novo.")
    if "error loading config" in details:
        return ProviderError("client_config", "O Codex não conseguiu ler o seu arquivo config.toml. Corrija esse arquivo e tente de novo.")
    if re.search(r"unknown feature flag|unexpected argument|unrecognized subcommand|invalid value .{0,80} for '", details):
        return ProviderError("client_outdated", f"Esta versão do Codex não aceita uma opção que o ANACONDA usa. Rode {install_command('Codex', newest)} em um terminal e tente de novo.")
    error = of_message(output, f"Codex terminou com código {code}.")
    return crashed("Codex", code, newest) or error if error.kind == "provider_error" else error
