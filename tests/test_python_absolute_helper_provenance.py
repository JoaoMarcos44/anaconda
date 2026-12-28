"""A root import must not claim an overridden default helper."""
import pytest

from anaconda_harness import conversation, cross_file
from anaconda_harness.chat_prompt import _within_confirmed
from anaconda_harness.conversation import GitScope
from anaconda_harness.experiment_data import fixture_repository


PADDING = "# unrelated padding\n" * 80


def project(tmp_path, *, relative, asynchronous, overridden):
    root = "shop/" if relative else ""
    prefix, wait = ("async def", "await ") if asynchronous else ("def", "")
    target, dependency, leaf = f"{root}order.py", f"{root}fees.py", f"{root}tax.py"
    caller_import = "from .fees import score" if relative else "from fees import score"
    dependency_import = "from .tax import resolve" if relative else "from tax import resolve"
    argument = "override" if overridden else ""
    call = "resolve=override" if overridden else ""
    caller = f"{caller_import}\n{prefix} report({argument}):\n    return {wait}score({call})\n"
    middle = (f"{dependency_import}\n{prefix} offline():\n    return 71\n"
              f"{prefix} score(resolve=offline):\n    return {wait}resolve()\n")
    files = {target: caller + PADDING, dependency: middle + PADDING,
             leaf: f"{prefix} resolve():\n    return 97\n" + PADDING}
    repo = tmp_path / "repo"
    fixture_repository(repo, files, "Default helper provenance")
    return GitScope(repo, ".", tmp_path / "profile"), target, dependency, leaf, caller_import


def context(scope, target, budget):
    question = f"Explique report() em `{target}`."
    return conversation._build_context(scope.revision(), budget, conversation._question_target(question),
                                       question=question)


@pytest.mark.parametrize("relative", [False, True], ids=["absolute", "relative"])
@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("budget", [5400, 32000], ids=["bounded", "larger"])
def test_overridden_default_keeps_compact_selection_and_never_reads_the_homonym(
        tmp_path, monkeypatch, relative, asynchronous, budget):
    scope, target, dependency, leaf, caller_import = project(
        tmp_path, relative=relative, asynchronous=asynchronous, overridden=True)
    read, visited = cross_file.read_inventory, []

    def track(index, paths, **options):
        visited.extend(paths)
        assert leaf not in paths
        return read(index, paths, **options)

    monkeypatch.setattr(cross_file, "read_inventory", track)
    result = context(scope, target, budget)

    assert result.lines_by_path == ((target, (2, 3)), (dependency, (2, 3, 4, 5)))
    assert result.restorable == ((target, (1,)),)
    assert caller_import not in result.text
    assert "score(resolve=override)" in result.text and "score(resolve=offline)" in result.text
    assert "return 71" in result.text and "return 97" not in result.text
    assert dependency in visited and leaf not in visited and result.size_bytes <= budget


@pytest.mark.parametrize("relative", [False, True], ids=["absolute", "relative"])
@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("budget", [5400, 32000], ids=["bounded", "larger"])
def test_unmodified_default_keeps_the_proven_origin_and_helper(
        tmp_path, monkeypatch, relative, asynchronous, budget):
    scope, target, dependency, leaf, caller_import = project(
        tmp_path, relative=relative, asynchronous=asynchronous, overridden=False)
    read, visited = cross_file.read_inventory, []

    def track(index, paths, **options):
        visited.extend(paths)
        assert leaf not in paths
        return read(index, paths, **options)

    monkeypatch.setattr(cross_file, "read_inventory", track)
    result = context(scope, target, budget)

    assert result.lines_by_path == ((target, (1, 2, 3)), (dependency, (2, 3, 4, 5)))
    assert caller_import in result.text and "score(resolve=offline)" in result.text
    assert "return 71" in result.text and "return 97" not in result.text
    assert dependency in visited and leaf not in visited and result.size_bytes <= budget


@pytest.mark.parametrize("relative", [False, True], ids=["absolute", "relative"])
def test_default_origin_fallback_respects_the_exact_byte_budget(tmp_path, relative):
    scope, target, dependency, _, _ = project(tmp_path, relative=relative, asynchronous=False, overridden=False)
    full = context(scope, target, 5400)
    assert full.lines_by_path == ((target, (1, 2, 3)), (dependency, (2, 3, 4, 5)))
    assert context(scope, target, full.size_bytes).text == full.text

    compact = full.fallback_context
    assert compact and compact.lines_by_path == ((target, (2, 3)), (dependency, (2, 3, 4, 5)))
    assert compact.restorable == ((target, (1,)),)
    assert _within_confirmed(compact, full)
    smaller = context(scope, target, full.size_bytes - 1)
    assert smaller.text == compact.text and smaller.size_bytes <= full.size_bytes - 1


def test_definition_words_are_not_a_second_helper(tmp_path):
    repo = tmp_path / "repo"
    fixture_repository(repo, {
        "order.py": "from fees import score\ndef report(value):\n    return score(value)\n" + PADDING,
        "fees.py": "def score(value):\n    return value.get('default', 'def')\n",
    }, "Direct dependency without helper")
    result = context(GitScope(repo, ".", tmp_path / "profile"), "order.py", 5400)
    assert result.lines_by_path == (("order.py", (1, 2, 3)), ("fees.py", (1, 2)))
    assert "from fees import score" in result.text
