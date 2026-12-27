"""The model picker must preview the same local choice that Enter will commit."""
import pytest

from anaconda_harness import console_preferences
from anaconda_harness.choice_ui import Picker
from anaconda_harness.model_ui import EFFORT_HINTS
from tests.test_console_choices import _prefix_regression_read, catalog, session  # noqa: F401 - fixtures


@pytest.mark.parametrize("menu", ["/effort", "/models"])
@pytest.mark.parametrize("entry, level", [("2 1", "auto"), ("02 03", "xhigh"), ("GPT-6 2", "high")])
def test_two_numbers_use_the_same_order_as_the_level_menu(session, catalog, menu, entry, level):
    session.inline_choices = True
    session.execute("/effort 2")
    assert session.picker.values[int(entry.split()[1]) - 1] == level
    session.execute(menu)
    line, frames = _prefix_regression_read(session, entry, "enter")
    _, open_menu, view, toolbar = frames[0]
    assert not open_menu and "Enter" in toolbar and "gpt-6.3-astra" in view
    assert EFFORT_HINTS[level] in " ".join(view.split())
    assert session.model == "gpt-small" and session.chat.history and not session.data_dir.exists()
    session.execute(line)
    assert session.picker is None and not session.chat.history
    assert session.model == "gpt-6.3-astra" and (session.effort or "auto") == level
    assert console_preferences.load(session.data_dir, "codex") == {
        "model": "gpt-6.3-astra", "effort": None if level == "auto" else level,
    }
    session.ask.assert_not_called()


@pytest.mark.parametrize("action", ["tab", "up", "down"])
def test_numeric_level_expands_to_the_previewed_name(session, catalog, action):
    session.inline_choices = True
    session.execute("/effort")
    line, frames = _prefix_regression_read(session, "2 3", action)
    assert (frames[-1][0] if action == "tab" else line) == "2 xhigh"
    assert session.chat.history and not session.data_dir.exists()
    session.ask.assert_not_called()


@pytest.mark.parametrize("number", ["0", "4", "9" * 5000, "３"])
def test_invalid_level_number_stays_local_even_if_another_model_has_it(session, catalog, number):
    session.inline_choices = True
    session.execute("/effort")
    picker = session.picker
    entry = f"1 {number}"
    assert picker.preview(entry) == (("gpt-small",), ())
    with pytest.raises(ValueError, match="supported level"):
        session.execute(entry)
    assert session.picker is picker and not session.data_dir.exists()
    assert (session.model, session.effort, session.chat.history) == ("gpt-small", "low", [("keep", "this")])
    session.ask.assert_not_called()


def test_level_shortcut_cannot_silently_select_or_shadow_a_model(session, catalog):
    catalog.return_value["models"].append({"id": "auto", "reasoning_efforts": ["high"]})
    session.inline_choices = True
    session.execute("/effort")
    assert session.picker.preview("AUTO") == (("gpt-small",), ("auto",))
    session.execute("AUTO")
    assert session.model == "gpt-small" and session.effort is None and session.chat.history
    session.execute("/effort")
    assert session.picker.preview("au") == (("auto",), None)
    session.execute("au")
    assert session.picker.kind == "effort" and session.picker.model == "auto"
    assert session.model == "gpt-small" and session.chat.history
    session.ask.assert_not_called()


def test_number_cannot_resolve_an_ambiguous_model_prefix(session, catalog):
    session.inline_choices = True
    session.execute("/effort")
    picker = session.picker
    assert picker.command("  ") is None
    assert picker.paired_levels("gpt-", "4") == ()  # Only model two offers a fourth level.
    with pytest.raises(ValueError, match="Several options"):
        session.execute("gpt- 4")
    assert session.picker is picker and session.chat.history and not session.data_dir.exists()
    session.ask.assert_not_called()


def test_catalog_lookups_fold_each_model_only_once_per_picker():
    class Model(str):
        calls = 0

        def casefold(self):
            Model.calls += 1
            return super().casefold()

    values = tuple(Model(f"model-{n}") for n in range(2000))
    picker = Picker("model", "", "", values, ("",) * len(values), None,
                    model_levels=(("auto", "low"),) * len(values))
    for _ in range(10):
        assert picker.preview("MODEL-19 2") == (("model-19",), ("low",))
        assert picker.command("2000 2") == "/model 2000 low"
    assert Model.calls <= len(values) + 40


@pytest.mark.parametrize("model", ["auto", "high", "skill", "1"])
def test_tab_and_second_step_cannot_reinterpret_a_model_id(session, catalog, model):
    catalog.return_value["models"].append({"id": model, "reasoning_efforts": ["high"]})
    session.inline_choices = True
    session.execute("/effort")
    if model.isdecimal():
        entry = "3"
    else:
        _, frames = _prefix_regression_read(session, model[:2], "tab")
        entry = frames[-1][0]
    session.execute(entry)
    assert session.picker.kind == "effort" and session.picker.model == model
    assert session.chat.history and not session.data_dir.exists()
    session.execute("2")
    assert (session.model, session.effort, session.skill) == (model, "high", None)
    session.ask.assert_not_called()


def test_bare_command_is_not_previewed_as_a_model_change(session, catalog):
    catalog.return_value["models"].append({"id": "skill", "reasoning_efforts": ["high"]})
    session.inline_choices = True
    session.execute("/effort")
    assert not session.picker.accepts("skill 2")
    assert session.picker.accepts("3 2")
    session.execute("3 2")
    assert (session.model, session.effort, session.skill) == ("skill", "high", None)
    session.ask.assert_not_called()
