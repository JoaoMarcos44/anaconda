"""A review of one large source is a sequence of independently approved, bounded excerpts."""

import hashlib
import json
import re
import shlex

import pytest

from anaconda_harness import claude_code, cli, i18n, repository_actions, snapshot, terminal, workflow
from anaconda_harness.display import Cancelled
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.ledger import load
from anaconda_harness.provenance import Reply
from anaconda_harness.review import DEFAULT_MODELS, ProviderError


PATH = "src/café.py"
PROVIDER = "claude-code"
MODEL = DEFAULT_MODELS[PROVIDER]
TEXT = "".join(f'item_{i} = "café {i} \\\\x"\r\n' for i in range(1, 4001))


def repository(tmp_path, text=TEXT):
    repo, profile = tmp_path / "repo", tmp_path / "history"
    fixture_repository(repo, {PATH: text, "other.py": "item = 0\n"}, "review")

    def run(action, scope=PATH, **options):
        return repository_actions.run(repository_actions.RepositoryRequest(
            action=action, repo=repo, profile=profile, scope=scope, authorized=True, provider=PROVIDER, model=MODEL, **options))

    return repo, profile, run


def simulated(monkeypatch, seen, outside=False):
    def review(files, model, **options):
        seen.append((files.copy(), claude_code.audit_prompt(files, case_focus=options.get("case_focus"), skill=options.get("skill"))))
        lines = files[PATH].splitlines()
        finding = {"path": PATH, "line": 2, "quote": "item_4000 =" if outside else lines[1],
                   "observation": "Check this value.", "recommendation": "Confirm it with the owner.",
                   "references": [{"role": "context", "path": PATH, "line": 1, "quote": lines[0]}]}
        return Reply(json.dumps({"summary": "Fixture.", "findings": [finding], "limitations": []}), None,
                     {"reported_model": model})
    monkeypatch.setattr(claude_code, "review", review)


@pytest.mark.parametrize("budget", [5200, 32000, 200000])
def test_exact_budget_line_mapping_receipt_and_full_file_history(tmp_path, monkeypatch, budget):
    repo, profile, run = repository(tmp_path)
    seen = []
    simulated(monkeypatch, seen)
    options = dict(budget=budget, from_line=51)
    plan = run("plan", **options)
    preview = run("privacy", **options)
    assert preview["selection_status"] == plan["selection_status"] == "partial"
    assert preview["selected"] == plan["selected"] == [PATH] and preview["allowed_to_send"]
    excerpt = preview["source_excerpt"]
    assert excerpt == plan["source_excerpt"] and excerpt["first_line"] == 51 and excerpt["total_lines"] == 4000
    assert 52 <= excerpt["last_line"] < 4000
    assert not seen and "item_51" not in json.dumps(preview)
    report = run("audit", expected_selection=preview["selection_id"], **options)
    (files, prompt), = seen
    assert "excerpt" in prompt and "item_4000" not in prompt
    assert plan["planning"]["prompt_reserve_bytes"] == len(prompt.encode()) <= budget
    actual = "".join(TEXT.splitlines(keepends=True)[50:excerpt["last_line"]])
    assert files == {PATH: actual} and files[PATH].endswith("\r\n")
    assert len(actual.encode()) == report["coverage"]["source_bytes"] <= snapshot.MAX_FILE_BYTES
    assert report["coverage"]["digests"] == {PATH: hashlib.sha256(actual.encode()).hexdigest()}
    assert report["source_excerpt"] == load(profile, report["audit_id"])["source_excerpt"] == excerpt
    finding, = report["findings"]
    assert (finding["line"], finding["references"][0]["line"]) == (52, 51)
    assert not workflow.prior_coverage(profile, str(repo)) and not workflow.prior_git_blobs(profile, str(repo), [PATH])
    compared = run("compare", audit_id=report["audit_id"])
    assert "out_of_coverage" not in json.dumps(compared) and "item_52" in finding["quote"]


def test_pages_cover_every_line_including_unterminated_last_line(tmp_path):
    _, _, run = repository(tmp_path, TEXT.rstrip())
    first = 1
    while first <= 4000:
        preview = run("privacy", **({"from_line": first} if first > 1 else {}))
        assert preview["allowed_to_send"] and preview["source_excerpt"]["first_line"] == first
        assert preview["source_excerpt"]["last_line"] >= first
        first = preview["source_excerpt"]["last_line"] + 1
    assert first == 4001


@pytest.mark.parametrize("lines, budget", [(350, 5200), (1600, 32000)])
def test_prompt_escaping_can_require_an_excerpt_even_below_the_default_budget(tmp_path, lines, budget):
    text = 'x = "a" + "b"\r\n' * lines
    assert len(text.encode()) < snapshot.DEFAULT_REVIEW_BYTES
    _, _, run = repository(tmp_path, text)
    plan = run("plan", budget=budget)
    preview = run("privacy", budget=budget)
    assert plan["selected"] == preview["selected"] == [PATH]
    assert preview["allowed_to_send"] and plan["selection_status"] == "partial"
    assert plan["source_excerpt"] == preview["source_excerpt"]
    assert 1 <= plan["source_excerpt"]["last_line"] < lines
    assert plan["planning"]["prompt_reserve_bytes"] <= budget


def test_a_whole_file_keeps_its_history_and_is_read_once_per_preview(tmp_path, monkeypatch):
    text = TEXT[:36000].rsplit("\r\n", 1)[0]
    repo, profile, run = repository(tmp_path, text)
    seen = []
    simulated(monkeypatch, seen)
    result = run("audit", budget=100_000)
    assert "source_excerpt" not in result and result["selection_status"] == "selected_scope"
    assert seen[0][0] == {PATH: text}
    assert workflow.prior_coverage(profile, str(repo))[PATH] == hashlib.sha256(text.encode()).hexdigest()
    reads, original = [], snapshot._read_blobs

    def count(repo, rows, *args, **kwargs):
        reads.extend(row[0] for row in rows)
        return original(repo, rows, *args, **kwargs)

    monkeypatch.setattr(snapshot, "_read_blobs", count)
    plan = run("plan", budget=100_000, from_line=1, auto_lenses=True)
    assert "source_excerpt" not in plan and plan["selection_status"] == "selected_scope"
    assert plan["planning"]["modules"][0]["previous_coverage"] == 1
    assert reads == [PATH]


def test_a_preview_is_bound_to_the_range_even_if_the_text_repeats(tmp_path, monkeypatch):
    _, _, run = repository(tmp_path, "x = 1\n" * 20_000)
    seen = []
    simulated(monkeypatch, seen)
    preview = run("privacy")
    assert preview["selection_id"] != run("privacy", from_line=2)["selection_id"]
    with pytest.raises(ValueError, match="prévia"):
        run("audit", from_line=2, expected_selection=preview["selection_id"])
    assert not seen


def test_only_submitted_lines_can_be_evidence(tmp_path, monkeypatch):
    _, _, run = repository(tmp_path)
    simulated(monkeypatch, [], outside=True)
    with pytest.raises(ProviderError, match="citou"):
        run("audit")


def test_the_entire_file_is_checked_locally_even_when_only_the_start_would_go(tmp_path, monkeypatch):
    _, _, run = repository(tmp_path, TEXT + 'password = "synthetic-example-value"\n')
    seen = []
    simulated(monkeypatch, seen)
    checked = run("privacy")
    assert not checked["allowed_to_send"] and checked["flags"][0]["line"] == 4001
    assert "synthetic-example-value" not in json.dumps(checked)
    with pytest.raises(ValueError, match="privacidade"):
        run("audit")
    assert not seen


def test_privacy_preview_keeps_physical_line_numbers_outside_an_excerpt(tmp_path, monkeypatch):
    _, _, run = repository(tmp_path, "# heading\fcontinued\n" + TEXT + 'password = "synthetic-example-value"\n---')
    seen = []
    simulated(monkeypatch, seen)
    preview = run("privacy", from_line=100)
    assert not preview["allowed_to_send"] and preview["flags"][0]["line"] == 4002
    assert "synthetic-example-value" not in json.dumps(preview)
    with pytest.raises(ValueError, match="privacidade"):
        run("audit", from_line=100)
    assert not seen


@pytest.mark.parametrize("start", [0, -1, True, 4001, 10**20])
def test_an_invalid_line_never_changes_the_selection(tmp_path, start):
    _, _, run = repository(tmp_path)
    with pytest.raises(ValueError, match="linha|line"):
        run("plan", from_line=start)


def test_a_single_complete_line_must_fit_and_folders_are_never_expanded(tmp_path):
    _, _, run = repository(tmp_path, "#" * snapshot.MAX_FILE_BYTES + "\nnumber = 1\n")
    assert not run("privacy")["allowed_to_send"]
    assert run("privacy", from_line=2)["source_excerpt"]["last_line"] == 2
    assert run("plan", scope=".")["selected"] == ["other.py"]
    with pytest.raises(ValueError, match="arquivo|file"):
        run("plan", scope=".", from_line=1)


@pytest.mark.parametrize("source, first, reason, following", [
    ("á" * (snapshot.MAX_FILE_BYTES // 2) + "\r\n \nvalue = 2", 1, "line_size", 3),
    ("x = 0\r" + '"\\' * 3000 + "\rvalue = 3\n", 2, "prompt_budget", 3),
    ("\r\n" * 25000 + "value = 4\n", 1, "blank", 25001),
    ("x = 0\r\n \n\t\r\n", 2, "blank", None),
])
def test_a_blocked_excerpt_explains_what_would_be_skipped_and_never_sends_it(
        tmp_path, monkeypatch, capsys, source, first, reason, following):
    repo, profile, run = repository(tmp_path, source)
    seen = []
    simulated(monkeypatch, seen)
    options = dict(from_line=first, budget=5200)
    preview = run("privacy", **options)
    plan = run("plan", **options)
    assert not preview["allowed_to_send"] and not preview["selected"] and not plan["selected"]
    assert "source_excerpt" not in plan and "source_excerpt" not in preview
    blocked = plan["excerpt_blocked"]
    assert preview["excerpt_blocked"] == blocked
    assert (blocked["first_line"], blocked["reason"], blocked["next_line"]) == (first, reason, following)
    assert "value =" not in json.dumps(preview)
    with pytest.raises(ValueError):
        run("audit", **options)
    assert not seen
    if reason == "prompt_budget":
        required = blocked["required_prompt_bytes"]
        assert required > options["budget"]
        assert not run("privacy", from_line=first, budget=required - 1)["allowed_to_send"]
        assert run("privacy", from_line=first, budget=required)["source_excerpt"]["last_line"] == first
    if following:
        assert run("privacy", from_line=following, budget=5200)["source_excerpt"]["first_line"] == following
    session = terminal.Session(repo=repo, data_dir=profile, provider=PROVIDER, model=MODEL, scope=PATH, budget=5200)
    for lang, flag, check in (("pt", "--da-linha", "/privacidade"), ("en", "--from-line", "/privacy")):
        with i18n.using(lang):
            session.execute(f"{check} {flag}={first}")
            text = capsys.readouterr().out
        assert (f"{flag}={following}" in text) == bool(following)
        if reason == "line_size":
            assert "48 KiB" in text
        elif reason == "prompt_budget":
            with i18n.using(lang):
                localized = run("privacy", **options)["excerpt_blocked"]["required_prompt_bytes"]
                assert str(localized) in text
                assert run("privacy", from_line=first, budget=localized)["allowed_to_send"]
        else:
            assert ("em branco" if lang == "pt" else "blank") in text


def test_the_minimum_prompt_can_be_the_whole_file_without_excerpt_instructions(tmp_path):
    _, _, run = repository(tmp_path, 'value = "' + "a" * 4600 + '"\n')
    blocked = run("privacy", budget=5200)["excerpt_blocked"]
    needed = blocked["required_prompt_bytes"]
    assert not run("privacy", budget=needed - 1)["selected"]
    assert run("privacy", budget=needed)["selection_status"] == "selected_scope"


def test_over_ceiling_and_language_filters_keep_the_content_out(tmp_path, monkeypatch):
    _, _, run = repository(tmp_path, "#" * (snapshot.MAX_EXCERPT_FILE_BYTES + 1))
    monkeypatch.setattr(snapshot, "scan", lambda *_: pytest.fail("must not read"))
    assert not run("privacy")["allowed_to_send"] and run("plan")["skipped"] == {"file_size": 1}
    assert not run("privacy", languages=("Ruby",))["selected"]


@pytest.mark.parametrize("lang, names, flag, label", [
    ("en", ("plan", "privacy", "audit"), "--from-line", "lines 3950"),
    ("pt", ("plano", "privacidade", "auditar"), "--da-linha", "linhas 3950"),
])
def test_console_and_cli_show_the_same_range_before_consent(tmp_path, monkeypatch, capsys, lang, names, flag, label):
    repo, profile, _ = repository(tmp_path)
    session = terminal.Session(repo=repo, data_dir=profile, provider=PROVIDER, model=MODEL, scope=PATH)
    seen = []
    simulated(monkeypatch, seen)
    monkeypatch.setattr(terminal, "_confirm_send", lambda: False)
    with i18n.using(lang):
        for name in names:
            session.execute(f"/help {name}")
            assert flag in capsys.readouterr().out
        for name in names[:2]:
            session.execute(f"/{name} {flag}=3950")
            assert label in capsys.readouterr().out.lower().replace(",", "").replace(".", "")
        with pytest.raises(Cancelled):
            session.execute(f"/{names[-1]} {flag}=3950")
        assert label in capsys.readouterr().out.lower().replace(",", "").replace(".", "") and not seen
        args = ["--repo", str(repo), "--scope", PATH, "--provider", PROVIDER, "--ledger-dir", str(profile), "--authorized"]
        assert cli.main([*args, "--privacy", flag, "3950"]) == 0
        assert json.loads(capsys.readouterr().out)["source_excerpt"]["last_line"] == 4000


@pytest.mark.parametrize("lang, names, flag", [
    ("en", ("plan", "privacy", "audit"), "--from-line"),
    ("pt", ("plano", "privacidade", "auditar"), "--da-linha"),
])
def test_invalid_review_arguments_teach_the_same_range_syntax_as_help(tmp_path, capsys, lang, names, flag):
    repo, profile, _ = repository(tmp_path)
    session = terminal.Session(repo=repo, data_dir=profile, provider=PROVIDER, model=MODEL, scope=PATH)
    with i18n.using(lang):
        for name in names:
            with pytest.raises(ValueError) as refused:
                session.execute(f"/{name} extra")
            assert f"/{name} [{flag}=N]" in i18n.tr(refused.value)
            assert cli.main([name, "extra", "--repo", str(repo), "--scope", PATH, "--ledger-dir", str(profile)]) != 0
            assert f"anaconda {name} [{flag}=N]" in capsys.readouterr().err


@pytest.mark.parametrize("lang, plan, privacy, flag", [
    ("en", "plan", "privacy", "--from-line"),
    ("pt", "plano", "privacidade", "--da-linha"),
])
def test_next_excerpt_command_retains_the_scope_when_run_from_the_shell(tmp_path, capsys, lang, plan, privacy, flag):
    repo, profile = tmp_path / "repo", tmp_path / "history"
    path = "src/café com leite.py"
    fixture_repository(repo, {path: TEXT}, "preview")
    common = ["--repo", str(repo), "--ledger-dir", str(profile), "--provider", PROVIDER]
    with i18n.using(lang):
        for command in (plan, privacy):
            assert cli.main([command, "--scope", path, *common]) == 0
            output = capsys.readouterr().out
            continuation = next(line for line in output.splitlines() if f"anaconda {plan} {flag}=" in line)
            parts = shlex.split(continuation[continuation.index("anaconda "):].rstrip("."))
            assert f"--scope={path}" in parts
            assert cli.main([*parts[1:], *common]) == 0
            assert parts[2].split("=")[1] + "–" in capsys.readouterr().out


def test_line_options_with_no_review_fail_before_starting_a_session(capsys):
    with i18n.using("en"):
        for args in ([], ["--console"], ["--doctor"], ["--analyze"], ["other question"]):
            assert cli.main([*args, "--from-line=2"]) != 0
            assert "only supported for a plan" in capsys.readouterr().err


@pytest.mark.parametrize("lang, check, audit, option", [
    ("en", "/privacy", "/audit", "--from-line=241"),
    ("pt", "/privacidade", "/auditar", "--da-linha=241"),
])
@pytest.mark.parametrize("provider, blocked", [(PROVIDER, False), (PROVIDER, True), ("codex", False)])
def test_rich_plan_next_steps_reuse_the_line_and_respect_the_block(tmp_path, capsys, rich_tty,
                                                                    lang, check, audit, option, provider, blocked):
    rich_tty(width=90)
    # The command name may occur as a directory in the displayed repository path.
    root = tmp_path / audit.removeprefix("/")
    root.mkdir()
    repo, profile, _ = repository(root, TEXT + ('password = "synthetic-example-value"\n' if blocked else ""))
    session = terminal.Session(repo=repo, data_dir=profile, provider=provider,
                               model=DEFAULT_MODELS[provider], scope=PATH)
    with i18n.using(lang):
        session.execute("/plan --from-line 241")
        presentation = capsys.readouterr().out
    assert f"{check} {option}" in presentation
    assert (f"{audit} {option}" in presentation) == (not blocked and provider == PROVIDER)
    if blocked:
        assert not re.search(rf"(?<!\S){audit}(?![\w/-])", presentation)


def test_a_continuation_does_not_put_shell_metacharacters_into_a_command():
    from anaconda_harness import terminal_reports, theme
    part = {"first_line": 1, "last_line": 20, "total_lines": 80}
    for scope in ("src/$var.py", 'src/a"b.py', "src/%var%.py", "src/secret&name.py"):
        blocks = terminal_reports._excerpt_notes({"source_excerpt": part, "scope": scope}, one_shot=True)
        out = theme.render_text(blocks, theme.Mode(rich=False, width=180))
        assert "--scope" in out and "--from-line=21" in out and scope not in out
