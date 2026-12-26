"""Local receipts derived from official client metadata, independent of model-written text."""
from dataclasses import dataclass, field
import hashlib
import hmac
import re
from uuid import UUID, uuid4

from .integrity import digest
from .privacy import display_path
from .prompt_privacy import sensitive
from .provider_usage import TOKEN_FIELDS
from .review import MAX_REPLY_BYTES, ProviderError, valid_model_id


@dataclass
class Reply:
    text: str = ""
    usage: dict | None = None
    execution: dict = field(default_factory=dict)


def begin(provider, model, configuration):
    return {"client": provider, "requested_model": model, "reported_model": None,
            "invocation_id": str(uuid4()), "provider_session_id": None,
            "configuration_sha256": digest(configuration), "identity_status": "unreported"}


def session(execution, value):
    if value is None:
        return
    try:
        observed = str(UUID(value)) if isinstance(value, str) else ""
    except ValueError:
        observed = ""
    if not observed or execution.get("provider_session_id") not in (None, observed):
        raise ProviderError("session_mismatch", "A CLI informou uma sessão inválida ou conflitante.")
    execution["provider_session_id"] = observed


def identity(requested, reported):
    if not isinstance(reported, str) or not reported or display_path(reported) != reported:
        return "unreported"
    return "matched" if requested == reported else "mismatch"


# Client output is untrusted even when a transport or offline fixture wraps it in
# Reply or ProviderError. Receipts contain measurements and IDs, never arbitrary
# provider fields such as prompts, account details or diagnostics.
_COUNTS = (
    "provider_calls", "elapsed_ms", "duration_ms", "duration_api_ms",
    "observed_plugins_count", "observed_skills_count", "observed_mcp_servers_count",
)
_LABELS = (
    "client", "configuration_scope", "requested_reasoning_effort", "cli_version",
    "auth_method", "auth_provider", "auth_preference", "observed_plan", "observed_permission_mode",
    "identity_status", "evaluation_status", "phase",
)


def _counters(values, names):
    if not isinstance(values, dict):
        return {}
    return {key: values[key] for key in names if type(values.get(key)) is int and values[key] >= 0}


def measured_usage(usage):
    return _counters(usage, (*TOKEN_FIELDS, "cache_write_input_tokens", "reasoning_output_tokens")) or None


EXECUTION_ID_FIELDS = ("invocation_id", "provider_session_id")


def valid_execution_id(value: object) -> bool:
    return type(value) is str and re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", value) is not None


def adapter_metrics(values) -> dict:
    if not isinstance(values, dict):
        return {}
    clean = _counters(values, _COUNTS)
    for key in _LABELS:
        value = values.get(key)
        if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", value) and not sensitive(value):
            clean[key] = value
    if valid_model_id(values.get("requested_model")):
        clean["requested_model"] = values["requested_model"]
    if "reported_model" in values:
        observed = values["reported_model"]
        clean["reported_model"] = observed if valid_model_id(observed) else None
    if values.get("usage_source") in ("assistant_message", "result"):
        clean["usage_source"] = values["usage_source"]
    for key in EXECUTION_ID_FIELDS:
        value = values.get(key)
        if valid_execution_id(value):
            clean[key] = value
        elif key in values:
            clean[key] = None
    for key in ("binary_sha256", "configuration_sha256", "prompt_sha256", "response_sha256"):
        value = values.get(key)
        if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value):
            clean[key] = value
    for key in ("logged_in", "auth_route_compatible"):
        if type(values.get(key)) is bool:
            clean[key] = values[key]
    cost = values.get("estimated_cost_usd")
    if type(cost) in (int, float) and 0 <= cost < 1e15:
        clean["estimated_cost_usd"] = cost
    if "usage" in values:
        clean["usage"] = measured_usage(values["usage"])
    if "hook_events" in values:
        clean["hook_events"] = _counters(values["hook_events"], ("hook_started", "hook_progress", "hook_response"))
    names = values.get("isolation_env")
    if isinstance(names, list):
        clean["isolation_env"] = [name for name in names if isinstance(name, str)
                                  and re.fullmatch(r"CLAUDE_CODE_DISABLE_[A-Z_]{1,60}", name)]
    return clean


def billing_metrics(execution):
    """Keep the source of partial counters even when the reply cannot be used."""
    if not isinstance(execution, dict):
        return {}
    return adapter_metrics({k: execution.get(k) for k in ("provider_calls", "estimated_cost_usd", "usage_source")})


def _rejection(reply, kind, message):
    # An unusable response may already have been billed. Never endorse its identity or retain diagnostics.
    error = ProviderError(kind, message, usage=measured_usage(reply.usage))
    error.execution = billing_metrics(getattr(reply, "execution", None))
    return error


def invalid_reply(reply=None):
    return _rejection(reply if isinstance(reply, Reply) else Reply(), "invalid_response",
                      "O cliente oficial devolveu uma resposta vazia, inválida ou grande demais.")


def finish(reply, requested):
    if not isinstance(reply, Reply) or not isinstance(getattr(reply, "execution", None), dict):
        raise invalid_reply(reply)
    try:
        raw = reply.text.encode("utf-8") if type(reply.text) is str and len(reply.text) <= MAX_REPLY_BYTES else b""
    except UnicodeError:
        raw = b""
    if not raw or len(raw) > MAX_REPLY_BYTES or reply.text.isspace():
        raise invalid_reply(reply)
    actual = hashlib.sha256(raw).hexdigest()
    previous = reply.execution.get("response_sha256")
    if previous is not None and (not isinstance(previous, str) or not previous.isascii() or not hmac.compare_digest(previous, actual)):
        raise _rejection(reply, "integrity_mismatch", "O texto recebido diverge do digest do recibo da execução.")
    if reply.execution.get("requested_model", requested) != requested:
        raise _rejection(reply, "model_mismatch", "O recibo pertence a uma solicitação de modelo diferente.")
    observed = reply.execution.get("reported_model")
    reply.usage = measured_usage(reply.usage)
    reply.execution = adapter_metrics(reply.execution)
    state = identity(requested, reply.execution.get("reported_model"))
    reply.execution.update(identity_status=state, response_sha256=actual,
                           evaluation_status="verified" if state == "matched" else "inconclusive")
    if observed is not None and reply.execution["reported_model"] is None:
        error = ProviderError("model_unverified", "Identificador de modelo inválido.", usage=reply.usage)
        error.execution = reply.execution
        raise error
    return reply


def require_identity(requested, execution):
    state = identity(requested, execution.get("reported_model"))
    if state != "matched":
        kind = "model_mismatch" if state == "mismatch" else "model_unverified"
        raise ProviderError(kind, "Avaliação inconclusiva. A identidade do modelo solicitado não foi confirmada pela CLI.")


def failure_category(kind):
    if kind in {"integrity_mismatch", "binary_integrity"}:
        return "integrity"
    if kind in {"model_mismatch", "model_unverified", "session_mismatch"}:
        return "identity"
    if kind in {"authentication_missing", "authentication_rejected"}:
        return "authentication"
    if kind in {"access_rejected", "unavailable_or_unauthorized"}:
        return "authorization"
    if kind == "permission_denied":
        return "permission"
    if kind == "unexpected_tool":
        return "unexpected_tool"
    if kind == "context_incomplete":
        return "incomplete_context"
    if kind == "provider_refusal":
        return "safety_refusal"
    if kind in {"rate_limited", "rate_limit", "usage_limit"}:
        return "usage_limit"
    if kind in {"incomplete_response", "invalid_response", "unexpected_output", "output_limit"}:
        return "incomplete_response"
    if kind == "interrupted":
        return "cancelled"
    return "infrastructure"


def evidence_reference(report):
    """The finding-to-audit relationship already stored by Hermes identifies each occurrence."""
    run = report.get("provider_execution")
    if not isinstance(run, dict) or not run.get("invocation_id"):
        # Historical claim graphs keep the same leaves and externally recorded root.
        return None
    return {"audit_id": report["audit_id"], "attempt_id": report.get("attempt_id"), "commit": report["commit"],
            "provider": report["provider"], "requested_model": report["model"], "reported_model": run.get("reported_model"),
            "session_id": run.get("provider_session_id"), "invocation_id": run.get("invocation_id"),
            "configuration_sha256": run.get("configuration_sha256"),
            "request_configuration_sha256": run.get("request_configuration_sha256"), "response_sha256": run.get("response_sha256"),
            "binary_sha256": run.get("binary_sha256"), "identity_status": run.get("identity_status", "unreported")}
