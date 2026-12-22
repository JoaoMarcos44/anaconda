"""A lexical hit on a decorator line seeds the module-level function it decorates."""
import pytest

from anaconda_harness import retrieval, snapshot
from anaconda_harness.experiment_data import fixture_repository

MAIN = "src/main.py"

STACK = "\n".join([
    "def helper_a():",                 # 1
    "    return 1",                    # 2
    "",                                # 3
    "",                                # 4
    "def helper_b():",                 # 5
    "    return 2",                    # 6
    "",                                # 7
    "",                                # 8
    "def preceding():",                # 9
    "    return helper_a()",           # 10
    "",                                # 11
    "",                                # 12
    "# comentario",                    # 13
    "@primeira",                       # 14
    '@rota("/faturas")',               # 15
    "@ultima",                         # 16
    "def emitir():",                   # 17
    "    return helper_b()  # corpo",  # 18
    "",                                # 19
    "",                                # 20
    "@agendador(",                     # 21
    '    "argumento",',                # 22
    "    retries=3,",                  # 23
    ")",                               # 24
    "async def agendar():",            # 25
    "    return helper_b()",           # 26
]) + "\n"

CLASSES = "\n".join([
    "def helper():",                   # 1
    "    return 1",                    # 2
    "",                                # 3
    "",                                # 4
    "@classdeco",                      # 5
    "class Servico:",                  # 6
    "    @metododeco",                 # 7
    "    def metodo(self):",           # 8
    "        return helper()",         # 9
    "",                                # 10
    "",                                # 11
    "def livre():",                    # 12
    "    return helper()",             # 13
]) + "\n"


def decorator_call(body):
    return "\n".join([
        "def helper():",               # 1
        "    return 1",                # 2
        "",                            # 3
        "",                            # 4
        "@registrar(helper())",        # 5
        "def decorada():",             # 6
        f"    return {body}",          # 7
    ]) + "\n"


def search(tmp_path, source, query):
    repo = tmp_path / "repo"
    fixture_repository(repo, {MAIN: source}, "decorator seeds")
    return retrieval.search_index(snapshot.inventory(repo, "src"), query)


def relations(result):
    return sorted((relation["source_path"], relation["source_line"],
                   relation["target_path"], relation["target_line"])
                  for row in result["results"] for relation in row["relations"])


@pytest.mark.parametrize("query", ["primeira", "faturas", "ultima"], ids=["first", "middle", "last"])
def test_any_decorator_of_a_stack_seeds_its_function_and_not_the_previous_one(tmp_path, query):
    result = search(tmp_path, STACK, query)
    assert result["coverage"]["seeded_functions"] == 1
    assert relations(result) == [(MAIN, 18, MAIN, 5)]


@pytest.mark.parametrize("query", ["agendador", "argumento", "retries"],
                         ids=["opening-line", "argument-line", "last-argument-line"])
def test_multiline_decorator_of_an_async_function_seeds_it(tmp_path, query):
    result = search(tmp_path, STACK, query)
    assert result["coverage"]["seeded_functions"] == 1
    assert relations(result) == [(MAIN, 26, MAIN, 5)]


@pytest.mark.parametrize("query, source_line", [("emitir", 18), ("corpo", 18), ("agendar", 26)],
                         ids=["def-line", "body", "async-def-line"])
def test_def_line_and_body_still_seed(tmp_path, query, source_line):
    result = search(tmp_path, STACK, query)
    assert result["coverage"]["seeded_functions"] == 1
    assert relations(result) == [(MAIN, source_line, MAIN, 5)]


def test_comment_above_the_decorators_seeds_nothing(tmp_path):
    result = search(tmp_path, STACK, "comentario")
    assert result["coverage"]["candidate_results"] == 1
    assert result["coverage"]["seeded_functions"] == 0
    assert relations(result) == []


@pytest.mark.parametrize("query", ["classdeco", "metododeco", "metodo"],
                         ids=["class-decorator", "method-decorator", "method-def"])
def test_class_and_method_lines_seed_nothing(tmp_path, query):
    result = search(tmp_path, CLASSES, query)
    assert result["coverage"]["candidate_results"] == 1
    assert result["coverage"]["seeded_functions"] == 0
    assert relations(result) == []


def test_module_function_next_to_a_class_still_seeds(tmp_path):
    result = search(tmp_path, CLASSES, "livre")
    assert result["coverage"]["seeded_functions"] == 1
    assert relations(result) == [(MAIN, 13, MAIN, 1)]


@pytest.mark.parametrize("declaration", ["def inner()", "async def inner()", "class Inner"])
def test_nested_decorators_do_not_seed_the_enclosing_function(tmp_path, declaration):
    source = (
        "def helper():\n"
        "    return 1\n"
        "def outer():\n"
        "    @first\n"
        "    @route(\n"
        "        'invoices',\n"
        "    )\n"
        f"    {declaration}:\n"
        "        pass\n"
        "    return helper()  # fallback\n"
    )
    repo = tmp_path / "repo"
    fixture_repository(repo, {MAIN: source}, "nested decorators")
    index = snapshot.inventory(repo, "src")
    for query, line in [("first", 4), ("route", 5), ("invoices", 6)]:
        result = retrieval.search_index(index, query)
        assert result["coverage"]["seeded_functions"] == 0
        assert [row["start_line"] for row in result["results"]] == [line]
        assert relations(result) == []
    assert relations(retrieval.search_index(index, "fallback")) == [(MAIN, 10, MAIN, 1)]


@pytest.mark.parametrize("query", ["decorada", "registrar"], ids=["def-line", "decorator-line"])
def test_call_in_a_decorator_is_not_a_relation_but_the_body_call_is(tmp_path, query):
    result = search(tmp_path, decorator_call("helper()"), query)
    assert result["coverage"]["seeded_functions"] == 1
    assert relations(result) == [(MAIN, 7, MAIN, 1)]


@pytest.mark.parametrize("query", ["decorada", "registrar"], ids=["def-line", "decorator-line"])
def test_decorator_call_alone_creates_no_relation(tmp_path, query):
    result = search(tmp_path, decorator_call("1"), query)
    assert result["coverage"]["seeded_functions"] == 1
    assert relations(result) == []
