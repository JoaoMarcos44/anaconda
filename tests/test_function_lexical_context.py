"""Exercise lexical dependencies in bounded Git function previews."""
import hashlib

import pytest

from anaconda_harness import providers
from anaconda_harness import conversation, envelope, python_bindings, python_closure, slicing
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope, Prompt
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.ledger import recent_attempts
from anaconda_harness.slicing import contract_source


@pytest.mark.parametrize("size, question, scoped, accepted", [
    (48 * 1024 + 1, "Confira calcular().", "src/grande.py", True),
    (64 * 1024, "Confira calcular() em src/grande.py.", "src/grande.py", True),
    (64 * 1024 + 1, "Confira calcular() em src/grande.py.", "src/grande.py", True),
    (48 * 1024 + 1, "Confira src/grande.py.", "src/grande.py", True),
    (48 * 1024 + 1, "Confira calcular() em src/grande.py.", "src", True),
    (256 * 1024 + 1, "Confira calcular() em src/grande.py.", "src", False),
    (256 * 1024 + 1, "Confira src/grande.py.", "src/grande.py", False),
    (48 * 1024 + 1, "Confira calcular() em src/outro.py.", "src/grande.py", False),
    (48 * 1024 + 1, "Confira calcular() e outro().", "src/grande.py", False),
])
def test_large_python_blob_is_previewed_without_its_unrelated_text(tmp_path, monkeypatch, size, question, scoped, accepted):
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
    monkeypatch.setattr(providers.codex, "complete", complete)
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
