"""Following a review excerpt must keep the file, the physical lines and the consent boundary."""
import json
import re
import shlex
from unittest.mock import Mock

import pytest

from anaconda_harness import claude_code, cli, i18n, terminal
from anaconda_harness.commands import parse_command
from anaconda_harness.display import Cancelled
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.ledger import load
from anaconda_harness.provenance import Reply
from anaconda_harness.review import DEFAULT_MODELS


PATH = "src/café com leite.py"
OTHER = "src/total.py"
ROWS = [f'item_{i} = "café {i}"' + ("\n", "\r\n", "\r")[i % 3] for i in range(1, 450)] + ["total = 450"]
PROVIDER = "claude-code"


def no_send(*args, **kwargs):
    pytest.fail("Unexpected chat or review submission")


@pytest.fixture
def console(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    fixture_repository(repo, {PATH: "".join(ROWS), OTHER: "outro = 1\n" * 800}, "review excerpts")
    monkeypatch.setattr(terminal.Session, "ask", no_send)
    monkeypatch.setattr(claude_code, "review", no_send)
    return terminal.Session(repo=repo, data_dir=tmp_path / "history", provider=PROVIDER,
                            model=DEFAULT_MODELS[PROVIDER], scope=PATH, budget=5200)


def change_commit(console):
    console.repo.rename(console.repo.with_name("previous"))
    fixture_repository(console.repo, {PATH: "# new line\n" + "".join(ROWS)}, "changed revision")


def reviewer(monkeypatch, during_review=None):
    sent = []

    def review(files, model, **options):
        sent.append(files.copy())
        if during_review:
            during_review()
        result = {"summary": "Fixture.", "findings": [], "limitations": []}
        return Reply(json.dumps(result), None, {"reported_model": model})

    monkeypatch.setattr(claude_code, "review", review)
    return sent


@pytest.mark.parametrize("verb, option", [
    ("plan", "--from-line=51"), ("privacy", "--da-linha 51"), ("audit", "--from-line 51"),
])
def test_bare_range_commands_share_local_preview_and_confirmation(console, monkeypatch, capsys, verb, option):
    confirm = Mock(return_value=False)
    monkeypatch.setattr(terminal, "_confirm_send", confirm)
    with i18n.using("en"):
        if verb == "audit":
            with pytest.raises(Cancelled):
                console.execute(f"{verb} {option}")
        else:
            console.execute(f"{verb} {option}")
        text = capsys.readouterr().out
        assert "lines 51–" in text and PATH in text and OTHER not in text
        assert confirm.call_count == (1 if verb == "audit" else 0)
        with pytest.raises(ValueError):
            console.execute(f"{verb} --from-line=0")
    assert not console.data_dir.exists()


def test_discussing_an_english_review_or_asking_explicitly_still_uses_chat(tmp_path, monkeypatch):
    questions = []
    session = terminal.Session(repo=tmp_path, data_dir=tmp_path / "profile")
    monkeypatch.setattr(session, "ask", lambda text, **kw: questions.append(text))
    words = ["plan a budget for this project", "privacy matters here, why?", "audit the totals for me",
             "anaconda plan works with JSON?", "what does --from-line mean?"]
    for line in words:
        session.execute(line)
    session.execute("/ask plan --from-line=84")
    assert questions == [*words, "plan --from-line=84"]
    for verb, command in (("plan", "/plano"), ("privacy", "/privacidade"), ("audit", "/auditar")):
        assert parse_command(verb) == (command, "")


@pytest.mark.parametrize("lang, verb, option", [("pt", "plano", "--da-linha"), ("en", "plan", "--from-line")])
def test_pasting_the_shell_hint_in_a_console_never_sends_it_or_changes_scope(console, lang, verb, option):
    with i18n.using(lang):
        with pytest.raises(ValueError) as error:
            console.execute(f'anaconda {verb} {option}=61 --scope="{OTHER}"')
        assert ("terminal" if lang == "pt" else "shell") in i18n.tr(error.value)
    assert OTHER not in str(error.value) and console.scope == PATH
    assert not console.data_dir.exists()


@pytest.mark.parametrize("lang, report, option", [("pt", "/relatorio", "--da-linha"), ("en", "/report", "--from-line")])
def test_saved_report_only_offers_to_continue_the_same_file_and_commit(
        console, monkeypatch, capsys, rich_tty, lang, report, option):
    rich_tty(width=120)
    sent = reviewer(monkeypatch)
    monkeypatch.setattr(terminal, "_confirm_send", lambda: True)
    with i18n.using(lang):
        console.execute("/audit --from-line=41")
        selected = console.audit_id
        saved = load(console.data_dir, selected)
        last = saved["source_excerpt"]["last_line"]
        assert sent == [{PATH: "".join(ROWS[40:last])}]
        capsys.readouterr()
        console.execute(f"{report} {selected}")
        assert f"{option}={last + 1}" in capsys.readouterr().out

        console.execute(f"/scope {OTHER}")
        capsys.readouterr()
        console.execute(f"{report} {selected}")
        output = capsys.readouterr().out
        assert PATH in output and f"41–{last}" in output and option not in output
        assert console.scope == OTHER
        console.execute(f'/scope "{PATH}"')
        change_commit(console)
        capsys.readouterr()
        console.execute(f"{report} {selected}")
        output = capsys.readouterr().out
        assert saved["commit"][:12] in output and f"41–{last}" in output and option not in output
        assert load(console.data_dir, selected) == saved and len(sent) == 1


def test_report_checks_the_commit_again_after_the_reviewer_returns(console, monkeypatch, capsys, rich_tty):
    def during_review():
        assert "/plan --from-line=" in capsys.readouterr().out
        change_commit(console)

    rich_tty(width=120)
    sent = reviewer(monkeypatch, during_review)
    monkeypatch.setattr(terminal, "_confirm_send", lambda: True)
    with i18n.using("en"):
        console.execute("/audit --from-line=41")
        output = capsys.readouterr().out
    assert len(sent) == 1 and PATH in output and "lines 41–" in output
    assert "--from-line" not in output and "file and commit" in output


def test_localized_shell_hint_preserves_paths_that_match_interface_text(tmp_path, capsys):
    repo = tmp_path / "repo"
    path = "Read src/cart.py"
    other = "Leia src/cart.py"
    fixture_repository(repo, {path: "".join(ROWS), other: "other = 2\n" * 800}, "literal paths")
    args = ["--repo", str(repo), "--ledger-dir", str(tmp_path / "profile"),
            "--budget-bytes", "5200", "--provider", PROVIDER]
    with i18n.using("pt"):
        for verb in ("plano", "privacidade"):
            assert cli.main([verb, "--scope", path, *args]) == 0
            text = capsys.readouterr().out
            last = int(re.search(r"linhas 1–(\d+)", text)[1])
            hint = next(line for line in text.splitlines() if "anaconda plano " in line)
            command = shlex.split(hint[hint.index("anaconda "):].rstrip("."))
            assert command == ["anaconda", "plano", f"--da-linha={last + 1}", f"--scope={path}"]
            assert cli.main([*command[1:], *args]) == 0
            following = capsys.readouterr().out
            assert path in following and other not in following and f"linhas {last + 1}–" in following
