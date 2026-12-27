"""Operator-directed investigations in the existing local Hermes profile.

This module only records context and references. It never reads source contents,
starts a review, or grants permission to send data to a provider.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import unicodedata
from uuid import uuid4

from . import hypothesis, ledger_schema, moved_profile, policy, session_state, snapshot
from .encrypted_fields import active, seal, unseal
from .path_spelling import directory_scope
from .inspection import OutsideAuthorizedDirectory, _current_key, check_report_paths
from .integrity import BROKEN_EVIDENCE, LOCAL_METHODS
from .ledger import _has_table, _missing, _store, load, recent_attempts
from .ledger_store import _object
from .privacy import display_path, path_token
from .prompt_privacy import SensitivePrompt, check, sensitive, sensitive_entry


MAX_RECORD_BYTES = 256 * 1024
MAX_REVISIONS = 1024
MAX_LINKS = 256
MAX_ITEMS = 128
METRICS = ("prompt_bytes", "source_bytes", "analyzed_bytes", "attempts", "provider_calls",
           "elapsed_ms", "input_tokens", "output_tokens", "total_tokens", "cached_input_tokens",
           "cache_creation_input_tokens", "cache_write_input_tokens")
_TEXT_FIELDS = {"hypothesis", "contract", "next_action", "stop_reason"}
_LIST_FIELDS = {"dependencies", "controls", "alternatives"}
_ID = re.compile(r"[A-Za-z0-9_.:\-]{1,128}\Z")
_OID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")


def _stamp():
    return datetime.now(timezone.utc).isoformat()


def _id(value, name):
    if not isinstance(value, str) or not _ID.fullmatch(value) or path_token(value):
        raise ValueError(f"invalid {name}")
    if sensitive_entry(value):
        raise SensitivePrompt()
    return value


def _text(value, name, *, required=False):
    if (not isinstance(value, str) or len(value) > 8000 or "\x00" in value
            or (required and not value.strip()) or sensitive(value)):
        raise ValueError(f"invalid or sensitive {name}")
    return value


def _encode(value):
    try:
        encoded = json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))
        if len(encoded.encode("utf-8")) > MAX_RECORD_BYTES:
            raise ValueError("investigation record exceeds size limit")
        return encoded
    except (TypeError, UnicodeError, RecursionError) as exc:
        raise ValueError("invalid investigation JSON") from exc


def _budgets(value):
    if value is None:
        value = {}
    if not isinstance(value, dict) or set(value) - set(METRICS):
        raise ValueError("invalid budget fields")
    result = {}
    for name in METRICS:
        limit = value.get(name)
        if limit is not None and (type(limit) is not int or not 0 <= limit < 2**63):
            raise ValueError("budget must be a nonnegative integer or null")
        result[name] = limit
    return result


def _tables(conn):
    ledger_schema.migrate(conn, "investigations")


_BROKEN_CASE = "Falha de integridade no registro da investigação."
_CASE_FIELD = "anaconda_investigations.state_json"
_EVENT_FIELD = "anaconda_investigation_revisions.event_json"
_CHECKPOINT_FIELD = "anaconda_investigation_revisions.checkpoint_json"
_STATE_TEXT = ("id", "repository", "authorized_directory", "scope", "commit", "status", "next_action", "updated_at")
# Lists that later code reads by key. An empty tuple marks a list of paths.
_STATE_LISTS = {"targets": (), "configs": (), "sources": ("path",), "audits": ("audit_id",), "attempts": ("attempt_id", "commit")}


_OPERATOR_FIELDS = _TEXT_FIELDS | _LIST_FIELDS | {
    "completion_reason", "reason", "repository", "authorized_directory", "scope", "path", "targets", "configs",
    "allow", "deny", "audit_id", "attempt_id",
}


def _check_retained(record, checked=None):
    """Recheck operator fields in older cases, including nested evidence and policy snapshots."""
    if checked is None:
        checked = set()
    pending = list(record.items())
    while pending:
        name, value = pending.pop()
        if isinstance(value, dict):
            pending.extend(value.items())
        elif isinstance(value, list):
            pending.extend((name, item) for item in value)
        elif name in _OPERATOR_FIELDS and value and value not in checked:
            check(value)
            if len(checked) < MAX_ITEMS:
                checked.add(value)


def _state(conn, investigation_id, raw):
    """Check the identity and shape that the commands rely on in every profile."""
    state = _object(unseal(conn, _CASE_FIELD, (investigation_id,), raw), _BROKEN_CASE)
    valid = (state.get("id") == investigation_id and all(isinstance(state.get(name), str) for name in _STATE_TEXT)
             and all(isinstance(state.get(name), dict) for name in ("policy", "budgets")))
    for name, keys in _STATE_LISTS.items():
        items = state.get(name)
        valid = valid and isinstance(items, list) and all(
            isinstance(item, dict) and all(isinstance(item.get(key), str) for key in keys) if keys
            else isinstance(item, str) for item in items)
    if not valid:
        raise ValueError(_BROKEN_CASE)
    _check_retained(state)
    return state


def _current_case(state, moves):
    """Resolve only an accepted move. An opaque destination cannot authorize a case by path."""
    recorded = state["repository"]
    destination = moves.get(recorded, recorded)
    if destination == recorded:
        return state
    if not isinstance(destination, str) or destination.startswith("sha256:"):
        raise SensitivePrompt()
    check(destination)
    return {**state, "repository": destination}


def _stored_case(conn, investigation_id):
    if not _has_table(conn, "anaconda_investigations"):
        raise ValueError("unknown investigation ID")
    row = conn.execute("SELECT state_json FROM anaconda_investigations WHERE investigation_id=?",
                       (investigation_id,)).fetchone()
    if row is None:
        raise ValueError("unknown investigation ID")
    return _state(conn, investigation_id, row[0])


def _row(conn, investigation_id):
    return _current_case(_stored_case(conn, investigation_id), moved_profile.moves(conn))


def _append_revision(conn, state, revision, request_id, encoded_event):
    key = (state["id"], revision)
    checkpoint = _encode({"commit": state["commit"], "policy": state["policy"]})
    conn.execute("INSERT INTO anaconda_investigation_revisions VALUES (?, ?, ?, ?, ?, ?)",
                 (*key, request_id, seal(conn, _EVENT_FIELD, key, encoded_event), state["updated_at"],
                  seal(conn, _CHECKPOINT_FIELD, key, checkpoint)))


def _revisions(conn, investigation_id):
    rows = conn.execute("""SELECT revision, request_id, event_json, recorded_at, checkpoint_json
        FROM anaconda_investigation_revisions WHERE investigation_id=? ORDER BY revision LIMIT ?""",
        (investigation_id, MAX_REVISIONS + 1))
    # Each revision repeats the policy. Reuse only successful checks during this read.
    checked = set()
    for offset, row in enumerate(rows):
        if offset >= MAX_REVISIONS:
            raise ValueError("investigation revision limit exceeded")
        revision, request_id, event, recorded, checkpoint = row
        _id(request_id, "request ID")
        key = (investigation_id, revision)
        event = _object(unseal(conn, _EVENT_FIELD, key, event), _BROKEN_CASE)
        checkpoint = _object(unseal(conn, _CHECKPOINT_FIELD, key, checkpoint), _BROKEN_CASE)
        _check_retained(event, checked)
        _check_retained(checkpoint, checked)
        yield {"revision": revision, "request_id": request_id, "event": event, "recorded_at": recorded, **checkpoint}


def _location(repo):
    return session_state._repository(Path(repo))


def _within(path, directory):
    return directory == "." or path == directory or path.startswith(directory + "/")


def _access(state, location, root):
    if policy._repository(root) != state["repository"]:
        raise ValueError("repository differs from investigation")
    directory = directory_scope(root, location)
    if not _within(state["authorized_directory"], directory):
        raise OutsideAuthorizedDirectory("investigation exceeds authorized repository directory")
    paths = [state["scope"], *state["targets"], *state["configs"],
             *(source["path"] for source in state["sources"])]
    if any(not _within(path, directory) or not _within(path, state["authorized_directory"]) for path in paths):
        raise OutsideAuthorizedDirectory("investigation exceeds authorized repository directory")


def _fresh(data_dir, state, location, root, env, deadline):
    _access(state, location, root)
    current_policy = policy.policy_for(data_dir, root)
    commit = snapshot._head(root, env, deadline)
    reasons = []
    if commit != state["commit"]:
        reasons.append("commit")
    if current_policy.evidence() != state["policy"]:
        reasons.append("policy")
    return commit, current_policy, reasons


def _path(value, state, current_policy, *, code):
    path = snapshot._scope(value)
    check(path)
    if (path != value or path == "." or not _within(path, state["authorized_directory"])
            or (code and not _within(path, state["scope"])) or not current_policy.includes(path)
            or snapshot._secret(path.split("/")) or display_path(path) != path
            or any(unicodedata.category(char) in {"Cc", "Cf"} for char in path)):
        raise ValueError("path is outside the authorized scope or policy")
    return path


def _check_blobs(root, commit, fields, env, deadline):
    """Verify all authorized paths without reading their bodies or consulting the working tree."""
    sources = fields.get("sources", ())
    paths = dict.fromkeys((*fields.get("targets", ()), *fields.get("configs", ()), *(ref["path"] for ref in sources)))
    if not paths:
        return

    # _path rejects line breaks. Without %(rest), spaces are part of the exact path.
    request = "".join(f"{commit}:{path}\n" for path in paths).encode("utf-8")
    output = snapshot._run(root, ["cat-file", "--batch-check=%(objectname) %(objecttype)"], env, deadline, request)
    rows = output.splitlines()
    if len(rows) != len(paths) or not output.endswith(b"\n"):
        raise ValueError("incomplete Git blob metadata")
    ids = {}
    for path, row in zip(paths, rows):
        oid, _, kind = row.partition(b" ")
        # Git can report missing objects in the output and still exit successfully.
        if kind != b"blob" or not snapshot._OBJECT_ID.fullmatch(oid):
            raise ValueError("path does not identify a blob in the recorded commit")
        ids[path] = oid.decode("ascii")
    if any(ids[ref["path"]] != ref["oid"] for ref in sources):
        raise ValueError("source reference does not match a blob")


def _fields(fields, state, root, current_policy, env, deadline):
    allowed = _TEXT_FIELDS | _LIST_FIELDS | {"sources", "targets", "configs", "budgets"}
    if not isinstance(fields, dict) or not fields or set(fields) - allowed:
        raise ValueError("invalid investigation fields")
    result = {}
    for name in sorted(fields, key=lambda field: field == "sources"):
        value = fields[name]
        if name in _TEXT_FIELDS:
            result[name] = _text(value, name, required=name in {"hypothesis", "contract"})
        elif name in _LIST_FIELDS:
            if not isinstance(value, list) or len(value) > MAX_ITEMS:
                raise ValueError(f"invalid {name}")
            result[name] = [_text(item, name, required=True) for item in value]
        elif name == "budgets":
            result[name] = _budgets(value)
        elif name in {"targets", "configs"}:
            # A saved case must fit the same path limits when the audit resumes.
            limit = hypothesis.MAX_TARGETS if name == "targets" else hypothesis.MAX_CONFIGS
            if not isinstance(value, list) or len(value) > limit:
                raise ValueError(f"invalid {name}: expected a list of at most {limit} paths")
            checked = []
            for item in value:
                path = _path(item, state, current_policy, code=name == "targets")
                if name == "configs" and not snapshot._config_path(path, path.split("/"), path):
                    raise ValueError("invalid config path")
                if path in checked:
                    raise ValueError("duplicate path")
                checked.append(path)
            result[name] = checked
        else:
            if not isinstance(value, list) or len(value) > MAX_ITEMS:
                raise ValueError("invalid source references")
            checked = []
            for item in value:
                if not isinstance(item, dict) or set(item) != {"path", "start_line", "end_line", "oid"}:
                    raise ValueError("invalid source reference")
                configs = result.get("configs", state["configs"])
                path = _path(item["path"], state, current_policy, code=item["path"] not in configs)
                start, end, oid = item["start_line"], item["end_line"], item["oid"]
                if (type(start) is not int or type(end) is not int or not 1 <= start <= end < 2**31
                        or not isinstance(oid, str) or not _OID.fullmatch(oid)):
                    raise ValueError("source reference does not match a blob")
                checked.append({"path": path, "start_line": start, "end_line": end, "oid": oid})
            result[name] = checked
    _check_blobs(root, state["commit"], result, env, deadline)
    return result


def create(data_dir, repo, scope, *, authorized, hypothesis, contract, budgets=None):
    """Create a case for an explicitly authorized repository directory and scope."""
    if authorized is not True:
        raise ValueError("repository authorization is required")
    scope = snapshot._scope(scope)
    check(scope)
    hypothesis, contract = _text(hypothesis, "hypothesis", required=True), _text(contract, "contract", required=True)
    limits = _budgets(budgets)
    location, root, env, deadline = _location(repo)
    directory = directory_scope(root, location)
    check(str(root))
    check(directory)
    if not _within(scope, directory):
        raise ValueError("scope exceeds authorized repository directory")
    current_policy = policy.policy_for(data_dir, root)
    if not current_policy.includes(scope):
        raise ValueError("scope is not permitted by policy")
    commit = session_state._head(root, scope, env, deadline)
    store = _store(data_dir)
    policy._ensure_untracked(store, policy._repository(root))
    stamp, iid = _stamp(), "investigation_" + uuid4().hex
    state = {"id": iid, "repository": policy._repository(root), "authorized_directory": directory,
             "scope": scope, "commit": commit, "policy": current_policy.evidence(),
             "hypothesis": hypothesis, "contract": contract, "targets": [], "configs": [],
             "dependencies": [], "controls": [], "alternatives": [], "sources": [],
             "source_validation": {"blob_oid": "verified_at_recording", "line_ranges": "declared_by_operator_not_verified"},
             "next_action": "", "stop_reason": "", "completion_reason": "", "status": "active", "budgets": limits,
             "baselines": [{"commit": commit, "policy": current_policy.evidence()}],
             "audits": [], "attempts": [], "created_at": stamp, "updated_at": stamp}
    with store.connect() as conn, store.transaction(conn):
        store._checked_version(conn)
        # The source of an adopted copy can still exist. A new case must reopen in the folder that created it.
        _access(_current_case(state, moved_profile.moves(conn)), location, root)
        if policy.policy_for(data_dir, root).evidence() != state["policy"]:
            raise ValueError("policy changed while creating investigation")
        if snapshot._head(root, env, deadline) != commit:
            raise ValueError("commit changed while creating investigation")
        _tables(conn)
        conn.execute("INSERT INTO anaconda_investigations VALUES (?, ?, ?)",
                     (iid, state["repository"], seal(conn, _CASE_FIELD, (iid,), _encode(state))))
        event = {"type": "create", "commit": commit, "policy": state["policy"], "scope": scope,
                 "hypothesis": hypothesis, "contract": contract, "budgets": limits}
        _append_revision(conn, state, 1, "create", _encode(event))
    return get(data_dir, iid)


def _number(value):
    return value if type(value) is int and 0 <= value < 2**63 else None


def _metrics(record, *, audit):
    execution = record.get("provider_execution") or {}
    execution = execution if isinstance(execution, dict) else {}
    coverage = record.get("coverage") or {}
    coverage = coverage if isinstance(coverage, dict) else {}
    resources = record.get("resource_usage") or {}
    resources = resources if isinstance(resources, dict) else {}
    usage = record.get("provider_usage") if audit else execution.get("usage")
    usage = usage if isinstance(usage, dict) else {}
    planning = record.get("planning") or {}
    planning = planning if isinstance(planning, dict) else {}
    prompt = _number(execution.get("prompt_bytes"))
    if prompt is None and audit:
        prompt = _number(planning.get("prompt_reserve_bytes"))
    execution_calls = _number(execution.get("provider_calls"))
    resource_calls = _number(resources.get("provider_calls"))
    if "provider_calls" in execution and "provider_calls" in resources and execution_calls != resource_calls:
        provider_calls = None
    elif "provider_calls" in execution:
        provider_calls = execution_calls
    else:
        provider_calls = resource_calls
    inp, out = _number(usage.get("input_tokens")), _number(usage.get("output_tokens"))
    cached = _number(usage.get("cached_input_tokens"))
    created = _number(usage.get("cache_creation_input_tokens"))
    written = _number(usage.get("cache_write_input_tokens"))
    provider = record.get("provider")
    if provider in ("claude-code-cli", "claude-code", "claude"):
        token_counts = (inp, cached, created, out)
    elif provider in ("codex-exec", "codex") or not any(
            key in usage for key in ("cached_input_tokens", "cache_creation_input_tokens", "cache_write_input_tokens")):
        token_counts = (inp, out)
    else:
        token_counts = ()
    total_tokens = sum(token_counts) if token_counts and all(value is not None for value in token_counts) else None
    elapsed = _number(execution.get("elapsed_ms"))
    source_bytes = _number(coverage.get("source_bytes"))
    if not audit and execution.get("phase") == "preflight":
        raw_resources, raw_coverage = record.get("resource_usage"), record.get("coverage")
        no_send = (
            provider == "codex-exec" and record.get("state") == "failed" and record.get("audit_id") is None
            and bool(record.get("receipt_seal")) and execution.get("client") == "codex-exec"
            and execution.get("outcome") == "model_unverified" and execution.get("category") == "identity"
            and execution.get("evaluation_status") == "inconclusive" and execution.get("identity_status") == "unreported"
            and type(execution.get("provider_calls")) is int and execution["provider_calls"] == 0
            and execution.get("usage") is None and record.get("provider_usage") is None and record.get("usage") is None
            and all(execution.get(key) is None for key in ("reported_model", "provider_session_id", "invocation_id", "response_sha256"))
            and (raw_resources is None or (type(raw_resources) is dict and not raw_resources))
            and (raw_coverage is None or (type(raw_coverage) is dict and not raw_coverage))
            and not any(key in record or key in execution for key in ("input_tokens", "output_tokens", "cached_input_tokens",
                          "cache_creation_input_tokens", "cache_write_input_tokens", "total_tokens"))
        )
        if no_send:
            inp = out = cached = created = written = total_tokens = source_bytes = elapsed = 0
        else:
            total_tokens = None
            if provider_calls == 0:
                provider_calls = None
    local_only = False
    if provider == "local" or record.get("method") in LOCAL_METHODS:
        raw_execution = record.get("provider_execution")
        local_only = (
            audit and provider == "local" and record.get("method") in LOCAL_METHODS
            and type(resources.get("provider_calls")) is int and resources["provider_calls"] == 0
            and not (set(resources) - {"provider_calls", "ast_parses", "ast_cache_hits"})
            and type(coverage.get("submitted")) is list and not coverage["submitted"]
            and type(coverage.get("source_bytes")) is int and coverage["source_bytes"] == 0
            and record.get("attempt_id") is None and record.get("provider_usage") is None
            and record.get("usage") is None
            and (raw_execution is None or (type(raw_execution) is dict and not raw_execution))
            and "prompt_reserve_bytes" not in planning and "prompt_bytes" not in record and "elapsed_ms" not in record
            and not any(key in record for key in ("input_tokens", "output_tokens", "cached_input_tokens",
                                                   "cache_creation_input_tokens", "cache_write_input_tokens", "total_tokens"))
        )
        inp = out = cached = created = written = total_tokens = 0 if local_only else None
        if local_only:
            prompt = elapsed = 0
    analyzed = _number(coverage.get("analyzed_bytes"))
    raw_resources, raw_execution = record.get("resource_usage"), record.get("provider_execution")
    if (audit and provider in ("codex-exec", "claude-code-cli") and record.get("method") == "static_inspection"
            and type(record.get("coverage")) is dict and "analyzed_bytes" not in coverage
            and type(coverage.get("submitted")) is list and _number(coverage.get("source_bytes")) is not None
            and ("scanned" not in coverage or (type(coverage["scanned"]) is list and not coverage["scanned"]))
            and ("scanned_git_blobs" not in coverage
                 or (type(coverage["scanned_git_blobs"]) is dict and not coverage["scanned_git_blobs"]))
            and (raw_resources is None or (type(raw_resources) is dict and not raw_resources))
            and (raw_execution is None or type(raw_execution) is dict)
            and not any(key in record or key in execution for key in ("analyzed_bytes", "ast_parses", "ast_cache_hits"))):
        analyzed = 0
    attempts = 1 if not audit or record.get("attempt_id") else (0 if record.get("method") in LOCAL_METHODS else None)
    return {"prompt_bytes": prompt, "source_bytes": source_bytes,
            "analyzed_bytes": analyzed, "attempts": attempts,
            "provider_calls": provider_calls,
            "elapsed_ms": elapsed, "input_tokens": inp, "output_tokens": out,
            "cached_input_tokens": cached, "cache_creation_input_tokens": created,
            "cache_write_input_tokens": written, "total_tokens": total_tokens}


def _case_reports(data_dir, state, pending_ids):
    for link in state["audits"]:
        report = load(data_dir, link["audit_id"])
        if report.get("evidence_seal", {}).get("root") != link["evidence_seal"]:
            raise ValueError("audit seal changed")
        check_report_paths(report, state["authorized_directory"])
        yield link, report, False
    for audit_id in pending_ids:
        report = load(data_dir, audit_id)
        if report.get("investigation_id") != state["id"]:
            continue
        try:
            link = _audit_link(state, report, data_dir)
        except ValueError:
            # A recorded ID alone cannot grant access to a different scope or revision.
            continue
        yield link, report, True


def _partial_usage(record):
    execution = record.get("provider_execution")
    return isinstance(execution, dict) and execution.get("usage_source") == "assistant_message"


def _enrich(data_dir, state, revisions, pending_ids):
    audited_attempts = set()
    audits, attempts, measurements, pending = [], [], [], []
    for link, report, unlinked in _case_reports(data_dir, state, pending_ids):
        if isinstance(report.get("attempt_id"), str) and report["attempt_id"]:
            audited_attempts.add((report["attempt_id"], report["audit_id"]))
        metrics = _metrics(report, audit=True)
        measurements.append((metrics, _partial_usage(report)))
        if unlinked:
            pending.append(report["audit_id"])
            continue
        coverage = report.get("coverage") or {}
        sources = {key: coverage[key] for key in ("submitted", "git_blobs", "scanned", "scanned_git_blobs")
                   if key in coverage}
        audits.append({**link, "metrics": metrics, "coverage": sources,
                       "context_omissions": (report.get("context_selection") or {}).get("omissions", [])})
    for link in state["attempts"]:
        rows = recent_attempts(data_dir, link["attempt_id"])
        row = next((row for row in rows if row.get("attempt_id") == link["attempt_id"]), None)
        if row is None or row.get("commit") != link["commit"]:
            raise ValueError("registered attempt is missing or changed")
        # An unfinished/missing receipt proves only that an attempt was registered.
        trusted = row if row.get("receipt_seal") else {"attempt_id": link["attempt_id"]}
        metrics = _metrics(trusted, audit=False)
        if (link["attempt_id"], row.get("audit_id")) not in audited_attempts:
            measurements.append((metrics, _partial_usage(trusted)))
        execution = trusted.get("provider_execution")
        execution = execution if isinstance(execution, dict) else {}
        labels = {key: value if isinstance(value := execution.get(key), str) and re.fullmatch(r"[a-z0-9_]{1,64}", value) else None
                  for key in ("outcome", "category")}
        attempts.append({**link, "state": row["state"], "audit_id": row.get("audit_id"), **labels, "metrics": metrics})
    budget_status = {}
    for name in METRICS:
        # An assistant snapshot contributes observations but cannot establish the remaining token budget.
        known = sum(item[name] for item, _ in measurements if item[name] is not None)
        unknown = sum(item[name] is None or (partial and name.endswith("_tokens")) for item, partial in measurements)
        limit = state["budgets"].get(name)
        budget_status[name] = {"limit": limit, "known": known, "unknown_receipts": unknown,
                               "remaining": max(0, limit - known) if limit is not None and not unknown else None}
    return {**state, "completion_reason": state.get("completion_reason", ""), "audits": audits,
            "attempts": attempts, "revisions": revisions, "budget_status": budget_status,
            "unlinked_audits": pending, "unlinked_audits_truncated": False}


def get(data_dir, investigation_id):
    """Read a case by ID without creating a missing profile."""
    _id(investigation_id, "investigation ID")
    store = _store(data_dir)
    if _missing(store):
        raise ValueError("unknown investigation ID")
    with store.read_only() as conn:
        conn.execute("BEGIN")
        try:
            store._checked_version(conn)
            state = _row(conn, investigation_id)
            revisions = list(_revisions(conn, investigation_id))
            pending_ids = _pending_ids(conn, state)
        finally:
            conn.rollback()
    policy._ensure_untracked(store, state["repository"])
    return _enrich(data_dir, state, revisions, pending_ids)


def list_for_repo(data_dir, repo, limit=50):
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    location, root, _, _ = _location(repo)
    store = _store(data_dir)
    if _missing(store):
        return []
    policy._ensure_untracked(store, policy._repository(root))
    with store.read_only() as conn:
        conn.execute("BEGIN")
        try:
            store._checked_version(conn)
            if not _has_table(conn, "anaconda_investigations"):
                return []
            # Stream newest first. Cases outside this directory must not consume the result limit.
            repository = policy._repository(root)
            moves = moved_profile.moves(conn)
            origins = [repository, *(old for old, new in moves.items() if new == repository)]
            placeholders = ",".join("?" for _ in origins)
            rows = conn.execute("SELECT investigation_id, state_json FROM anaconda_investigations "
                                f"WHERE repository IN ({placeholders}) ORDER BY rowid DESC", origins)
            result = []
            for iid, raw in rows:
                state = _current_case(_state(conn, iid, raw), moves)
                try:
                    _access(state, location, root)
                except ValueError:
                    continue
                result.append({key: state[key] for key in ("id", "repository", "scope", "commit", "status", "next_action", "updated_at")})
                if len(result) == limit:
                    break
            return result
        finally:
            conn.rollback()


def _pending_ids(conn, state):
    if not _has_table(conn, "anaconda_audits"):
        return []
    linked = {item["audit_id"] for item in state["audits"]}
    iid = state["id"]
    sql = "SELECT audit_id, report_json FROM anaconda_audits"
    # The substring filter is useful only on plaintext. Verify the actual field in either case.
    if active(conn):
        rows = conn.execute(sql + " ORDER BY rowid")
    else:
        rows = conn.execute(sql + " WHERE instr(report_json, ?) > 0 ORDER BY rowid", (iid,))
    pending = []
    for audit_id, raw in rows:
        if audit_id in linked:
            continue
        raw = unseal(conn, "anaconda_audits.report_json", (audit_id,), raw)
        if isinstance(raw, str) and iid not in raw:
            continue
        if _object(raw, BROKEN_EVIDENCE).get("investigation_id") == iid:
            pending.append(audit_id)
    return pending


def resume(data_dir, repo, investigation_id):
    """Inspect a case and compare HEAD and policy without initiating any review."""
    location, root, env, deadline = _location(repo)
    state = get(data_dir, investigation_id)
    commit, current_policy, reasons = _fresh(data_dir, state, location, root, env, deadline)
    can_rebase = current_policy.includes(state["scope"])
    if can_rebase:
        try:
            can_rebase = session_state._head(root, state["scope"], env, deadline) == commit
        except ValueError:
            can_rebase = False
    return {**state, "current_commit": commit, "current_policy": current_policy.evidence(),
            "stale": bool(reasons), "stale_reasons": reasons,
            "can_rebase": can_rebase}


def export_state(data_dir, repo, investigation_id):
    """Return JSON-compatible local state; writing an export is the caller's choice."""
    return resume(data_dir, repo, investigation_id)


def _capacity_blockers(state, *, review):
    pending = len(state["unlinked_audits"])
    blockers = []
    if len(state["audits"]) + pending + 1 > MAX_LINKS:
        blockers.append("audit_links")
    if review and len(state["attempts"]) + 1 > MAX_LINKS:
        blockers.append("attempt_links")
    if len(state["revisions"]) + pending + (2 if review else 1) > MAX_REVISIONS:
        blockers.append("revisions")
    return blockers


def audit_context(data_dir, repo, investigation_id):
    """Return only reusable operator context after current commit and policy checks."""
    state = resume(data_dir, repo, investigation_id)
    if state["stale"]:
        raise ValueError("stale investigation: commit or policy changed; explicitly rebase first")
    if state["status"] != "active":
        raise ValueError("investigation is completed" if state["status"] == "completed" else "investigation is paused")
    for name in ("hypothesis", "contract"):
        _text(state[name], name, required=True)
    fields = ("id", "repository", "authorized_directory", "scope", "commit", "policy", "hypothesis", "contract",
              "targets", "configs", "next_action", "status", "budgets", "budget_status")
    context = {key: state[key] for key in fields}
    context["capacity_blockers"] = {"analysis": _capacity_blockers(state, review=False),
                                    "review": _capacity_blockers(state, review=True)}
    return context


def _mutate(data_dir, repo, investigation_id, event, request_id, apply):
    _id(investigation_id, "investigation ID")
    _id(request_id, "request ID")
    encoded = _encode(event)
    location, root, env, deadline = _location(repo)
    store = _store(data_dir)
    if _missing(store):
        raise ValueError("unknown investigation ID")
    policy._ensure_untracked(store, policy._repository(root))
    with store.connect() as conn, store.transaction(conn):
        store._checked_version(conn)
        stored = _stored_case(conn, investigation_id)
        state = _current_case(stored, moved_profile.moves(conn))
        _access(state, location, root)
        prior = conn.execute("SELECT revision, event_json FROM anaconda_investigation_revisions "
                             "WHERE investigation_id=? AND request_id=?",
                             (investigation_id, request_id)).fetchone()
        if prior:
            if unseal(conn, _EVENT_FIELD, (investigation_id, prior[0]), prior[1]) != encoded:
                raise ValueError("request ID already used for a different event")
        else:
            # A refusal while returning the history must not leave a partial update on disk.
            count = sum(1 for _ in _revisions(conn, investigation_id))
            if count >= MAX_REVISIONS:
                raise ValueError("investigation revision limit exceeded")
            commit, current_policy, reasons = _fresh(data_dir, state, location, root, env, deadline)
            apply(state, root, commit, current_policy, reasons, env, deadline)
            _check_retained(state)
            _access(state, location, root)
            state["updated_at"] = _stamp()
            # Keep both repository fields in the original spelling, including on later moves.
            state["repository"] = stored["repository"]
            conn.execute("UPDATE anaconda_investigations SET state_json=? WHERE investigation_id=?",
                         (seal(conn, _CASE_FIELD, (investigation_id,), _encode(state)), investigation_id))
            _append_revision(conn, state, count + 1, request_id, encoded)
    return get(data_dir, investigation_id)


def update(data_dir, repo, investigation_id, event, *, request_id):
    """Apply a typed operator event once; event history is append-only."""
    if not isinstance(event, dict):
        raise ValueError("event must be an object")
    kind = event.get("type")

    def apply(state, root, commit, current_policy, reasons, env, deadline):
        if kind == "set" and set(event) == {"type", "fields"}:
            fields = event["fields"]
            if reasons and isinstance(fields, dict) and set(fields) & {"sources", "targets", "configs"}:
                raise ValueError("stale investigation cannot reuse evidence or paths")
            state.update(_fields(fields, state, root, current_policy, env, deadline))
        elif kind == "pause" and set(event) == {"type", "stop_reason", "next_action"}:
            if state["status"] == "completed":
                raise ValueError("investigation is completed; resume it first")
            state.update(status="paused", stop_reason=_text(event["stop_reason"], "stop_reason", required=True),
                         next_action=_text(event["next_action"], "next_action", required=True))
        elif kind == "complete" and set(event) == {"type", "reason"}:
            state.update(status="completed", completion_reason=_text(event["reason"], "reason", required=True))
        elif kind == "resume" and set(event) == {"type"}:
            if reasons:
                raise ValueError("stale investigation must be rebased before resuming")
            state.update(status="active", completion_reason="")
        elif kind == "rebase" and set(event) == {"type", "authorized"} and event["authorized"] is True:
            if not current_policy.includes(state["scope"]):
                raise ValueError("scope is not permitted by policy")
            if session_state._head(root, state["scope"], env, deadline) != commit:
                raise ValueError("commit changed while rebasing investigation")
            baseline = {"commit": commit, "policy": current_policy.evidence()}
            if baseline not in state["baselines"]:
                state["baselines"].append(baseline)
            state.update(commit=commit, policy=current_policy.evidence(), sources=[], targets=[], configs=[])
        else:
            raise ValueError("invalid investigation event")

    return _mutate(data_dir, repo, investigation_id, event, request_id, apply)


def _audit_link(state, report, data_dir):
    root_hash = report.get("evidence_seal", {}).get("root")
    if not root_hash:
        raise ValueError("audit must have a verified seal")
    report_scope = report.get("scope")
    local_subscope = (isinstance(report_scope, str) and report.get("provider") == "local"
                      and report.get("method") in LOCAL_METHODS and report.get("investigation_id") == state["id"]
                      and snapshot._scope(report_scope) == report_scope and _within(report_scope, state["scope"]))
    if _current_key(data_dir, report["repository"]) != state["repository"] or (report_scope != state["scope"] and not local_subscope):
        raise ValueError("audit repository or scope differs")
    if {"commit": report.get("commit"), "policy": report.get("policy")} not in state["baselines"]:
        raise ValueError("audit commit or policy differs from investigation history")
    if report.get("investigation_id") not in (None, state["id"]):
        raise ValueError("audit belongs to a different investigation")
    check_report_paths(report, state["authorized_directory"])
    return {"audit_id": report["audit_id"], "commit": report["commit"], "scope": report_scope,
            "policy": report["policy"], "evidence_seal": root_hash}


def link_audit(data_dir, repo, investigation_id, audit_id, *, request_id):
    """Link a locally sealed report; usage is derived from it on every read."""
    _id(audit_id, "audit ID")
    report = load(data_dir, audit_id)
    event = {"type": "link_audit", "audit_id": audit_id}

    def apply(state, root, commit, current_policy, reasons, env, deadline):
        link = _audit_link(state, report, data_dir)
        if not any(item["audit_id"] == audit_id for item in state["audits"]):
            if len(state["audits"]) >= MAX_LINKS:
                raise ValueError("audit link limit exceeded")
            state["audits"].append(link)

    return _mutate(data_dir, repo, investigation_id, event, request_id, apply)


def register_attempt(data_dir, repo, investigation_id, attempt_id, *, request_id):
    """Bind a newly started attempt while its caller still holds the authorized context."""
    _id(attempt_id, "attempt ID")
    event = {"type": "register_attempt", "attempt_id": attempt_id}

    def apply(state, root, commit, current_policy, reasons, env, deadline):
        if reasons:
            raise ValueError("stale investigation cannot start an attempt")
        if state["status"] != "active":
            raise ValueError("investigation is completed" if state["status"] == "completed" else "investigation is paused")
        rows = recent_attempts(data_dir, attempt_id)
        row = next((item for item in rows if item.get("attempt_id") == attempt_id), None)
        if row is None or row.get("state") != "started" or row.get("commit") != state["commit"]:
            raise ValueError("attempt must be started for the recorded commit")
        if not any(item["attempt_id"] == attempt_id for item in state["attempts"]):
            if len(state["attempts"]) >= MAX_LINKS:
                raise ValueError("attempt link limit exceeded")
            state["attempts"].append({"attempt_id": attempt_id, "commit": state["commit"],
                                      "association": "authorized_caller"})

    return _mutate(data_dir, repo, investigation_id, event, request_id, apply)
