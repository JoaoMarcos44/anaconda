"""Effort completion is driven only by the catalog already loaded in the session."""
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.keys import Keys
from prompt_toolkit.output import DummyOutput

from anaconda_harness import console_ui


@pytest.fixture
def completer():
    item = console_ui._ConsoleCompleter({"/modelo": "Modelo", "/esforco": "Esforço"})
    item.model_ids = ("gpt-alpha", "gpt-beta", "gpt-6.3-astra")
    item.model_efforts = {"gpt-alpha": ("low", "high", "persistent"),
                          "gpt-beta": ("medium", "high", "persistent"),
                          "gpt-6.3-astra": ("medium", "high", "persistent")}
    item.current_model = "gpt-beta"
    return item


def choices(completer, text):
    return list(completer.get_completions(Document(text), CompleteEvent(completion_requested=True)))


def texts(completer, text):
    return [result.text for result in choices(completer, text)]


@pytest.mark.parametrize("command", ["/esforco", "/effort"])
def test_effort_options_use_only_current_model_and_auto(completer, command):
    assert set(texts(completer, command + " ")) == {"auto", "medium", "high"}
    assert texts(completer, command + " h") == ["high"]
    assert texts(completer, command + " a") == ["auto"]
    assert texts(completer, command + " p") == []


def test_absent_catalog_has_only_explicit_auto(completer):
    completer.model_efforts = {}
    assert texts(completer, "/esforco ") == ["auto"]
    assert texts(completer, "/modelo gpt-beta ") == []
    assert texts(completer, "/modelo 1 ") == []


def test_effort_completion_uses_the_same_supported_values_as_the_client(completer):
    completer.model_efforts["gpt-beta"] = ("none", "minimal", "high", "auto", "unknown", "minimal")
    assert texts(completer, "/esforco ") == ["auto", "none", "minimal", "high"]
    assert texts(completer, "/model 2 ") == ["none", "minimal", "high"]


@pytest.mark.parametrize(("line", "expected"), [
    ("/modelo gpt-alpha ", ["low", "high"]),
    ("/model gpt-beta h", ["high"]),
    ("/modelo 1 ", ["low", "high"]),
    ("/model 2 m", ["medium"]),
    ("/modelo 3 p", ["persistent"]),
    ("/model gpt-6.3-astra p", ["persistent"]),
    ("/modelo gpt-beta a", []),
    ("/modelo gpt-beta p", []),
    ("/modelo unknown ", []),
    ("/modelo 0 ", []),
    ("/model 4 ", []),
    ("/modelo 99999999999999999999999999999999999999999999999 ", []),
    ("/modelo gpt-alpha high extra", []),
])
def test_model_efforts_follow_exact_id_or_session_number(completer, line, expected):
    assert texts(completer, line) == expected


def test_persistent_is_available_only_for_astra(completer):
    completer.current_model = "gpt-6.3-astra"
    assert texts(completer, "/esforco p") == ["persistent"]
    completer.current_model = "gpt-beta"
    completer.model_efforts["gpt-beta"] = ("Persistent", "persistent", "high")
    assert texts(completer, "/esforco p") == []
    assert texts(completer, "/model gpt-beta p") == []


def test_model_id_completion_is_unchanged(completer):
    assert texts(completer, "/modelo gpt-a") == ["gpt-alpha"]
    assert texts(completer, "/model gpt-b") == ["gpt-beta"]


@pytest.mark.parametrize("command", ["model", "effort"])
def test_bare_model_completions_only_offer_ids_that_will_stay_local(completer, command):
    from anaconda_harness import commands

    completer.model_ids += ("custom-beta",)
    completer.model_efforts["custom-beta"] = ("high",)
    for prefix in ("gpt-", "2 h", "gpt-beta h"):
        line = f"{command} {prefix}"
        options = choices(completer, line)
        assert options
        for option in options:
            result = line[:len(line) + option.start_position] + option.text
            assert commands.parse_command(result) == commands.parse_command("/" + result)
    assert texts(completer, command + " custom") == []
    assert texts(completer, command + " custom-beta ") == []
    assert texts(completer, "/" + command + " custom") == ["custom-beta"]
    assert "high" in texts(completer, "/" + command + " custom-beta ")
    assert texts(completer, command + " 4 h") == ["high"]


def test_completion_never_reads_disk_or_calls_a_provider(completer):
    with patch("builtins.open", side_effect=AssertionError("disk")), \
         patch("os.listdir", side_effect=AssertionError("disk")), \
         patch("os.scandir", side_effect=AssertionError("disk")), \
         patch("socket.socket", side_effect=AssertionError("network")):
        assert texts(completer, "/esforco h") == ["high"]
        assert texts(completer, "/model 3 p") == ["persistent"]


def test_tab_replaces_only_effort_at_cursor(completer):
    before, after = "/model 3 per", " tail"
    buffer = Buffer(document=Document(before + after, cursor_position=len(before)), completer=completer)
    binding, = console_ui._console_bindings(console_ui._CtrlC()).get_bindings_for_keys((Keys.ControlI,))
    binding.handler(SimpleNamespace(current_buffer=buffer))
    assert buffer.text == "/model 3 persistent" + after


def test_read_sets_current_model_and_replaces_efforts_each_time():
    with create_pipe_input() as pipe:
        console = console_ui._ConsoleUI({"/modelo": "Modelo"}, input=pipe, output=DummyOutput())
        with patch.object(console._session, "prompt", return_value="/sair"):
            efforts = {"gpt-alpha": ("low", "high")}
            assert console.read("repo", ".", "gpt-alpha", model_ids=("gpt-alpha",), model_efforts=efforts,
                                effort="high") == "/sair"
            assert "high" in console._context[2]
            assert console._completer.model_ids == ("gpt-alpha",)
            assert console._completer.current_model == "gpt-alpha"
            assert console._completer.model_efforts == efforts
            console.read("repo", ".", "other", model_ids=())
            assert "high" not in console._context[2]
            assert console._completer.model_ids == ()
            assert console._completer.current_model == "other"
            assert console._completer.model_efforts == {}
