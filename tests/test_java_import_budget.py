"""Exercise the conservative Java import fallback through source approval."""
import shutil

import pytest

from anaconda_harness import conversation, java_context
from anaconda_harness.experiment_data import fixture_repository


PATH = "src/Example.java"
SOURCE = """package demo;
import alpha.Type;
import beta.Type;
import sample.Marker;
import java.util.List;
import java.util.Map;
import alpha.Duplicate;
import beta.Duplicate;
import java.util.*;
import static one.Functions.same;
import static two.Functions.same;
import static one.Functions.absent;
import static java.util.Collections.*;
import
    example.Unused;
class Example {
    @Marker
    List<T\\u0079pe> pick(List<Type> values) {
        // Unused and absent are only mentioned in comments and literals.
        String ignored = "Unused absent";
        return same(values);
    }
}
""" + "// outside the excerpt\n" * 150


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_reduced_java_imports_preserve_references_wildcards_and_consent(tmp_path, monkeypatch):
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    fixture_repository(repo, {PATH: SOURCE}, "Java import budget")
    question = f"Confira o método `Example.pick` em {PATH}."
    scope = conversation.GitScope(repo, "src", profile)
    launches, sent = [], []
    capture = java_context.capture

    def observe_capture(*args, **kwargs):
        launches.append(1)
        return capture(*args, **kwargs)

    monkeypatch.setattr(java_context, "capture", observe_capture)
    monkeypatch.setattr(conversation.codex, "complete", lambda prompt, *_args, **_kwargs: (sent.append(prompt) or "Java.", None))

    def ask(context_budget, consent=True):
        default = conversation.ChatSettings()
        overhead = conversation.Prompt(default.instructions, None, [{"role": "user", "content": question}]).size()
        settings = conversation.ChatSettings(budget=overhead + 1 + context_budget)
        previews = []
        chat = conversation.Conversation()
        result = chat.ask(question, settings, scope, confirm=lambda context: previews.append(context) or consent)
        return previews[0], result, settings.budget

    roomy, _, _ = ask(10000)
    assert roomy.lines == tuple([*range(1, 16), *range(17, 23)])
    tight, result, budget = ask(roomy.size_bytes - 1)
    assert tight.lines == (1, 2, 3, 4, 5, 7, 8, 9, 10, 11, 13, 17, 18, 19, 20, 21, 22)
    assert tight.size_bytes < roomy.size_bytes and result["prompt_bytes"] <= budget
    assert "T\\\\u0079pe" in sent[-1]
    assert len(launches) == 2

    before = len(sent)
    with pytest.raises(ValueError, match="cancelado"):
        ask(roomy.size_bytes - 1, consent=False)
    assert len(sent) == before and len(launches) == 3


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
@pytest.mark.parametrize("unsafe_source", [
    SOURCE.replace("    @Marker\n", "    List<Type> pick(int n) { return null; }\n    @Marker\n"),
    SOURCE.replace("import java.util.Map;\n", "import java.util.Map; import java.util.Queue;\n"),
])
def test_reduced_imports_do_not_guess_for_overloads_or_shared_lines(tmp_path, monkeypatch, unsafe_source):
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    fixture_repository(repo, {PATH: unsafe_source}, "Java ambiguous import budget")
    question = f"Confira o método `Example.pick` em {PATH}."
    settings = conversation.ChatSettings()
    overhead = conversation.Prompt(settings.instructions, None, [{"role": "user", "content": question}]).size()
    scope = conversation.GitScope(repo, "src", profile)
    previews, sent = [], []
    monkeypatch.setattr(conversation.codex, "complete", lambda prompt, *_args, **_kwargs: (sent.append(prompt) or "Java.", None))

    chat = conversation.Conversation()
    chat.ask(question, conversation.ChatSettings(budget=overhead + 10000), scope,
             confirm=lambda context: previews.append(context) or True)
    settings = conversation.ChatSettings(budget=overhead + previews[0].size_bytes)
    previews.clear()
    sent.clear()
    with pytest.raises(ValueError, match="orçamento"):
        conversation.Conversation().ask(question, settings, scope,
                                        confirm=lambda context: previews.append(context) or True)
    assert not previews and not sent
