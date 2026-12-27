"""Ordinary development requests must use the same consent and patch checks as /implement."""
import io
import json
import sys
from unittest.mock import Mock

import pytest

from anaconda_harness import cli, codex, codex_models, console_ui, implementation, ledger, patch_ui, terminal
from anaconda_harness.display import Cancelled
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.sandbox_git import _git
from .discovery_support import discovery_root as discovery_root


REQUEST = ("aplique o rsi no repositorio anaconda, o objetivo é melhorar ele. "
           "melhore o design e a documentação da seleção de modelos")
MODEL = "gpt-6.3-astra"


@pytest.fixture
def project(tmp_path, monkeypatch):
    repo = tmp_path / "shop"
    fixture_repository(repo, {
        "src/cart.py": "def total(items):\n    return 0\n",
        "src/other.py": "OTHER_UNRELATED_CONTENT = True\n",
        "tests/test_cart.py": "def test_empty():\n    assert True\n",
        "tools/report.py": "def render_dashboard(): pass\n",
    }, "shop")
    state = terminal.Session(repo=repo, data_dir=tmp_path / "ledger", model=MODEL, effort="persistent")
    monkeypatch.setattr(terminal.Session, "ask", Mock(side_effect=AssertionError("unexpected chat")))
    monkeypatch.setattr(codex, "complete", Mock(side_effect=AssertionError("unexpected provider call")))
    return state


@pytest.mark.parametrize("explicit", [False, True])
def test_request_discovers_anaconda_from_home_and_prepares_real_patch(
        discovery_root, project, monkeypatch, capsys, explicit):
    from anaconda_harness import repository_discovery

    repo = discovery_root / "Projects" / "anaconda-cli"
    repo.parent.mkdir()
    fixture_repository(repo, {
        "anaconda_harness/cli.py": "def main(): pass\n",
        "anaconda_harness/model_ui.py": "def show_models():\n    return 'Models'\n",
        "anaconda_harness/codex_models.py": "def catalog(): pass\n",
        "anaconda_harness/rsi.py": "UNRELATED_RSI = True\n",
        "docs/skills.md": "# Select a model\nUse /models to list models.\n",
        "tests/test_model_selection.py": "def test_model(): pass\n",
    }, "application")
    fixture_repository(discovery_root / "Projects" / "ANACONDA", {"other.py": "UNRELATED = 1\n"}, "other")
    monkeypatch.setattr(repository_discovery, "__file__", str(repo / "anaconda_harness/repository_discovery.py"))
    project.repo = discovery_root
    project.model, project.effort = "gpt-6.2-astra", None
    monkeypatch.setattr(codex_models, "catalog", lambda: {
        "models": [{"id": MODEL, "reasoning_efforts": ["high", "persistent"], "default_reasoning_effort": "high"}]
    })
    project.execute("models")
    project.execute("1")
    project.execute("/effort persistent")
    capsys.readouterr()
    diff = ("diff --git a/anaconda_harness/model_ui.py b/anaconda_harness/model_ui.py\n"
            "--- a/anaconda_harness/model_ui.py\n+++ b/anaconda_harness/model_ui.py\n"
            "@@ -1,2 +1,2 @@\n def show_models():\n-    return 'Models'\n+    return 'Models (active)'\n"
            "diff --git a/docs/skills.md b/docs/skills.md\n--- a/docs/skills.md\n+++ b/docs/skills.md\n"
            "@@ -1,2 +1,2 @@\n # Select a model\n-Use /models to list models.\n+Type a number and press Enter.\n")
    reply = json.dumps({"arquivos_tocados": ["anaconda_harness/model_ui.py", "docs/skills.md"],
                        "testes_novos": [], "riscos": [], "justificativa": "Show the active model.", "patch": diff})
    send = Mock(return_value=(reply, {"input_tokens": 20, "output_tokens": 10}))
    monkeypatch.setattr(codex, "complete", send)

    def confirm(prompt):
        before = capsys.readouterr().out
        assert "Send this patch request" in prompt
        assert "anaconda-cli" in before and "model_ui.py" in before and "docs/skills.md" in before
        assert "test_model_selection.py" in before and "persistent" in before
        if not explicit:
            assert "RSI" in before
        send.assert_not_called()
        return "yes"

    monkeypatch.setattr(console_ui, "ask", confirm)
    if explicit:
        project.execute("Explore the Anaconda repository")
        project.execute("/implement --target=anaconda_harness/model_ui.py --target=docs/skills.md "
                        "--tests=tests/test_model_selection.py " + REQUEST)
    else:
        project.execute(REQUEST)
    send.assert_called_once()
    prompt, model, _ = send.call_args.args
    assert REQUEST in prompt and "UNRELATED" not in prompt
    assert model == MODEL and send.call_args.kwargs["effort"] == "persistent"
    assert send.call_args.kwargs["schema"] == implementation.PATCH_SCHEMA
    assert project.repo == repo and not project.use_sources
    patch, = ledger.patches(project.data_dir)
    assert patch["estado"] == "VALIDADO"
    assert "Nothing was applied or executed" in capsys.readouterr().out
    assert "Models (active)" not in (repo / "anaconda_harness/model_ui.py").read_text()


@pytest.mark.parametrize("request_text", ["Corrija o cálculo em src/cart.py", "Fix the bug in cart.py"])
def test_declining_a_patch_never_falls_back_to_chat(project, request_text, monkeypatch, capsys):
    project.chat.history.append(("before", "after"))
    monkeypatch.setattr(console_ui, "ask", Mock(return_value=""))
    with pytest.raises(Cancelled):
        project.execute(request_text)
    output = capsys.readouterr().out
    assert "src/cart.py" in output and "tests/test_cart.py" in output and "src/other.py" not in output
    console_ui.ask.assert_called_once()
    assert project.chat.history == [("before", "after")]
    assert not project.data_dir.exists()


def test_exploration_and_preview_are_local_and_keep_history(project, monkeypatch, capsys):
    monkeypatch.setattr(console_ui, "ask", Mock(side_effect=AssertionError("unexpected prompt")))
    project.chat.history.append(("question", "reply"))
    project.execute("Find files related to cart")
    text = capsys.readouterr().out
    assert "src/cart.py" in text and "tests/test_cart.py" in text
    project.execute("Preview a fix for src/cart.py")
    assert "Nothing was sent" in capsys.readouterr().out
    assert project.chat.history == [("question", "reply")]
    assert not project.data_dir.exists()


def test_explicit_ask_and_ordinary_questions_still_use_chat(project, monkeypatch):
    ask = Mock()
    monkeypatch.setattr(project, "ask", ask)
    project.execute("/ask Fix the bug in src/cart.py")
    project.execute("How does cart.py calculate the total?")
    assert [call.args[0] for call in ask.call_args_list] == [
        "Fix the bug in src/cart.py", "How does cart.py calculate the total?"]


def test_one_shot_natural_request_is_a_preview_without_consent(project, monkeypatch, capsys):
    monkeypatch.chdir(project.repo)
    monkeypatch.setattr(console_ui, "interactive_terminal", lambda: False)
    assert cli.main(["Fix the bug in src/cart.py"]) == 0
    text = capsys.readouterr().out
    assert "src/cart.py" in text and "Nothing was sent" in text
    assert not (project.repo / ".anaconda").exists()


def test_console_initial_request_uses_patch_confirmation(project, monkeypatch, capsys):
    monkeypatch.setattr(terminal, "interactive_console", lambda _: None)
    monkeypatch.setattr(sys, "stdin", io.StringIO("no\n/exit\n"))
    monkeypatch.setattr(console_ui, "interactive_terminal", lambda: True)
    assert cli.main(["--console", "--repo", str(project.repo), "Fix the bug in src/cart.py"]) == 0
    output = capsys.readouterr().out
    assert "Send this patch request" in output and "Goodbye" in output


def test_named_repository_ambiguity_is_resolved_locally(discovery_root, project, monkeypatch, capsys):
    for name in ("Projects", "repos"):
        directory = discovery_root / name
        directory.mkdir()
        fixture_repository(directory / "store", {"src/cart.py": "pass\n"}, "example")
    project.repo = discovery_root
    answers = Mock(side_effect=["2", "no"])
    monkeypatch.setattr(console_ui, "ask", answers)
    with pytest.raises(Cancelled):
        project.execute("In the store repository, fix the bug in cart.py")
    output = capsys.readouterr().out
    assert "Projects" in output and "repos" in output and "src/cart.py" in output
    assert len(answers.call_args_list) == 2
    assert project.repo == discovery_root and not project.use_sources
    assert not project.data_dir.exists()


def test_file_choice_only_prepares_the_selected_path(project, tmp_path, monkeypatch, capsys):
    project.repo = tmp_path / "multi"
    fixture_repository(project.repo, {"first/shop.py": "pass\n", "other/shop.py": "pass\n",
                                      "tests/test_shop.py": "pass\n"}, "example")
    monkeypatch.setattr(console_ui, "ask", Mock(side_effect=["1", "no"]))
    with pytest.raises(Cancelled):
        project.execute("Fix the bug in shop.py")
    output = capsys.readouterr().out
    assert output.count("first/shop.py") > output.count("other/shop.py") >= 1
    assert "tests/test_shop.py" in output
    assert console_ui.ask.call_count == 2


def test_listing_repositories_stays_local_and_does_not_select(discovery_root, project, monkeypatch, capsys):
    root = discovery_root / "Projects"
    root.mkdir()
    fixture_repository(root / "example", {"app.py": "pass\n"}, "example")
    project.repo = discovery_root
    monkeypatch.setattr(console_ui, "ask", Mock(side_effect=AssertionError("unexpected prompt")))
    project.execute("List local repositories")
    assert "example" in capsys.readouterr().out and project.repo == discovery_root
    assert not project.data_dir.exists()


def test_list_then_number_selects_the_displayed_checkout_without_sharing_sources(
        discovery_root, project, monkeypatch, capsys):
    from anaconda_harness import repository_discovery

    found = tuple(discovery_root / f"project-{n:02}" for n in range(1, 21)) + (project.repo,)
    discover = Mock(return_value=found)
    monkeypatch.setattr(repository_discovery, "discover_repositories", discover)
    project.repo = discovery_root
    project.execute("List local repositories")
    output = capsys.readouterr().out
    assert f"21. {found[-1]}" in output and "Enter" in output
    assert project.repo == discovery_root
    for invalid in ("22", "0", "２", "9" * 5000):
        with pytest.raises(ValueError, match="number"):
            project.execute(invalid)
    project.execute("21")
    assert project.repo == found[-1] and project.chat_source() is None
    assert "Selected repository" in capsys.readouterr().out
    project.execute("Find files related to cart")
    assert "src/cart.py" in capsys.readouterr().out
    discover.assert_called_once()
    assert not project.data_dir.exists()


@pytest.mark.parametrize("cancel", ["", "/help"])
def test_a_repository_number_only_applies_immediately_after_the_list(
        discovery_root, project, monkeypatch, cancel):
    from anaconda_harness import repository_discovery

    monkeypatch.setattr(repository_discovery, "discover_repositories", lambda *args: (project.repo,))
    project.execute("List local repositories")
    project.execute(cancel)
    ask = Mock()
    monkeypatch.setattr(project, "ask", ask)
    project.execute("1")
    ask.assert_called_once_with("1")


def test_repository_choice_cannot_silently_open_a_changed_or_missing_checkout(
        discovery_root, project, monkeypatch):
    from anaconda_harness import repository_discovery

    monkeypatch.setattr(repository_discovery, "discover_repositories", lambda *args: (project.repo / "src",))
    project.execute("List local repositories")
    previous = project.repo
    with pytest.raises(ValueError, match="checkout"):
        project.execute("1")
    assert project.repo == previous and not project.use_sources


def test_prompt_can_choose_the_twenty_first_checkout_and_continue_the_original_request(
        discovery_root, project, monkeypatch, capsys):
    from anaconda_harness import repository_discovery

    found = tuple(discovery_root / f"store-{n:02}" for n in range(1, 21)) + (project.repo,)
    monkeypatch.setattr(repository_discovery, "discover_repositories", lambda *args: found)
    project.repo = discovery_root
    monkeypatch.setattr(console_ui, "ask", Mock(side_effect=["21", ""]))
    with pytest.raises(Cancelled):
        project.execute("Fix the total in cart.py")
    output = capsys.readouterr().out
    assert "21." in output and "src/cart.py" in output and "tests/test_cart.py" in output
    assert project.repo == discovery_root and not project.data_dir.exists()


def test_one_shot_list_has_no_unusable_number_prompt(discovery_root, project, monkeypatch, capsys):
    from anaconda_harness import repository_discovery

    monkeypatch.setattr(repository_discovery, "discover_repositories", lambda *args: (project.repo,))
    project.one_shot = True
    project.execute("List local repositories")
    output = capsys.readouterr().out
    assert "shop" in output and "Enter" not in output and "/repo PATH" in output
    assert not project.repository_choices


def test_search_sentence_and_rsi_guidance_resolve_the_named_checkout(discovery_root, project, monkeypatch, capsys):
    projects = discovery_root / "Projects"
    projects.mkdir()
    repo = projects / "store"
    fixture_repository(repo, {"src/cart.py": "pass\n", "src/other.py": "pass\n"}, "store")
    project.repo = discovery_root
    monkeypatch.setattr(console_ui, "ask", Mock(side_effect=AssertionError("unexpected prompt")))
    project.execute("Search for files related to cart in the store repository")
    output = capsys.readouterr().out
    assert "src/cart.py" in output and "src/other.py" not in output
    project.execute("Apply RSI to the store repository")
    output = capsys.readouterr().out
    assert str(repo) in output and "anaconda rsi cycle --preview" in output and "--dev-set" in output
    assert "anaconda rsi seal --dev-set" in output and "anaconda rsi verify --dev-set" in output
    assert "anaconda rsi check-cases --dev-set" in output
    assert "anaconda rsi baseline --dev-set" in output
    assert "anaconda rsi status --run latest" in output
    assert project.repo == discovery_root and not project.data_dir.exists()


@pytest.mark.parametrize(("text", "message"), [
    ("Find files related to cart", "Search cancelled."),
    ("Fix src/cart.py", "Patch request cancelled."),
])
def test_keyboard_interrupt_names_the_action_and_keeps_the_console_open(project, text, message, monkeypatch, capsys):
    from anaconda_harness import snapshot

    monkeypatch.setattr(snapshot, "inventory", Mock(side_effect=KeyboardInterrupt))
    assert project.execute(text) is None
    assert message in capsys.readouterr().out
    assert not project.data_dir.exists()


def test_missing_repo_no_hits_and_outside_scope_fail_closed(project, monkeypatch):
    monkeypatch.setattr(console_ui, "ask", Mock(side_effect=AssertionError("unexpected prompt")))
    project.scope = "src"
    project.use_sources = True
    for text in ("Fix the bug in tools/report.py", "Fix the error in repo somewhere-else",
                 "Find files related to shipping", "Update docs/guide.md", "Fix the checkout bug"):
        with pytest.raises(ValueError):
            project.execute(text)
    assert project.scope == "src" and project.repo.name == "shop" and project.use_sources
    assert not project.data_dir.exists()


def test_search_uses_read_only_head_and_preserves_the_session(project, monkeypatch, capsys):
    monkeypatch.setattr(console_ui, "ask", Mock(side_effect=AssertionError("unexpected prompt")))
    project.execute("Find files related to render_dashboard()")
    assert "tools/report.py:1" in capsys.readouterr().out
    project.execute("Apply RSI to the shop repository")
    text = capsys.readouterr().out
    assert "anaconda rsi cycle --preview" in text and "--dev-set" in text
    assert not project.data_dir.exists()


@pytest.mark.parametrize("text", ["Leia o arquivo cart.py", "Show the contents of src/cart.py",
                                  "Read src/cart.py"])
def test_explicit_read_shows_committed_source_without_a_patch_or_chat(project, text, monkeypatch, capsys):
    monkeypatch.setattr(console_ui, "ask", Mock(side_effect=AssertionError("unexpected confirmation")))
    (project.repo / "src/cart.py").write_text("LOCAL_CHANGE = 1\n")
    project.chat.history.append(("before", "after"))
    project.execute(text)
    output = capsys.readouterr().out
    assert "src/cart.py" in output and "def total(items)" in output and "Nothing was sent" in output
    assert "LOCAL_CHANGE" not in output and "Patch request" not in output
    assert project.chat.history == [("before", "after")] and not project.use_sources
    assert not project.data_dir.exists()


def test_numbered_read_from_another_repository_can_continue_locally(discovery_root, project, monkeypatch, capsys):
    projects = discovery_root / "Projects"
    projects.mkdir()
    fixture_repository(projects / "store", {
        "src/listing.py": "".join(f"ITEM_{n} = {n}\n" for n in range(1, 101)),
    }, "store")
    project.repo = discovery_root
    project.execute("Read src/listing.py:10 in the store repository")
    first = capsys.readouterr().out
    assert "ITEM_10 = 10" in first and "ITEM_9 = 9" not in first and "/more" in first
    project.execute("/more")
    assert "ITEM_70 = 70" in capsys.readouterr().out
    assert project.repo == discovery_root and not project.use_sources
    assert project.page is None and not project.data_dir.exists()


def test_natural_read_pages_large_committed_file(project, tmp_path, monkeypatch, capsys):
    from anaconda_harness import reader

    lines = "".join(f"ITEM_{n} = {n}\n" for n in range(1, 101))
    padding = "# padding\n"
    remaining = reader.MAX_READ_BYTES - len(lines)
    source = lines + padding * (remaining // len(padding)) + "#" * (remaining % len(padding))
    project.repo = tmp_path / "large_read"
    fixture_repository(project.repo, {"src/large.py": source}, "large")
    (project.repo / "src/large.py").write_text("LOCAL_CHANGE = 1\n", encoding="utf-8")
    monkeypatch.setattr(console_ui, "ask", Mock(side_effect=AssertionError("unexpected prompt")))
    project.chat.history.append(("before", "after"))

    project.execute("Read src/large.py:10")
    first = capsys.readouterr().out
    assert "Git inventory: 1 eligible file at" in first
    assert "ITEM_10 = 10" in first and "ITEM_9 = 9" not in first and "/more" in first
    assert "LOCAL_CHANGE" not in first and "Nothing was sent" in first
    project.execute("/more")
    second = capsys.readouterr().out
    assert "ITEM_70 = 70" in second and "LOCAL_CHANGE" not in second
    assert project.chat.history == [("before", "after")] and not project.use_sources
    assert not project.data_dir.exists()


@pytest.mark.parametrize(("choice", "expected", "unexpected"), [
    ("1", "SMALL_FILE = 1", "LARGE_FILE = 2"),
    ("2", "LARGE_FILE = 2", "SMALL_FILE = 1"),
])
def test_natural_read_disambiguates_large_and_small_files(project, tmp_path, monkeypatch, capsys,
                                                          choice, expected, unexpected):
    project.repo = tmp_path / "several_large"
    fixture_repository(project.repo, {"a/cart.py": "SMALL_FILE = 1\n",
                                      "b/cart.py": "LARGE_FILE = 2\n" + "# padding\n" * 6_000}, "app")
    monkeypatch.setattr(console_ui, "ask", Mock(return_value=choice))

    project.execute("Read cart.py")
    output = capsys.readouterr().out
    assert "Matching files" in output and "a/cart.py" in output and "b/cart.py" in output
    assert expected in output and unexpected not in output
    console_ui.ask.assert_called_once()
    assert not project.data_dir.exists()


def test_natural_read_withholds_large_file_failing_privacy(project, tmp_path, monkeypatch, capsys):
    from anaconda_harness import reader

    project.repo = tmp_path / "large_private"
    fixture_repository(project.repo, {"src/private.py": "PRIVATE_MARKER = True\n" + "# padding\n" * 6_000}, "app")
    monkeypatch.setattr(reader, "privacy_flags", lambda files: [{"line": 1, "rule": "synthetic"}])

    project.execute("Read src/private.py")
    output = capsys.readouterr().out
    assert "privacy" in output.lower() and "PRIVATE_MARKER" not in output
    assert project.page is None and not project.data_dir.exists()


def test_natural_read_disambiguates_file_above_read_limit(project, tmp_path, monkeypatch, capsys):
    from anaconda_harness import reader

    project.repo = tmp_path / "over_limit"
    fixture_repository(project.repo, {"a/report.py": "SMALL_FILE = 1\n",
                                      "b/report.py": "TOO_LARGE = True\n" + "#" * reader.MAX_READ_BYTES}, "app")
    monkeypatch.setattr(console_ui, "ask", Mock(return_value="2"))

    with pytest.raises(ValueError) as error:
        project.execute("Read report.py")
    output = capsys.readouterr().out
    assert "Matching files" in output and "a/report.py" in output and "b/report.py" in output
    assert "SMALL_FILE = 1" not in output and "TOO_LARGE" not in output
    assert error.value.read_refusal == "size"
    console_ui.ask.assert_called_once()
    assert not project.data_dir.exists()


def test_read_requires_disambiguation_before_displaying_content(project, tmp_path, monkeypatch, capsys):
    project.repo = tmp_path / "several"
    fixture_repository(project.repo, {"a/cart.py": "FIRST = 1\n", "b/cart.py": "SECOND = 2\n"}, "app")
    monkeypatch.setattr(console_ui, "ask", Mock(return_value="2"))
    project.execute("Read cart.py")
    output = capsys.readouterr().out
    assert "Matching files" in output and "SECOND = 2" in output and "FIRST = 1" not in output
    console_ui.ask.assert_called_once()
    assert not project.data_dir.exists()


def test_read_only_users_can_inspect_an_explicit_tracked_guide(project, tmp_path, capsys):
    project.repo = tmp_path / "manual"
    fixture_repository(project.repo, {"docs/skills.md": "# Committed guide\n", "app.py": "pass\n"}, "manual")
    (project.repo / "docs/skills.md").write_text("Uncommitted change\n")
    for request in ("Read docs/skills.md", "/read docs/skills.md"):
        project.execute(request)
        output = capsys.readouterr().out
        assert "Committed guide" in output and "Uncommitted change" not in output
    assert not project.data_dir.exists()


def test_read_respects_policy_and_rechecks_head(project, monkeypatch, capsys):
    from anaconda_harness.policy import set_policy

    set_policy(project.data_dir, project.repo, ["."], ["src/other.py"], allow_send=False)
    with pytest.raises(ValueError):
        project.execute("Read src/other.py")
    original = terminal.read_source

    def changed(*args, **kwargs):
        result = _git(project.repo, ["-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                                     "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-qm", "later"])
        assert result.code == 0
        return original(*args, **kwargs)

    monkeypatch.setattr(terminal, "read_source", changed)
    with pytest.raises(ValueError, match="HEAD"):
        project.execute("Read src/cart.py")
    output = capsys.readouterr().out
    assert "OTHER_UNRELATED_CONTENT" not in output and "def total" not in output


def test_search_reports_actual_content_coverage_and_no_patch_prompt(project, capsys):
    project.execute("Find the definition of render_dashboard()")
    output = capsys.readouterr().out
    assert "Searched" in output and "3 of 3" in output and "tools/report.py:1" in output
    assert "Nothing was sent" in output
    project.execute("Find files related to cart")
    assert "Searched" not in capsys.readouterr().out


def test_omitted_content_is_counted_without_printing_private_paths_or_data(project, monkeypatch, capsys):
    from anaconda_harness import retrieval

    def withhold(files):
        return [{"rule": "synthetic"}] if "src/other.py" in files else []

    monkeypatch.setattr(retrieval, "privacy_flags", withhold)
    with pytest.raises(ValueError, match="No match in the files searched"):
        project.execute("Find the definition of not_available()")
    output = capsys.readouterr().out
    assert "2 of 3" in output and "Privacy checks withheld 1 file." in output
    assert "src/other.py" not in output and "OTHER_UNRELATED_CONTENT" not in output
    assert "Nothing was sent" in output


def test_read_preserves_spaces_and_checks_privacy_before_showing_a_page(project, tmp_path, monkeypatch, capsys):
    from anaconda_harness import reader

    project.repo = tmp_path / "manual"
    fixture_repository(project.repo, {"src/line items.py": "def total_items(): pass\n",
                                      "docs/guide.md": "# EXAMPLE_PRIVATE_CONTENT\n"}, "manual")
    project.execute('Read "src/line items.py"')
    assert "def total_items" in capsys.readouterr().out
    monkeypatch.setattr(reader, "privacy_flags", lambda files: [{"line": 1, "rule": "synthetic"}])
    project.execute("Read docs/guide.md")
    output = capsys.readouterr().out
    assert "privacy" in output.lower() and "EXAMPLE_PRIVATE_CONTENT" not in output
    assert project.page is None and not project.data_dir.exists()


def test_a_layout_request_shows_directories_and_counts_without_loading_sources(project, monkeypatch, capsys):
    from anaconda_harness import snapshot

    monkeypatch.setattr(snapshot, "read_inventory", Mock(side_effect=AssertionError("unexpected content read")))
    project.execute("Explore the repository")
    text = capsys.readouterr().out
    assert "Project layout" in text and "src/" in text and "2 files" in text and "tests/" in text
    assert "Nothing was sent" in text and not project.data_dir.exists()


def test_unavailable_repo_or_selection_does_not_offer_a_guess(discovery_root, project, monkeypatch):
    project.repo = discovery_root
    monkeypatch.setattr(console_ui, "ask", Mock(side_effect=AssertionError("unexpected prompt")))
    with pytest.raises(ValueError, match="/repo PATH"):
        project.execute("Fix the bug in the missing repository")
    assert project.repo == discovery_root and not project.data_dir.exists()


@pytest.mark.parametrize("answer", ["", "0", "3", "２", "9" * 5000])
def test_no_file_is_sent_on_an_empty_or_invalid_choice(project, tmp_path, monkeypatch, answer):
    project.repo = tmp_path / "ambiguous"
    fixture_repository(project.repo, {"one/cart.py": "pass\n", "two/cart.py": "pass\n"}, "choices")
    monkeypatch.setattr(console_ui, "ask", Mock(return_value=answer))
    with pytest.raises(ValueError if answer else Cancelled, match="Nothing was sent"):
        project.execute("Fix cart.py")
    console_ui.ask.assert_called_once()
    assert not project.data_dir.exists()


def test_ambiguous_preview_only_displays_candidates(project, tmp_path, monkeypatch, capsys):
    project.repo = tmp_path / "ambiguous"
    fixture_repository(project.repo, {"one/cart.py": "pass\n", "two/cart.py": "pass\n"}, "choices")
    monkeypatch.setattr(console_ui, "ask", Mock(side_effect=AssertionError("unexpected prompt")))
    with pytest.raises(ValueError, match="/implement --target"):
        project.execute("Preview a fix for cart.py")
    output = capsys.readouterr().out
    assert "one/cart.py" in output and "two/cart.py" in output


def test_exact_doc_search_requires_existence_and_does_not_switch_the_chat(discovery_root, project, monkeypatch, capsys):
    projects = discovery_root / "Projects"
    projects.mkdir()
    fixture_repository(projects / "store", {"docs/cart.md": "# Cart\n", "app.py": "pass\n"}, "docs")
    project.repo = discovery_root
    monkeypatch.setattr(console_ui, "ask", Mock(side_effect=AssertionError("unexpected prompt")))
    project.execute("Find the file docs/cart.md in the store repository")
    output = capsys.readouterr().out
    assert "docs/cart.md" in output and "/repo PATH" in output and "Nothing was sent" in output
    assert project.repo == discovery_root and not project.use_sources
    with pytest.raises(ValueError, match="unavailable"):
        project.execute("Find the file docs/missing.md in the store repository")


@pytest.mark.parametrize("first", ["Find files related to cart in the store repository",
                                   "Preview a fix for cart.py in the store repository"])
def test_follow_up_from_home_reuses_local_checkout_without_changing_chat(
        discovery_root, project, monkeypatch, capsys, first):
    from anaconda_harness import repository_discovery

    projects = discovery_root / "Projects"
    projects.mkdir()
    repo = projects / "store"
    fixture_repository(repo, {"src/cart.py": "def count_items(): pass\n"}, "store")
    project.repo = discovery_root
    project.chat.history.append(("hello", "welcome"))
    monkeypatch.setattr(console_ui, "ask", Mock(side_effect=AssertionError("unexpected question")))
    project.execute(first)
    assert "local follow-ups" in capsys.readouterr().out
    discover = Mock(side_effect=AssertionError("unexpected rediscovery"))
    monkeypatch.setattr(repository_discovery, "discover_repositories", discover)
    for command in ("/index --language=Python", "/search defs:count_items", "Read cart.py",
                    "/read src/cart.py", "Where is count_items defined?", "Find cart.py in the store repository",
                    "Preview a fix for src/cart.py"):
        project.execute(command)
        output = capsys.readouterr().out
        assert "src/cart.py" in output and str(repo) in output
    assert project.paths == ("src/cart.py",)
    assert project.repo == discovery_root and project.chat_source() is None
    assert project.chat.history == [("hello", "welcome")]
    assert not project.data_dir.exists()
    project.execute("/clear")
    assert not project.paths and project.local_checkout is None
    discover.side_effect = None
    discover.return_value = ()
    with pytest.raises(ValueError, match="/repo PATH"):
        project.execute("Read cart.py")
    discover.assert_called_once()


def test_switching_local_lookups_drops_previous_suggestions_and_rechecks_the_checkout(
        discovery_root, project, monkeypatch, capsys):
    from anaconda_harness import repository_discovery

    projects = discovery_root / "Projects"
    projects.mkdir()
    fixture_repository(projects / "store", {"cart.py": "def total(): pass\n"}, "store")
    fixture_repository(projects / "office", {"report.py": "def total(): pass\n"}, "office")
    project.repo = discovery_root
    project.execute("Explore the store repository")
    project.execute("/index")
    assert project.paths == ("cart.py",)
    project.execute("Explore the office repository")
    assert not project.paths
    capsys.readouterr()
    project.execute("/search defs:total")
    output = capsys.readouterr().out
    assert "report.py" in output and "cart.py" not in output
    assert not project.use_sources and project.repo == discovery_root
    monkeypatch.setattr(repository_discovery, "is_repository", lambda _: False)
    monkeypatch.setattr(project, "repository_action", Mock(side_effect=AssertionError("unexpected lookup")))
    for command in ("/index", "/search defs:total", "/read report.py"):
        with pytest.raises(ValueError, match="no longer available"):
            project.execute(command)


def test_portuguese_discovery_keeps_the_literal_scope_name(discovery_root, project, capsys):
    from anaconda_harness import i18n

    projects = discovery_root / "Projects"
    projects.mkdir()
    fixture_repository(projects / "store", {"Answer/cart.py": "def total(): pass\n"}, "store")
    project.repo = discovery_root
    with i18n.using("pt"):
        project.execute("Explore the store repository")
        project.execute("/scope Answer")
        project.execute("Find cart.py")
    output = capsys.readouterr().out
    assert "1 arquivo elegível no commit" in output
    assert "Escopo local: Answer" in output
    assert "Escopo: Answer" in output and "Answer/cart.py" in output
    project.execute("Where is total defined?")
    output = capsys.readouterr().out
    assert "1 eligible file at" in output and "1 of 1 candidate file\n" in output


def test_scope_after_discovery_limits_only_local_lookups_and_previews(discovery_root, project, capsys):
    projects = discovery_root / "Projects"
    projects.mkdir()
    fixture_repository(projects / "store", {"src/cart.py": "def count_items(): pass\n",
                                            "old/cart.py": "def count_items(): pass\n"}, "store")
    fixture_repository(projects / "office", {"report.py": "pass\n"}, "office")
    project.repo = discovery_root
    project.chat.history.append(("before", "after"))
    project.execute("Explore the store repository")
    project.execute("/index")
    assert len(project.paths) == 2
    project.execute("/scope src")
    assert not project.paths and project.scope == "."
    assert "Local scope" in capsys.readouterr().out
    with pytest.raises(ValueError, match="not found"):
        project.execute("/scope missing")
    for command in ("/index", "/search defs:count_items", "/read src/cart.py", "Read cart.py",
                    "Where is count_items?", "Preview a fix for cart.py",
                    "/implement --preview --target=src/cart.py Fix the total"):
        project.execute(command)
        output = capsys.readouterr().out
        assert "src/cart.py" in output and "old/cart.py" not in output
    with pytest.raises(ValueError, match="unavailable"):
        project.execute("Find old/cart.py")
    assert project.repo == discovery_root and project.chat_source() is None
    assert project.chat.history == [("before", "after")]
    project.execute("Find report.py in the office repository")
    project.execute("/index")
    assert project.paths == ("report.py",)
    project.execute("/clear")
    assert not project.paths and project.local_checkout is None and project.scope == "."


def test_switching_repository_drops_the_local_follow_up(discovery_root, project, capsys):
    projects = discovery_root / "Projects"
    projects.mkdir()
    fixture_repository(projects / "store", {"src/cart.py": "OTHER_SOURCE = 1\n"}, "store")
    shop = project.repo
    project.repo = discovery_root
    project.execute("Find the file cart.py in the store repository")
    project.execute(f'/repo "{shop}"')
    capsys.readouterr()
    project.execute("/read src/cart.py")
    output = capsys.readouterr().out
    assert "def total" in output and "OTHER_SOURCE" not in output


def test_temporary_scope_cannot_widen_a_configured_scope_or_policy(discovery_root, project):
    from anaconda_harness.policy import set_policy

    projects = discovery_root / "Projects"
    projects.mkdir()
    repo = projects / "store"
    fixture_repository(repo, {"src/cart.py": "pass\n", "src/ignored.py": "pass\n", "other.py": "pass\n"}, "store")
    set_policy(project.data_dir, repo, ["."], ["src/ignored.py"], allow_send=False)
    project.repo, project.scope = discovery_root, "src"
    project.execute("Find cart.py in the store repository")
    project.execute("/scope src/cart.py")
    for path in (".", "other.py", "src/ignored.py"):
        with pytest.raises(ValueError, match="outside the allowed scope"):
            project.execute("/scope " + path)
    project.execute("/index")
    assert project.paths == ("src/cart.py",)
    project.execute("/clear")
    assert project.local_scope is None and project.scope == "src" and not project.use_sources


def test_unreadable_git_marker_cannot_trigger_a_model_call(discovery_root, project, monkeypatch):
    folder = discovery_root / "Projects" / "store"
    (folder / ".git").mkdir(parents=True)
    project.repo = discovery_root
    monkeypatch.setattr(console_ui, "ask", Mock(side_effect=AssertionError("unexpected prompt")))
    with pytest.raises(ValueError, match="readable Git commit"):
        project.execute("Fix the bug in cart.py in the store repository")


def test_a_changed_commit_during_discovery_invalidates_the_selection(project, monkeypatch):
    from dataclasses import replace

    original = implementation.prepare
    monkeypatch.setattr(implementation, "prepare", lambda *a, **k: replace(original(*a, **k), commit="0" * 40))
    monkeypatch.setattr(console_ui, "ask", Mock(side_effect=AssertionError("unexpected prompt")))
    with pytest.raises(ValueError, match="changed during discovery"):
        project.execute("Fix src/cart.py")


def test_excluded_scope_is_checked_before_any_inventory_read(project, monkeypatch):
    from anaconda_harness import snapshot
    from anaconda_harness.policy import set_policy

    set_policy(project.data_dir, project.repo, ["src"], [], allow_send=True)
    monkeypatch.setattr(snapshot, "inventory", Mock(side_effect=AssertionError("unexpected inventory")))
    with pytest.raises(ValueError, match="excludes the selected scope"):
        project.execute("Find src/cart.py")
    assert not ledger.patches(project.data_dir)


def test_no_send_policy_produces_local_preview_and_never_asks_for_consent(project, monkeypatch, capsys):
    from anaconda_harness.policy import set_policy

    set_policy(project.data_dir, project.repo, ["."], ["src/other.py"], allow_send=False)
    monkeypatch.setattr(console_ui, "ask", Mock(side_effect=AssertionError("unexpected prompt")))
    project.execute("Fix src/cart.py")
    text = capsys.readouterr().out
    assert "policy blocks sending" in text and "Nothing was sent" in text
    with pytest.raises(ValueError, match="unavailable"):
        project.execute("Fix src/other.py")
    assert not ledger.patches(project.data_dir)


@pytest.mark.parametrize("text", ["Update src/cart.py", "implementar um recurso em src/cart.py"])
def test_bare_sentence_that_starts_like_a_command_uses_the_focused_preview(project, text, capsys):
    project.one_shot = True
    project.execute(text)
    output = capsys.readouterr().out
    assert "src/cart.py" in output and "src/other.py" not in output and "Nothing was sent" in output


def test_general_cli_consent_never_authorizes_an_inferred_patch(project, monkeypatch, capsys):
    monkeypatch.setattr(console_ui, "interactive_terminal", lambda: False)
    assert cli.main(["--repo", str(project.repo), "--scope", ".", "--authorized", "--model", MODEL,
                     "--effort", "persistent", "Fix src/cart.py"]) == 0
    text = capsys.readouterr().out
    assert "Nothing was sent" in text and "persistent" in text and "src/other.py" not in text


def test_a_changed_head_while_confirming_never_submits_the_old_request(project, monkeypatch):
    def confirm(question):
        assert "Send this patch request" in question
        commit = _git(project.repo, ["-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                                     "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-qm", "new base"])
        assert commit.code == 0
        return "yes"

    monkeypatch.setattr(console_ui, "ask", confirm)
    with pytest.raises(ValueError, match="HEAD changed"):
        project.execute("Fix src/cart.py")
    assert not ledger.patches(project.data_dir)


def test_an_approved_request_still_needs_separate_test_and_apply_reviews(project, monkeypatch, capsys):
    source = project.repo / "src/cart.py"
    new_test = project.repo / "tests/test_cart_totals.py"
    original = source.read_bytes()
    diff = ("diff --git a/src/cart.py b/src/cart.py\n--- a/src/cart.py\n+++ b/src/cart.py\n"
            "@@ -1,2 +1,2 @@\n def total(items):\n-    return 0\n+    return sum(items)\n"
            "diff --git a/tests/test_cart_totals.py b/tests/test_cart_totals.py\nnew file mode 100644\n"
            "--- /dev/null\n+++ b/tests/test_cart_totals.py\n@@ -0,0 +1,5 @@\n"
            "+from src.cart import total\n+\n+\n+def test_total():\n+    assert total([2, 3]) == 5\n")
    response = json.dumps({"arquivos_tocados": ["src/cart.py", "tests/test_cart_totals.py"],
                           "testes_novos": ["tests/test_cart_totals.py"], "riscos": [],
                           "justificativa": "Sum all the items.", "patch": diff})
    send = Mock(return_value=(response, None))
    monkeypatch.setattr(codex, "complete", send)
    monkeypatch.setattr(console_ui, "ask", Mock(return_value="yes"))
    project.execute("Fix the bug in cart.py so totals include every item")
    proposal, = ledger.patches(project.data_dir)
    assert proposal["estado"] == "VALIDADO" and "testes" not in proposal["desfechos"]
    assert source.read_bytes() == original and not new_test.exists()

    short = implementation.short_id(proposal["id"])
    monkeypatch.setattr(patch_ui, "_interactive", lambda: True)
    answers = Mock(side_effect=["yes", short, "yes", short])
    monkeypatch.setattr(console_ui, "ask", answers)
    project.execute(f"/test {short}")
    assert "Tests completed in the disposable copy" in capsys.readouterr().out
    assert source.read_bytes() == original and not new_test.exists()
    project.execute(f"/apply {short}")
    assert "APPLIED" in capsys.readouterr().out
    assert "return sum(items)" in source.read_text() and new_test.is_file()
    assert answers.call_count == 4 and send.call_count == 1


def test_explicit_shell_question_overrides_natural_detection(project, monkeypatch):
    def chat(self, question, *args, **kwargs):
        raise AssertionError(question)

    monkeypatch.setattr(cli.Conversation, "ask", chat)
    for args in (["--prompt", "Fix src/cart.py"], ["ask", "Fix src/cart.py"]):
        with pytest.raises(AssertionError, match="Fix src/cart.py"):
            cli.main(args)
