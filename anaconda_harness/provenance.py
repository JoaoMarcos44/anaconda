"""Local receipts derived from official client metadata, independent of model-written text."""
from dataclasses import dataclass, field
import hashlib
import hmac
from uuid import UUID, uuid4

from .integrity import digest
from .privacy import display_path
from .review import MAX_REPLY_BYTES, ProviderError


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


def finish(reply, requested):
    try:
        raw = reply.text.encode("utf-8") if isinstance(reply.text, str) and len(reply.text) <= MAX_REPLY_BYTES else b""
    except UnicodeError:
        raw = b""
    if len(raw) > MAX_REPLY_BYTES or not raw.strip():
        raise ProviderError("invalid_response", "O cliente oficial devolveu uma resposta vazia, inválida ou grande demais.")
    actual = hashlib.sha256(raw).hexdigest()
    previous = reply.execution.get("response_sha256")
    if previous is not None and (not isinstance(previous, str) or not previous.isascii() or not hmac.compare_digest(previous, actual)):
        raise ProviderError("integrity_mismatch", "O texto recebido diverge do digest do recibo da execução.")
    if reply.execution.get("requested_model", requested) != requested:
        raise ProviderError("model_mismatch", "O recibo pertence a uma solicitação de modelo diferente.")
    state = identity(requested, reply.execution.get("reported_model"))
    reply.execution.update(identity_status=state, response_sha256=actual,
                           evaluation_status="verified" if state == "matched" else "inconclusive")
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
