"""Offline checks for RSI planning and focused candidate boundaries."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from anaconda_harness import codex_models, i18n, ledger, rsi
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.policy import ScopePolicy
from anaconda_harness.provenance import Reply
from tests.test_rsi import GENEROUS_BUDGET, Fakes, ab, args_cycle, call, environment, journal


@pytest.fixture
def planning(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    plan = SimpleNamespace(
        root=repo,
        commit="a" * 40,
        targets=("pkg/target.py", "pkg/other.py"),
        neighbors=("pkg/helper.py",),
        prompt="conteúdo de código que não deve aparecer na prévia",
        policy=ScopePolicy(allow_send=False),
        estimated_tokens=123,
    )
    prepare = Mock(return_value=plan)
    monkeypatch.setattr(rsi, "repository_root", lambda _repo: repo)
    monkeypatch.setattr(rsi.implementation, "prepare", prepare)
    monkeypatch.setattr(rsi.implementation, "send", Mock(side_effect=AssertionError("envio inesperado")))
    monkeypatch.setattr(rsi, "execute_cycle", Mock(side_effect=AssertionError("execução inesperada")))
    monkeypatch.setattr(rsi, "record", Mock(side_effect=AssertionError("diário inesperado")))
    monkeypatch.setattr("builtins.input", Mock(side_effect=AssertionError("confirmação inesperada")))
    return repo, tmp_path / "profile", prepare, plan


@pytest.mark.parametrize("action, flag", [("ciclo", "--previa"), ("cycle", "--preview")])
def test_preview_reports_focused_plan_without_side_effects(planning, capsys, action, flag):
    repo, profile, prepare, plan = planning
    result = rsi.main_cli([action, "--repo", str(repo), "--scope", "pkg", "--ledger-dir", str(profile),
                           flag, "--alvo", "pkg/target.py", "--target", "pkg/other.py", "--model", "model-x"])
    output = capsys.readouterr().out
    assert result == 0
    assert all(item in output for item in ("pkg/target.py", "pkg/other.py", "pkg/helper.py", "read-only",
                                           plan.commit, "model-x", "123", "blocked"))
    assert "Local RSI cycle preview" in output and "Nothing was sent or executed." in output
    assert plan.prompt not in output
    assert prepare.call_args.kwargs == {"target_paths": ("pkg/target.py", "pkg/other.py"), "preview": True}
    assert not profile.exists()
    rsi.implementation.send.assert_not_called()
    rsi.execute_cycle.assert_not_called()
    rsi.record.assert_not_called()


@pytest.mark.parametrize("language", ["pt", "en"])
@pytest.mark.parametrize("tokens, cost, reason", [
    (125, "0.125", ""), (124, "0.125", "tokens"), (125, "0.124", "cost"), (1, "0.001", "tokens"),
])
def test_preview_explains_when_the_first_proposal_exceeds_the_budget(planning, capsys, language, tokens, cost, reason):
    repo, profile, _, plan = planning
    with i18n.using(language):
        assert rsi.main_cli(["cycle", "--preview", "--repo", str(repo), "--scope", "pkg",
                             "--ledger-dir", str(profile), "--max-cycles", "1", "--max-output", "2",
                             "--usd-per-mtok", "1000", "--max-tokens", str(tokens), "--max-cost", cost,
                             "--deadline", "0.4"]) == 0
    output = capsys.readouterr().out
    pt = language == "pt"
    assert ("1 ciclo," if pt else "1 cycle,") in output
    assert ("0,4 s" if pt else "0.4 s") in output
    assert ("US$ " + cost.replace(".", ",") if pt else "USD " + cost) in output
    assert ("~US$ 0,125" if pt else "~USD 0.125") in output
    warning = "Nenhuma proposta" if pt else "No proposal"
    assert (warning in output) == bool(reason)
    if reason:
        assert ("--max-tokens" if reason == "tokens" else "--max-custo" if pt else "--max-cost") in output
    assert plan.prompt not in output and not profile.exists()
    rsi.implementation.send.assert_not_called()
    rsi.execute_cycle.assert_not_called()
    rsi.record.assert_not_called()


@pytest.mark.parametrize("language", ["pt", "en"])
def test_preview_distinguishes_an_exact_reservation_from_a_lower_limit(planning, capsys, language):
    repo, profile, _, _ = planning
    options = ["cycle", "--preview", "--repo", str(repo), "--scope", "pkg", "--ledger-dir", str(profile),
               "--max-cycles", "3", "--max-output", "2", "--max-tokens", "375", "--deadline", "1e-6"]
    with i18n.using(language):
        assert rsi.main_cli([*options, "--max-cost", "0.001875"]) == 0
        exact = capsys.readouterr().out
        assert rsi.main_cli([*options, "--max-cost", "0.0018749999999999997"]) == 0
        lower = capsys.readouterr().out
    pt = language == "pt"
    assert ("3 ciclos, 375 tokens, US$ 0,001875, prazo de 0,000001 s." if pt else
            "3 cycles, 375 tokens, USD 0.001875, deadline 0.000001 s.") in exact
    assert ("~US$ 0,001875." if pt else "~USD 0.001875.") in exact
    warning = "Nenhuma proposta" if pt else "No proposal"
    assert warning not in exact and warning in lower
    assert not profile.exists()
    rsi.implementation.send.assert_not_called()
    rsi.execute_cycle.assert_not_called()


@pytest.mark.parametrize("language, expected", [("pt", "1 registro ("), ("en", "1 entry (")])
def test_status_with_a_single_entry(tmp_path, capsys, language, expected):
    rsi.record(tmp_path, "inicio", {})
    with i18n.using(language):
        assert rsi.main_cli(["status", "--ledger-dir", str(tmp_path)]) == 0
    assert expected in capsys.readouterr().out


def test_local_cycle_help_explains_english_options(capsys):
    with pytest.raises(SystemExit) as exit_code:
        rsi.main_cli(["cycle", "--help"])
    assert exit_code.value.code == 0
    help_text = " ".join(capsys.readouterr().out.split())
    for term in ("--preview", "--target", "production file", "reasoning level", "without submitting"):
        assert term in help_text
    assert "gpt-6.3-astra" in help_text and "persistent" in help_text


@pytest.mark.parametrize("limit, count, stop", [
    ("tokens", 0, "max_tokens_previsto"),
    ("cost", 0, "max_custo_previsto"),
    ("equal", 1, "max_ciclos"),
    ("next", 1, "max_tokens_previsto"),
])
def test_cli_reserves_the_request_with_metrics_and_previous_rejections(environment, limit, count, stop):
    repo, _, profile = environment
    request = rsi.metrics_request(ab(5, 0.8, 0.5, 1000))
    plan = rsi.implementation.prepare(repo, ".", profile, request, target_paths=("calc.py",),
                                      kind=rsi.patch_kind.CHANGE)
    tokens = plan.estimated_tokens + 16
    # The second request also includes the first rejection, so two copies
    # of the first reservation no longer suffice.
    ceiling = {"tokens": tokens - 1, "next": 2 * tokens}.get(limit, tokens)
    cost = (tokens - 1) / 100_000 if limit == "cost" else 10
    args = args_cycle(environment, "--authorized", "--target", "calc.py", "--max-output", "16",
                      "--max-cycles", "2" if limit == "next" else "1", "--max-tokens", str(ceiling),
                      "--usd-per-mtok", "10", "--max-cost", str(cost))
    with (
        i18n.using("pt" if limit == "cost" else "en"),
        patch.object(rsi, "evaluate_with_ab", side_effect=Fakes().evaluate),
        patch.object(rsi.implementation, "send", return_value=Reply("sem patch", {}, {})) as send,
    ):
        code, output, error, seen = call(args, ["RSI"])
    assert code == 0 and not error and len(seen) == 1
    assert send.call_count == count
    assert stop in output
    if limit == "cost":
        amount = str(tokens / 100_000).replace(".", ",")
        assert f"reserva de ~US$ {amount} ultrapassaria --max-custo" in output
    elif limit == "tokens":
        assert f"Reserving ~{tokens} tokens would exceed --max-tokens" in output
    elif limit == "next":
        assert "The next request was not sent" in output
    else:
        assert "The next request was not sent" not in output
    assert len(ledger.patches(profile)) == count
    end = journal(profile)[-1]["dados"]
    assert end["parada"] == stop and end["tokens"] == tokens * count


def test_no_patch_attempt_if_time_runs_out_while_building_the_prompt(environment):
    repo, dev, profile = environment
    now = 0.0
    prepare = rsi.implementation.prepare

    def slow_prepare(*args, **kwargs):
        nonlocal now
        plan = prepare(*args, **kwargs)
        now = GENEROUS_BUDGET.timeout_s
        return plan

    generate = rsi.implementation_generator(repo, ".", profile, provider="codex", model="fixture",
                                            max_output=16, target_paths=("calc.py",))
    with patch.object(rsi.implementation, "prepare", slow_prepare), patch.object(rsi.implementation, "send") as send:
        report = rsi.execute_cycle(repo, dev, generate_patch=generate, evaluate=Fakes().evaluate,
                                   approve_patch=lambda *_: False, budget=GENEROUS_BUDGET, data_dir=profile,
                                   clock=lambda: now)
    send.assert_not_called()
    assert report.stop == "prazo" and not report.cycles
    assert ledger.patches(profile) == []


@pytest.mark.parametrize("missing", ["repo", "scope"])
def test_preview_requires_repo_and_scope(planning, missing):
    repo, _, prepare, _ = planning
    args = ["ciclo", "--preview"]
    if missing != "repo":
        args += ["--repo", str(repo)]
    if missing != "scope":
        args += ["--scope", "pkg"]
    assert rsi.main_cli(args) != 0
    prepare.assert_not_called()


def test_rsi_accepts_windows_relative_selection(planning):
    repo, _, prepare, plan = planning
    plan.targets = ("pkg/target.py",)
    assert rsi.main_cli(["ciclo", "--previa", "--repo", str(repo), "--scope", r".\pkg",
                         "--alvo", r".\pkg\target.py"]) == 0
    assert prepare.call_args.args[1] == "pkg"
    assert prepare.call_args.kwargs["target_paths"] == ("pkg/target.py",)


def test_rsi_inventory_preserves_utf8_names_without_including_directories(tmp_path):
    repo = tmp_path / "repo"
    fixture_repository(repo, {"src/cálculo.py": "VALUE = 1\n", "src/loja antiga.py": "VALUE = 2\n"}, "loja")
    assert rsi._inventory(repo, rsi._head(repo)) == {"src/cálculo.py", "src/loja antiga.py"}


def test_rsi_inventory_reads_the_whole_tree_beyond_the_command_output_limit(tmp_path):
    from anaconda_harness.sandbox_git import OUTPUT_LIMIT

    repo = tmp_path / "repo"
    fixture_repository(repo, {"modulo.py": "VALUE = 1\n"}, "base")
    blob = rsi._git(repo, ["rev-parse", "HEAD:modulo.py"]).output.strip()
    # A large Git tree can share one blob. No need to create the working files.
    paths = [f"modulo_{n:05d}_para_verificar_a_selecao_de_arquivos.py" for n in range(1500)]
    assert len("\n".join(paths)) > OUTPUT_LIMIT
    entries = "".join(f"100644 blob {blob}\t{path}\0" for path in paths)
    tree = rsi._git(repo, ["mktree", "-z"], entries.encode("utf-8"))
    assert tree.code == 0
    assert rsi._inventory(repo, tree.output.strip()) == set(paths)


@pytest.mark.parametrize("target", ["tests/test_old.py", "pkg/tests/example.py", "pkg/test_unit.py"])
def test_explicit_targets_must_be_production_files(planning, target):
    repo, _, prepare, _ = planning
    assert rsi.main_cli(["cycle", "--repo", str(repo), "--scope", "pkg", "--preview", "--target", target]) != 0
    prepare.assert_not_called()


def test_preview_verifies_optional_seal_and_rejects_overlap(planning, tmp_path):
    repo, _, prepare, _ = planning
    dev = tmp_path / "dev"
    dev.mkdir()
    (dev / "case.txt").write_text("fixture", encoding="utf-8")
    base = ["ciclo", "--preview", "--repo", str(repo), "--scope", "pkg", "--dev-set"]
    assert rsi.main_cli([*base, str(dev)]) != 0
    prepare.assert_not_called()
    rsi.seal_dataset(dev)
    assert rsi.main_cli([*base, str(dev)]) == 0
    assert prepare.call_count == 1
    inside = repo / "dev"
    inside.mkdir()
    rsi.seal_dataset(inside)
    assert rsi.main_cli([*base, str(inside)]) != 0
    assert rsi.main_cli([*base, str(tmp_path)]) != 0
    assert prepare.call_count == 1


@pytest.mark.parametrize("field", ["max_cost_usd", "timeout_s", "max_cycles", "max_tokens"])
@pytest.mark.parametrize("number", [float("nan"), float("inf"), float("-inf")])
def test_budget_rejects_nonfinite_values(field, number):
    values = dict(max_cycles=1, max_tokens=100, max_cost_usd=1.0, timeout_s=60.0)
    values[field] = number
    with pytest.raises(ValueError):
        rsi.Budget(**values)


@pytest.mark.parametrize("flag", ["--max-cost", "--deadline", "--usd-per-mtok"])
@pytest.mark.parametrize("number", ["nan", "inf", "-inf"])
def test_preview_rejects_nonfinite_budget_before_preparation(planning, flag, number):
    repo, _, prepare, _ = planning
    assert rsi.main_cli(["cycle", "--repo", str(repo), "--scope", "pkg", "--preview", f"{flag}={number}"]) != 0
    prepare.assert_not_called()


@pytest.mark.parametrize("options", [["--model", "modelo inválido"], ["--model", ""],
                                     ["--provider", "claude-code", "--blue"]])
def test_invalid_model_or_provider_fails_before_planning(planning, options):
    repo, _, prepare, _ = planning
    assert rsi.main_cli(["ciclo", "--repo", str(repo), "--scope", "pkg", "--previa", *options]) != 0
    prepare.assert_not_called()


def test_generator_passes_the_same_focused_targets_to_preparation(monkeypatch, tmp_path):
    plan = SimpleNamespace(prompt="pedido", estimated_tokens=123, commit="a" * 40,
                           targets=("pkg/target.py",))
    prepare = Mock(return_value=plan)
    monkeypatch.setattr(rsi.implementation, "prepare", prepare)
    monkeypatch.setattr(rsi.implementation, "send", lambda *_: Reply("sem patch", {}, {}))
    generate = rsi.implementation_generator(tmp_path, "pkg", tmp_path, provider="codex", model="m",
                                            target_paths=("pkg/target.py",), expected_commit=plan.commit)
    generate("pedido")
    assert prepare.call_args.kwargs["target_paths"] == ("pkg/target.py",)


@pytest.mark.parametrize("commit, targets", [("b" * 40, ("pkg/target.py",)),
                                             ("a" * 40, ("pkg/other.py",))])
def test_generator_rejects_changed_commit_or_targets_before_send(monkeypatch, tmp_path, commit, targets):
    plan = SimpleNamespace(prompt="pedido", estimated_tokens=123, commit=commit, targets=targets)
    monkeypatch.setattr(rsi.implementation, "prepare", Mock(return_value=plan))
    send = Mock(side_effect=AssertionError("envio inesperado"))
    monkeypatch.setattr(rsi.implementation, "send", send)
    generate = rsi.implementation_generator(tmp_path, "pkg", tmp_path, provider="codex", model="m",
                                            target_paths=("pkg/target.py",), expected_commit="a" * 40)
    with pytest.raises(ValueError):
        generate("pedido")
    send.assert_not_called()


def test_generator_rejects_changed_unfocused_selection_before_send(monkeypatch, tmp_path):
    plan = SimpleNamespace(prompt="pedido", estimated_tokens=123, commit="a" * 40, targets=("pkg/other.py",))
    monkeypatch.setattr(rsi.implementation, "prepare", Mock(return_value=plan))
    send = Mock(side_effect=AssertionError("envio inesperado"))
    monkeypatch.setattr(rsi.implementation, "send", send)
    generate = rsi.implementation_generator(tmp_path, "pkg", tmp_path, provider="codex", model="m",
                                            expected_commit=plan.commit, expected_targets=("pkg/target.py",))
    with pytest.raises(ValueError):
        generate("pedido")
    send.assert_not_called()


def test_preview_rejects_unrequested_files_in_focused_selection(planning):
    repo, _, prepare, _ = planning
    assert rsi.main_cli(["cycle", "--repo", str(repo), "--scope", "pkg", "--preview",
                         "--target", "pkg/target.py"]) != 0
    prepare.assert_called_once()


def test_real_cycle_passes_estimated_targets_and_commit_to_execution(planning, monkeypatch):
    repo, profile, prepare, plan = planning
    plan.policy = ScopePolicy()
    plan.targets = ("pkg/target.py",)
    dev = repo.parent / "dev"
    dev.mkdir()
    (dev / "case.txt").write_text("fixture", encoding="utf-8")
    rsi.seal_dataset(dev)
    monkeypatch.setattr("builtins.input", lambda _prompt: "RSI")
    report = rsi.Report(rsi.Metrics(1, 1.0, 1.0, 1), (), "max_ciclos", 0, 0.0)
    execute = Mock(return_value=report)
    monkeypatch.setattr(rsi, "execute_cycle", execute)
    assert rsi.main_cli(["ciclo", "--repo", str(repo), "--scope", "pkg", "--dev-set", str(dev),
                         "--ledger-dir", str(profile), "--authorized", "--target", "pkg/target.py"]) == 0
    assert prepare.call_args.kwargs["target_paths"] == ("pkg/target.py",)
    assert execute.call_args.kwargs["target_paths"] == plan.targets
    assert execute.call_args.kwargs["expected_commit"] == plan.commit


def _edit(path):
    return (f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
            "@@ -1 +1 @@\n-VALUE = 1\n+VALUE = 2\n")


def _new(path):
    return (f"diff --git a/{path} b/{path}\nnew file mode 100644\n--- /dev/null\n+++ b/{path}\n"
            "@@ -0,0 +1 @@\n+VALUE = 2\n")


@pytest.mark.parametrize("diff", [_edit("pkg/other.py"), _new("pkg/new.py"),
                                  _new("pkg/test_new.py"), _edit("tests/test_old.py")])
def test_focused_candidate_rejects_other_files_before_review_or_execution(diff, monkeypatch):
    approve = Mock(side_effect=AssertionError("revisão inesperada"))
    monkeypatch.setattr(rsi, "with_worktree", Mock(side_effect=AssertionError("execução inesperada")))
    reasons, metrics = rsi._candidate(None, diff, {"pkg/target.py", "pkg/other.py", "tests/test_old.py"},
                                      ScopePolicy(), approve, target_paths=("pkg/target.py",))
    assert reasons and metrics is None
    approve.assert_not_called()


def test_focused_candidate_allows_new_test_to_reach_review(monkeypatch):
    approve = Mock(return_value=False)
    monkeypatch.setattr(rsi, "with_worktree", Mock(side_effect=AssertionError("execução inesperada")))
    diff = _edit("pkg/target.py") + _new("tests/test_new_focus.py")
    reasons, metrics = rsi._candidate(None, diff, {"pkg/target.py", "tests/test_old.py"}, ScopePolicy(),
                                      approve, target_paths=("pkg/target.py",))
    assert reasons == [rsi.REVIEW_REJECTED] and metrics is None
    approve.assert_called_once()


def test_focused_cycle_rejects_candidate_before_review(tmp_path):
    repo = tmp_path / "repo"
    fixture_repository(repo, {"pkg/target.py": "VALUE = 1\n", "pkg/other.py": "VALUE = 1\n",
                              "tests/test_old.py": "VALUE = 1\n",
                              "benchmarks/ab_contexto.py": "VALUE = 1\n"}, "fixture")
    dev = tmp_path / "dev"
    dev.mkdir()
    (dev / "case.txt").write_text("fixture", encoding="utf-8")
    rsi.seal_dataset(dev)
    arm = {"casos": 1, "completos": 1, "recall_essenciais_medio": 1.0,
           "precisao_relevantes_media": 1.0, "bytes_total": 1, "falhas": 0}
    case = {"completo": True, "recall_essenciais": 1.0, "precisao_relevantes": 1.0, "bytes": 1}
    evaluate = Mock(return_value={"agregados": {"geral": {"anaconda": arm}},
                                  "casos": [{"bracos": {"anaconda": case}}]})
    approve = Mock(side_effect=AssertionError("revisão inesperada"))
    result = rsi.execute_cycle(repo, dev, generate_patch=lambda _: rsi.Proposal(_edit("pkg/other.py")),
                               evaluate=evaluate, approve_patch=approve, budget=rsi.Budget(1, 1000, 1.0, 60.0),
                               data_dir=tmp_path / "profile", target_paths=("pkg/target.py",))
    assert result.cycles[0].state == "REJEITADO"
    assert evaluate.call_count == 1
    approve.assert_not_called()


@pytest.mark.parametrize("action, flag", [("ciclo", "--esforco"), ("cycle", "--effort")])
def test_preview_validates_and_displays_effort_without_sending(planning, monkeypatch, capsys, action, flag):
    repo, _, prepare, _ = planning
    validate = Mock()
    monkeypatch.setattr(codex_models, "validate_effort", validate, raising=False)
    assert rsi.main_cli([action, "--repo", str(repo), "--scope", "pkg", "--preview", "--provider", "codex",
                         "--model", "gpt-6.3-astra", flag, "persistent", "--prazo", "45"]) == 0
    output = capsys.readouterr().out.casefold()
    assert "persistent" in output and "more tokens" in output and "budget" in output and "45" in output
    validate.assert_called_once_with("codex", "gpt-6.3-astra", "persistent")
    prepare.assert_called_once()
    rsi.implementation.send.assert_not_called()
    rsi.execute_cycle.assert_not_called()


@pytest.mark.parametrize("provider, model", [("codex", "gpt-6.2"), ("claude-code", "claude-test")])
def test_invalid_effort_is_rejected_before_preparation(planning, monkeypatch, provider, model):
    repo, _, prepare, _ = planning
    validate = Mock(side_effect=ValueError("esforço incompatível"))
    monkeypatch.setattr(codex_models, "validate_effort", validate, raising=False)
    assert rsi.main_cli(["cycle", "--repo", str(repo), "--scope", "pkg", "--preview", "--provider", provider,
                         "--model", model, "--effort", "persistent"]) != 0
    validate.assert_called_once_with(provider, model, "persistent")
    prepare.assert_not_called()


@pytest.mark.parametrize("provider, model, effort, allowed", [
    ("codex", "gpt-6.3-astra", "persistent", True),
    ("codex", "gpt-6.2", "persistent", False),
    ("codex", "gpt-6.2", "high", True),
    ("codex", "gpt-6.3-astra", "invalid", False),
    ("claude-code", "claude-test", "high", False),
])
def test_preview_uses_real_local_effort_validator(planning, monkeypatch, provider, model, effort, allowed):
    repo, _, prepare, _ = planning
    monkeypatch.setattr(codex_models, "catalog", Mock(side_effect=AssertionError("consulta inesperada")))
    code = rsi.main_cli(["cycle", "--repo", str(repo), "--scope", "pkg", "--preview", "--provider", provider,
                         "--model", model, "--effort", effort])
    assert (code == 0) is allowed
    assert prepare.call_count == int(allowed)
    codex_models.catalog.assert_not_called()


@pytest.mark.parametrize("provider, model, effort", [
    ("codex", "gpt-6.3-astra", None), ("codex", "gpt-6.3-astra", "persistent"),
    ("claude-code", "claude-sonnet-4-6", None),
])
def test_real_cycle_passes_effort_and_one_deadline_only_after_acceptance(planning, monkeypatch, provider, model, effort):
    repo, profile, _, plan = planning
    plan.policy = ScopePolicy()
    dev = repo.parent / "dev"
    dev.mkdir()
    (dev / "case.txt").write_text("fixture", encoding="utf-8")
    rsi.seal_dataset(dev)
    events = []
    validate = Mock()
    monkeypatch.setattr(codex_models, "validate_effort", validate, raising=False)
    monkeypatch.setattr("builtins.input", lambda _prompt: events.append("aceite") or "RSI")
    clock = Mock(side_effect=lambda: events.append("relógio") or 100.0)
    monkeypatch.setattr(rsi, "time", SimpleNamespace(monotonic=clock))
    generator = Mock(return_value=Mock())
    monkeypatch.setattr(rsi, "implementation_generator", generator)
    report = rsi.Report(rsi.Metrics(1, 1.0, 1.0, 1), (), "max_ciclos", 0, 0.0)
    monkeypatch.setattr(rsi, "execute_cycle", Mock(return_value=report))
    args = ["cycle", "--repo", str(repo), "--scope", "pkg", "--dev-set", str(dev), "--authorized",
            "--ledger-dir", str(profile), "--provider", provider, "--model", model, "--deadline", "45"]
    if effort:
        args += ["--effort", effort]
    assert rsi.main_cli(args) == 0
    generator.assert_called_once()
    rsi.execute_cycle.assert_called_once()
    kwargs = generator.call_args.kwargs
    cycle = rsi.execute_cycle.call_args.kwargs
    assert cycle["generate_patch"] is generator.return_value
    assert kwargs["deadline"] == cycle["deadline"] == 145.0
    assert kwargs["effort"] == effort
    clock.assert_called_once_with()
    assert events == ["aceite", "relógio"]
    if effort:
        validate.assert_called_once_with(provider, model, effort)
    else:
        validate.assert_not_called()


@pytest.mark.parametrize("effort", [None, "persistent"])
def test_generator_shares_the_same_deadline_across_requests(monkeypatch, tmp_path, effort):
    plan = SimpleNamespace(prompt="pedido", estimated_tokens=123)
    monkeypatch.setattr(rsi.implementation, "prepare", Mock(return_value=plan))
    now = 50.0
    monkeypatch.setattr(rsi, "time", SimpleNamespace(monotonic=lambda: now))
    send = Mock(return_value=Reply("sem patch", {}, {}))
    monkeypatch.setattr(rsi.implementation, "send", send)
    generate = rsi.implementation_generator(tmp_path, "pkg", tmp_path, provider="codex", model="gpt-6.3-astra",
                                            effort=effort, deadline=60.0)
    for now in (50.0, 59.0):
        generate("pedido")
        send.assert_called_once_with("pedido", "codex", "gpt-6.3-astra", False, effort=effort, deadline=60.0)
        send.reset_mock()
    now = 60.0
    with pytest.raises(ValueError, match="prazo"):
        generate("pedido")
    send.assert_not_called()


@pytest.mark.parametrize("effort", [None, "persistent"])
def test_generator_does_not_send_if_preparation_consumes_deadline(monkeypatch, tmp_path, effort):
    now = [50.0]
    monkeypatch.setattr(rsi, "time", SimpleNamespace(monotonic=lambda: now[0]))

    def prepare(*_args, **_kwargs):
        now[0] = 60.0
        return SimpleNamespace(prompt="pedido", estimated_tokens=123)

    monkeypatch.setattr(rsi.implementation, "prepare", prepare)
    send = Mock(side_effect=AssertionError("envio fora do prazo"))
    monkeypatch.setattr(rsi.implementation, "send", send)
    generate = rsi.implementation_generator(tmp_path, "pkg", tmp_path, provider="codex", model="gpt-6.3-astra",
                                            effort=effort, deadline=60.0)
    with pytest.raises(ValueError, match="prazo"):
        generate("pedido")
    send.assert_not_called()


@pytest.mark.parametrize("effort", [None, "persistent"])
def test_generator_does_not_prepare_if_deadline_already_expired(monkeypatch, tmp_path, effort):
    monkeypatch.setattr(rsi, "time", SimpleNamespace(monotonic=lambda: 60.0))
    prepare = Mock(side_effect=AssertionError("preparação fora do prazo"))
    monkeypatch.setattr(rsi.implementation, "prepare", prepare)
    generate = rsi.implementation_generator(tmp_path, "pkg", tmp_path, provider="codex", model="gpt-6.3-astra",
                                            effort=effort, deadline=60.0)
    with pytest.raises(ValueError, match="prazo"):
        generate("pedido")
    prepare.assert_not_called()


def test_generator_requires_finite_deadline_when_effort_is_requested(monkeypatch, tmp_path):
    send = Mock(side_effect=AssertionError("envio sem prazo"))
    monkeypatch.setattr(rsi.implementation, "send", send)
    for deadline in (None, float("inf"), float("nan")):
        with pytest.raises(ValueError, match="prazo"):
            generate = rsi.implementation_generator(tmp_path, "pkg", tmp_path, provider="codex",
                                                    model="gpt-6.3-astra", effort="persistent", deadline=deadline)
            generate("pedido")
    send.assert_not_called()


def test_generator_without_effort_keeps_legacy_send_call(monkeypatch, tmp_path):
    monkeypatch.setattr(rsi.implementation, "prepare", Mock(return_value=SimpleNamespace(prompt="p", estimated_tokens=1)))
    send = Mock(return_value=Reply("sem patch", {}, {}))
    monkeypatch.setattr(rsi.implementation, "send", send)
    rsi.implementation_generator(tmp_path, "pkg", tmp_path, provider="codex", model="m")("pedido")
    send.assert_called_once_with("p", "codex", "m", False)
