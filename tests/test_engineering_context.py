"""Behavior of bounded, offline engineering context from synthetic inputs."""

from unittest.mock import patch

from anaconda_harness import engineering_context
from anaconda_harness.engineering_context import (
    dependency_paths,
    public_signatures,
    suggested_tests,
)


def test_dependencies_are_direct_unique_resolved_and_exclude_targets_and_tests():
    targets = {
        "pkg/main.py": (
            "from . import a\nfrom .sub import child\nimport pkg.main2\n"
            "import pkg.shared\nimport pkg.tests.helper\nimport pkg.test_helper\n"
            "import pkg.check_test\nimport pkg.missing\n"
        ),
        "pkg/main2.py": "import pkg.a\nimport pkg.b\n",
    }
    paths = [
        "pkg/main2.py", "pkg/b.py", "pkg/sub/child.py", "pkg/shared.py",
        "pkg/shared/__init__.py", "pkg/tests/helper.py", "pkg/test_helper.py",
        "pkg/check_test.py", "pkg/sub/__init__.py", "pkg/a.py", "pkg/main.py",
        "pkg/a.py", "pkg/not_python.txt",
    ]

    expected = ("pkg/a.py", "pkg/b.py", "pkg/sub/__init__.py", "pkg/sub/child.py")
    assert dependency_paths(targets, paths, ".") == expected
    assert dependency_paths(dict(reversed(list(targets.items()))), list(reversed(paths)), ".") == expected


def test_dependencies_are_bounded_and_do_not_include_unsafe_paths():
    paths = ["pkg/main.py", *(f"pkg/d{i:02}.py" for i in range(12)), "pkg/bad\u202epath.py"]
    source = "".join(f"import pkg.d{i:02}\n" for i in range(12))
    source += "import pkg.bad\u202epath\n"
    assert dependency_paths({"pkg/main.py": source}, paths, ".") == ()

    safe_source = "".join(f"import pkg.d{i:02}\n" for i in range(12))
    assert dependency_paths({"pkg/main.py": safe_source}, paths, ".") == tuple(
        f"pkg/d{i:02}.py" for i in range(8)
    )


def test_signatures_preserve_argument_shapes_without_source_expressions():
    source = '''\
@decorate("DECORATOR_MARKER")
def api(a: "ANNOTATION_MARKER", b=dangerous(), /, c=42, *args, required, key="DEFAULT_MARKER", **kwargs) -> "RETURN_MARKER":
    """DOCSTRING_MARKER"""
    raise RuntimeError("BODY_MARKER")

def _private(value):
    pass

class Worker:
    @decorate("METHOD_DECORATOR_MARKER")
    def __init__(self, seed="INIT_MARKER"):
        pass

    async def run(self, /, task, *items, strict=True, **options):
        pass

    def _hidden(self):
        pass

    class Inner:
        def show(self, *, count=5):
            pass

class _Hidden:
    def expose(self):
        pass
'''
    signatures = public_signatures({"pkg/service.py": source})
    assert signatures == {
        "pkg/service.py": (
            "def api(a, b=..., /, c=..., *args, required, key=..., **kwargs):\n"
            "class Worker:\n"
            "    def __init__(self, seed=...):\n"
            "    async def run(self, /, task, *items, strict=..., **options):\n"
            "    class Inner:\n"
            "        def show(self, *, count=...):"
        )
    }
    assert "MARKER" not in str(signatures)
    assert "dangerous" not in str(signatures)


def test_signatures_omit_unsafe_invalid_or_empty_files():
    marker = "-----BEGIN " + "PRIVATE KEY-----"
    token = "s" + "k-proj-" + "SYNTHETIC0123456789abcdefghij"
    files = {
        "good.py": "def visible(x):\n\tpass\n",
        "private.py": f"def hidden():\n    pass\n# {marker}\n",
        f"{token}.py": "def hidden(): pass\n",
        "invalid.py": "def hidden(:\n    pass\n",
        "empty.py": "x = 1\nclass Empty:\n    pass\n",
        "control.py": "# forbidden \x01\ndef hidden(): pass\n",
        "format.py": "# forbidden \u202e\ndef hidden(): pass\n",
        "bad\u202ename.py": "def hidden(): pass\n",
        "bad\u2028name.py": "def hidden(): pass\n",
        "separator.py": "# forbidden \u2029\ndef hidden(): pass\n",
        "invalid_unicode.py": "# forbidden \ud800\ndef hidden(): pass\n",
    }

    assert public_signatures(files) == {"good.py": "def visible(x):"}


def test_signatures_find_conditional_bindings_without_exposing_nested_functions():
    source = '''\
if enabled:
    async def conditional(value):
        def inner(): pass

    class Component:
        if enabled:
            def method(self, *, choice=None): pass

try:
    def attempt(): pass
except Exception:
    def fallback(): pass

def wrapper():
    def not_public(): pass
'''
    assert public_signatures({"conditional.py": source}) == {
        "conditional.py": (
            "async def conditional(value):\n"
            "class Component:\n"
            "    def method(self, *, choice=...):\n"
            "def attempt():\n"
            "def fallback():\n"
            "def wrapper():"
        )
    }


def test_signatures_are_deterministic_and_total_bytes_are_bounded_by_complete_lines():
    many = "".join(f"def public_{i:04}_ação(value): pass\n" for i in range(700))
    files = {"z.py": many, "a.py": many}
    signatures = public_signatures(files)

    assert signatures == public_signatures(dict(reversed(list(files.items()))))
    assert list(signatures) == sorted(signatures)
    assert sum(len(path.encode("utf-8")) + len(text.encode("utf-8"))
               for path, text in signatures.items()) <= 8 * 1024
    assert signatures
    assert all(line.startswith("def public_") and line.endswith("(value):")
               for text in signatures.values() for line in text.splitlines())


def test_signatures_skip_a_line_too_large_to_fit_without_dropping_short_lines():
    oversized = "name_" + "x" * 8200
    source = f"def {oversized}(): pass\ndef short(): pass\n"
    assert public_signatures({"large.py": source}) == {"large.py": "def short():"}


def test_suggested_tests_match_inventory_names_and_prioritize_same_package():
    targets = ("src/shop/order.py", "src/billing/order.py")
    paths = [
        "tests/test_order.py", "src/other/test_order.py", "tests/shop/test_order.py",
        "src/shop/tests/test_order.py", "src/shop/test_order.py", "src/shop/order_test.py",
        "tests/billing/order_test.py", "tests/test_order.txt", "tests/test_order_extra.py",
        "tests/order_tests.py", "src/shop/test_order.py", "src/shop/order.py",
    ]

    expected = (
        "src/shop/order_test.py", "src/shop/test_order.py", "src/shop/tests/test_order.py",
        "tests/billing/order_test.py", "tests/shop/test_order.py", "src/other/test_order.py",
        "tests/test_order.py",
    )
    assert suggested_tests(targets, paths) == expected
    assert suggested_tests(tuple(reversed(targets)), list(reversed(paths))) == expected


def test_suggested_tests_limit_matches_and_omit_unsafe_paths():
    targets = ("pkg/item.py",)
    paths = [f"tests/group{i:02}/test_item.py" for i in range(12)]
    paths += ["tests/\u202ehidden/test_item.py", "tests/group00/test_item.py"]
    assert suggested_tests(targets, paths) == tuple(
        f"tests/group{i:02}/test_item.py" for i in range(8)
    )
    assert suggested_tests(("pkg/unrelated.js",), paths) == ()


def test_signatures_after_a_long_elif_chain():
    """Generated dispatchers have thousands of branches, and each elif is one level deeper in the tree."""
    chain = "".join(f"elif modo == {i}:\n    valor = {i}\n" for i in range(1, 3000))
    source = ("modo = 0\nif modo == 0:\n    def antes(): pass\n" + chain + "else:\n    class Fim:\n"
              "        def __init__(self, a): pass\n        def usar(self): pass\n    def depois(): pass\n")
    assert public_signatures({"pkg/modos.py": source}) == {"pkg/modos.py": (
        "def antes():\nclass Fim:\n    def __init__(self, a):\n    def usar(self):\ndef depois():")}


def test_signatures_recover_from_parser_recursion_without_changing_literals():
    source = '''\
marker = """line
elif fake:
    def exposed(): pass
"""
# elif comment
if ready:
    def first(a="elif value"):
        def inner(): pass
elif (
    condition("elif text")
):
    class Worker:
        if enabled:
            def __init__(self, seed="elif value"): pass
        elif alternate:
            async def run(self, value: "elif") -> "elif": pass
else:
    def last(value="elif"): pass
'''
    expected = {"pkg/recovery.py": (
        "def first(a=...):\nclass Worker:\n    def __init__(self, seed=...):\n"
        "    async def run(self, value):\ndef last(value=...):")}
    original_parse = engineering_context.parse_source

    for newline in ("\n", "\r\n", "\r"):
        original = source.replace("\n", newline)
        assert public_signatures({"pkg/recovery.py": original}) == expected

        def limited_parse(text):
            if text == original:
                raise RecursionError("simulated parser depth limit")
            return original_parse(text)

        with patch.object(engineering_context, "parse_source", side_effect=limited_parse) as parse:
            assert public_signatures({"pkg/recovery.py": original}) == expected

        rewritten = parse.call_args_list[1].args[0]
        assert f'"""line{newline}elif fake:{newline}    def exposed(): pass{newline}"""' in rewritten
        assert '"elif value"' in rewritten
        assert '# elif comment' in rewritten
        assert parse.call_count == 2


def test_signature_recovery_only_runs_after_recursion_error():
    with patch.object(engineering_context, "parse_source", side_effect=SyntaxError("invalid")) as parse:
        assert public_signatures({"invalid.py": "elif condition:\n    def exposed(): pass\n"}) == {}
        assert parse.call_count == 1
    with patch.object(engineering_context, "parse_source", side_effect=RecursionError) as parse:
        assert public_signatures({"deep.py": "total = " + "+".join(["1"] * 3000)}) == {}
        assert parse.call_count == 1


def test_signature_recovery_rejects_invalid_source_and_tokenization_errors():
    original_parse = engineering_context.parse_source
    for original in (
        "if ready:\n    pass\nelif other:\n    def broken(: pass\n",
        'if ready:\n    pass\nelif other:\n    value = """unterminated\n',
    ):
        def limited_parse(text):
            if text == original:
                raise RecursionError("simulated parser depth limit")
            return original_parse(text)

        with patch.object(engineering_context, "parse_source", side_effect=limited_parse):
            assert public_signatures({"invalid.py": original}) == {}
