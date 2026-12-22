from copy import deepcopy
import ast
from itertools import combinations
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from anaconda_harness import cli, codex, envelope, snapshot, terminal
from anaconda_harness.claims import claim_graph
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.dependencies import adjacency, maximum_coverage, topology
from anaconda_harness.integrity import verify_seal
from anaconda_harness.ledger import _store, load
from anaconda_harness.policy import set_policy
from anaconda_harness.slicing import parse_source, slice_text
from anaconda_harness.static_rules import RULES, dispatch, inspect_tree
from anaconda_harness.triage import AstCache
from anaconda_harness.validation import minimize, ochiai
from anaconda_harness.workflow import prior_coverage, transition


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


def commit(repo):
    git(repo, "add", ".")
    git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false",
        "-c", "core.hooksPath=", "commit", "-qm", "fixture")
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def project(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "core.autocrlf", "false")
    (repo / "src").mkdir()
    (repo / "src" / "a.py").write_text("from . import b\n\ndef soma(valor, itens=[]):\n"
        "    dispensavel = 45678\n    total = valor + 2\n    assert total > 0\n    return total\n", encoding="utf-8")
    (repo / "src" / "b.py").write_text("from . import a\nq = 2\n", encoding="utf-8")
    (repo / "fora.py").write_text("assert segredo_externo\n", encoding="utf-8")
    return repo, tmp_path / "ledger", commit(repo)


def invoke(args, capsys, **kw):
    code = cli.main(list(map(str, args)), **kw)
    captured = capsys.readouterr()
    assert code == 0, captured.err
    return json.loads(captured.out)


def test_ast_audit_reads_utf8_bom_and_preserves_cited_line(project, capsys):
    repo, profile, _ = project
    target = "src/with_bom.py"
    (repo / target).write_bytes(b"\xef\xbb\xbf# header\nassert 2 > 1\n")
    commit(repo)
    report = invoke(["--repo", repo, "--scope", target, "--authorized", "--ledger-dir", profile, "--analyze"], capsys)
    assert report["coverage"]["scanned"] == [target]
    finding, = report["findings"]
    assert (finding["rule_id"], finding["line"], finding["quote"]) == ("ANA104", 2, "assert 2 > 1")
    assert report["resource_usage"]["provider_calls"] == 0


def test_assertion_rule_skips_only_truthy_literals_and_debug_flag(project, capsys):
    repo, profile, _ = project
    path = "src/parcelas.py"
    lines = [
        "assert True", "assert __debug__", "assert 1, registrar()", "assert 'total'",
        "assert False", "assert 0", "assert None", "assert subtotal > 0",
        "assert __debug__ and saldo", "assert (subtotal, imposto)", "assert registro.__debug__",
    ]
    (repo / path).write_text("\n".join(lines) + "\n", encoding="utf-8")
    commit(repo)
    report = invoke(["--repo", repo, "--scope", path, "--authorized", "--ledger-dir", profile,
                     "--analyze", "--rule", "ANA104"], capsys)
    assert [(f["line"], f["quote"]) for f in report["findings"]] == list(enumerate(lines[4:], 5))
    assert report["coverage"]["scanned"] == [path]
    assert report["resource_usage"]["provider_calls"] == 0


def test_complete_local_audit_scope_evidence_graph_and_sarif(project, tmp_path, monkeypatch, capsys):
    repo, profile, sha = project
    monkeypatch.setattr(codex, "complete", Mock(side_effect=AssertionError("provider invoked")))
    set_policy(profile, repo, ["src"], [], False)
    sample = tmp_path / "coverage.json"
    sample.write_text(json.dumps({"commit": sha, "tests": [
        {"id": "f", "outcome": "fail", "covered": [{"path": "src/a.py", "line": 6}]},
        {"id": "p", "outcome": "pass", "covered": [{"path": "fora.py", "line": 1}]}]}), encoding="utf-8")
    base = ["--repo", repo, "--scope", "src", "--authorized", "--ledger-dir", profile]
    report = invoke([*base, "--analyze", "--test-results", sample], capsys)
    assert report["method"] == "static_ast" and report["commit"] == sha
    assert [f["rule_id"] for f in report["findings"]] == ["ANA101", "ANA104"]
    assert report["coverage"]["submitted"] == [] and prior_coverage(profile, str(repo)) == {}
    assert report["architecture"]["cycles"] == [["src/a.py", "src/b.py"]]
    assert report["test_spectrum"]["ranking"] == [{"path": "src/a.py", "line": 6, "ef": 1, "nf": 0, "ep": 0, "score": 1.0}]
    audit = report["audit_id"]
    fid = report["findings"][1]["finding_id"]
    assert verify_seal(load(profile, audit), report["evidence_seal"]["root"])["status"] == "verified"
    sarif = invoke(["--report", audit, "--format", "sarif", "--ledger-dir", profile], capsys)["runs"][0]
    assert [r["ruleId"] for r in sarif["results"]] == ["ANA101", "ANA104"]
    assert sarif["results"][1]["locations"][0]["physicalLocation"]["region"] == {"startLine": 6, "startColumn": 5}
    transition(profile, fid, "UNDER_REVIEW", "Triagem local")
    records = [
        {"id": "b", "kind": "negative_control", "relation": "contradicts", "alternative": "a",
         "text": "Controle de fronteira.", "source": "ensaio-1", "finding_id": fid},
        {"id": "a", "kind": "alternative", "relation": "alternative_to", "text": "Invariante de depuração.",
         "source": "contrato-1", "finding_id": fid}]
    evidence = tmp_path / "evidence.json"
    def write(records):
        evidence.write_text(json.dumps({"audit_id": audit, "commit": sha, "records": records}), encoding="utf-8")
    write(records)
    graph = invoke(["--claims", audit, "--evidence-file", evidence, "--ledger-dir", profile], capsys)
    assert claim_graph(profile, audit, evidence) == graph
    assert {"from": "record:b", "to": "record:a", "relation": "contradicts"} in graph["edges"]
    assert {n["kind"] for n in graph["nodes"]} >= {"human_decision", "hypothesis", "source_quote", "imported_test_coverage"}
    assert claim_graph(profile, audit, expected_root=graph["graph_seal"]["root"]) == graph
    with pytest.raises(ValueError, match="raiz externa"):
        claim_graph(profile, audit, expected_root="0" * 64)
    write([{**records[0], "id": "c"}, {**records[1], "text": "alteração conflitante"}])
    with pytest.raises(ValueError, match="outro conteúdo"):
        claim_graph(profile, audit, evidence)
    assert claim_graph(profile, audit) == graph
    with pytest.raises(ValueError, match="outro repositório"):
        claim_graph(profile, audit, repository=tmp_path)
    with _store(profile).connect() as db:
        db.execute("UPDATE anaconda_audit_findings SET finding_json=replace(finding_json,'assert total','assert TAMPER') WHERE finding_id=?", (fid,))
    with pytest.raises(ValueError, match="integridade"):
        load(profile, audit)


def test_legacy_unsealed_and_external_pin():
    report = {"findings": [], "commit": "old"}
    assert verify_seal(report) == {"status": "legacy_unsealed"}
    with pytest.raises(ValueError, match="integridade"):
        verify_seal(report, "1" * 64)


def test_lru_parses_by_blob_across_commits_without_reusing_changed_or_denied_content(project, capsys):
    repo, profile, _ = project
    args = ["--repo", repo, "--scope", "src", "--authorized", "--ledger-dir", profile, "--analyze"]
    cache = AstCache(capacity=2)
    first = invoke(args, capsys, ast_cache=cache)
    second = invoke(args, capsys, ast_cache=cache)
    assert first["resource_usage"]["ast_parses"] == second["resource_usage"]["ast_cache_hits"] == 2
    (repo / "src" / "b.py").write_text("assert updated\n", encoding="utf-8")
    commit(repo)
    third = invoke(args, capsys, ast_cache=cache)
    assert third["resource_usage"] == {"ast_cache_hits": 1, "ast_parses": 1, "provider_calls": 0}
    set_policy(profile, repo, ["src"], ["src/a.py"], False)
    last = invoke(args, capsys, ast_cache=cache)
    assert last["resource_usage"]["ast_cache_hits"] == 0 and last["coverage"]["scanned"] == ["src/b.py"]
    assert "src/a.py" not in json.dumps(last["architecture"])


def test_console_accounts_for_local_cache_separately_from_provider_tokens(project, monkeypatch, capsys):
    repo, profile, _ = project
    monkeypatch.setattr(sys, "stdin", io.StringIO(f"/repo {repo}\n/escopo src\n/analisar\n/cache\n/analisar\n/cache\n/limpar\n/cache\n/sair\n"))
    assert terminal.session(data_dir=profile) == 0
    output = capsys.readouterr().out
    # The AST counts left the /analisar screen (simplified layout) and live in /cache.
    assert "ASTs na última análise local: preparadas 2 · reutilizadas 0" in output
    assert "ASTs na última análise local: preparadas 0 · reutilizadas 2" in output
    assert "cache de AST da sessão: 2/32" in output and "cache de AST da sessão: 0/32" in output
    assert "Tokens lidos do cache na última resposta: não informado" in output


def test_privacy_syntax_dirty_code_and_budget_are_accounted(project, capsys):
    repo, profile, _ = project
    (repo / "src" / "bad.py").write_text("def incomplete(:\n", encoding="utf-8")
    (repo / "src" / "hidden.py").write_text('password = "fixture-sensitive-value"\nassert x\n', encoding="utf-8")
    commit(repo)
    (repo / "src" / "a.py").write_text("raise RuntimeError('DIRTY')", encoding="utf-8")
    args = ["--repo", repo, "--scope", "src", "--authorized", "--ledger-dir", profile, "--analyze"]
    report = invoke([*args, "--review-bytes", "0"], capsys)
    assert not report["findings"] and not report["coverage"]["scanned"]
    assert report["coverage"]["skipped"] == {"syntax_error": 1, "privacy": 1, "review_budget": 2}
    report = invoke([*args, "--rule", "ANA101"], capsys)
    assert len(report["findings"]) == 1 and "DIRTY" not in str(report) and "fixture-sensitive-value" not in str(report)


def test_observed_coverage_prioritizes_capture_and_invalid_locations_never_persist(project, tmp_path, monkeypatch, capsys):
    repo, profile, sha = project
    args = list(map(str, ["--repo", repo, "--scope", "src", "--authorized", "--ledger-dir", profile, "--analyze"]))
    monkeypatch.setattr(snapshot, "MAX_FILES", 1)
    assert invoke(args, capsys)["coverage"]["scanned"] == ["src/b.py"]
    sample = tmp_path / "spectrum.json"
    def write(revision, line):
        sample.write_text(json.dumps({"commit": revision, "tests": [
            {"id": "f", "outcome": "fail", "covered": [{"path": "src/a.py", "line": line}]}]}), encoding="utf-8")
    args += ["--test-results", str(sample)]
    write(sha, 7)
    active = invoke(args, capsys)
    assert active["coverage"]["scanned"] == ["src/a.py"] and active["coverage"]["skipped"]["file_limit"] == 1
    for revision, line, error in (("0" * 40, 7, "commit"), (sha, 8, "linha inexistente")):
        write(revision, line)
        assert cli.main(args) == 1 and error in capsys.readouterr().err
    with _store(profile).connect() as conn:
        assert conn.execute("SELECT count(*) FROM anaconda_audits").fetchone()[0] == 2


def test_bandit_style_dispatch_positive_negative_and_unicode_columns():
    src = ('def élève(a=[], *, b={}):\n    try:\n        pass\n    except:\n        pass\n'
           '    return a is 7\n')
    findings, omitted = inspect_tree("file.py", src, parse_source(src), dispatch(RULES), 10)
    assert [r["rule_id"] for r in findings] == ["ANA101", "ANA101", "ANA102", "ANA103"] and omitted == 0
    assert findings[0]["column"] == src.splitlines()[0].index("[") + 1
    safe = "def sample(a=None):\n    assert a is None\n    try:\n        return a == 1\n    except ValueError:\n        raise\n"
    assert inspect_tree("tests/test_sample.py", safe, parse_source(safe), dispatch(RULES), 10) == ([], 0)


def test_tarjan_deep_chain_cycles_self_edges_and_dependency_order():
    graph = {f"{i:04}": (f"{i+1:04}",) if i < 1399 else () for i in range(1400)}
    graph.update({"x": ("y",), "y": ("x",), "z": ("z",)})
    result = topology(graph)
    assert result["cycles"] == [["x", "y"], ["z"]]
    assert result["dependency_order"][0] == ["1399"]
    assert len(set(result["bfs"])) == len(set(result["dfs"])) == len(graph)
    g = adjacency(list("abcd"), [{"source": a, "target": b} for a, b in ("ab", "ac", "bd")])
    assert topology(g)["bfs"] == list("abcd") and topology(g)["dfs"] == list("abdc")


def test_exact_coverage_matches_exhaustive_oracle_and_greedy_respects_budget():
    goals = {"a": {"1", "2", "3"}, "b": {"3", "4"}, "c": {"1", "5"}, "d": {"2", "6"}}
    costs = {"a": 4, "b": 2, "c": 3, "d": 3}
    weights = {str(i): i for i in range(1, 7)}
    for budget in range(15):
        result = maximum_coverage(goals, costs, weights, budget)
        optimal = max(sum(weights[k] for k in set().union(*(goals[p] for p in subset))) for n in range(5)
                      for subset in combinations(goals, n) if sum(costs[p] for p in subset) <= budget)
        assert result["covered_weight"] == optimal and result["spent_bytes"] <= budget
    many = {str(i): {str(i)} for i in range(18)}
    result = maximum_coverage(many, {k: 1 for k in many}, {k: int(k)+1 for k in many}, 2)
    assert result["method"] == "greedy_with_best_singleton" and set(result["selected"]) == {"17", "16"}


def test_slice_tracks_branch_redefinitions_and_loop_and_omits_unrelated_code():
    source = ("def calc(x, ok):\n    noise = 999\n    n = 0\n    n = x + 1\n    if ok:\n"
              "        n = x + 2\n    result = n * 3\n    return result\n")
    part = slice_text(source, 8)
    assert [r["line"] for r in part["lines"]] == [1, 4, 5, 6, 7, 8]
    assert {e["kind"] for e in part["graph"]["edges"]} >= {"flow", "data", "controls", "contains"}
    loop = slice_text("def calc(xs):\n    n = 0\n    for x in xs:\n        n += x\n    return n\n", 5)
    assert [r["line"] for r in loop["lines"]] == [1, 2, 3, 4, 5]
    with pytest.raises(ValueError):
        slice_text(source, 9999)


def test_console_and_cli_slice_deliver_only_selected_lines_after_consent(project, monkeypatch, capsys):
    repo, profile, sha = project
    args = ["--repo", repo, "--scope", "src/a.py", "--authorized", "--ledger-dir", profile, "--slice", "7"]
    part = invoke(args, capsys)
    assert part["commit"] == sha and [r["line"] for r in part["lines"]] == [3, 5, 7]
    transport = Mock(return_value=("Resposta sintética.", None))
    monkeypatch.setattr(codex, "complete", transport)
    result = invoke([*args, "--prompt", "Explique o cálculo", "--format", "json"], capsys)
    assert result["selected"] == ["src/a.py"]
    prompt = transport.call_args.args[0]
    assert envelope.blocks(prompt, ("src/a.py",))["src/a.py"].rows == {row["line"]: row["text"] for row in part["lines"]}
    assert "valor + 2" in prompt and "45678" not in prompt
    monkeypatch.setattr(sys, "stdin", io.StringIO(f"/repo {repo}\n/escopo src/a.py\n/fatiar 7\nPor quê?\nsim\n/sair\n"))
    assert terminal.session(data_dir=profile) == 0
    assert "Linhas da fatia: 3, 5, 7" in capsys.readouterr().out
    set_policy(profile, repo, ["src"], [], False)
    with pytest.raises(ValueError, match="política"):
        Conversation().ask("pergunta", ChatSettings(), GitScope(repo, "src/a.py", profile, 7), confirm=lambda _: True)
    assert transport.call_count == 2


def test_resumed_terminal_preserves_slice_until_explicitly_cleared(project, monkeypatch, capsys):
    repo, profile, _ = project
    transport = Mock(return_value=("Resposta sintética.", None))
    monkeypatch.setattr(codex, "complete", transport)
    for script in (f"/repo {repo}\n/escopo src/a.py\n/fatiar 7\n/checkpoint\n/sair",
                   f"/repo {repo}\n/retomar\nPergunta?\nsim\n/fatiar off\n/checkpoint\n/sair",
                   f"/repo {repo}\n/retomar\nPergunta?\nsim\n/sair"):
        monkeypatch.setattr(sys, "stdin", io.StringIO(script + "\n"))
        assert terminal.session(data_dir=profile) == 0
    output = capsys.readouterr().out
    assert "Fatia de contexto na linha 7" in output and "Linhas da fatia: 3, 5, 7" in output
    assert transport.call_count == 2
    sliced, whole = (call.args[0] for call in transport.call_args_list)
    assert "valor + 2" in sliced and "45678" not in sliced and "45678" in whole


def test_ochiai_equation_dedup_empty_and_wrong_revision(project):
    _, _, revision = project
    a, b = {"path": "a.py", "line": 1}, {"path": "b.py", "line": 2}
    data = {"commit": revision, "tests": [{"id":"f1","outcome":"fail","covered":[a,a,b]},
        {"id":"f2","outcome":"fail","covered":[a]}, {"id":"p","outcome":"pass","covered":[b]},
        {"id":"s","outcome":"skip"}]}
    ranking = ochiai(data)["ranking"]
    assert [(r["path"], r["score"]) for r in ranking] == [("a.py", 1.0), ("b.py", .5)]
    assert ochiai({"commit": revision, "tests": data["tests"][2:]})["ranking"][0]["score"] is None
    with pytest.raises(ValueError, match="commit"):
        ochiai(data, commit="0" * 40)
    invalid = deepcopy(data)
    invalid["tests"][0]["covered"][0]["path"] = "../outside.py"
    with pytest.raises(ValueError):
        ochiai(invalid)
    with pytest.raises(ValueError, match="duplicado"):
        ochiai({**data, "tests": [data["tests"][0]] * 2})


def test_recorded_ddmin_preserves_signature_and_handles_unknown_and_conflict(tmp_path):
    case = tmp_path / "case.json"
    all_ids = ["limite", "arredondar", "ruido", "formato"]
    rows = []
    for n in range(5):
        for subset in combinations(all_ids, n):
            fail = {"limite", "arredondar"} <= set(subset)
            rows.append({"conditions": list(subset), "outcome": "fail" if fail else "pass",
                         **({"failure_id": "total-errado"} if fail else {})})
    def run(observed):
        case.write_text(json.dumps({"conditions": all_ids, "failure_id": "total-errado", "observations": observed}))
        return minimize(case)
    result = run(rows)
    assert result["reduced"] == ["limite", "arredondar"] and result["one_minimal"]
    assert not run([rows[-1]])["one_minimal"]
    alt = {"conditions": ["ruido"], "outcome": "fail", "failure_id": "outra-falha"}
    assert run([rows[-1], alt])["reduced"] == all_ids
    with pytest.raises(ValueError, match="contraditórios"):
        run([*rows, alt])


@pytest.mark.parametrize("sys_platform, system_name", [("win32", "Windows"), ("linux", "Linux"), ("darwin", "Darwin")])
def test_benchmark_reproducible_labels_and_offline_ablations(tmp_path, monkeypatch, sys_platform, system_name):
    monkeypatch.setenv("GIT_AUTHOR_NAME", "ignored fixture override")
    script = Path(__file__).resolve().parents[1] / "benchmarks" / "medir_estatica.py"
    spec = importlib.util.spec_from_file_location("static_measure_benchmark", script)
    benchmark = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(benchmark)
    system = Mock(return_value=system_name)
    if sys_platform == "win32":
        system.side_effect = AssertionError("Windows metadata must not query the system version")
    monkeypatch.setattr(benchmark, "sys", SimpleNamespace(platform=sys_platform), raising=False)
    monkeypatch.setattr(benchmark, "platform", SimpleNamespace(python_version=benchmark.platform.python_version, system=system))
    result = benchmark.measure(tmp_path)
    assert result["platform"] == system_name
    if sys_platform == "win32":
        system.assert_not_called()
    else:
        system.assert_called_once_with()
    assert result["commit"] == "f6569b0c32cec90511781915af09ab808d0a6939"
    cold, warm, limited = (result["runs"][key] for key in ("cold", "warm", "limited"))
    for entry in (cold, warm):
        assert (entry["tp"], entry["fp"], entry["fn"]) == (4, 0, 1)
        assert entry["literal_quotes"] == entry["findings"] and entry["evidence_integrity"] == "verified"
    assert cold["ast_parses"] == warm["ast_cache_hits"] == 8
    assert limited["spent_bytes"] <= limited["budget"] and (limited["tp"], limited["fp"], limited["fn"]) == (3, 0, 2)
    prompts = result["codex_prompt_bytes"]
    assert prompts["slice"] < prompts["whole_file"]
    assert result["coverage_ablation"] == {"budget": 2, "alphabetical": 1, "planned": 3}
    assert result["provider_calls"] == 0 and result["delta"]["one_minimal"]


def _observations(source, limit=128):
    return inspect_tree("invoice.py", source, parse_source(source), dispatch(RULES), limit)


@pytest.mark.parametrize("wrapper", [
    "if False:\n{}",
    "if None:\n{}",
    "if 0:\n{}",
    "if 'active':\n    pass\nelse:\n{}",
    "if not True:\n{}",
    "while False:\n{}",
    "while True:\n    break\nelse:\n{}",
    "for item in ():\n{}",
    "for item in []:\n{}",
])
def test_disabled_statements_do_not_use_the_finding_budget(wrapper):
    disabled = ("    def quote(rates=[]):\n        try:\n            assert rates is 3\n"
                "        except:\n            pass\n")
    source = wrapper.format(disabled) + "assert current\n"
    findings, omitted = _observations(source, limit=1)
    assert omitted == 0
    assert [f["quote"] for f in findings] == ["assert current"]


@pytest.mark.parametrize("source,expected", [
    ("if enabled:\n    assert first\nelse:\n    assert second", [2, 4]),
    ("if enabled():\n    assert first\nelse:\n    assert second", [2, 4]),
    ("if 1:\n    assert first\nelse:\n    assert second", [2]),
    ("if 0:\n    assert first\nelif enabled:\n    assert second", [4]),
    ("while active:\n    assert first\nelse:\n    assert second", [2, 4]),
    ("while 0:\n    assert first\nelse:\n    assert second", [4]),
    ("for item in ():\n    assert first\nelse:\n    assert second", [4]),
    ("for item in values:\n    assert first\nelse:\n    assert second", [2, 4]),
    ("for item in [0]:\n    assert first\nelse:\n    assert second", [2, 4]),
    ("if __debug__:\n    assert first\nelse:\n    def release(items=[]): pass", [2, 4]),
])
def test_static_rules_keep_live_branches_and_unknown_guards(source, expected):
    findings, omitted = _observations(source)
    assert [f["line"] for f in findings] == expected and omitted == 0


@pytest.mark.parametrize("expression,observed", [
    ("False and (fee is 5)", False),
    ("enabled and False and (fee is 5)", False),
    ("True or (fee is 5)", False),
    ("(fee is 5) if False else False", False),
    ("True if True else (fee is 5)", False),
    ("(fee is 5) and False", True),
    ("enabled or (fee is 5)", True),
    ("True and (fee is 5)", True),
    ("(fee is 5) if enabled else False", True),
    ("(fee is 5) if True else False", True),
    ("False if False else (fee is 5)", True),
    ("[fee is 5 for fee in fees]", True),
])
def test_identity_observation_requires_an_evaluated_operand(expression, observed):
    findings, omitted = _observations(f"match_fee = {expression}\n")
    assert [f["rule_id"] for f in findings] == (["ANA103"] if observed else [])
    assert omitted == 0


@pytest.mark.parametrize("value,observed", [
    ("-1", True), ("+1", True), ("-0.0", True), ("-2j", True), ("+0x10", True),
    ("0", True), ("False", False), ("None", False), ("...", False),
    ("-amount", False), ("total", False), ("discount()", False),
])
@pytest.mark.parametrize("pattern", ["value is not {}", "{} is value", "floor < value is {}"])
def test_identity_rule_distinguishes_signed_numbers_from_names_and_singletons(value, observed, pattern):
    findings, omitted = _observations("result = " + pattern.format(value))
    assert [f["rule_id"] for f in findings] == (["ANA103"] if observed else [])
    assert omitted == 0


@pytest.mark.parametrize("newline", ["\n", "\r", "\r\n"], ids=["lf", "cr", "crlf"])
@pytest.mark.parametrize("source,rule,primary,support", [
    ("def quote(\n    fees: list =\n    [\n        3,\n    ],\n    other=42,\n): return fees\n",
     "ANA101", 3, [(1, "definition"), (2, "definition"), (4, "context"), (5, "context")]),
    ("async def quote(\n    *, fees=[],\n    other=None,\n): return fees\n",
     "ANA101", 2, [(1, "definition")]),
    ("def quote(\n    fees=None,\n    /,\n    amount={},\n): pass\n", "ANA101", 4, [(1, "definition")]),
    ("try:\n    price()\nexcept:\n    # pending review\n    pass\n", "ANA102", 3, [(5, "context")]),
    ("same = (\n    amount\n    is not\n    10\n)\n", "ANA103", 2, [(3, "context"), (4, "context")]),
    ("assert (\n    amount > 0\n    and tax > 0\n), 'unrelated message'\n",
     "ANA104", 1, [(2, "guard"), (3, "guard")]),
])
def test_static_multiline_evidence_identifies_the_decisive_rows(newline, source, rule, primary, support):
    findings, omitted = _observations(("\ufeff" + source).replace("\n", newline))
    finding, = findings
    lines = ("\ufeff" + source).split("\n")
    assert omitted == 0 and (finding["rule_id"], finding["line"]) == (rule, primary)
    assert finding["quote"] == lines[primary - 1]
    assert finding.get("references") == [
        {"path": "invoice.py", "line": line, "quote": lines[line - 1], "role": role}
        for line, role in support
    ]
    assert not finding.get("partial_evidence")


def test_evidence_is_bounded_and_discloses_an_interrupted_condition():
    terms = [f"    amount_{i} > 0" for i in range(17)]
    source = "assert (\n" + " and\n".join(terms) + "\n)\n"
    findings, omitted = _observations(source)
    finding, = findings
    references = finding.get("references", [])
    assert omitted == 0 and finding.get("partial_evidence") is True
    assert len(references) == 8
    assert references[0]["quote"] == terms[0] + " and"
    assert references[-1]["quote"] == terms[-1]
    assert len({item["line"] for item in references}) == len(references)
    assert all(source.split("\n")[item["line"] - 1] == item["quote"] for item in references)


def test_static_single_line_findings_keep_their_existing_identity_fields():
    source = "def fee(values=[]):\n    assert values\n    return values is 10\n"
    findings, _ = _observations(source)
    assert [f["rule_id"] for f in findings] == ["ANA101", "ANA104", "ANA103"]
    assert all("references" not in f and "partial_evidence" not in f for f in findings)


def test_static_supplementary_quotes_respect_the_line_contract():
    source = "assert (\n    " + "a" * 510 + "\n    and 'one\u2028two'\n    and valid\n)\n"
    findings, _ = _observations(source)
    finding, = findings
    assert finding.get("partial_evidence") is True
    references = finding["references"]
    assert [entry["line"] for entry in references] == [2, 4]
    assert len(references[0]["quote"]) == 480
    assert all(entry["quote"] in source.split("\n")[entry["line"] - 1] for entry in references)


def test_multiline_evidence_round_trips_in_a_saved_audit(project, capsys):
    from anaconda_harness import report_ui, reporting

    repo, profile, _ = project
    path = "src/invoice.py"
    code = ("try:\n    calculate()\nexcept:\n    pass\n"
            "assert (\n    valid_quote\n    and valid_amount\n)\n")
    (repo / path).write_bytes(code.encode())
    revision = commit(repo)
    args = ["--repo", repo, "--scope", path, "--authorized", "--ledger-dir", profile, "--analyze"]
    report = invoke(args, capsys)
    assert report["commit"] == revision
    assert report["resource_usage"]["provider_calls"] == 0
    first, second = report["findings"]
    assert [f["rule_id"] for f in (first, second)] == ["ANA102", "ANA104"]
    expected = [[4], [6, 7]]
    assert [[r["line"] for r in f.get("references", [])] for f in (first, second)] == expected
    audit = report["audit_id"]
    saved = load(profile, audit)
    assert verify_seal(saved)["status"] == "verified"
    graph = claim_graph(profile, audit)
    assert sorted(node["line"] for node in graph["nodes"] if node["kind"] == "source_quote") == [3, 4, 5, 6, 7]
    line = r"  - Papel: guard · Fonte: src/invoice\.py · Linha: 7 · Citação literal:     and valid\_amount"
    assert line in reporting.markdown(saved).splitlines()
    assert "valid_amount" in str(report_ui.detailed_list(saved["findings"]))
    sarif = invoke(["--report", audit, "--format", "sarif", "--ledger-dir", profile], capsys)["runs"][0]
    assert [[r["physicalLocation"]["region"]["startLine"] for r in result["relatedLocations"]]
            for result in sarif["results"]] == expected
    transition(profile, second["finding_id"], "UNDER_REVIEW", "Confirm the condition")
    repeat = invoke(args, capsys)
    assert repeat["findings"] == report["findings"]
    assert load(profile, audit) == saved
    changed = deepcopy(saved)
    changed["findings"][1]["references"][1]["quote"] = "    and other_amount"
    with pytest.raises(ValueError, match="integridade"):
        verify_seal(changed)
    (repo / path).write_bytes(code.replace("valid_amount", "new_amount").encode())
    commit(repo)
    new_first, new_second = invoke(args, capsys)["findings"]
    assert new_first["finding_id"] == first["finding_id"]
    assert new_second["finding_id"] != second["finding_id"]
    assert load(profile, audit) == saved


def test_partial_evidence_is_visible_in_saved_exports(project, capsys):
    from anaconda_harness import report_ui, reporting

    repo, profile, _ = project
    path = "src/long.py"
    code = "assert (\n" + " and\n".join(f"    charge_{n}" for n in range(12)) + "\n)\n"
    (repo / path).write_bytes(code.encode())
    commit(repo)
    report = invoke(["--repo", repo, "--scope", path, "--authorized", "--ledger-dir", profile, "--analyze"], capsys)
    assert "Evidência parcial" in reporting.markdown(report)
    assert "Evidência parcial" in str(report_ui.detailed_list(report["findings"]))
    run = invoke(["--report", report["audit_id"], "--format", "sarif", "--ledger-dir", profile], capsys)["runs"][0]
    result, = run["results"]
    assert result["properties"]["partialEvidence"] is True and len(result["relatedLocations"]) == 8


def test_disabled_observations_do_not_inflate_planning_coverage(project, capsys):
    repo, profile, _ = project
    path = "src/conditional.py"
    code = "if False:\n    assert disabled\nelse:\n    def invoice(rates=[]): return rates\n"
    (repo / path).write_bytes(code.encode())
    commit(repo)
    args = ["--repo", repo, "--scope", path, "--authorized", "--ledger-dir", profile, "--analyze"]
    report = invoke(args, capsys)
    assert [item["rule_id"] for item in report["findings"]] == ["ANA101"]
    goals = report["planning"]["covered_goals"]
    assert "rule:ANA104" not in goals and "rule:ANA101" in goals


@pytest.mark.parametrize("expression, active", [
    ("[item is 3 for item in []]", False),
    ("{item is 3 for item in ()}", False),
    ("(item is 3 for item in {})", False),
    ("[item is 3 for item in '']", False),
    ("{item: item is 3 for item in items if False}", False),
    ("[item is 3 for item in items if ready if 0]", False),
    ("[item for item in [] if item is 3]", False),
    ("[item for item in items if False if item is 3]", False),
    ("[x for item in items if False for x in [item is 3]]", False),
    ("[x for item in items for x in () if item is 3]", False),
    ("[item is 3 for item in [0]]", True),
    ("[item is 3 for item in items if ready]", True),
    ("[item for item in [price is 3] if False]", True),
    ("[item for item in items if item is 3 if False]", True),
    ("[x for item in items if ready for x in [item is 3]]", True),
    ("[x for x in [item is 3] for y in []]", True),
    ("[item is 3 for item in [*other]]", True),
    ("[item is 3 for item in make_items()]", True),
    ("[item is 3 for item in {**options}]", True),
    ("[item is 3 for item in (0,)]", True),
    ("[item is 3 for item in range(limit)]", True),
])
def test_comprehension_rules_distinguish_iterator_filter_and_result(expression, active):
    findings, omitted = _observations(f"result = {expression}")
    assert omitted == 0
    assert [f["rule_id"] for f in findings] == (["ANA103"] if active else [])


@pytest.mark.parametrize("guard, expected", [
    ("False and ready", [4]),
    ("1 and False", [4]),
    ("True or ready", [2]),
    ("0 or True", [2]),
    ("-1", [2]),
    ("-0.0", [4]),
    ("not ()", [2]),
    ("[]", [4]),
    ("{}", [4]),
    ("[ *items ]", [2, 4]),
    ("{**data}", [2, 4]),
    ("active and ready", [2, 4]),
    ("0 or config()", [2, 4]),
    ("not value", [2, 4]),
])
def test_simple_constant_conditions_keep_dynamic_paths(guard, expected):
    findings, omitted = _observations(f"if {guard}:\n    assert live\nelse:\n    assert other")
    assert [f["line"] for f in findings] == expected and omitted == 0


@pytest.mark.parametrize("condition, observed", [("True", False), ("1", False), ("ready", True), ("False", True)])
def test_skipped_assertion_message_does_not_add_an_identity_warning(condition, observed):
    findings, omitted = _observations(f"assert {condition}, (item is 12)")
    assert omitted == 0
    assert any(f["rule_id"] == "ANA103" for f in findings) == observed


@pytest.mark.parametrize("prefix,indent", [
    ("def rate():\n    return fixed", 4),
    ("async def rate():\n    return fixed", 4),
    ("def rate():\n    raise ValueError()", 4),
    ("def rate():\n    if active: return 2\n    else: raise ValueError()", 4),
    ("def rate():\n    if True: return fixed", 4),
    ("def rate():\n    if False: pass\n    else: return fixed", 4),
    ("for item in prices:\n    continue", 4),
    ("while active:\n    break", 4),
    ("for item in prices:\n    if item: break\n    else: continue", 4),
    ("if active:\n    raise ValueError()", 4),
    ("if True:\n    raise ValueError()", 4),
    ("if False:\n    pass\nelse:\n    raise ValueError()", 4),
    ("try:\n    load()\nexcept LookupError:\n    raise", 4),
    ("try:\n    load()\nfinally:\n    raise ValueError()", 4),
    ("match state:\n    case 1:\n        raise ValueError()", 8),
])
@pytest.mark.parametrize("observation", [
    "def hidden(items=[]): pass",
    "try:\n    compute()\nexcept:\n    pass",
    "expired = price is -1",
    "assert expired",
])
def test_dead_statements_do_not_count_toward_the_finding_limit(prefix, indent, observation):
    body = "\n".join(" " * indent + line for line in observation.splitlines())
    source = f"assert current\n{prefix}\n{body}\n"
    findings, omitted = _observations(source, limit=1)
    assert omitted == 0 and [r["quote"] for r in findings] == ["assert current"]


@pytest.mark.parametrize("source", [
    "def rate():\n    if active: return 0\n    assert visible",
    "def rate():\n    yield 0\n    assert visible",
    "def rate():\n    yield from previous\n    assert visible",
    "def rate():\n    def previous(): return 0\n    assert visible",
    "def rate():\n    for line in lines: return line\n    assert visible",
    "def rate():\n    with suppress(ValueError): raise ValueError()\n    assert visible",
    "def rate():\n    try: return compute()\n    finally: assert visible",
    "def rate():\n    try: return compute()\n    except ValueError: assert visible",
    "def rate():\n    try: raise ValueError()\n    except ValueError: pass\n    assert visible",
    "def rate():\n    match status:\n        case 1: return 0\n        case 2: assert visible",
    "def rate():\n    if active: return 0\n    else: assert visible",
    "for item in items:\n    for entry in item: break\n    assert visible",
    "for item in items:\n    if item: continue\n    assert visible",
    "for item in items:\n    break\nelse:\n    assert visible",
    "for item in items:\n    continue\nassert visible",
    "assert False\nassert visible",
    "def rate():\n    if ready(): raise ValueError()\n    assert visible",
    "def rate():\n    if False: return 0\n    assert visible",
    "class Price:\n    def quote(self): return 0\n    assert visible",
])
def test_local_exits_do_not_hide_independent_statements(source):
    findings, omitted = _observations(source)
    assert not omitted
    assert sum("assert visible" in row["quote"] for row in findings) == 1


@pytest.mark.parametrize("code,rule", [
    ("def rate():\n    return price is -1\n    assert dead", "ANA103"),
    ("def rate():\n    raise ValueError(price is 2)\n    assert dead", "ANA103"),
    ("def rate(values=[]):\n    return 2\n    assert dead", "ANA101"),
    ("@register(price is 9)\ndef rate():\n    return 2\n    assert dead", "ANA103"),
    ("def rate():\n    try: return 2\n    finally: assert visible", "ANA104"),
])
def test_exit_value_and_other_definition_fields_stay_visible(code, rule):
    findings, omitted = _observations(code)
    assert not omitted and [r["rule_id"] for r in findings] == [rule]


def test_planner_and_dispatch_share_one_walk_without_storing_a_filtered_rule_set(project, capsys, monkeypatch):
    from anaconda_harness import static_rules, triage

    repo, profile, _ = project
    path = "src/rate.py"
    code = ("def price(items=[]):\n    assert items\n    return items\n    x = fee is -7\n")
    (repo / path).write_bytes(code.encode())
    commit(repo)
    visits = []
    original = static_rules.review_nodes

    def traced(tree):
        if isinstance(tree, ast.Module):
            visits.append(tree)
        yield from original(tree)

    monkeypatch.setattr(static_rules, "review_nodes", traced)
    monkeypatch.setattr(triage, "review_nodes", traced)
    shared = AstCache()
    args = ["--repo", repo, "--scope", path, "--authorized", "--ledger-dir", profile, "--analyze"]
    for enabled, expected in [([], ["ANA101", "ANA104"]), (["--rule", "ANA104"], ["ANA104"]),
                              (["--rule", "ANA101"], ["ANA101"])]:
        report = invoke([*args, *enabled], capsys, ast_cache=shared)
        assert [row["rule_id"] for row in report["findings"]] == expected
        assert "rule:ANA103" not in report["planning"]["covered_goals"]
        assert len(visits) == 1
        visits.clear()


@pytest.mark.parametrize("comparison", ["    is\n    -9", "    is not\n    7", "    is\n    'missing'"])
def test_long_identity_chain_keeps_the_decisive_pair(comparison):
    before = "".join(f"    < amount{i}\n" for i in range(9))
    source = f"match_fee = (\n    base\n{before}{comparison}\n    < ceiling\n    < total\n)\n"
    findings, omitted = _observations(source)
    finding, = findings
    assert finding["rule_id"] == "ANA103" and finding["partial_evidence"] and not omitted
    references = finding["references"]
    assert len(references) == 8
    cited = [ref["line"] for ref in references]
    assert cited == sorted(set(cited))
    assert {11, 12, 13, 15} <= set(cited)
    assert all(ref["quote"] == source.splitlines()[ref["line"] - 1] for ref in references)


@pytest.mark.parametrize("block", [
    "if active: return 2\nelif premium: return 3\nelse: raise ArithmeticError",
    "if active: return 2\nelif premium: return 3\nelif trial: return 4\nelse: return 5",
    "if active: return 2\nelif True: raise ArithmeticError",
    "if 0: pass\nelif premium: return 3\nelse: return 5",
    "try: compute()\nfinally: raise ArithmeticError",
    "try: compute()\nexcept LookupError: pass\nfinally: return 1",
    "try: compute()\nexcept* LookupError: pass\nfinally: raise ArithmeticError",
    "match category:\n    case 'free': return 0\n    case _: return 2",
    "match category:\n    case 1 if active: return 1\n    case other: raise ValueError(other)",
    "for item in (4,): return item",
    "for item in [fee]: raise ValueError(item)",
    "for item in [*fees, 3]: return item",
])
def test_definite_exits_do_not_displace_a_later_live_observation(block):
    body = "\n".join("    " + line for line in block.splitlines())
    source = f"def subtotal():\n{body}\n    assert dead\n\ndef total():\n    assert visible\n"
    findings, omitted = _observations(source, limit=1)
    assert not omitted
    assert [row["line"] for row in findings] == [len(source.splitlines())]


@pytest.mark.parametrize("block", [
    "if active: return 1\nelif premium: return 2",
    "if active: return 1\nelif premium: apply()\nelse: return 3",
    "if active: return 1\nelif premium: return 2\nelse: yield 3",
    "if active: return 1\nif not active: return 2",
    "try: compute()\nexcept ValueError: return 2",
    "try: compute()\nfinally:\n    if active: raise ValueError",
    "try: return compute()\nexcept ValueError: pass\nfinally: log()",
    "match category:\n    case 'free': return 0\n    case _ if active: return 2",
    "match category:\n    case 'free': return 0\n    case [other]: return other",
    "match category:\n    case 'free': yield 0\n    case _: return 2",
    "match category:\n    case 0: return 1\n    case 1: return 2",
    "for item in []: return item",
    "for item in [*fees]: return item",
    "for item in (*fees,): return item",
    "for item in fees: raise ValueError",
    "for item in (1, 2): break",
    "for item in (1,): continue",
    "for item in (1,):\n    if active: break\n    return item",
    "for item in [2]:\n    if premium: continue\n    raise ValueError",
    "for item in (1,):\n    if active: return item",
])
def test_potential_fallthrough_keeps_the_observation(block):
    body = "\n".join("    " + line for line in block.splitlines())
    source = f"def subtotal():\n{body}\n    assert visible\n"
    findings, omitted = _observations(source)
    assert not omitted
    assert [row["line"] for row in findings] == [len(source.splitlines())]


def test_long_elif_chains_are_checked_in_linear_work(monkeypatch):
    from anaconda_harness import static_rules

    count = 120
    body = "    if code == 0: return 1\n" + "".join(
        f"    elif code == {i}: return {i+1}\n" for i in range(1, count)
    )
    source = "def rate(code):\n" + body + "    else: raise ValueError(code)\n    assert dead\n"
    original = static_rules._literal_truth
    probes = 0

    def count_probes(node):
        nonlocal probes
        probes += 1
        return original(node)

    monkeypatch.setattr(static_rules, "_literal_truth", count_probes)
    findings, omitted = _observations(source)
    assert not findings and not omitted
    assert probes <= 3 * count


@pytest.mark.parametrize("block", [
    "if active: return 3\nelif amount is -7: return 4\nelse: return 5",
    "try: check()\nfinally: raise ValueError(amount is -7)",
    "match amount:\n    case 4 if amount is -7: return 3\n    case _: return 4",
    "for item in (amount is -7,): return item",
])
def test_condition_or_exit_expression_remains_visible(block):
    body = "\n".join("    " + line for line in block.splitlines())
    source = f"def subtotal():\n{body}\n    assert dead\n"
    findings, omitted = _observations(source)
    assert not omitted
    assert [row["rule_id"] for row in findings] == ["ANA103"]
    assert "amount is -7" in findings[0]["quote"]


@pytest.mark.parametrize("left,right", [("amount", "-7"), ("0", "balance")])
@pytest.mark.parametrize("gap", [1, 2, 3])
@pytest.mark.parametrize("notes", [0, 7, 24])
def test_long_comparison_preserves_both_operands_and_split_operator_around_comments(left, right, gap, notes):
    prefix = "ok = (\n    base\n" + "    < limit\n" * 10
    parts = [f"    < {left}", "    is", "    not", f"    {right}"]
    parts.insert(gap, "    # Old price is not required.\n" * notes)
    source = prefix + "\n".join(parts) + "\n    < top\n)\n"
    findings, omitted = _observations(source)
    finding, = findings
    assert not omitted and finding["partial_evidence"]
    refs = finding["references"]
    assert len(refs) == 8 and [r["line"] for r in refs] == sorted({r["line"] for r in refs})
    assert all(source.splitlines()[r["line"] - 1] == r["quote"] for r in refs)
    assert {f"< {left}", "is", "not", right, "< top"} <= {r["quote"].strip() for r in refs}


@pytest.mark.parametrize("guard", [
    "raise RuntimeError('import disabled')",
    "if True: raise ImportError",
    "try: setup()\nfinally: raise SystemExit",
    "match mode:\n    case _: raise ValueError",
])
@pytest.mark.parametrize("definition,rule", [
    ("def charge():\n    assert valid\n    return 3\n    assert dead", "ANA104"),
    ("def charge(items=[]): return sum(items)", "ANA101"),
    ("async def charge(): return amount is 2", "ANA103"),
    ("class Basket:\n    def amount(self):\n        assert ready", "ANA104"),
])
def test_top_level_declarations_remain_reviewable_after_module_exit(guard, definition, rule):
    source = f"{guard}\nassert skipped\n{definition}\nassert still_skipped\n"
    findings, omitted = _observations(source)
    assert not omitted and [item["rule_id"] for item in findings] == [rule]
    assert findings[0]["quote"] in definition.splitlines()
