"""`+page.svelte`, `$user.tsx` and `[id].tsx` can be cited without a folder, as `web/$user.tsx` already could."""
from __future__ import annotations

import pytest

from anaconda_harness.chat_context import ChatSettings, GitScope
from anaconda_harness.conversation import Conversation
from anaconda_harness.experiment_data import fixture_repository

NAMES = ["Package@swift-6.2.swift", "+page.svelte", "$user.tsx", "[id].tsx", "a=b.py", "b.py", "web/+server.ts", "web/$lang.tsx", "web/[slug]/layout.tsx"]


@pytest.fixture(scope="module")
def scope(tmp_path_factory):
    folder = tmp_path_factory.mktemp("signs")
    fixture_repository(folder / "repo", {name: f"value{number} = {number}\n" for number, name in enumerate(NAMES)}, "app")
    return GitScope(folder / "repo", ".", folder / "profile")


@pytest.mark.parametrize("question", ["explique {}", "o que faz {}?", "{} está certo?", "explique ./{}", "por que `{}` falha?", "explain ({})"])
@pytest.mark.parametrize("name", NAMES)
def test_the_file_is_the_first_source(scope, question, name):
    assert next(iter(Conversation().preview(question.format(name), ChatSettings(), scope).lines_by_path))[0] == name


@pytest.mark.parametrize("name, path", [("+server.ts", "web/+server.ts"), ("$lang.tsx", "web/$lang.tsx"), ("layout.tsx", "web/[slug]/layout.tsx")])
def test_the_only_file_with_that_name_is_found(scope, name, path):
    assert next(iter(Conversation().preview(f"explique {name}", ChatSettings(), scope).lines_by_path))[0] == path


def test_code_next_to_a_name_is_not_a_part_of_it(scope):
    prompt = Conversation().preview("x=b.py está certo?", ChatSettings(), scope)
    assert next(iter(prompt.lines_by_path))[0] == "b.py"
