"""A Python file that exhausts the parser is one unreadable file. It never stops the work on the others."""
import pytest

from anaconda_harness import project_graph, question_focus, repository_actions
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.patching import _ast_reasons
from anaconda_harness.python_bindings import parse_source

HOSTILE = {"minus": "x = " + "-" * 6_000 + "1\n", "calls": "x = " + "f(" * 90 + ")" * 90 + "\n" + "y = " + "not " * 6_000 + "1\n"}


@pytest.mark.parametrize("source", HOSTILE.values(), ids=HOSTILE)
def test_an_exhausted_parser_is_a_syntax_error(source):
    with pytest.raises((SyntaxError, RecursionError)):
        parse_source(source)
    with pytest.raises((SyntaxError, RecursionError)):
        parse_source("-" * 6_000 + "1", mode="eval")


@pytest.mark.parametrize("source", HOSTILE.values(), ids=HOSTILE)
def test_the_other_files_are_still_read(tmp_path, source):
    root = tmp_path / "repo"
    fixture_repository(root, {"a/mau.py": source, "a/b.py": "import a.c\n", "a/c.py": "def soma(a, b):\n    return a + b\n",
                              "a/d.py": "try:\n    x()\nexcept:\n    pass\n"}, "Limites")
    graph = project_graph.module_graph(root, ".", tmp_path / "p")
    assert graph["coverage"]["syntax_errors"] == 1 and graph["coverage"]["analyzed_python"] == 3 and graph["edges"]

    def run(action, **values):
        return repository_actions.run(repository_actions.RepositoryRequest(
            action=action, repo=root, profile=tmp_path / "p", scope=".", authorized=True, **values))

    report = run("analyze")
    assert report["coverage"]["skipped"]["syntax_error"] == 1 and [item["path"] for item in report["findings"]] == ["a/d.py"]
    assert run("rules")["total"] == 1 and run("lenses")["completo"] and run("plan")["selected"]
    for query in ("soma", "defs:soma", "callers:soma", "calls:soma", "imports:a.c"):
        assert run("search", query=query)["coverage"]
    for question in ("o que faz soma()?", "explique a/mau.py", "a/mau.py:1", "quem chama soma()?"):
        assert Conversation()._prepare(question, ChatSettings(), GitScope(root, ".", tmp_path / "p"))[2].sources.paths
    assert not question_focus.definitions("a/mau.py", source)


def test_a_patch_with_such_a_file_is_refused():
    assert _ast_reasons("a.py", HOSTILE["minus"], None, True) == ["arquivo .py não parseia: a.py"]
