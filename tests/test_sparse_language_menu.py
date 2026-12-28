"""A rare language must not force a new inventory scan or leak a narrower menu into the next query."""
from itertools import islice
import random

import pytest

from anaconda_harness import path_completion
from anaconda_harness.path_completion import PathIndex, candidates


RUST = ("Rust",)
PYTHON = ("Python",)


def page(index, prefix, labels=RUST, command="analisar"):
    return [path for path, _ in islice(candidates(index, command, prefix, languages=labels), 100)]


@pytest.mark.parametrize("prefix", ["", "s", "src", "src/", "src/module"])
@pytest.mark.parametrize("command", ["analisar", "defs", "imports"])
def test_same_language_can_reuse_a_sparse_prefix_after_an_incomplete_page(prefix, command, monkeypatch):
    early = tuple(f"src/module{n:06}.py" for n in range(6000))
    late = tuple(f"src/module{n:06}.rs" for n in range(150))
    index = PathIndex(early + late)
    classified = []
    original = path_completion.language_for

    def track(path):
        classified.append(path)
        return original(path)

    monkeypatch.setattr(path_completion, "language_for", track)
    assert page(index, prefix) == list(late[:100])
    classified.clear()
    assert page(index, prefix, command=command) == list(late[:100])
    assert page(index, "src/module0001", command=command) == list(late[100:])
    assert len(classified) <= 250
    assert page(index, "src/module", PYTHON) == list(early[:100])
    assert page(index, "src/module", ()) == list(early[:100])


@pytest.mark.parametrize("length", [1, 99, 100, 101])
def test_changing_language_or_resuming_a_generator_keeps_the_original_membership(length):
    rows = tuple(f"src/{n:04}.{ext}" for n in range(120) for ext in ("py", "rs", "js"))
    index = PathIndex(rows)
    pending = candidates(index, "defs", "src/", languages=RUST)
    result = list(islice(pending, length))
    assert page(index, "src/011", PYTHON, "defs") == [p for p in rows if p.startswith("src/011") and p.endswith(".py")]
    assert page(index, "src/000", (), "defs") == [p for p in rows if p.startswith("src/000")]
    assert result + list(pending) == [(p, "") for p in rows if p.endswith(".rs")]
    assert page(index, "src/000", ("Python", "Rust")) == [
        p for p in rows if p.startswith("src/000") and not p.endswith(".js")]


def test_empty_language_match_does_not_make_an_unfiltered_directory_look_absent():
    rows = ("mod/main.py", "lib/module.rs", "mod/extra.ts", "old/module.py")
    index = PathIndex(rows)
    assert page(index, "mo") == ["lib/module.rs"]
    assert page(index, "mod", (), "ler") == ["mod/main.py", "mod/extra.ts"]
    assert page(index, "mo", PYTHON) == ["mod/main.py"]
    assert page(index, "mo", ("JavaScript",)) == []
    assert page(index, "mo", ("Rust", "TypeScript")) == ["mod/extra.ts"]


def test_first_hit_is_before_command_and_visibility_checks(monkeypatch):
    rows = ("src/first.rs", "src/old.py", "src/last.rs", "src/later.py")
    hidden = {rows[0]}
    monkeypatch.setattr(path_completion, "_shown", lambda path: path not in hidden)
    index = PathIndex(rows)
    assert page(index, "src/") == ["src/last.rs"]
    hidden.clear()
    assert page(index, "src/", command="defs") == [rows[0], rows[2]]
    assert page(index, "src/", PYTHON, "buscar") == [rows[1], rows[3]]


def test_mixed_prefixes_and_filters_agree_with_a_new_iterator():
    rng = random.Random(510)
    rows = [f"{name}/{n:03}/" + rng.choice(["mod.py", "module.rs", "MODULE.ts", "a.py", "part.js"])
            for n in range(125) for name in ("src", "Module", "mód", "MOD", "ß")]
    rng.shuffle(rows)
    index = PathIndex(rows)
    for _ in range(80):
        prefix = rng.choice(["s", "sr", "src", "src/", "ss/", "ss", "mo", "mod", "mó", "missing", "", "part"])
        labels = rng.choice([RUST, PYTHON, (), ("Rust", "Python"), ("Go",), ("TypeScript",)])
        command = rng.choice(["analisar", "imports", "defs"])
        assert page(index, prefix, labels, command) == page(iter(rows), prefix, labels, command)
