"""Operations over a commit of an authorized repository, shared by the command line and the console.

A caller builds a `RepositoryRequest` and gets a result back. Nothing here reads arguments or prints, and an error
reaches the caller as it was raised.
"""
from __future__ import annotations

import json
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import partial
from pathlib import Path, PurePosixPath
from typing import Literal

from . import providers, review_answer, review_excerpt, review_order, scope_lookup
from .inspection import _current_key
from .ledger import audit_attempt, load, save
from .ledger_store import patiently
from .languages import language_for
from .locking import audit_lock
from .planning import inventory_order, plan
from .policy import ScopePolicy, policy_for, repository_key, set_policy
from .privacy import SENSITIVE_PATH_RULE, display_path, privacy_flags, public_preview
from .prompt_privacy import SensitivePrompt
from .provenance import digest, require_identity
from .reporting import compare_evidence, source_digests
from .retrieval import search_index, search_locations
from .review import DEFAULT_MODELS, ProviderError, TIMEOUT_SECONDS
from .slicing import physical_lines
from .snapshot import DEFAULT_REVIEW_BYTES, Inventory, _scope, explicit_source, inventory, read_explicit, read_inventory, repository_root
from .triage import analyze
from .workflow import prior_coverage, prior_git_blobs

Action = Literal["set_policy", "policy", "search", "index", "analyze", "lenses", "rules", "compare", "plan", "privacy", "audit"]
AUTHORIZE_ANALYSIS = "Para analisar outro repositório, acrescente --authorized (confirma que você pode ler esse código)."


@dataclass(frozen=True, kw_only=True)
class RepositoryRequest:
    """One operation, with values that were already parsed. Only an `audit` sends anything."""
    action: Action
    repo: Path
    profile: Path
    authorized: bool = False
    scope: str | None = None
    include_config: bool = False
    languages: tuple[str, ...] = ()
    batch: int | None = None
    # Selection for a review
    provider: str = "codex"
    model: str = DEFAULT_MODELS["codex"]
    blue: bool = False
    skill: str | None = None
    budget: int = 32_000
    lenses: tuple[str, ...] = ()
    auto_lenses: bool = False
    targets: tuple[str, ...] = ()
    configs: tuple[str, ...] = ()
    case_id: str | None = None
    expected_selection: str | None = None
    from_line: int | None = None
    # Local operations
    query: str | None = None
    page: int = 1
    locations_only: bool = False
    review_bytes: int | None = None
    rules: tuple[str, ...] = ()
    test_results: Path | None = None
    audit_id: str | None = None
    # Policy
    allow_paths: tuple[str, ...] = ()
    deny_paths: tuple[str, ...] = ()
    send_mode: str | None = None


@dataclass
class _Context:
    """What the policy, the saved case and the commit add to a request."""
    root: Path
    policy: ScopePolicy
    location: Path
    scope: str
    targets: list[str]
    configs: list[str]
    budget: int
    index: Inventory
    stamp: dict
    case: dict | None = None
    original: dict | None = None
    capacity: list[str] = field(default_factory=list)


def run(request: RepositoryRequest, *, ast_cache=None, lookup_cache=None) -> dict:
    """Run one operation. A review and a local analysis hold the audit lock of the profile."""
    if not request.authorized:
        raise ValueError(AUTHORIZE_ANALYSIS if request.action == "analyze"
                         else "Informe --authorized para usar o repositório indicado.")
    root = repository_root(request.repo)
    if request.from_line is not None and request.action not in {"plan", "privacy", "audit"}:
        raise ValueError("A linha inicial só se aplica a um plano, uma prévia ou uma auditoria.")
    if request.action == "set_policy":
        return _set_policy(request, root)
    if request.action in {"audit", "analyze"}:
        # The receipt records both fields even when the selected files are harmless.
        if any(display_path(value) != value for value in (str(root), request.scope) if value):
            raise SensitivePrompt()
    with audit_lock(request.profile) if request.action in {"audit", "analyze"} else nullcontext():
        policy = policy_for(request.profile, root)
        if request.action == "policy":
            return {"repository": str(root), "policy": policy.as_dict()}
        if request.action == "audit" and not policy.allow_send:
            raise ValueError("A política deste repositório bloqueia o envio ao provedor.")
        context = _context(request, root, policy, lookup_cache)
        if request.action == "search":
            if lookup_cache is not None:
                lookup_cache.bind(context.index, context.location, context.index.scope, request.profile, policy,
                                  request.include_config)
            result = search_index(context.index, request.query, cache=lookup_cache, page=request.page)
            return search_locations(result) if request.locations_only else result
        _stamp(request, context)
        if request.action == "analyze":
            return _analyze(request, context, ast_cache)
        if request.action == "index":
            return _index(context)
        if request.action == "lenses":
            from . import lens_scope  # lazy: the lens catalog is large and most commands never read it
            return {**context.stamp, "mode": "offline_lenses", **lens_scope.scan(context.index)}
        if request.action == "rules":
            from . import rule_scope
            return {**context.stamp, "mode": "offline_rules",
                    **rule_scope.scan(context.index, request.rules, skip=frozenset(request.targets))}
        if request.action == "compare":
            return _compare(request, context)
        return _review(request, context)


def _set_policy(request, root):
    if request.repo.resolve() != root:
        raise ValueError("Informe a raiz Git em --repo para configurar a política.")
    if not request.allow_paths or request.send_mode is None:
        raise ValueError("Para substituir a política, informe --allow-path e --send-mode.")
    with audit_lock(request.profile):
        policy = set_policy(request.profile, root, list(request.allow_paths), list(request.deny_paths),
                            request.send_mode == "allow")
    return {"repository": str(root), "policy": policy.as_dict()}


def _context(request, root, policy, lookup_cache) -> _Context:
    """Resolve the scope against the case, the compared audit and the policy, then list the commit."""
    scope, location, budget = request.scope, request.repo, request.budget
    targets, configs = list(request.targets), list(request.configs)
    case, original, capacity = None, None, []
    if request.case_id:
        from . import investigations
        case = investigations.audit_context(request.profile, request.repo, request.case_id)
        capacity = case["capacity_blockers"]["analysis" if request.action == "analyze" else "review"]
        if request.action == "analyze" and capacity:
            raise ValueError("Limite de registros do caso excedido: " + ", ".join(capacity))
        scope = _scope(scope) if scope is not None else case["scope"]
        if scope != case["scope"] and not (request.action == "analyze"
                                           and PurePosixPath(scope).is_relative_to(case["scope"])):
            raise ValueError("O escopo deve corresponder ao da investigação.")
        location = root / case["authorized_directory"]
        targets = list(dict.fromkeys([*case["targets"], *targets]))
        configs = list(dict.fromkeys([*case["configs"], *configs]))
        prompt_budget = case["budget_status"]["prompt_bytes"]
        if prompt_budget["limit"] is not None:
            budget = min(budget, prompt_budget["remaining"] or 0)
    if request.action == "compare":
        original = load(request.profile, request.audit_id)
        if (_current_key(request.profile, original["repository"]) != repository_key(str(root))
                or (scope is not None and _scope(scope) != original["scope"])):
            raise ValueError("A comparação usa o repositório e o escopo registrados na auditoria.")
        scope = original["scope"]
    if not scope:
        raise ValueError("Informe --scope para selecionar arquivos do commit.")
    if not policy.includes(scope):
        if lookup_cache is not None:
            lookup_cache.clear()
        raise ValueError("O escopo solicitado está fora da política deste repositório.")
    include_config = original.get("include_config", False) if original is not None else request.include_config
    index = inventory(location, scope, missing_ok=original is not None, permits=policy.includes,
                      include_config=include_config)
    if index.repo != root:
        raise ValueError("A raiz Git mudou durante a seleção. Repita a operação.")
    if request.languages:
        index = index.for_languages(request.languages)
    if request.batch is not None:
        index = index.for_batch(request.batch)
    stamp = {"include_config": True} if include_config else {}
    return _Context(root, policy, location, scope, targets, configs, budget, index, stamp, case, original, capacity)


def _stamp(request, context) -> None:
    index, case = context.index, context.case
    stamp = {"repository": str(context.root), "commit": index.commit, "scope": index.scope}
    if request.languages:
        stamp["language_filter"] = list(request.languages)
    if index.source_batch is not None:
        stamp["source_batch"] = index.source_batch
    if case is not None:
        if case["commit"] != index.commit:
            raise ValueError("O commit mudou durante a seleção. Retome a investigação antes de continuar.")
        stamp["investigation_id"] = request.case_id
    context.stamp = {**stamp, **context.stamp}


def _analyze(request, context, ast_cache):
    case, index = context.case, context.index
    review_bytes = request.review_bytes
    if review_bytes is None:
        exact = explicit_source(index)
        review_bytes = max(DEFAULT_REVIEW_BYTES, exact.size) if exact else DEFAULT_REVIEW_BYTES
    if case:
        allowance = case["budget_status"]["analyzed_bytes"]
        if allowance["limit"] is not None:
            if not allowance["remaining"]:
                raise ValueError("Orçamento acumulado indisponível ou esgotado: analyzed_bytes")
            review_bytes = min(review_bytes, allowance["remaining"])
    required = [p for p in context.targets if PurePosixPath(p).is_relative_to(context.scope)
                and (not request.languages or language_for(p) in request.languages)
                and (request.batch is None or p in index.entries)
                and (p.casefold().endswith(".py") if request.rules else language_for(p))]
    report = analyze(index, context.policy, request.profile, budget=review_bytes, required=required,
                     investigation_id=request.case_id, rule_ids=list(request.rules) or None,
                     results_path=request.test_results, cache=ast_cache)
    if case:
        from . import investigations
        investigations.link_audit(request.profile, request.repo, case["id"], report["audit_id"],
                                  request_id=report["audit_id"])
    return report


def _index(context):
    from .forensics import language_counts
    index = context.index
    return {**context.stamp, "mode": "offline_index", "eligible_count": len(index.entries), "skipped": index.skipped,
            "languages": language_counts(index.entries),
            "files": [{"path": p, "oid": e.oid, "bytes": e.size} for p, e in index.entries.items()]}


def _compare(request, context):
    original, index = context.original, context.index
    cited = {ref["path"] for finding in original["findings"] for ref in (finding, *finding.get("references", []))}
    if configs := original.get("context_selection", {}).get("configs", []):
        from .hypothesis import composite_inventory
        index, _ = composite_inventory(request.repo, index, configs, request.profile, missing_ok=True)
    recorded = source_digests(original)
    if explicit_source(index) and (recorded is None or index.scope in recorded):
        snapshot = read_explicit(index)
    else:
        paths = [p for p in index.entries if recorded is None or p in recorded]
        # Withhold marked names before reserving any of the file or byte budget.
        visible = [p for p in paths if display_path(p) == p]
        snapshot = read_inventory(index, sorted(visible, key=lambda p: p not in cited))
        if withheld := len(paths) - len(visible):
            snapshot.skipped["privacy_path"] = snapshot.skipped.get("privacy_path", 0) + withheld
    # Only the local comparison uses the confirmed project location. The sealed report keeps its origin.
    compared = compare_evidence({**original, "repository": str(context.root)}, snapshot)
    compared["repository"] = display_path(compared["repository"])
    return compared


# Review: one selection answers the plan, the privacy preview and the audit.


def _review(request, context):
    index, case, policy = context.index, context.case, context.policy
    provider = providers.get(request.provider)
    lens_ids, lens_selection, use_index = _lens_ids(request.lenses), None, False
    case_focus = {key: case[key] for key in ("hypothesis", "contract")} if case is not None else None

    scores = {}  # what the order of a large scope read, shared by both selections
    source = review_excerpt.prepare(index, request.from_line, focused=bool(context.targets or context.configs))

    def selected_with(lens_ids, use_index):
        prompt_focus = _prompt_focus(case_focus, lens_ids, use_index)
        options = {"skill": request.skill, **({"case_focus": prompt_focus} if prompt_focus is not None else {})}
        render = partial(provider.audit_prompt, **options)
        whole_bytes = source.whole_prompt_bytes(render) if source else None
        if source and (whole_bytes is None or whole_bytes > context.budget):
            prompt_focus = {**(prompt_focus or {}), "source_excerpt": review_excerpt.INSTRUCTIONS}
            options["case_focus"] = prompt_focus
            render = partial(provider.audit_prompt, **options)
            return prompt_focus, options, render, source.select(context.budget, render, whole_bytes=whole_bytes)
        return prompt_focus, options, render, _select_review(context.location, request.profile, index, context.targets,
                                                             context.configs, context.budget, render, scores,
                                                             captured=source.captured if source else None)

    if request.auto_lenses:
        # The lenses are for the files that go to the review, so a first selection without them finds these files.
        *_, (files, *_) = selected_with(lens_ids, False)
        selected_ids, lens_selection, use_index = _lens_selection(files)
        lens_ids = list(dict.fromkeys([*lens_ids, *selected_ids]))
    prompt_focus, options, render, chosen = selected_with(lens_ids, use_index)
    selected, selection, skipped, digests, git_blobs = chosen
    destination = {"provider": provider.client, "model": request.model, "skill": request.skill,
                   "access_program_requested": "daybreak_blue" if request.blue else "default"}
    partial_selection = bool(skipped or selection.get("source_excerpt") or selection.get("context_selection", {}).get("omissions")
                             or len(selected) < selection["eligible_count"])
    for key in ("source_excerpt", "excerpt_blocked"):
        if key in selection:
            context.stamp[key] = selection[key]
    base = {**context.stamp, **destination, **selection, "harness": "ANACONDA",
            "selection_status": "partial" if partial_selection else "selected_scope"}
    if case_focus is not None:
        base["investigation_focus"] = case_focus
    if lens_ids:
        base["lenses"] = lens_ids
    if lens_selection is not None:
        base["lens_selection"] = lens_selection
    source_bytes = sum(len(source.encode("utf-8")) for source in selected.values())
    exhausted = _exhausted(case, source_bytes, selection) if case is not None else []
    if case is not None:
        base["investigation_budget"] = case["budget_status"]
    capability = {"serving_model_metadata": "checked_on_response" if provider.reports_model else "unavailable"}
    blockers = {"capacity_blockers": context.capacity} if context.capacity else {}
    if request.action == "plan":
        return {**base, **capability, "mode": "offline_plan", "selected": list(selected), "skipped": skipped,
                "exhausted_budgets": exhausted, **blockers}
    flags = privacy_flags(source.captured.files if source else selected)
    if source and "source_excerpt" in selection and not flags:
        flags = privacy_flags(selected)  # the excerpt by itself must also pass the provider's check
    if prompt_focus:
        flags.extend(privacy_flags({"investigation.txt": "\n".join(prompt_focus.values())}))
    # Bind a preview to the exact destination, revision and ordered prompt.
    selection_id = digest([context.stamp, destination, policy.binding(), render(selected),
                           selection.get("context_selection")])
    if request.action == "privacy":
        root, scope = context.stamp["repository"], index.scope
        shown_root, shown_scope = display_path(root), display_path(scope)
        if (shown_root, shown_scope) != (root, scope) and not any(f["rule"] == SENSITIVE_PATH_RULE for f in flags):
            flags.append({"path": "[caminho oculto]", "line": None, "rule": SENSITIVE_PATH_RULE})
        return {**context.stamp, "repository": shown_root,
                "scope": shown_scope, **destination, **capability, "mode": "offline_privacy",
                "selected": [display_path(p) for p in selected], "skipped": skipped,
                "selection_status": base["selection_status"], "exhausted_budgets": exhausted,
                "selection_id": selection_id, "flags": flags, **blockers,
                "allowed_to_send": bool(selected) and policy.allow_send and not flags and not exhausted
                                   and not context.capacity}
    if context.capacity:
        raise ValueError("Limite de registros do caso excedido: " + ", ".join(context.capacity))
    if exhausted:
        raise ValueError("Orçamento acumulado indisponível ou esgotado: " + ", ".join(exhausted))
    if flags:
        raise ValueError("Envio bloqueado pela verificação de privacidade. Consulte --privacy ou /privacidade.")
    if not selected:
        raise ValueError("Nenhuma fonte cabe no escopo e orçamento. Omissões: " + json.dumps(skipped))
    if request.expected_selection is not None and selection_id != request.expected_selection:
        raise ValueError("O lote, o commit ou o destino mudou. Confira uma nova prévia antes de enviar.")
    if "planning" in base:
        # A partial review still records modules and imports that did not fit in the prompt.
        base["planning"] = public_preview(base["planning"])
    return _audit(request, context, selected, options, destination, selection_id, base, coverage={
        "submitted": list(selected), "skipped": skipped, "digests": digests, "git_blobs": git_blobs,
        "source_bytes": source_bytes})


def _audit(request, context, selected, options, destination, selection_id, base, *, coverage):
    """Send the approved selection once and save the report only after the citations match the commit."""
    from . import investigations
    case = context.case
    started = datetime.now(timezone.utc).isoformat()
    execution = {"requested_model": request.model, "prompt_bytes": base["planning"]["prompt_reserve_bytes"],
                 "request_configuration_sha256": digest([destination, context.budget, context.policy.binding()])}
    with audit_attempt(request.profile, selection_id=selection_id, commit=context.index.commit,
                       provider=destination["provider"], model=request.model, started_at=started,
                       execution=execution) as attempt_id:
        if case is not None:
            investigations.register_attempt(request.profile, request.repo, request.case_id, attempt_id,
                                            request_id=attempt_id)
        reply = providers.get(request.provider).audit(selected, request.model, authorized=request.authorized,
                                                      blue=request.blue, **options)
        execution.update(reply.execution, usage=reply.usage)
        require_identity(request.model, execution)
        try:
            answer = review_answer.parsed(reply.text)
        except (ValueError, RecursionError):
            raise ProviderError("invalid_response", "A resposta do modelo veio incompleta ou fora do formato, então nada foi gravado. Repita a revisão. Se continuar, escolha um escopo menor.") from None
        try:
            excerpt = base.get("source_excerpt")
            answer = review_answer.settled(answer, selected, first_line=excerpt["first_line"] if excerpt else 1)
            verify(answer, selected)
            if excerpt:
                review_excerpt.original_lines(answer, excerpt)
        except ValueError as exc:
            raise ProviderError("invalid_response", str(exc)) from None
        finished = {
            **base, "provider_execution": {**execution, "outcome": "completed"}, "selection_id": selection_id,
            "started_at": started, "finished_at": datetime.now(timezone.utc).isoformat(),
            "timeout_seconds": TIMEOUT_SECONDS, "provider_usage": reply.usage, "method": "static_inspection",
            "policy": context.policy.evidence(), "evidence_check": "literal_source_line", "coverage": coverage, **answer,
        }
        report = patiently(lambda: save(request.profile, finished, attempt_id=attempt_id))
    if case is not None:
        investigations.link_audit(request.profile, request.repo, request.case_id, report["audit_id"],
                                  request_id=report["audit_id"])
    return report


def _exhausted(case, source_bytes, selection):
    planned = {"source_bytes": source_bytes, "prompt_bytes": selection["planning"]["prompt_reserve_bytes"]}
    return [metric for metric, state in case["budget_status"].items()
            if state["limit"] is not None and metric != "analyzed_bytes"
            and (state["remaining"] is None or state["remaining"] < planned.get(metric, 1))]


def _select_review(repo, data_dir, index, targets, configs, budget, render, scores, *, captured=None):
    if targets or configs:
        from .hypothesis import selection_context
        selected, context = selection_context(repo, index, targets, configs, data_dir, budget, render)
        planning = {key: context[key] for key in ("budget_tokens", "instructions_reserve_bytes", "prompt_reserve_bytes")}
        details = {key: value for key, value in context.items() if key not in {"git_blobs", "digests"}}
        base = {"context_selection": details, "eligible_count": context["eligible_count"], "read_count": context["read_count"],
                "planning": planning}
        return selected, base, context["skipped"], context["digests"], context["git_blobs"]

    history = prior_git_blobs(data_dir, str(index.repo), index.entries)
    available = budget - len(render({}).encode("utf-8"))
    order = [path for path in inventory_order(index.entries, history) if index.entries[path].size <= available]
    rank, withheld = None, 0
    large = scope_lookup.exceeds_capture(index, order)
    if large or sum(index.entries[path].size for path in order) > available:  # a part of the scope goes: the best one first
        if best := review_order.ordered(index, order, history, scores):
            order, rank = best, {path: position for position, path in enumerate(best)}
    if captured is not None:
        snap = captured
    elif rank is not None and large:
        snap, withheld = review_order.without_secrets(index, order, read_inventory)
    else:
        snap = read_inventory(index, order)
    previous = prior_coverage(data_dir, str(index.repo), paths=list(snap.files))
    selected, planning = plan(snap.files, budget, previous, render, scope=index.scope, rank=rank)
    digests = planning.pop("digests")
    skipped = dict(snap.skipped)
    if withheld:
        skipped["privacy"] = withheld
    budget_skips = len(index.entries) - len(order) + len(snap.files) - len(selected)
    if budget_skips:
        skipped["prompt_budget"] = budget_skips
    base = {"eligible_count": len(index.entries), "read_count": len(snap.files), "planning": planning,
            **({"review_order": "sensitive_code_first"} if rank is not None else {})}
    return selected, base, skipped, digests, {p: index.entries[p].oid for p in selected}


def _lens_ids(values) -> list[str]:
    if not values:
        return []
    from . import classes, lenses  # lazy: the lens catalog is large and most commands never read it

    def chosen(value):
        try:
            return lenses.lens(value).id
        except KeyError:
            pass
        try:
            found = classes.resolver(value).lens
        except ValueError:
            found = None
        if found is None:
            raise ValueError(f"Lente desconhecida: {display_path(value)[:80]}. Use CWE-n, um nome comum, como sql injection, "
                             f"ou uma destas: {', '.join(item.id for item in lenses.load())}.")
        return found.id

    return list(dict.fromkeys(chosen(value) for value in values))


def _lens_selection(files) -> tuple[list[str], dict, bool]:
    """Run lens selection over the files of a review, already authorized and read locally from HEAD."""
    from . import lenses
    choice = lenses.select(files)
    shown = {"lentes": [{"lente": item.id, "sinais": [f"{s.path}:{s.line} ({s.role})"
                                                     for s in choice.signals_by_lens[item.id]]}
                        for item in choice.lenses],
             "omitidas": list(choice.omitted), "indice": choice.index, "arquivos": len(files)}
    return [item.id for item in choice.lenses], shown, choice.index


def _prompt_focus(case_focus, lens_ids, use_index):
    text = ""
    if lens_ids or use_index:
        from . import lenses
        text = lenses.focus([lenses.lens(i) for i in lens_ids], index=use_index)
    focus = {**(case_focus or {}), **({"lentes": text} if text else {})}
    return focus or None


def _text(value, max_chars):
    return isinstance(value, str) and 0 < len(value) <= max_chars and bool(value.strip()) and "\0" not in value


def verify(answer: dict, files: dict[str, str]) -> None:
    """Only matching source references are verified. Observations remain hypotheses."""
    if not isinstance(answer, dict) or set(answer) != {"summary", "findings", "limitations"}:
        raise ValueError("A resposta deve conter summary, findings e limitations.")
    limits = answer["limitations"]
    if (not _text(answer["summary"], 4000) or not isinstance(limits, list) or len(limits) > 16
            or not all(_text(limit, 2000) for limit in limits)):
        raise ValueError("Resumo ou limitações inválidos.")
    findings = answer["findings"]
    if not isinstance(findings, list) or len(findings) > 32:
        raise ValueError("Lista de observações inválida.")

    def citation(item):
        path, n, quote = item["path"], item["line"], item["quote"]
        if (not _text(path, 2048) or path not in files or type(n) is not int or
                not _text(quote, 2000) or len(quote.splitlines()) != 1 or "\n" in quote or "\r" in quote):
            raise ValueError("Observação sem citação válida dentro do escopo.")
        lines = physical_lines(files[path])
        if n < 1 or n > len(lines) or quote not in lines[n - 1]:
            raise ValueError("A resposta citou um trecho que não está no commit, então nada foi gravado. Repita a revisão.")
        return path, n, quote

    for item in findings:
        required = {"path", "line", "quote", "observation", "recommendation"}
        optional = {"references", "cause", "impact", "preconditions"}
        if not isinstance(item, dict) or not required <= set(item) or set(item) - required - optional:
            raise ValueError("Campos de uma observação inválidos.")
        if not _text(item["observation"], 4000) or not _text(item["recommendation"], 4000):
            raise ValueError("Observação sem citação válida dentro do escopo.")
        if any(item.get(field) is not None and not _text(item[field], 4000) for field in ("cause", "impact")):
            raise ValueError("Causa ou impacto inválido.")
        preconditions = item.get("preconditions", [])
        if (not isinstance(preconditions, list) or len(preconditions) > 8
                or not all(_text(condition, 2000) for condition in preconditions)):
            raise ValueError("Condições prévias inválidas.")
        seen = {citation(item)}
        references = item.get("references", [])
        if not isinstance(references, list) or len(references) > 8:
            raise ValueError("Lista de referências inválida.")
        for reference in references:
            if (not isinstance(reference, dict) or set(reference) != {"role", "path", "line", "quote"}
                    or reference["role"] not in ("source", "sink", "guard", "call", "definition", "context")):
                raise ValueError("Referência inválida.")
            location = citation(reference)
            if location in seen:
                raise ValueError("Referência duplicada.")
            seen.add(location)
    review_answer.check_privacy(answer)
