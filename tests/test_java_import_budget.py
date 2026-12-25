"""Exercise the conservative Java import fallback through source approval."""
from io import BytesIO
from pathlib import Path
import shutil

import pytest

from anaconda_harness import providers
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


def test_compact_metadata_and_environment_are_limited_to_one_named_source(tmp_path, monkeypatch):
    monkeypatch.setenv("ANACONDA_JAVA_IMPORTS", "operator-value")
    monkeypatch.setattr(java_context, "select", lambda *_args, **_kwargs: "trusted-java")
    seen = []

    def capture(_argv, _work, _payload, read, *_args, **options):
        option = options["env"].get("ANACONDA_JAVA_IMPORTS")
        seen.append(option)
        output = b"0\tpick\t1\t1\n0\t%\t1\t1\n" if option else b""
        return read(BytesIO(output))

    monkeypatch.setattr(java_context, "capture", capture)
    source = {PATH: "class Example {}\n"}
    matches = java_context.find_methods(source, ("pick",), tmp_path)
    assert matches == {PATH: {"pick": [(1, 1)], "-": [(1, 1)]}}
    assert matches[PATH].compact_imports == [(1, 1)]
    java_context.find_methods(source, (), tmp_path, all_methods=True)
    java_context.find_methods({**source, "src/Other.java": "class Other {}\n"}, ("pick",), tmp_path)
    assert seen == ["1", None, None]


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_reduced_java_imports_preserve_references_wildcards_and_consent(tmp_path, monkeypatch):
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    fixture_repository(repo, {PATH: SOURCE}, "Java import budget")
    question = f"Confira o método `Example.pick` em {PATH}."
    scope = conversation.GitScope(repo, "src", profile)
    launches, sent = [], []
    capture = java_context.capture

    def observe_capture(argv, *args, **kwargs):
        if "javac" not in Path(argv[0]).name:  # the parser compiles once per process, in the first test that needs it
            launches.append(1)
        return capture(argv, *args, **kwargs)

    monkeypatch.setattr(java_context, "capture", observe_capture)
    monkeypatch.setattr(providers.codex, "complete", lambda prompt, *_args, **_kwargs: (sent.append(prompt) or "Java.", None))

    def ask(context_budget, consent=True):
        default = conversation.ChatSettings()
        overhead = conversation.Prompt(default.instructions, None, [{"role": "user", "content": question}]).size()
        settings = conversation.ChatSettings(budget=overhead + 1 + context_budget)
        previews = []
        chat = conversation.Conversation()
        result = chat.ask(question, settings, scope, confirm=lambda context: previews.append(context) or consent)
        return previews[0], result, settings.budget

    roomy, _, _ = ask(10000)
    # Drop unused imports of Map and Duplicate and standalone closing braces.
    assert roomy.lines == (1, 2, 3, 4, 5, *range(9, 22))
    tight, result, budget = ask(roomy.size_bytes - 1)
    assert tight.lines == (1, 2, 3, 4, 5, 9, 10, 11, 13, 16, 17, 18, 19, 20, 21)
    assert tight.size_bytes < roomy.size_bytes and result["prompt_bytes"] <= budget
    assert "T\\u0079pe" in sent[-1]
    assert len(launches) == 2

    before = len(sent)
    with pytest.raises(ValueError, match="(?i)cancelado"):
        ask(roomy.size_bytes - 1, consent=False)
    assert len(sent) == before and len(launches) == 3


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_reduced_imports_include_package_annotation_references(tmp_path, monkeypatch):
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    source = """@Marker(PACKAGE_FLAG)
package demo;
import sample.Marker;
import static sample.Flags.PACKAGE_FLAG;
import sample.Unused;
class Example {
    int pick() {
        return 1;
    }
}
"""
    fixture_repository(repo, {PATH: source}, "Annotated package imports")
    question = f"Confira o método `Example.pick` em {PATH}."
    scope = conversation.GitScope(repo, "src", profile)
    default = conversation.ChatSettings()
    overhead = conversation.Prompt(default.instructions, None, [{"role": "user", "content": question}]).size()
    previews = []
    monkeypatch.setattr(providers.codex, "complete", lambda *_args, **_kwargs: ("Java.", None))

    def ask(budget):
        conversation.Conversation().ask(question, conversation.ChatSettings(budget=overhead + 1 + budget),
                                        scope, confirm=lambda context: previews.append(context) or True)

    ask(10000)
    # Drop the unused import and standalone closing braces.
    assert previews[0].lines == (1, 2, 3, 4, 6, 7, 8)
    with pytest.raises(ValueError, match="excede o orçamento"):
        ask(previews[0].size_bytes - 1)


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_many_ambiguous_imports_keep_roomy_context_and_parser_output_bounded(tmp_path, monkeypatch):
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    path = "src/Header.java"
    count = 4000
    source = "import a.B;\n" * count + "\nfinal class Header {\n    int answer() {\n        return 21;\n    }\n}\n"
    fixture_repository(repo, {path: source}, "Java parser output limit")
    previews, sent = [], []
    monkeypatch.setattr(providers.codex, "complete", lambda prompt, *_args, **_kwargs: (sent.append(prompt) or "Java.", None))
    conversation.Conversation().ask(f"Confira o método `Header.answer` em {path}.",
                                    conversation.ChatSettings(budget=128000),
                                    conversation.GitScope(repo, "src", profile),
                                    confirm=lambda context: previews.append(context) or True)
    # Skip repeated unused imports.
    assert previews[0].lines == (count + 2, count + 3, count + 4)
    assert sent[0].count("import a.B;") == 0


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
    monkeypatch.setattr(providers.codex, "complete", lambda prompt, *_args, **_kwargs: (sent.append(prompt) or "Java.", None))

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
