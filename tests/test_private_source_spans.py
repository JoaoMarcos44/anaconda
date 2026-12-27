"""A marked source is withheld intact, so review locations still refer to the committed bytes."""
from unittest.mock import Mock
from uuid import uuid4

import pytest

from anaconda_harness import i18n, patch_prompt, privacy, providers, review, terminal_reports
from anaconda_harness.chat_context import ChatSettings, SourceContext
from anaconda_harness.chat_prompt import Prompt


def marked(value, tag="private"):
    return f"[{tag}]{value}[/{tag}]"


@pytest.mark.parametrize("path,tag", [("docs/notes.md", "private"), ("src/t.py", "PRIVADO"), ("tests/test_t.py", "Private")])
@pytest.mark.parametrize("value", ["a", "ação", "🔎", "item [0]", "x\n🌎", "a\u2028b", "{value} extra"])
def test_source_privacy_reports_only_the_marker_location(path, tag, value):
    source = "# Intro\r\n# " + marked(value, tag) + "\r# end\n"
    assert privacy.privacy_flags({path: source}) == [{"path": path, "line": 2, "rule": "private_span"}]


@pytest.mark.parametrize("newline", ["\n", "\r", "\r\n"])
def test_marker_rows_follow_git_lines_and_do_not_repeat(newline):
    source = newline.join(["intro", marked("a") + marked("b"), "text\u2028" + marked("c"), "end"])
    assert privacy.privacy_flags({"docs/notes.md": source}) == [
        {"path": "docs/notes.md", "line": row, "rule": "private_span"} for row in (2, 3)
    ]


@pytest.mark.parametrize("source", [
    marked("{item}"), marked("a") + marked("..."), marked("…") + marked("b"),
    marked(marked("a")), "[privado]x[/private]", "[private]y[/privado]",
    'example = f"Check [private]{item} extra[/private]"',
])
def test_variable_names_in_prose_and_values_next_to_public_examples_remain_private(source):
    assert privacy.privacy_flags({"README.md": source}) == [
        {"path": "README.md", "line": 1, "rule": "private_span"}
    ]


def test_source_text_stops_before_receipt_or_provider(tmp_path, monkeypatch):
    marker = uuid4().hex
    source = '# Review ' + marked(marker, "privado")
    path = "src/doc.py"
    files = {path: source}
    send = Mock(return_value=("OK", None))
    monkeypatch.setattr(providers.codex, "complete", send)
    context = SourceContext(None, (path,), source)
    prompt = Prompt("Explain.", context, [{"role": "user", "content": "Summarize."}])
    for submit in (
        lambda: review.submission_prompt(files),
        lambda: patch_prompt.build_request("Explain.", files, {}, "", True),
        lambda: patch_prompt.build_request("Explain.", {"a.py": "pass"}, files, "", True),
        lambda: prompt.submit(ChatSettings(), authorized=True, data_dir=tmp_path),
    ):
        with pytest.raises(ValueError, match="privacidade") as error:
            submit()
        assert marker not in str(error.value)
        send.assert_not_called()
        assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("source", [
    "private int x;", "result = values[private]", "# Closing tag: [/private]",
    "Use [private]…[/private] or [privado]...[/privado].", "Veja [privado]<redacted>[/privado].",
    'message = f"Check [private]{item}[/private]"', 'template = "[privado]{}[/privado]"',
])
def test_documentation_and_unfilled_templates_remain_reviewable(source):
    files = {"src/help.py": source}
    assert privacy.privacy_flags(files) == []
    assert review.submission_prompt(files) == review.render_prompt(files)
    assert source in patch_prompt.build_request("Explain.", files, {}, "", True)
    SourceContext(None, tuple(files), source).check_privacy()


@pytest.mark.parametrize("language, reason", [("pt", "trecho marcado como privado"), ("en", "text marked as private")])
def test_marked_source_reason_is_localized(language, reason):
    with i18n.using(language):
        assert terminal_reports._privacy_reason("private_span") == reason
