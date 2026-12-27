"""Local rule manager, incremental AST cache and budgeted review of an authorized Git snapshot."""
from collections import OrderedDict
from datetime import datetime, timezone
import hashlib
import json
from pathlib import PurePosixPath

from .architecture import analyze_imports
from .complexity import summarize_complexity
from .dependencies import adjacency, maximum_coverage, topology
from .forensics import manifest
from .languages import language_for, language_rounds
from .ledger import save
from .local_tools import _read_json, package_version
from .privacy import privacy_flags
from .slicing import parse_source, physical_lines
from .snapshot import explicit_source, read_explicit, read_inventory
from .static_rules import BY_ID, RULES, dispatch, inspect_tree, review_nodes
from .validation import ochiai


ENGINE = "anaconda-ast/1"


class AstCache:
    """Only a session can reuse parsed blobs. Scope or policy changes drop the partition."""
    def __init__(self, capacity=32):
        self.capacity = capacity
        self.entries = OrderedDict()
        self.partition = None

    def begin(self, partition, live_oids):
        if self.partition != partition:
            self.entries.clear()
        self.partition = partition
        for oid in tuple(self.entries):
            if oid not in live_oids:
                del self.entries[oid]

    def parse(self, oid, source):
        if oid in self.entries:
            self.entries.move_to_end(oid)
            return self.entries[oid], True
        try:
            tree = parse_source(source)
        except (SyntaxError, RecursionError, ValueError, MemoryError, OverflowError):
            tree = None
        self.entries[oid] = tree
        if len(self.entries) > self.capacity:
            self.entries.popitem(last=False)
        return tree, False


def analyze(index, policy, profile, *, budget, rule_ids=None, results_path=None, cache=None, required=(), investigation_id=None):
    report = inspect_snapshot(index, policy, profile, budget=budget, rule_ids=rule_ids,
                              results_path=results_path, cache=cache, required=required)
    if investigation_id is not None:
        report["investigation_id"] = investigation_id
    return save(profile, report)


def _capture_order(index, paths, targets, priority):
    """Required paths and test evidence, one file of each language, what the rules can check, then language turns.

    Only Python files can have findings. Full turns let a few makefiles and style sheets push the package itself out.
    """
    ordered = sorted(paths, key=lambda p: (index.entries[p].size, p))
    ranks = language_rounds(ordered)

    def group(path):
        return 0 if ranks[path] == 0 else 1 if path.casefold().endswith(".py") else 2

    return sorted(ordered, key=lambda p: (p not in targets, -priority.get(p, 0), group(p), ranks[p]))


def inspect_snapshot(index, policy, profile, *, budget, rule_ids=None, results_path=None, cache=None, required=()):
    """Prepare the same static report before the Ledger adds persistent identities and a seal."""
    started = datetime.now(timezone.utc).isoformat()
    rules = [BY_ID[r] for r in dict.fromkeys(rule_ids)] if rule_ids else RULES
    by_node = dispatch(rules)
    exact = explicit_source(index)
    entries = {index.scope: exact} if exact else index.entries
    python = sorted(p for p in entries if p.casefold().endswith(".py"))
    eligible = python if rule_ids else [path for path in entries if language_for(path)]
    multilingual = len(eligible) != len(python) or any(label != "Python" for label in index.language_filter)
    spectrum, provenance = None, None
    priority = {}
    if results_path is not None:
        data = _read_json(results_path)
        spectrum = ochiai(data, commit=index.commit, allowed=set(eligible))
        provenance = hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":"),
                                               ensure_ascii=False).encode()).hexdigest()
        for item in spectrum["ranking"]:
            priority[item["path"]] = max(priority.get(item["path"], 0), item["score"] or 0)
    targets = set(required)
    if exact and eligible:
        snap = read_explicit(index, budget=budget)
    else:
        snap = read_inventory(index, _capture_order(index, eligible, targets, priority))
    skips = dict(snap.skipped)
    cache = cache if cache is not None else AstCache()
    cache.begin((index.repo, index.scope, policy, profile.absolute()), {entries[p].oid for p in python})
    sources, trees, goals, costs, weights = {}, {}, {}, {}, {}
    candidates = {}
    reused = 0
    for path, source in snap.files.items():
        if privacy_flags({path: source}):
            skips["privacy"] = skips.get("privacy", 0) + 1
            continue
        sources[path] = source
        if path.casefold().endswith(".py"):
            tree, hit = cache.parse(entries[path].oid, source)
            reused += hit
            trees[path] = tree
            if tree is None:
                skips["syntax_error"] = skips.get("syntax_error", 0) + 1
                continue
        directory = "directory:" + str(PurePosixPath(path).parent)
        own = "file:" + path
        goals[path] = {directory, own}
        weights[directory], weights[own] = 2, 1
        costs[path] = max(1, len(source.encode("utf-8")))
        if multilingual:
            language = "language:" + language_for(path)
            weights[language] = 3
            goals[path].add(language)
        if path not in trees:
            continue
        # Retain just the nodes relevant to this request, independently of the session AST cache.
        candidates[path] = [node for node in review_nodes(trees[path]) if type(node) in by_node]
        for kind in {type(node) for node in candidates[path]}:
            for rule in by_node.get(kind, ()):
                goal = "rule:" + rule.id
                goals[path].add(goal)
                weights[goal] = 3
    imports = analyze_imports(python, sources, index.scope, trees=trees)
    graph = adjacency(goals, imports["edges"])
    structure = topology(graph)
    if spectrum is not None:
        ranking = spectrum["ranking"]
        spectrum["ranking"] = [item for item in ranking if item["path"] in goals]
        spectrum["outside_analyzed_batch"] = len(ranking) - len(spectrum["ranking"])
        line_counts = {p: len(physical_lines(sources[p])) for p in goals}
        if any(item["line"] > line_counts[item["path"]] for item in spectrum["ranking"]):
            raise ValueError("A cobertura contém uma linha inexistente no commit.")
        for path in goals:
            weights["file:" + path] += round(4 * priority.get(path, 0))
    for source, targets in graph.items():
        for target in targets:
            goal = "interface:" + target
            goals[source].add(goal)
            goals[target].add(goal)
            weights[goal] = 2
    plan = maximum_coverage(goals, costs, weights, budget, required=required)
    chosen = set(plan["selected"])
    order = [p for component in structure["dependency_order"] for p in component if p in chosen]
    rule_paths = [p for p in order if p in trees]
    findings, omitted = [], 0
    for path in rule_paths:
        issues, extra = inspect_tree(path, sources[path], trees[path], by_node, 128 - len(findings),
                                     candidates=candidates[path])
        findings.extend(issues)
        omitted += extra
    if len(goals) > len(chosen):
        skips["review_budget"] = len(goals) - len(chosen)
    evidence = manifest(eligible, {p: sources[p] for p in order}, trees, index.repo)
    if index.language_filter:
        evidence["language_filter"] = list(index.language_filter)
    report = {
        "repository": str(index.repo), "commit": index.commit, "scope": index.scope, "harness": "ANACONDA",
        "harness_version": package_version(), "model": ENGINE, "provider": "local", "method": "static_ast",
        "rule_ids": [r.id for r in rules], "policy": policy.evidence(), "started_at": started,
        "finished_at": datetime.now(timezone.utc).isoformat(), "evidence_check": "literal_source_line",
        "eligible_count": len(eligible), "read_count": len(snap.files),
        "selection_status": "partial" if skips or len(order) < len(eligible) else "selected_scope",
        "planning": {**plan, "review_order": order},
        "architecture": {"edges": [{"source": p, "target": t} for p, ts in graph.items() for t in ts],
                         **structure, "import_coverage": imports["coverage"]},
        "coverage": {"scanned": order, "submitted": [], "source_bytes": 0, "skipped": skips,
                     "analyzed_bytes": sum(costs[p] for p in chosen),
                     "scanned_git_blobs": {p: entries[p].oid for p in order}},
        "resource_usage": {"ast_parses": len(trees) - reused, "ast_cache_hits": reused, "provider_calls": 0},
        "cyclomatic_complexity": summarize_complexity(rule_paths, trees),
        "test_spectrum": spectrum, "test_results_sha256": provenance, "omitted_findings": omitted,
        "summary": f"{len(findings)} observações de regras em {len(order)} arquivos Python.",
        "limitations": ["A cobertura corresponde a objetivos estáticos do lote. O grafo considera imports locais.",
                        "Os resultados dos testes são declarações importadas. Ochiai mede associação com falhas."],
        "findings": findings, "forensics": evidence,
    }
    if index.source_batch is not None:
        report["coverage"]["source_batch"] = index.source_batch
        if index.source_batch["count"] > 1:
            report["selection_status"] = "partial"
    if multilingual:
        report.update(method="static_source", model="anaconda-source/1")
        if not rule_paths:
            report["rule_ids"] = []
        report["summary"] = (f"Sources inspected locally: {len(order)}. Files checked by Python rules: "
                             f"{len(rule_paths)}. Rule findings: {len(findings)}.")
        report["limitations"] = [
            "Language is inferred from the file name. Parsed ranges may be incomplete.",
            "Rules, complexity and the import graph are specific to Python (.py) files.",
            "Text and structure alone cannot establish runtime behavior. No source code was executed.",
        ]
    return report
