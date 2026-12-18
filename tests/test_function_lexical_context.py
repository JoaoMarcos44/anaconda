"""Exercise lexical dependencies in bounded Git function previews."""

import hashlib
import subprocess

import pytest

from anaconda_harness import conversation, envelope, python_bindings, python_closure, slicing
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope, Prompt
from anaconda_harness.experiment_context import context, prepare
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.ledger import recent_attempts
from anaconda_harness.slicing import contract_source


@pytest.mark.parametrize("size, question, scoped, accepted", [
    (48 * 1024 + 1, "Confira calcular().", "src/grande.py", True),
    (64 * 1024, "Confira calcular() em src/grande.py.", "src/grande.py", True),
    (64 * 1024 + 1, "Confira calcular() em src/grande.py.", "src/grande.py", False),
    (48 * 1024 + 1, "Confira src/grande.py.", "src/grande.py", False),
    (48 * 1024 + 1, "Confira calcular() em src/grande.py.", "src", False),
    (48 * 1024 + 1, "Confira calcular() em src/outro.py.", "src/grande.py", False),
    (48 * 1024 + 1, "Confira calcular() e outro().", "src/grande.py", False),
])
def test_large_python_blob_is_previewed_only_for_one_named_function(tmp_path, monkeypatch, size, question, scoped, accepted):
    path = "src/grande.py"
    dependency = "from decimal import Decimal\n"
    body = "def calcular():\n    return Decimal(1)\n"
    unrelated = "# FORA_DO_RECORTE "
    padding = size - len((dependency + unrelated + "\n" + body).encode("utf-8"))
    source = dependency + unrelated + "x" * padding + "\n" + body
    repo = tmp_path / "repo"
    commit = fixture_repository(repo, {path: source, "src/outro.py": "def outro(): return 1\n"}, "Arquivo grande")
    scope = GitScope(repo, scoped, tmp_path / "profile")
    settings = ChatSettings(budget=160 * 1024)
    previewed = []
    monkeypatch.setattr(Prompt, "submit", lambda *_args, **_kwargs: pytest.fail("unexpected transport"))

    def refuse(preview):
        previewed.append(preview)
        return False

    with pytest.raises(ValueError) as failure:
        Conversation().ask(question, settings, scope, confirm=refuse)
    if accepted:
        context, = previewed
        assert "cancelado" in str(failure.value).casefold()
        assert context.paths == (path,) and context.revision.commit == commit
        assert context.lines == (1, 3, 4)
        rows = envelope.blocks(context.text, context.paths)[path].rows
        assert rows == {1: dependency.rstrip(), 3: "def calcular():", 4: "    return Decimal(1)"}
        assert "FORA_DO_RECORTE" not in context.text
    else:
        assert not previewed


def test_large_python_blob_rejects_numbered_context_over_48k(tmp_path, monkeypatch):
    path = "src/grande.py"
    source = "def calcular():\n    # " + "x" * (48 * 1024) + "\n    return 1\n"
    fixture_repository(tmp_path / "repo", {path: source}, "Recorte grande")
    scope = GitScope(tmp_path / "repo", path, tmp_path / "profile")
    monkeypatch.setattr(Prompt, "submit", lambda *_args, **_kwargs: pytest.fail("unexpected transport"))
    with pytest.raises(ValueError):
        Conversation().ask("Confira calcular().", ChatSettings(budget=160 * 1024), scope,
                           confirm=lambda _: pytest.fail("unexpected preview"))


def test_python_blob_at_the_ordinary_limit_sends_the_proven_excerpt(tmp_path, monkeypatch):
    path = "src/grande.py"
    body = "def calcular():\n    return 1\n"
    source = "# " + "x" * (48 * 1024 - len(body) - 3) + "\n" + body
    fixture_repository(tmp_path / "repo", {path: source}, "Arquivo Python no limite ordinário")
    scope = GitScope(tmp_path / "repo", path, tmp_path / "profile")
    previewed = []
    monkeypatch.setattr(Prompt, "submit", lambda *_args, **_kwargs: pytest.fail("unexpected transport"))
    with pytest.raises(ValueError, match="(?i)cancelado"):
        Conversation().ask("Confira calcular().", ChatSettings(budget=160 * 1024), scope,
                           confirm=lambda preview: previewed.append(preview) or False)
    context, = previewed
    assert context.lines == (2, 3)
    assert envelope.blocks(context.text, context.paths)[path].rows == {2: "def calcular():", 3: "    return 1"}
    assert "x" * 64 not in context.text


def test_function_preview_includes_relevant_module_import_when_it_fits():
    dependency = "from importlib.resources import (\n    files as recursos,\n)\n"
    padding = "from math import sqrt\n" + "# contexto pouco relevante\n" * 140
    body = "def calcular():\n    return recursos(__package__).joinpath('ação.txt')\n"
    source = (dependency + padding + body).replace("\n", "\r\n")
    budget = len((dependency + body).replace("\n", "\r\n").encode("utf-8"))
    lines, size, names = contract_source(source, "calcular", budget)
    final = len(source.splitlines())
    assert names == ["recursos"]
    assert size == budget
    assert list(lines) == [1, 2, 3, final - 1, final]
    assert list(lines.values()) == dependency.splitlines() + body.splitlines()

    for limit, options in [(budget - 1, {}), (budget, {"include_module": False})]:
        rows, _, external = contract_source(source, "calcular", limit, **options)
        assert external == names
        assert list(rows.values()) == body.splitlines()


def test_function_preview_charges_module_imports_on_the_same_line_once():
    imports = "import os; import sys\n"
    body = "def calcular():\n    return os.name, sys.version\n"
    source = imports + "# detalhe\n" * 140 + body
    budget = len((imports + body).encode("utf-8")) + 5
    lines, size, names = contract_source(source, "calcular", budget)
    assert list(lines.values()) == (imports + body).splitlines()
    assert size == budget - 5
    assert names == ["os", "sys"]


@pytest.mark.parametrize(("typing_import", "assignment", "body", "independent"), [
    ("from typing import TypeVar as TV\n", 'V = TV("V")\n',
     "def calcular(valor: V) -> V:\n    return valor\n", []),
    ("import typing as t\n", 'V = t.TypeVar("V")\n',
     "def calcular(valor: V) -> V:\n    return valor\n", []),
    ("import typing as t\n", 'V = t.TypeVar("V")\n',
     "def calcular(valor: V) -> V:\n    return t.cast(V, valor)\n", ["t"]),
], ids=["direct-alias", "qualified-alias", "independent-import"])
def test_function_preview_keeps_the_typevar_and_its_import_as_a_group(typing_import, assignment, body, independent):
    source = typing_import + assignment + "# " + "z" * 1500 + "\n" + body
    body_rows = dict(enumerate(body.splitlines(), 4))
    full_rows = {1: typing_import.rstrip("\n"), 2: assignment.rstrip("\n"), **body_rows}
    names = ["V", *independent]
    body_size = len(body.encode("utf-8"))
    budget = len((typing_import + assignment + body).encode("utf-8"))

    assert contract_source(source, "calcular", budget, include_module=False) == (body_rows, body_size, names)
    assert contract_source(source, "calcular", budget) == (full_rows, budget, names)
    remaining_rows = {1: typing_import.rstrip("\n"), **body_rows} if independent else body_rows
    remaining_size = body_size + (len(typing_import.encode("utf-8")) if independent else 0)
    assert contract_source(source, "calcular", budget - 1) == (remaining_rows, remaining_size, names)
    assert slicing.contract_source_variants(source, "calcular", budget) == (body_rows, full_rows, names)


@pytest.mark.parametrize("module", [
    'import typing as t\nV = t.TypeVar("V", int)\n',
    'import typing as t\nV = t.TypeVar("V", bound=int)\n',
    'import typing as t\nV = OUTRO = t.TypeVar("V")\n',
    'import typing as t\nif ativo:\n    V = t.TypeVar("V")\n',
    'import typing as t\nV = t.TypeVar("V")\nV = outro\n',
    'import typing as t\nV = t.TypeVar("V"); OUTRO = 3\n',
    'import typing as t; OUTRO = 3\nV = t.TypeVar("V")\n',
    'from typing import TypeVar\nfrom pacote import *\nV = TypeVar("V")\n',
], ids=["constraint", "keyword", "multiple-targets", "conditional", "rebound-target", "shared-assignment",
        "shared-import", "wildcard"])
def test_function_preview_omits_unproven_or_non_simple_typevars(module):
    body = "def calcular(valor: V) -> V:\n    return valor\n"
    source = module + "# " + "z" * 1500 + "\n" + body
    body_rows = dict(enumerate(body.splitlines(), len(module.splitlines()) + 2))

    assert contract_source(source, "calcular", 1000) == (body_rows, len(body.encode("utf-8")), ["V"])


@pytest.mark.parametrize("binding", [
    "LIMITE = 3\n",
    'LIMITE = (\n    "valor", b"unidade", None,\n)\n',
    "LIMITE = object()\n",
], ids=["scalar", "tuple", "sentinel"])
def test_function_preview_includes_simple_module_binding_when_it_fits(binding):
    body = "def calcular(valor=LIMITE):\n    return valor is LIMITE\n"
    source = binding + "# " + "z" * 1500 + "\n" + body
    module_rows = dict(enumerate(binding.splitlines(), 1))
    body_rows = dict(enumerate(body.splitlines(), len(module_rows) + 2))
    budget = len((binding + body).encode("utf-8"))

    assert contract_source(source, "calcular", budget, include_module=False) == (
        body_rows, len(body.encode("utf-8")), ["LIMITE"],
    )
    assert contract_source(source, "calcular", budget) == (
        {**module_rows, **body_rows}, budget, ["LIMITE"],
    )
    assert slicing.contract_source_variants(source, "calcular", budget - 1) == (
        body_rows, body_rows, ["LIMITE"],
    )


@pytest.mark.parametrize("module", [
    "LIMITE = 1\nLIMITE = 2\n",
    "if ativo:\n    LIMITE = 1\n",
    "LIMITE = OUTRO = 1\n",
    "LIMITE, OUTRO = (1, 2)\n",
    "LIMITE = 1; OUTRO = 2\n",
    "OUTRO = 2; LIMITE = 1\n",
    "LIMITE = (\n    1,\n); OUTRO = 2\n",
    "LIMITE = (1, outro)\n",
    "LIMITE = [1, 2]\n",
    "LIMITE = object(1)\n",
    "LIMITE = object(valor=1)\n",
    "LIMITE = object()\nobject = outra_coisa\n",
    "from pacote import *\nLIMITE = object()\n",
], ids=["rebound", "conditional", "multiple-targets", "unpacked-target", "shared-start", "shared-end",
        "shared-multiline-end", "dynamic-tuple", "mutable-list", "positional-argument", "keyword-argument",
        "shadowed-object", "unknown-object"])
def test_function_preview_omits_other_module_assignments(module):
    body = "def calcular(valor=LIMITE):\n    return valor is LIMITE\n"
    source = module + "# " + "z" * 1500 + "\n" + body
    body_rows = dict(enumerate(body.splitlines(), len(module.splitlines()) + 2))

    assert contract_source(source, "calcular", 1000) == (body_rows, len(body.encode("utf-8")), ["LIMITE"])


@pytest.mark.parametrize(("factory_import", "factory", "annotation"), [
    ("from types import MappingProxyType\n", "MappingProxyType", ""),
    ("from types import MappingProxyType as frozen\n", "frozen", ": Final"),
    ("from types import ＭappingProxyType as frozen\n", "frozen", ""),
    ("import types\n", "types.MappingProxyType", ""),
    ("import types as t\n", "t.MappingProxyType", ": Final"),
], ids=["direct", "direct-alias-annotated", "unicode-normalized-import", "qualified", "qualified-alias-annotated"])
def test_function_preview_keeps_literal_mapping_and_factory_as_one_group(factory_import, factory, annotation):
    assignment = f'ESCAPES{annotation} = {factory}(\n    {{"é": "E", "x": "X"}},\n)\n'
    body = "def calcular(key):\n    return ESCAPES[key]\n"
    source = (factory_import + assignment + "# " + "z" * 1500 + "\n" + body).replace("\n", "\r\n")
    prefix = (factory_import + assignment).replace("\n", "\r\n")
    body = body.replace("\n", "\r\n")
    body_start = len(prefix.splitlines()) + 2
    body_rows = dict(enumerate(body.splitlines(), body_start))
    full_rows = {**dict(enumerate(prefix.splitlines(), 1)), **body_rows}
    size = len((prefix + body).encode("utf-8"))

    assert contract_source(source, "calcular", size, include_module=False) == (
        body_rows, len(body.encode("utf-8")), ["ESCAPES"],
    )
    assert contract_source(source, "calcular", size) == (full_rows, size, ["ESCAPES"])
    assert contract_source(source, "calcular", size - 1) == (body_rows, len(body.encode("utf-8")), ["ESCAPES"])


@pytest.mark.parametrize("module", [
    'from types import MappingProxyType\nESCAPES = MappingProxyType({"x": "X"})\nMappingProxyType = other\n',
    'from other import MappingProxyType\nESCAPES = MappingProxyType({"x": "X"})\n',
    'from types import MappingProxyType\nfrom other import *\nESCAPES = MappingProxyType({"x": "X"})\n',
    'from types import MappingProxyType\nESCAPES = MappingProxyType({"x": "X"})\nESCAPES = other\n',
    'from types import MappingProxyType\nif condition:\n    ESCAPES = MappingProxyType({"x": "X"})\n',
    'from types import MappingProxyType\nESCAPES = OTHER = MappingProxyType({"x": "X"})\n',
    'from types import MappingProxyType; other = 1\nESCAPES = MappingProxyType({"x": "X"})\n',
    'from types import MappingProxyType\nESCAPES = MappingProxyType({"x": "X"}); other = 1\n',
    'from types import MappingProxyType\nESCAPES = MappingProxyType({key: "X"})\n',
    'from types import MappingProxyType\nESCAPES = MappingProxyType({"x": value})\n',
    'from types import MappingProxyType\nESCAPES = MappingProxyType({**other})\n',
    'from types import MappingProxyType\nESCAPES = MappingProxyType({"x": "X"}, other)\n',
    'from types import MappingProxyType\nESCAPES = MappingProxyType(mapping={"x": "X"})\n',
    'from types import MappingProxyType\nalias = MappingProxyType\nESCAPES = alias({"x": "X"})\n',
    'import types as t\nt.MappingProxyType = other\nESCAPES = t.MappingProxyType({"x": "X"})\n',
    'import types as t\nclass Patch:\n    t.MappingProxyType = other\nESCAPES = t.MappingProxyType({"x": "X"})\n',
    'import types as t\nalias = t\nalias.MappingProxyType = other\nESCAPES = t.MappingProxyType({"x": "X"})\n',
    'import types as t\nt.__dict__["MappingProxyType"] = other\nESCAPES = t.MappingProxyType({"x": "X"})\n',
    'import types as t\nt.MappingProxyType = other\nfrom types import MappingProxyType\nESCAPES = MappingProxyType({"x": "X"})\n',
    'import types as t\nalias = t\nalias.MappingProxyType = other\nfrom types import MappingProxyType\nESCAPES = MappingProxyType({"x": "X"})\n',
    'ESCAPES = MappingProxyType({"x": "X"})\nfrom types import MappingProxyType\n',
], ids=["factory-rebound", "wrong-module", "wildcard", "target-rebound", "conditional", "multiple-targets",
        "shared-import", "shared-assignment", "dynamic-key", "dynamic-value", "unpacked-mapping", "extra-arg",
        "keyword-arg", "factory-alias", "attribute-rebound", "class-attribute-rebound", "module-alias-rebound",
        "module-dict-rebound", "direct-import-after-attribute-rebound", "direct-import-after-alias-rebound",
        "import-after-use"])
def test_function_preview_omits_unproven_literal_mapping(module):
    body = "def calcular(key):\n    return ESCAPES[key]\n"
    source = module + "# " + "z" * 1500 + "\n" + body
    body_rows = dict(enumerate(body.splitlines(), len(module.splitlines()) + 2))

    assert contract_source(source, "calcular", 1000) == (body_rows, len(body.encode("utf-8")), ["ESCAPES"])


def test_function_preview_ignores_mapping_shadowed_by_function_parameter():
    module = 'from types import MappingProxyType\nESCAPES = MappingProxyType({"x": "X"})\n'
    body = "def calcular(ESCAPES, key):\n    return ESCAPES[key]\n"
    source = module + "# " + "z" * 1500 + "\n" + body
    body_rows = dict(enumerate(body.splitlines(), 4))

    assert contract_source(source, "calcular", 1000) == (body_rows, len(body.encode("utf-8")), [])


def test_literal_mapping_does_not_displace_existing_module_evidence():
    factory_import = "from types import MappingProxyType\n"
    mapping = 'ESCAPES = MappingProxyType({"x": "X"})\n'
    constant = "LIMITE = 3\n"
    body = "def calcular(key):\n    return ESCAPES[key], LIMITE\n"
    source = factory_import + mapping + constant + "# " + "z" * 1500 + "\n" + body
    budget = len((factory_import + mapping + body).encode("utf-8"))
    rows = {3: constant.rstrip(), 5: body.splitlines()[0], 6: body.splitlines()[1]}

    assert contract_source(source, "calcular", budget) == (
        rows, len((constant + body).encode("utf-8")), ["ESCAPES", "LIMITE"],
    )


def test_mapping_factory_used_by_function_remains_when_group_does_not_fit():
    factory_import = "import types as t\n"
    mapping = 'ESCAPES = t.MappingProxyType({"x": "X"})\n'
    body = "def calcular(key):\n    return ESCAPES[key], t.MappingProxyType\n"
    source = factory_import + mapping + "# " + "z" * 1500 + "\n" + body
    budget = len((factory_import + mapping + body).encode("utf-8")) - 1
    rows = {1: factory_import.rstrip(), 4: body.splitlines()[0], 5: body.splitlines()[1]}

    assert contract_source(source, "calcular", budget) == (
        rows, len((factory_import + body).encode("utf-8")), ["ESCAPES", "t"],
    )


@pytest.mark.parametrize(("overload_import", "decorator"), [
    ("import typing", "typing.overload"),
    ("import typing as t", "t.overload"),
    ("from typing import overload", "overload"),
    ("from typing import overload as signature", "signature"),
])
def test_function_preview_selects_the_overload_implementation(overload_import, decorator):
    module = f"{overload_import}\nfrom decimal import Decimal\n# " + "z" * 1500 + "\n"
    signatures = (f"@{decorator}\ndef calcular(x: int) -> int: ...\n\n"
                  f"@{decorator}\ndef calcular(x: str) -> str: ...\n\n")
    body = "def calcular(x):\n    return Decimal(x)\n"
    source = module + signatures + body
    budget = len(body.encode("utf-8"))
    expected_body = {10: "def calcular(x):", 11: "    return Decimal(x)"}
    assert contract_source(source, "calcular", budget, include_module=False) == (
        expected_body, budget, ["Decimal"],
    )
    assert contract_source(source, "calcular", budget - 1) == ({}, 0, ["Decimal"])
    base, expanded, names = slicing.contract_source_variants(source, "calcular", 1000)
    assert (base, expanded, names) == (
        expected_body, {2: "from decimal import Decimal", **expected_body}, ["Decimal"],
    )


@pytest.mark.parametrize(("prefix", "signatures", "implementation", "suffix"), [
    ("", "def calcular(x): return x\n", "def calcular(x): return x\n", ""),
    ("", "@decorate\ndef calcular(x): ...\n", "def calcular(x): return x\n", ""),
    ("from typing import overload\n", "@overload\n@decorate\ndef calcular(x): ...\n",
     "def calcular(x): return x\n", ""),
    ("from typing import overload\n", "@overload\ndef calcular(x): ...\nflag = True\n",
     "def calcular(x): return x\n", ""),
    ("from typing import overload\n", "@overload\ndef calcular(x: int): ...\n",
     "@overload\ndef calcular(x: str): ...\n", ""),
    ("from typing import overload\n", "@overload\ndef calcular(x: int): ...\n", "", ""),
    ("from typing import overload\n", "@overload\ndef calcular(x): ...\n", "def calcular(x): ...\n", ""),
    ("from typing import overload\n", "@overload\ndef calcular(x): ...\n",
     "@decorate\ndef calcular(x): return x\n", ""),
    ("from typing import overload\noverload = decorate\n", "@overload\ndef calcular(x): ...\n",
     "def calcular(x): return x\n", ""),
    ("", "@overload\ndef calcular(x): ...\n", "def calcular(x): return x\n", "from typing import overload\n"),
    ("from typing import overload\n", "@overload\ndef calcular(x): ...\n", "def calcular(x): return x\n",
     "calcular = substitute\n"),
    ("from .typing import overload\n", "@overload\ndef calcular(x): ...\n", "def calcular(x): return x\n", ""),
    ("import typing as t\nt.overload = decorate\n", "@t.overload\ndef calcular(x): ...\n",
     "def calcular(x): return x\n", ""),
], ids=["redefinition", "unproven-decorator", "stacked-decorators", "noncontiguous", "only-overloads",
        "single-overload", "empty-implementation", "decorated-implementation", "rebound-decorator", "late-import",
        "rebound-target", "relative-import", "rebound-attribute"])
def test_function_preview_rejects_ambiguous_overload_implementation(prefix, signatures, implementation, suffix):
    with pytest.raises(ValueError, match="definição única"):
        contract_source(prefix + signatures + implementation + suffix, "calcular", 1000)


@pytest.mark.parametrize(("annotation", "names"), [
    ('"Model"', ["Model"]),
    ('"t.Optional[Model]"', ["Model", "t"]),
    ('"Literal[\'Model\']"', ["Literal"]),
    ('Literal["Model"]', ["Literal"]),
    ('"t.Optional[Model"', []),
    (repr("\ufeffModel"), []),
    (repr("Model" + " " * 8192), []),
    (repr("tuple[" + ",".join(["Model"] * 256) + "]"), []),
], ids=["name", "qualified-expression", "quoted-literal", "literal", "syntax-error", "invalid-bom", "text-limit",
        "node-limit"])
def test_function_preview_reads_only_bounded_quoted_annotations(annotation, names):
    source = (f'def calcular(valor: {annotation} = "Default") -> {annotation}:\n'
              '    return "Body"\n')
    rows, size, external = contract_source(source, "calcular", len(source.encode("utf-8")), include_module=False)

    assert external == names
    assert rows == dict(enumerate(source.splitlines(), 1))
    assert size == len(source.encode("utf-8"))


@pytest.mark.parametrize(("prefix", "guard", "suffix", "keep"), [
    ("import typing as t\n", "if t.TYPE_CHECKING:\n    from .tipos import Model\n", "", True),
    ("import typing\n", "if typing.TYPE_CHECKING:\n    from .tipos import Model\n", "", True),
    ("", "if t.TYPE_CHECKING:\n    from .tipos import Model\n", "import typing as t\n", False),
    ("import typing as t\n", "if t.TYPE_CHECKING:\n    from .tipos import Model\n", "t = other\n", False),
    ("import typing as t\nt.TYPE_CHECKING = True\n", "if t.TYPE_CHECKING:\n    from .tipos import Model\n", "", False),
    ("import typing as t\n", "if t.TYPE_CHECKING:\n    from .tipos import Model\n    flag = 1\n", "", False),
    ("import typing as t\n", "if t.TYPE_CHECKING:\n    from .tipos import Model\nelse:\n    pass\n", "", False),
    ("import typing as t; flag = 1\n", "if t.TYPE_CHECKING:\n    from .tipos import Model\n", "", False),
    ("import typing as t\n", "if t.TYPE_CHECKING:\n    from .tipos import Model\n", "Model = other\n", False),
    ("from . import typing as t\n", "if t.TYPE_CHECKING:\n    from .tipos import Model\n", "", False),
], ids=["alias", "module", "late-import", "rebound-alias", "rebound-attribute", "not-imports-only", "else",
        "shared-import", "rebound-target", "relative-import"])
def test_function_preview_keeps_only_proven_qualified_type_checking_groups(prefix, guard, suffix, keep):
    module = prefix + guard + suffix
    body = "def calcular(valor: Model):\n    return valor\n"
    source = module + "# " + "z" * 1500 + "\n" + body
    body_rows = dict(enumerate(body.splitlines(), len(module.splitlines()) + 2))
    wanted = dict(enumerate((prefix + guard).splitlines(), 1)) if keep else {}
    body_size = len(body.encode("utf-8"))
    group_size = len((prefix + guard).encode("utf-8"))

    assert contract_source(source, "calcular", 1000) == (
        {**wanted, **body_rows}, body_size + (group_size if keep else 0), ["Model"],
    )
    assert contract_source(source, "calcular", body_size + group_size - 1) == (body_rows, body_size, ["Model"])


@pytest.mark.parametrize(("declaration", "keep"), [
    ("class Patch:\n    t = replacement\n", True),
    ("class Patch:\n    global t\n    pass\n", True),
    ("class Patch:\n    def update(self):\n        global t\n        t = replacement\n", True),
    ("class Patch:\n    global t\n    class Inner:\n        t = replacement\n", True),
    ("class Patch:\n    global t\n    t = replacement\n", False),
    ("class Patch:\n    class Inner(Base):\n        global t\n        t = replacement\n", False),
    ("class Patch(Base):\n    t.TYPE_CHECKING = True\n", False),
], ids=["local-name", "global-without-write", "method-body", "nested-local", "global-write",
        "nested-global-write", "attribute-write-in-subclass"])
def test_function_preview_checks_guards_against_class_body_writes(declaration, keep):
    head = "import typing as t\n"
    guard = "if t.TYPE_CHECKING:\n    from .tipos import Model\n"
    body = "def calcular(valor: Model):\n    return valor\n"
    module = head + declaration + guard
    source = module + "# " + "z" * 1500 + "\n" + body
    body_rows = dict(enumerate(body.splitlines(), len(module.splitlines()) + 2))
    expected = body_rows
    if keep:
        guard_start = len(declaration.splitlines()) + 2
        expected = {1: head.rstrip("\n"), **dict(enumerate(guard.splitlines(), guard_start)), **body_rows}
    size = len((body + (head + guard if keep else "")).encode("utf-8"))
    assert contract_source(source, "calcular", 1000) == (expected, size, ["Model"])


@pytest.mark.parametrize(("guarded", "tight", "annotation", "keep"), [
    ("from typing import TYPE_CHECKING, NamedTuple\nif TYPE_CHECKING:\n"
     "    from .models import (\n        Model,\n    )\n    from .other import Other\n", False, ": Model", True),
    ("from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from .models import Model\n",
     True, ": Model", False),
    ("from typing import TYPE_CHECKING\nTYPE_CHECKING = True\nif TYPE_CHECKING:\n    from .models import Model\n",
     False, ": Model", False),
    ("from .typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from .models import Model\n",
     False, ": Model", False),
    ("from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from .models import Model\nelse:\n    pass\n",
     False, ": Model", False),
    ("from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from .models import Model\n    model = 0\n",
     False, ": Model", False),
    ("from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from .models import Model\nModel = object\n",
     False, ": Model", False),
    ("from typing import TYPE_CHECKING; flag = 0\nif TYPE_CHECKING:\n    from .models import Model\n",
     False, ": Model", False),
    ("from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from .models import Model\n",
     False, "", False),
], ids=["complete-group", "one-byte-short", "shadowed-guard", "noncanonical-guard", "else-branch",
        "nonimport-statement", "rebound-type", "shared-guard-line", "runtime-only"])
def test_function_preview_type_checking_import_groups(guarded, tight, annotation, keep):
    direct = "import os\n"
    body = f"def calcular(modelo{annotation}):\n    return os.name, {('modelo' if annotation else 'Model')}\n"
    source = direct + guarded + "# " + "z" * 1500 + "\n" + body
    original = source.splitlines(keepends=True)
    body_rows = list(range(len(original) - 1, len(original) + 1))
    expected_lines = [1, *range(2, len(guarded.splitlines()) + 2), *body_rows] if keep else [1, *body_rows]
    expected = {line: original[line - 1].rstrip("\n") for line in expected_lines}
    budget = len((direct + guarded + body).encode("utf-8")) - int(tight)
    size = sum(len(original[line - 1].encode("utf-8")) for line in expected_lines)
    assert contract_source(source, "calcular", budget) == (expected, size, ["Model", "os"])
    assert contract_source(source, "calcular", budget, include_module=False) == (
        dict(zip(body_rows, body.splitlines())), len(body.encode("utf-8")), ["Model", "os"],
    )


@pytest.mark.parametrize(("module", "body_start", "expected_imports"), [
    ("import math as valor\nvalor = 7\nimport sys\n", "", (3,)),
    ("valor = 7\nimport math as valor\nimport sys\n", "", (3,)),
    ("import math as valor\nif condicao:\n    valor = 7\nimport sys\n", "", (4,)),
    ("import math as valor\nif condicao:\n    import cmath as valor\nimport sys\n", "", (4,)),
    ("import math as valor; import sys\nvalor = 7\n", "", ()),
    ("import math as valor, sys\nvalor = 7\n", "", ()),
    ("import math as valor\nimport sys\n", "    def auxiliar(valor):\n        return valor\n", (1, 2)),
    ("import math as valor\nvalor: object\nimport sys\n", "", (1, 3)),
    ("import math as valor\nfrom .padrao import *\nimport sys\n", "", ()),
    ("import math as valor\n[(valor := x) for x in (1,)]\nimport sys\n", "", (3,)),
    ("import math as valor\n[[(valor := x) for x in linhas] for linhas in ((1,),)]\nimport sys\n", "", (3,)),
    ("import math as valor\ng = (x for x in (1,) if (valor := x))\nimport sys\n", "", (3,)),
    ("import math as valor\n[valor for valor in (1,)]\nimport sys\n", "", (1, 3)),
    ("import math as valor\n[(lambda: (valor := x))() for x in (1,)]\nimport sys\n", "", (1, 3)),
    ("import math as valor\ndef auxiliar():\n    [(valor := x) for x in (1,)]\nimport sys\n", "", (1, 4)),
    ("import math as valor\n(lambda k=(valor := 7): k)\nimport sys\n", "", (3,)),
    ("import math as valor\ndef auxiliar(k=(valor := 7)):\n    return k\nimport sys\n", "", (4,)),
    ("import math as valor\ndef identidade(f):\n    return f\n@(valor := identidade)\n"
     "def auxiliar():\n    pass\nimport sys\n", "", (7,)),
    ("import math as valor\ndef identidade(f):\n    return f\n@(valor := identidade)\n"
     "class Auxiliar:\n    pass\nimport sys\n", "", (7,)),
], ids=["overwritten", "previous-assignment", "conditional-assignment", "conditional-import",
        "shared-line", "shared-statement", "local-only", "annotation-only", "wildcard",
        "walrus-list", "walrus-nested-list", "walrus-generator-filter", "walrus-iteration-target-control",
        "walrus-lambda-body", "walrus-function-body", "walrus-lambda-default", "walrus-function-default",
        "walrus-function-decorator", "walrus-class-decorator"])
def test_function_preview_includes_only_imports_with_unambiguous_module_bindings(module, body_start, expected_imports):
    body = "def calcular():\n" + body_start + "    return valor, sys\n"
    source = module + "# " + "z" * 1500 + "\n" + body
    original = source.splitlines(keepends=True)
    body_lines = range(len(module.splitlines()) + 2, len(original) + 1)
    expected_lines = (*expected_imports, *body_lines)
    expected_size = sum(len(original[line - 1].encode("utf-8")) for line in expected_lines)
    names_expected = ["sys", "valor"]
    rows, size, names = contract_source(source, "calcular", 1000)
    assert (rows, size, names) == (
        {line: original[line - 1].rstrip("\n") for line in expected_lines}, expected_size, names_expected,
    )
    whole = dict(enumerate(source.splitlines(), start=1))
    whole_size = len(source.encode("utf-8"))
    assert contract_source(source, "calcular", whole_size) == (whole, whole_size, names_expected)


@pytest.mark.parametrize(("expression", "external"), [
    ("[(Decimal := valor) for valor in (7,)]", []),
    ("[Decimal for Decimal in (7,)]", ["Decimal"]),
    ("[(lambda: (Decimal := valor))() for valor in (7,)]", ["Decimal"]),
    ("[(lambda x=(Decimal := valor): x)() for valor in (7,)]", []),
], ids=["walrus", "iteration-target", "lambda-body", "lambda-default"])
def test_function_preview_binds_comprehension_assignment_in_its_enclosing_scope(expression, external):
    source = ("from decimal import Decimal\n" + "# " + "z" * 1500 + "\n"
              f"def calcular():\n    {expression}\n    return Decimal\n")
    rows, _, names = contract_source(source, "calcular", 1000)
    expected_lines = (1, 3, 4, 5) if external else (3, 4, 5)
    assert names == external
    assert rows == {number: source.splitlines()[number - 1] for number in expected_lines}


@pytest.mark.parametrize(("source", "expected"), [
    ('aliquota = 2\n\ndef calcular(lancamentos):\n    return [linha * aliquota for linha in lancamentos if linha > 0]\n', ['aliquota']),
    ('sum = lambda valores: 0\naliquota = 2\n\ndef calcular(lancamentos):\n    return sum(linha * aliquota for linha in lancamentos)\n', ['aliquota', 'sum']),
    ('entradas = (1, 2)\n\ndef calcular():\n    return [entradas for entradas in entradas]\n', ['entradas']),
    ('desconto = 4\n\ndef calcular(valores):\n    return [(lambda abatimento=desconto: abatimento + taxa)() for taxa in valores]\n', ['desconto']),
    ('aliquota = 2\n\ndef calcular(grupos):\n    return [[(lambda parcela: parcela + indice)(valor) for indice, valor in linhas if valor > aliquota] for linhas in grupos]\n', ['aliquota']),
    ('referencia = 4\n\ndef calcular(linhas):\n    return ([referencia for referencia in linhas], referencia)\n', ['referencia']),
    ('referencia = (1, 2)\n\ndef calcular(itens):\n    return [(a, b) for a in itens for b in referencia if b > a]\n', ['referencia']),
    ('premio = 2\n\ndef calcular(linhas):\n    return {pessoa: {valor + premio for valor in valores} for pessoa, valores in linhas}\n', ['premio']),
    ('juros = 2\n\ndef calcular(linhas):\n    return [(lambda preco, acrescimo=juros: preco + acrescimo)(linha) for linha in linhas]\n', ['juros']),
    ('sum = lambda valores: 0\n\ndef calcular(valores):\n    return [sum for sum in valores]\n', []),
    ('taxa = 2\n\ndef calcular(valores, taxa=taxa):\n    return [parcela * taxa for parcela in valores]\n', ['taxa']),
    ('taxa = 2\n\ndef calcular():\n    return (lambda taxa=taxa: taxa)()\n', ['taxa']),
    ('aliquota = 2\n\ndef calcular(valor):\n    parcial = valor * aliquota\n    return parcial\n', ['aliquota']),
    ('aliquota = 2\n\ndef calcular(lancamentos):\n    def gerar():\n        return [linha * aliquota for linha in lancamentos]\n    return gerar()\n', ['aliquota']),
    ('cadastro = None\ntaxa = 2\n\ndef calcular(valores):\n    return [taxa for cadastro.valor in valores]\n', ['cadastro', 'taxa']),
    ("planilha = {}\ncoluna = 'total'\ntaxa = 2\n\ndef calcular(valores):\n    return [taxa for planilha[coluna] in valores]\n", ['coluna', 'planilha', 'taxa']),
    ("cadastro = None\nplanilha = {}\ncoluna = 'total'\naliquota = 2\n\ndef calcular(valores):\n    return [(conta, aliquota) for conta, cadastro.valor, planilha[coluna] in valores]\n", ['aliquota', 'cadastro', 'coluna', 'planilha']),
    ('taxa = 2\n\ndef calcular(valores):\n    return [linha * taxa for linha in valores]\n', ['taxa']),
    ('cadastro = None\norigem = (1, 2)\n\ndef calcular(cadastro, dados=[1 for cadastro.valor in origem]):\n    return cadastro\n', ['cadastro', 'origem']),
    ('planilha = {}\nindice = 9\n\ndef calcular(valores):\n    return [indice for indice, planilha[indice] in valores]\n', ['planilha']),
    ("coluna = 'total'\nplanilha = {}\n\nasync def calcular(valores):\n    return [valor async for valor, planilha[coluna] in valores]\n", ['coluna', 'planilha']),
    ('taxa = 5\n\ndef calcular(valores):\n    global taxa\n    return [linha * taxa for linha in valores]\n', ['taxa']),
    ('taxa = 5\n\ndef calcular(valores):\n    def gerar():\n        global taxa\n        return [linha * taxa for linha in valores]\n    return gerar()\n', ['taxa']),
])
def test_function_external_names_respect_comprehension_scopes(source, expected):
    lines = source.splitlines()
    start = next(number for number, line in enumerate(lines, 1)
                 if line.startswith(("def calcular(", "async def calcular(")))
    blob = source + "\nreserva = '" + ("z" * 8000) + "'\n"
    rows, _, external = contract_source(blob, "calcular", 1000, include_module=False)
    assert external == expected
    assert rows == {number: line for number, line in enumerate(lines, 1) if number >= start}


@pytest.mark.parametrize(("body", "expected"), [
    ("    global saldo\n    saldo += parcela", ["saldo"]),
    ("    global saldo, taxa\n    saldo -= parcela\n    taxa *= 2", ["saldo", "taxa"]),
    ("    global saldo\n    saldo = parcela", []),
    ("    saldo = 0\n    saldo += parcela", []),
    ("    global saldo\n    def ajustar(saldo):\n        saldo += parcela\n    return ajustar(parcela)", []),
    ("    global saldo\n    class Contagem:\n        saldo = 1\n        saldo += 2\n    return Contagem()", []),
])
def test_augmented_assignment_reports_direct_module_reads(body, expected):
    source = "saldo = 20\ntaxa = 2\n\ndef calcular(parcela):\n" + body + "\n"
    rows, _, external = contract_source(source, "calcular", 1000, include_module=False)
    assert external == expected
    assert list(rows.values()) == ["def calcular(parcela):", *body.splitlines()]


@pytest.mark.parametrize(("inner", "expected"), [
    ("    def aplicar(valor):\n        return valor", []),
    ("    def aplicar(valor):\n        global taxa\n        return valor + taxa", ["taxa"]),
    ("    def aplicar(valor):\n        global taxa\n        taxa += valor", ["taxa"]),
    ("    def aplicar(valor):\n        nonlocal taxa\n        taxa += valor", []),
])
def test_nested_function_owns_its_parameters_and_global_reads(inner, expected):
    source = f"taxa = 10\n\ndef calcular(total):\n    taxa = total\n{inner}\n    return aplicar(total)\n"
    rows, _, names = contract_source(source, "calcular", 1000, include_module=False)
    assert names == expected
    assert list(rows.values()) == source.splitlines()[2:]


@pytest.mark.parametrize(("body", "expected"), [
    ("global taxa\n        total = taxa", ["taxa"]),
    ("global taxa\n        taxa += valor", ["taxa"]),
    ("global taxa\n        taxa = valor", []),
    ("total = taxa", []),
    ("nonlocal taxa\n        taxa += valor", []),
    ("global taxa\n        total = [taxa for taxa in valor]", []),
])
def test_class_without_methods_owns_its_global_reads(body, expected):
    source = ("taxa = 7\n\ndef calcular(valor):\n    taxa = valor\n"
              f"    class Livro:\n        {body}\n    return Livro\n")
    lines, size, names = contract_source(source, "calcular", 1000, include_module=False)
    assert names == expected
    assert list(lines.values()) == source.splitlines()[2:]
    assert size == len(source[source.index("def calcular"):].encode("utf-8"))


def test_class_global_read_includes_the_module_definition_in_planned_context(tmp_path):
    source = ("taxa = 7\n\ndef calcular(valor):\n    taxa = valor\n"
              "    class Livro:\n        global taxa\n        total = taxa\n    return Livro\n")
    files = {"calculo.py": source}
    repo = tmp_path / "repo"
    fixture_repository(repo, {"contas/calculo.py": source}, "leitura global na classe")
    case = prepare(repo, "contas", {"files": files, "function": "calcular",
                                   "contract": "Conferir a origem da taxa."}, tmp_path / "perfil", len(source.encode()))
    result = context(case, planning=True, slicing=True)
    assert result["lines"]["calculo.py"][1] == "taxa = 7"
    assert result["coverage"]["target_complete"]


@pytest.mark.parametrize(("before", "after", "expected"), [
    ("        taxa = 2\n", "", []),
    ("", "        taxa = 2\n", ["taxa"]),
    ("        taxa = 2\n        del taxa\n", "", ["taxa"]),
    ("        if ativo:\n            taxa = 2\n", "", ["ativo", "taxa"]),
    ("        if ativo:\n            taxa = 2\n        else:\n            taxa = 3\n", "", ["ativo"]),
    ("        taxa = 2\n        if ativo:\n            del taxa\n", "", ["ativo", "taxa"]),
    ("        def taxa(self):\n            return 2\n", "", []),
])
def test_method_default_sees_bindings_already_present_in_the_class(before, after, expected):
    source = ("taxa = 7\nativo = True\n\ndef calcular():\n    class Livro:\n" + before
              + "        def aplicar(self, valor=taxa):\n            return valor\n" + after
              + "    return Livro\n")
    lines, _, names = contract_source(source, "calcular", 1000, include_module=False)
    assert names == expected
    assert list(lines.values()) == source.splitlines()[3:]


@pytest.mark.parametrize("body", [
    "        anterior = taxa\n        taxa = 2",
    "        taxa = 2\n        def aplicar(self, valor=taxa):\n            return valor + taxa",
    "        taxa = 2\n        valores = [taxa for item in (1, 2)]",
])
def test_class_namespace_does_not_hide_a_real_module_dependency(body):
    source = f"taxa = 7\n\ndef calcular():\n    class Livro:\n{body}\n    return Livro\n"
    _, _, names = contract_source(source, "calcular", 1000, include_module=False)
    assert "taxa" in names


@pytest.mark.parametrize("name", ["__module__", "__qualname__", "__doc__"])
def test_class_metadata_exists_before_an_explicit_assignment(name):
    source = (f'{name} = "módulo"\n\ndef calcular({name}):\n'
              f'    class Livro:\n        "Registro"\n        def aplicar(self, valor={name}):\n'
              f'            return valor\n        {name} = "metadado"\n    return Livro\n')
    _, _, names = contract_source(source, "calcular", 1000, include_module=False)
    assert name not in names


def test_class_default_leaves_context_for_the_imported_rule(tmp_path):
    source = ("# " + "n" * 512 + "\n\ndef calcular():\n    from .regras import arredondar\n"
              "    class Livro:\n        taxa = 2\n        def aplicar(self, valor=taxa):\n"
              "            return arredondar(valor)\n    return Livro\n")
    files = {"calculo.py": source, "regras.py": "def arredondar(valor):\n    return max(0, valor)\n"}
    repo = tmp_path / "repo"
    fixture_repository(repo, {"contas/" + name: text for name, text in files.items()}, "default de classe")
    budget = len(source.encode("utf-8"))
    case = prepare(repo, "contas", {"files": files, "function": "calcular",
                                   "contract": "Conferir o arredondamento do valor padrão."}, tmp_path / "perfil", budget)
    result = context(case, planning=True, slicing=True)
    assert result["selected"] == ["calculo.py", "regras.py"]
    assert result["lines"]["regras.py"][2] == "    return max(0, valor)"
    assert result["coverage"]["target_complete"] and result["source_bytes"] <= budget


@pytest.mark.parametrize(("body", "expected"), [
    ("    def aplicar(item: Moeda) -> Moeda:\n        return item", ["Moeda"]),
    ("    def aplicar(item):\n        montante: Moeda = item\n        return montante", ["Moeda"]),
    ("    Moeda = type(lote)\n    def aplicar(item: Moeda) -> Moeda:\n        return item", []),
    ("    def aplicar(item):\n        global taxa\n        return [taxa for taxa in item]", []),
])
def test_nested_annotations_and_comprehensions_keep_the_owning_scope(body, expected):
    source = ("from __future__ import annotations\nclass Moeda: pass\ntaxa = 5\n\n"
              f"def calcular(lote):\n{body}\n    return aplicar(lote)\n")
    rows, _, names = contract_source(source, "calcular", 1000, include_module=False)
    assert names == expected
    assert list(rows.values()) == source.splitlines()[4:]


def test_nested_operation_uses_the_available_budget_for_the_imported_rule(tmp_path):
    target = (
        "# " + "n" * 512 + "\n\n"
        "def calcular(lotes):\n"
        "    from .regras import arredondar\n"
        "    def parcela(item):\n"
        "        return arredondar(item)\n"
        "    return [parcela(v) for v in lotes]\n"
    )
    rule = "def arredondar(valor):\n    return max(0, valor)\n"
    files = {"calculo.py": target, "regras.py": rule}
    repo = tmp_path / "repo"
    fixture_repository(repo, {f"contas/{p}": src for p, src in files.items()}, "contas")
    (repo / "contas/regras.py").write_text("# rascunho\n", encoding="utf-8")
    budget = len(target.encode("utf-8"))
    case = prepare(repo, "contas", {"files": files, "function": "calcular",
                                   "contract": "Conferir o piso de cada parcela."}, tmp_path / "perfil", budget)
    result = context(case, planning=True, slicing=True)
    assert result["coverage"]["target_complete"]
    assert result["selected"] == ["calculo.py", "regras.py"]
    assert result["lines"]["regras.py"][2] == "    return max(0, valor)"
    assert result["source_bytes"] <= budget


@pytest.mark.parametrize("whole_file", [False, True])
def test_comprehension_preview_keeps_git_lines_and_target_dependencies(tmp_path, monkeypatch, whole_file):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    path = repo / "src" / "contas.py"
    path.parent.mkdir()
    source = (
        "cadastro = None\nplanilha = {}\ncoluna = 'total'\ntaxa = 2\n\n"
        "def calcular(valores):\n"
        "    return [(conta, taxa) for conta, cadastro.valor, planilha[coluna] in valores]\n"
    )
    if not whole_file:
        source += "\nreserva = '" + ("z" * 8000) + "'\n"
    path.write_text(source, encoding="utf-8", newline="\n")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                    "-c", "commit.gpgsign=false", "commit", "-qm", "fixture"], check=True)
    revision = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    path.write_text("raise AssertionError('uncommitted source')\n", encoding="utf-8")
    monkeypatch.setattr(Prompt, "submit", lambda *_args, **_kwargs: pytest.fail("unexpected transport"))
    settings = ChatSettings(budget=len(ChatSettings().instructions.encode("utf-8")) + 1000)
    captured = []
    with pytest.raises(ValueError, match="(?i)cancelado"):
        Conversation().ask("Explique calcular() no arquivo src/contas.py.", settings,
                           GitScope(repo, "src", tmp_path / "profile"),
                           confirm=lambda context: captured.append(context) or False)
    assert len(captured) == 1
    context, = captured
    assert context.revision.commit == revision and context.paths == ("src/contas.py",)
    block = envelope.blocks(context.text, context.paths)["src/contas.py"]
    if whole_file:
        # C4 numbers the whole file and skips blank lines.
        assert context.lines == tuple(block.rows) and " (arquivo)\n" in context.text
        assert [n for n, text in enumerate(source.splitlines(), 1) if text.strip()] == list(context.lines)
    else:
        assert block.meta == ("nomes externos: planilha",)  # R7: definitions sent in rows 1, 3, 4
        body = {6: "def calcular(valores):",
                7: "    return [(conta, taxa) for conta, cadastro.valor, planilha[coluna] in valores]"}
        assert block.rows == {1: "cadastro = None", 3: "coluna = 'total'", 4: "taxa = 2", **body}
        assert context.lines == (1, 3, 4, 6, 7)
        assert context.base_context.lines == (6, 7)
        assert envelope.blocks(context.base_context.text, context.paths)["src/contas.py"].rows == body


def test_named_python_reuses_approved_body_when_module_imports_no_longer_fit(tmp_path, monkeypatch):
    path = "src/calculo.py"
    head = "import os\nfrom typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from .modelo import Valor\n"
    body = "def calcular(valor: Valor):\n    return os.name, valor\n"
    source = head + "# " + "z" * 5000 + "\n" + body
    repo = tmp_path / "repo"
    fixture_repository(repo, {path: source, "src/modelo.py": "class Valor:\n    pass\n"}, "contexto Python")
    profile = tmp_path / "profile"
    scope = GitScope(repo, "src", profile)
    revision = scope.revision()
    first = f"Confira calcular() no arquivo {path}."
    follow = "Confira também o arredondamento e explique as etapas do cálculo."

    def evidence(numbers):
        return envelope.framed(conversation._numbered_source("alvo", {"path": path,
            "lines": [[n, source.splitlines()[n - 1]] for n in numbers], "external_names": ["Valor", "os"]}))

    primary, expanded = evidence((6, 7)), evidence((1, 2, 3, 4, 6, 7))

    def wire(text, question, history=()):
        candidate = conversation.SourceContext(revision, (path,), text)
        return Prompt(ChatSettings().instructions, candidate, conversation._messages(history, question)).text

    first_wire, next_wire = wire(expanded, first), wire(primary, follow)
    budget = len(first_wire.encode())
    assert len(next_wire.encode()) <= budget < len(wire(expanded, follow).encode())
    assert len(wire(primary, follow, ((first, "Simulado com uma resposta longa."),)).encode()) > budget
    sent, confirms, parses, captured = [], [], [], []
    parse = slicing.parse_source

    def parse_once(source):
        parses.append(source)
        return parse(source)

    read_inventory = conversation.read_inventory

    def capture(index, paths):
        captured.extend(paths)
        return read_inventory(index, paths)

    def complete(prompt, *_args, **_kwargs):
        sent.append(prompt)
        return "Simulado com uma resposta longa.", None

    for layer in (slicing, python_bindings, python_closure):
        monkeypatch.setattr(layer, "parse_source", parse_once)
    monkeypatch.setattr("anaconda_harness.snapshot.read_inventory", capture)
    monkeypatch.setattr(conversation.codex, "complete", complete)
    chat, settings = Conversation(), ChatSettings(budget=budget)

    def confirm(context):
        confirms.append(context.lines)
        return True

    initial = chat.ask(first, settings, scope, confirm=confirm)
    result = chat.ask(follow, settings, scope, confirm=confirm)
    assert sent[0] == first_wire
    assert sent[1] == next_wire and chat.history == [(follow, "Simulado com uma resposta longa.")]
    assert all(row["selected"] == [path] for row in (initial, result))
    assert result["prompt_bytes"] == len(sent[1].encode()) <= budget
    assert confirms == [(1, 2, 3, 4, 6, 7)] and parses == [source] and captured == [path]
    for row, text in ((initial, expanded), (result, primary)):
        receipt, = recent_attempts(profile, row["attempt_id"])
        assert receipt["selection_id"] == hashlib.sha256(text.encode()).hexdigest()

    tightened = ChatSettings(budget=budget - 1)
    smaller = Conversation().ask(first, tightened, scope, confirm=confirm)
    assert sent[2] == wire(primary, first) and smaller["selected"] == [path]
    assert confirms[-1] == (6, 7)
