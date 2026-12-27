"""A clear symbol in prose should keep its focus as the byte budget grows."""
import pytest

from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository


def _preview(tmp_path, files, query, limit=32000):
    repo = tmp_path / "repo"
    if not repo.exists():
        fixture_repository(repo, files, "Selected totals")
    return Conversation().preview(query, ChatSettings(budget=limit), GitScope(repo, ".", tmp_path / "profile"))


@pytest.mark.parametrize("path,preamble,decl,end,comment", [
    ("catalog.py", "", "def ItemCount(items):\n    return len(items)\n", "", "#"),
    ("catalog.ts", "", "export function ItemCount(items: number[]) {\n  return items.length;\n}\n", "", "//"),
    ("catalog.go", "package parts\n", "func ItemCount(items []int) int {\n  return len(items)\n}\n", "", "//"),
    ("catalog.rs", "", "fn ItemCount(items: &[i32]) -> usize {\n  items.len()\n}\n", "", "//"),
    ("Catalog.java", "class Catalog {\n", "  static int ItemCount(int[] items) {\n    return items.length;\n  }\n", "}\n", "//"),
])
@pytest.mark.parametrize("question", ["How does ItemCount in {} work?", "Como funciona ItemCount em {}?"])
def test_plain_identifier_uses_proven_definition_even_if_the_entire_file_fits(
        tmp_path, path, preamble, decl, end, comment, question):
    source = preamble + (comment + " Historical note " * 4 + "\n") * 112
    line = source.count("\n") + 1
    source += decl + decl.replace("ItemCount", "OtherCount") + end
    files = {path: source, "old/" + path: source.replace("items", "entries")}
    for budget in (3400, 32000):
        result = _preview(tmp_path, files, question.format(path), budget)
        assert result.prompt_bytes <= budget
        assert list(dict(result.lines_by_path)) == [path]
        selected = dict(result.lines_by_path)[path]
        assert selected is not None and {line, line + 1} <= set(selected)
        assert max(selected) < line + decl.count("\n")
        assert len(selected) <= 6


@pytest.mark.parametrize("question", [
    "Can you review the whole file service.py?",
    "Review the entire file, including item_count in service.py",
    "Compare item_count and label_count in service.py",
    "Explain item_count in service.py and how it differs from label_count.",
    "Explain invalid_count in service.py",
    "Explain item in service.py",
    "Explain item_count in service.py and also discuss item.",
    "Explain item and item_count in service.py.",
    "Explain item_count in service.py. Summarize the file.",
    "Explain item_count in service.py in full.",
    "Explain item_count in service.py. How does this module work?",
    "Explain item_count in service.py and review the rest.",
    "Como funciona item_count em service.py? E o restante do arquivo?",
    "Explain item_count in service.py alongside the other functions.",
    "Explain item_count in service.py and the imports of the module.",
    "Como funciona item_count em service.py? Descreva todas as outras rotinas.",
])
def test_general_competing_or_unknown_names_do_not_hide_other_definitions(tmp_path, question):
    path = "service.py"
    source = "def item_count():\n    return 2\n\ndef label_count():\n    return 3\n"
    source += "def item():\n    return 7\n" + "# other context\n" * 50
    result = _preview(tmp_path, {path: source}, question)
    lines = dict(result.lines_by_path)[path]
    assert lines is None or {1, 2, 4, 5, 6, 7} <= set(lines)


def test_named_python_keeps_the_rate_it_uses(tmp_path):
    source = "RATE = 3\n" + "# not relevant\n" * 90 + "def unit_price(n):\n    return RATE * n\n"
    view = _preview(tmp_path, {"rates.py": source}, "Explain unit_price in rates.py.")
    assert set(dict(view.lines_by_path)["rates.py"] or ()) == {1, 92, 93}


@pytest.mark.parametrize("first,second,expect", [
    ("Explain item_count in service.py.", "Explain label_count in service.py.", {4, 5}),
    ("Explain item_count in service.py.", "Explain service.py.", None),
    ("Explain service.py.", "Explain item_count in service.py.", {1, 2}),
    ("Explain item_count in service.py.", "Explain item_count in service.py in full.", None),
    ("Explain item_count in service.py.", "Explain item_count in service.py and the function item.", None),
])
def test_new_focus_in_the_same_file_needs_its_own_preview_and_confirmation(
        tmp_path, monkeypatch, first, second, expect):
    from unittest.mock import Mock

    from anaconda_harness import providers
    from anaconda_harness.conversation import Cancelled

    text = "def item_count():\n    return 2\n\ndef label_count():\n    return 3\n\ndef item():\n    return 1\n"
    repo = tmp_path / "repo"
    fixture_repository(repo, {"service.py": text + "# additional context\n" * 45}, "Switch focus")
    source = GitScope(repo, ".", tmp_path / "profile")
    send = Mock(return_value=("answer", None))
    monkeypatch.setattr(providers.codex, "complete", send)
    chat, settings = Conversation(), ChatSettings(budget=32000)
    chat.ask(first, settings, source, confirm=lambda _: True)
    original, history = chat.context, chat.history.copy()
    preview = chat.preview(second, settings, source)
    assert chat.approved and chat.context is original and chat.history == history
    assert preview.lines_by_path != original.lines_by_path
    selected = dict(preview.lines_by_path)["service.py"]
    if expect is None:
        assert selected is None or {1, 2, 4, 5, 7, 8} <= set(selected)
    else:
        assert set(selected or ()) == expect
    denied = Mock(return_value=False)
    with pytest.raises(Cancelled):
        chat.ask(second, settings, source, confirm=denied)
    denied.assert_called_once_with(chat.context)
    assert not chat.approved and not chat.history and send.call_count == 1
    assert chat.context.lines_by_path == preview.lines_by_path


def test_duplicate_members_do_not_select_one_owner(tmp_path):
    source = "class A:\n    def item_count(self): return 1\n\nclass B:\n    def item_count(self): return 2\n" + "# pad\n" * 60
    result = _preview(tmp_path, {"service.py": source}, "Explain item_count in service.py.")
    lines = dict(result.lines_by_path)["service.py"]
    assert lines is None or {1, 2, 4, 5} <= set(lines)


def test_failed_source_confirmation_is_not_reused_for_a_whole_file(tmp_path):
    from anaconda_harness.conversation import Cancelled

    text = "def item_count():\n    return 2\n\ndef label_count():\n    return 3\n"
    repo = tmp_path / "repo"
    fixture_repository(repo, {"service.py": text + "# extra\n" * 25}, "Cancel limited view")
    source = GitScope(repo, ".", tmp_path / "profile")
    chat, settings = Conversation(), ChatSettings(budget=32000)
    with pytest.raises(Cancelled):
        chat.ask("Explain item_count in service.py.", settings, source, confirm=lambda _: False)
    assert chat.context.lines == (1, 2) and not chat.approved
    preview = chat.preview("Explain service.py.", settings, source)
    lines = dict(preview.lines_by_path)["service.py"]
    assert lines is None or {1, 2, 4, 5} <= set(lines)


def test_short_followup_does_not_erase_the_focus_of_the_approved_file(tmp_path, monkeypatch):
    from anaconda_harness.chat_prompt import Prompt
    from anaconda_harness.conversation import Cancelled

    source = "def item_count():\n    return 2\n\ndef other_count():\n    return 3\n" + "# context\n" * 50
    repo = tmp_path / "repo"
    fixture_repository(repo, {"shop.py": source}, "One file, two functions")
    scope = GitScope(repo, ".", tmp_path / "profile")
    prompts = []

    def submit(prompt, *args, **kwargs):
        prompts.append(prompt.text)
        return "Two.", None, {}

    monkeypatch.setattr(Prompt, "submit", submit)
    chat, settings = Conversation(), ChatSettings(budget=32000)
    chat.ask("Explain item_count in shop.py.", settings, scope, confirm=lambda _: True)
    approved = chat.context
    chat.ask("Can you elaborate?", settings, scope)
    assert chat.approved and chat.context is approved and len(prompts) == 2
    assert all("other_count" not in prompt for prompt in prompts)
    with pytest.raises(Cancelled):
        chat.ask("Explain shop.py.", settings, scope, confirm=lambda _: False)
    assert len(prompts) == 2 and not chat.approved and not chat.history
    assert "other_count" in chat.context.text
    chat.clear()
    assert chat.context is None
