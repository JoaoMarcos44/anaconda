"""R7 context rules: dependency blocks without imports, `nomes externos` without names sent, partially covered
imports and a plain whole-file JSON header. Synthetic fixtures."""
import json

import pytest

from anaconda_harness import conversation, cross_file, envelope
from anaconda_harness.conversation import Revision
from anaconda_harness.cross_file import Dependency, Unresolved
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.policy import ScopePolicy

FILLER = "".join(f"# linha alheia {i} FORA_DO_RECORTE\n" for i in range(40))


def _revision(tmp_path, files):
    repo = tmp_path / "repo"
    commit = fixture_repository(repo, files, "R7")
    return Revision(repo, repo, commit, ".", tmp_path / "profile", ScopePolicy())


def _context(revision, question, budget=16_000):
    return conversation._build_context(revision, budget, conversation._question_target(question), question=question)


def _chain(context):
    while context is not None:
        yield context
        context = context.base_context


def _consistent(context):
    for link in _chain(context):
        parsed = envelope.blocks(link.text, link.paths)
        for path, lines in link.lines_by_path:
            if lines is not None:
                assert tuple(parsed[path].rows) == lines


def _rows(source):
    return dict(enumerate(source.splitlines(), 1))


# R2 -------------------------------------------------------------------------------------------------------------

RETRY = ("import time\nfrom .errors import Transient\ndef retry_with(fn, tries=3):\n    for n in range(tries):\n"
         "        try: return fn()\n        except Transient: time.sleep(n)\n")


def test_dependency_block_drops_its_imports():
    assert list(cross_file.dependency_rows("pkg/retry.py", RETRY, _rows(RETRY), {"retry_with"})) == [3, 4, 5, 6]


def test_reexport_alias_future_and_import_only_blocks_stay():
    init = "from .errors import Transient\nimport numpy as np\nfrom __future__ import annotations\n"
    assert list(cross_file.dependency_rows("pkg/__init__.py", init, _rows(init), {"Transient"})) == [1, 2, 3]
    only = "import time\nfrom .errors import Transient\n"
    assert list(cross_file.dependency_rows("pkg/a.py", only, _rows(only), {"Other"})) == [1, 2]


def test_java_dependency_drops_package_and_imports():
    source = "package x.y;\nimport x.y.Z;\npublic class Crust {\n    Z z;\n}\n"
    assert list(cross_file.dependency_rows("x/y/Crust.java", source, _rows(source), {"Crust"})) == [3, 4, 5]


def test_go_dependency_drops_package_and_import_block():
    source = ('package bakery\nimport (\n    "fmt"\n    "strings"\n)\nfunc Pick(k string) string {\n'
              '    return fmt.Sprint(strings.ToUpper(k))\n}\n')
    kept = cross_file.dependency_rows("bakery/oven.go", source, _rows(source), {"Pick"})
    assert list(kept) == [6, 7, 8]
    aliased = 'package bakery\nimport f "fmt"\nfunc Pick() {\n    f.Println()\n}\n'
    assert list(cross_file.dependency_rows("bakery/a.go", aliased, _rows(aliased), {"Pick"})) == [2, 3, 4, 5]


def test_dependency_rows_reach_the_block_and_its_confirmation(tmp_path, monkeypatch):
    files = {"pkg/job.py": "from .retry import retry_with\n" + FILLER + "def run(fn):\n    return retry_with(fn)\n",
             "pkg/retry.py": RETRY + FILLER, "pkg/errors.py": "class Transient(Exception):\n    pass\n"}
    monkeypatch.setattr(cross_file, "unresolved_names", lambda *_: (Unresolved("retry_with", "chamada", ".retry"),))
    monkeypatch.setattr(cross_file, "dependency_batch", lambda items, root, *, deadline=None: [
        {n: t for n, t in _rows(source).items() if n <= 6} for _, source, _ in items])
    context = _context(_revision(tmp_path, files), "Explique run() em `pkg/job.py`.")
    assert dict(context.lines_by_path)["pkg/retry.py"] == (3, 4, 5, 6)
    _consistent(context)


@pytest.mark.parametrize("line, kept", [
    ('import "os"', False), ('import f "fmt"', True), ('import _ "pkg"', True), ('import . "pkg"', True)])
def test_go_single_line_import_is_dropped_unless_renamed(line, kept):
    source = f"package bakery\n{line}\nfunc Pick() {{\n    run()\n}}\n"
    assert (2 in cross_file.dependency_rows("bakery/a.go", source, _rows(source), {"Pick"})) is kept


def test_go_renamed_entry_in_a_block_keeps_its_frame():
    source = 'package bakery\nimport (\n    f "fmt"\n    "os"\n)\nfunc Pick() {\n    f.Println(os.Args)\n}\n'
    assert list(cross_file.dependency_rows("bakery/a.go", source, _rows(source), {"Pick"})) == [2, 3, 5, 6, 7, 8]


# R3 -------------------------------------------------------------------------------------------------------------

OVEN = ("from .crust import Crust\nfrom .limits import FLOUR_LIMIT\n" + FILLER
        + "def _heat(t):\n    return t * 2\n\ndef bake(t):\n    c = Crust()\n    if t > FLOUR_LIMIT:\n"
          "        return _heat(t)\n    return c\n")
CRUST = FILLER + "class Crust:\n    size = 1\n"


def _crust_rows(source):
    lines = source.splitlines()
    start = next((n for n, text in enumerate(lines, 1) if text.startswith("class Crust")), None)
    if start is None:
        return {}
    return {start: lines[start - 1], start + 1: lines[start]}


@pytest.fixture
def oven_context(tmp_path, monkeypatch):
    monkeypatch.setattr(cross_file, "unresolved_names", lambda *_: (Unresolved("Crust", "tipo", ".crust"),))
    monkeypatch.setattr(cross_file, "dependency_batch", lambda items, root, *, deadline=None: [_crust_rows(s) for _, s, _ in items])
    files = {"pkg/oven.py": OVEN, "pkg/crust.py": CRUST}
    return _context(_revision(tmp_path, files), "Explique bake() em `pkg/oven.py`.")


def _external(context):
    meta = envelope.blocks(context.text, context.paths)["pkg/oven.py"].meta
    return [line for line in meta if line.startswith(envelope.EXTERNAL)]


def test_external_names_drop_names_sent_in_the_same_context(oven_context):
    assert "pkg/crust.py" in oven_context.paths
    assert _external(oven_context) == ["nomes externos: FLOUR_LIMIT"]
    bare = list(_chain(oven_context))[-1]
    assert "pkg/crust.py" not in bare.paths and _external(bare) == ["nomes externos: Crust; FLOUR_LIMIT"]
    _consistent(oven_context)


def test_fully_covered_external_label_disappears(tmp_path, monkeypatch):
    source = "from .crust import Crust\n" + FILLER + "def bake():\n    return Crust()\n"
    monkeypatch.setattr(cross_file, "unresolved_names", lambda *_: (Unresolved("Crust", "tipo", ".crust"),))
    monkeypatch.setattr(cross_file, "dependency_batch", lambda items, root, *, deadline=None: [_crust_rows(s) for _, s, _ in items])
    context = _context(_revision(tmp_path, {"pkg/oven.py": source, "pkg/crust.py": CRUST}),
                       "Explique bake() em `pkg/oven.py`.")
    assert "pkg/crust.py" in context.paths and _external(context) == []
    assert _external(list(_chain(context))[-1]) == ["nomes externos: Crust"]


def test_external_label_keeps_escaping():
    block = conversation._numbered_source("alvo", {"path": "a.py", "lines": [(1, "x")],
                                                    "external_names": ["A;B", "Crust"]})
    item = Dependency("b.py", ((1, "class Crust: pass"),), (("Crust", "tipo"),))
    text = conversation._without_sent_names(block, "a.py", [item])
    assert envelope.blocks(text, ("a.py",))["a.py"].meta == ("nomes externos: A\\U{3B}B",)


# R4 -------------------------------------------------------------------------------------------------------------

def test_partially_covered_import_with_unused_rest_goes():
    source = ('import { Crust, Glaze } from "./crust";\nimport { Flour, Yeast } from "./flour";\n'
              'import { Oven as O } from "./oven";\n'
              "export function bake() {\n  return new Crust(Flour, Yeast, O);\n}\n")
    deps = [Dependency("src/crust.ts", ((1, "export class Crust {}"),), (("Crust", "tipo"),)),
            Dependency("src/flour.ts", ((1, "export const Flour = 1;"),), (("Flour", "constante"),)),
            Dependency("src/oven.ts", ((1, "export class Oven {}"),), (("Oven", "tipo"),))]
    assert conversation._covered_imports("src/bake.ts", source, _rows(source), deps) == {1}
    assert conversation._covered_imports("src/bake.ts", source, _rows(source), deps[1:]) == set()


SERVICE = ("from .crust import Crust, Glaze\nfrom .flour import Flour, Yeast\n" + FILLER
           + "def bake():\n    return Crust(Flour, Yeast)\n")


@pytest.fixture
def bake_context(tmp_path, monkeypatch):
    monkeypatch.setattr(cross_file, "unresolved_names", lambda *_: (
        Unresolved("Crust", "tipo", ".crust"), Unresolved("Flour", "constante", ".flour")))
    monkeypatch.setattr(cross_file, "dependency_batch", lambda items, root, *, deadline=None: [
        {n: t for n, t in _rows(s).items() if t.startswith(("class", "Flour", "    size"))} for _, s, _ in items])
    files = {"pkg/bake.py": SERVICE, "pkg/crust.py": "class Crust:\n    size = 1\nGlaze = 2\n" + FILLER,
             "pkg/flour.py": "Flour = 3\nYeast = 4\n" + FILLER}
    return _context(_revision(tmp_path, files), "Explique bake() em `pkg/bake.py`.")


def test_partially_covered_import_returns_in_the_fallback(bake_context):
    sent = envelope.blocks(bake_context.text, bake_context.paths)["pkg/bake.py"].rows
    assert 1 not in sent and 2 in sent and dict(bake_context.restorable)["pkg/bake.py"] == (1,)
    for link in _chain(bake_context):
        rows = envelope.blocks(link.text, link.paths)["pkg/bake.py"].rows
        assert (1 in rows) == ("pkg/crust.py" not in link.paths)
    _consistent(bake_context)


# R5 -------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("path", ["a/Oven.java", "a/oven.rs", "a/oven.py"])
def test_whole_file_json_header_has_no_language_sentence(path):
    text = conversation._source_json({path: "x"}, "H")
    assert text.startswith("H\n{") and json.loads(text.partition("\n")[2]) == {path: "x"}


@pytest.mark.parametrize("events", [0, 8, 96])
@pytest.mark.parametrize("target,body", [
    ("put", "    catalog[name] = price"),
    ("put", "    history.append(price)"),
    ("put", "    seen.add(name)"),
    ("record", "    catalog[name] = price"),
])
def test_simple_registration_does_not_pull_unrelated_example_calls(tmp_path, events, target, body):
    path = "catalog.py"
    lines = ["catalog = {}", "history = []", "seen = set()", "def put(name, price):", body]
    if target == "record":
        lines += ["def record(name, price):", "    put(name, price)", "    history.append(price)"]
    calls = [f"{target}('example_{n}', {2100 + n})" for n in range(events)]
    source = "\n".join(lines + calls + ["def unused(): return 234567"]) + "\n"
    ctx = _context(_revision(tmp_path, {path: source}), f"Explain {target}() in {path}", 64000)
    assert body in ctx.text and f"def {target}(" in ctx.text
    if events:
        assert "example_" not in ctx.text and "234567" not in ctx.text
    if target == "record":
        assert "def put(" in ctx.text and "history.append(price)" in ctx.text


@pytest.mark.parametrize("observe", [
    "return catalog.get(name)",
    "catalog[name] = price\n    return dict(catalog)",
    "catalog[name] = catalog.get(name, 0) + price",
    "catalog[name] += price",
    "history.append(len(history))",
    "history[0] = price",
    "history.append(price)\n    return sum(history)",
    "return len(seen)",
    "seen.add(name)\n    return name in seen",
])
def test_read_modify_and_dependent_index_keep_earlier_registrations(tmp_path, observe):
    source = ("catalog = {}\nhistory = []\nseen = set()\n"
              "def put(name, price): catalog[name] = price\n"
              "def add(price): history.append(price)\n"
              "def tag(name): seen.add(name)\n"
              "put('previous', 2100)\nadd(2100)\ntag('previous_2100')\n"
              f"def record(name, price):\n    {observe}\n"
              + "def unused(): return 234567\n" * 8)
    ctx = _context(_revision(tmp_path, {"catalog.py": source}), "Explain record() in catalog.py", 64000)
    assert "2100" in ctx.text
    if "catalog" in observe:
        assert "put('previous', 2100)" in ctx.text
    if "history" in observe:
        assert "add(2100)" in ctx.text
    if "seen" in observe:
        assert "tag('previous_2100')" in ctx.text


@pytest.mark.parametrize("signature", [
    "def record(price: len(history)):",
    "def record(price) -> len(history):",
    "def record(price=len(history)):",
    "def record(*, price=len(history)):",
    "def record(price, *, first=history.copy()):",
])
def test_signature_that_reads_a_collection_keeps_the_earlier_registration(tmp_path, signature):
    source = ("history = []\ndef store(price): history.append(price)\nstore(197)\n"
              f"{signature} history.append(price)\n" + FILLER)
    ctx = _context(_revision(tmp_path, {"catalog.py": source}), "Explain record() in catalog.py")
    assert "store(197)" in ctx.text and "history = []" in ctx.text
    assert "def store(" in ctx.text and signature in ctx.text
