"""A patch for a Python file above 48 KiB: a part of it goes, and the diff is checked, tested and applied against the whole file."""
import json

import pytest

from anaconda_harness import implementation, ledger, patch_sources, snapshot
from anaconda_harness.experiment_data import fixture_repository
from tests.test_patch_follow_up import Console

HEAD = '"""Uma loja inteira em um arquivo."""\nimport os\nfrom decimal import Decimal\n\nTAXA = 2\n\n\ndef arredonda(v):\n    return round(v, 2)\n\n\nclass Caixa:\n    """O caixa."""\n\n    def __init__(self):\n        self.total = 0\n\n    def vender(self, valor):\n        self.total += desconto(valor, 10)\n        return self.total\n\n\n'
FILLER = "".join(f"def tarefa{n}(valor):\n    # passo {n} da rotina\n    if valor > {n}:\n        return valor - {n}\n    return valor\n\n\n" for n in range(900))
TARGET = "@registra\ndef desconto(v, p):\n    \"\"\"O valor com desconto.\"\"\"\n    return arredonda(v - v * p / 100)\n"
BIG = HEAD + FILLER[:len(FILLER) // 2].rsplit("def ", 1)[0] + "def registra(f):\n    return f\n\n\n" + TARGET + "\n\n" + FILLER[:len(FILLER) // 2].rsplit("def ", 1)[0].replace("tarefa", "rotina")
FILES = {"loja/__init__.py": "", "loja/tudo.py": BIG, "loja/uso.py": "from loja.tudo import Caixa\n", "tests/__init__.py": ""}
LINE = BIG.splitlines().index("def desconto(v, p):") + 1


def answer(line=None):
    line = line or LINE + 1
    diff = (f"diff --git a/loja/tudo.py b/loja/tudo.py\n--- a/loja/tudo.py\n+++ b/loja/tudo.py\n@@ -{line},3 +{line},3 @@\n"
            "     \"\"\"O valor com desconto.\"\"\"\n-    return arredonda(v - v * p / 100)\n+    return max(0, arredonda(v - v * p / 100))\n \n"
            "diff --git a/tests/test_desconto.py b/tests/test_desconto.py\nnew file mode 100644\n--- /dev/null\n+++ b/tests/test_desconto.py\n@@ -0,0 +1,5 @@\n"
            "+from loja.tudo import desconto\n+\n+\n+def test_desconto_limitado():\n+    assert desconto(100, 150) == 0\n")
    return json.dumps({"justificativa": "Limita o desconto", "arquivos_tocados": ["loja/tudo.py", "tests/test_desconto.py"], "testes_novos": ["tests/test_desconto.py"], "riscos": [], "patch": diff})


@pytest.fixture
def repo(tmp_path):
    assert len(BIG) > snapshot.MAX_FILE_BYTES
    fixture_repository(tmp_path / "repo", FILES, "Loja")
    return tmp_path


def prepared(tmp_path, request, **more):
    return implementation.prepare(tmp_path / "repo", ".", tmp_path / "perfil", request, preview=True, **more)


def shown(prompt):
    return {int(line.split("|")[0]) for line in prompt.splitlines() if line[:6].strip().isdigit() and line[6:7] == "|"}


@pytest.mark.parametrize("request_, more", [
    ("Corrija desconto em loja/tudo.py", {"target_paths": ("loja/tudo.py",)}), ("Corrija `desconto` para não ficar negativo", {}), ("Limite o valor com desconto", {"target_paths": ("loja/tudo.py",)}),
])
def test_the_function_goes_with_what_is_around_it(repo, request_, more):
    preparation = prepared(repo, request_, **more)
    rows = shown(preparation.prompt)
    assert preparation.targets == ("loja/tudo.py",) and {*range(LINE - 4, LINE + 6)} <= rows  # the decorator and the lines of context too
    assert "in part because of its size" in preparation.prompt and "complete, numbered" not in preparation.prompt
    assert "import os" in preparation.prompt and preparation.bytes < 45_000
    part, total = preparation.excerpts["loja/tudo.py"]
    assert part == len(rows) and total == len(BIG.splitlines())


def test_what_it_calls_and_who_calls_it_go_too(repo):
    prompt = prepared(repo, "Corrija desconto()", target_paths=("loja/tudo.py",)).prompt
    assert "return round(v, 2)" in prompt and "self.total += desconto(valor, 10)" in prompt and "class Caixa:" in prompt


@pytest.mark.parametrize("request_", ["Corrija loja/tudo.py:{n}", 'corrija: Traceback (most recent call last):\n  File "loja/tudo.py", line {n}, in rotina80\nValueError', "corrija o último commit\n\nNew lines in commit abc, by file:\nloja/tudo.py: 3-4, {n}"])
def test_the_line_of_an_error_or_of_a_change_goes(repo, request_):
    line = BIG.splitlines().index("def rotina80(valor):") + 3
    rows = shown(prepared(repo, request_.format(n=line), target_paths=("loja/tudo.py",)).prompt)
    assert {*range(line - 2, line + 3)} <= rows


def test_a_smaller_file_goes_whole_as_before(repo):
    preparation = prepared(repo, "Mude loja/uso.py", target_paths=("loja/uso.py",))
    assert "complete, numbered" in preparation.prompt and preparation.excerpts == {}


def test_a_function_too_long_says_what_to_do(tmp_path):
    body = "".join(f"    total += valores[{n}]  # parcela {n}\n" for n in range(1_800))
    fixture_repository(tmp_path / "repo", {"a.py": f"def somar(valores):\n    total = 0\n{body}    return total\n"}, "Longa")
    with pytest.raises(ValueError, match="somar em a.py é longa demais para um patch"):
        prepared(tmp_path, "Corrija somar()", target_paths=("a.py",))


def test_a_file_above_the_limit_of_a_part_is_refused(tmp_path):
    fixture_repository(tmp_path / "repo", {"a.py": "def f():\n    return 1\n" + "# nada\n" * 120_000, "b.py": "x = 1\n"}, "Imenso")
    for more in ({"target_paths": ("a.py",)}, {}):
        with pytest.raises(ValueError, match="a.py passa de 768 KiB"):
            prepared(tmp_path, "Corrija a.py", **more)


def test_a_secret_in_the_file_stops_the_request(tmp_path):
    fixture_repository(tmp_path / "repo", {"a.py": BIG + "\napi_key = '50fe39c839958dfad797000f33e2ec17'\n"}, "Segredo")
    with pytest.raises(ValueError, match="possível segredo em a.py"):
        prepared(tmp_path, "Corrija desconto()", target_paths=("a.py",))


@pytest.mark.parametrize("asked", ["corrija a função desconto em loja/tudo.py", "corrija a função desconto"])
def test_the_whole_way_from_the_request_to_the_file(tmp_path, monkeypatch, capsys, asked):
    console = Console(tmp_path, monkeypatch, FILES, [answer()], typed="sim")
    capsys.readouterr()
    console.session.execute(asked)
    out = capsys.readouterr().out
    assert "Only a part of loja/tudo.py goes, because of its size" in out
    record = ledger.patches(console.session.data_dir)[0]
    assert record["estado"] == "VALIDADO" and record["arquivos"] == ["loja/tudo.py", "tests/test_desconto.py"]
    reasons, verification = implementation.verify_after_review(console.session.data_dir, console.session.repo, record["id"])
    assert reasons == []
    implementation.apply(console.session.data_dir, console.session.repo, record["id"], verification=verification)
    assert (console.session.repo / "loja/tudo.py").read_text(encoding="utf-8") == BIG.replace("return arredonda(v - v * p / 100)", "return max(0, arredonda(v - v * p / 100))")


def test_correct_this_after_a_question_about_the_large_file(tmp_path, monkeypatch, capsys):
    console = Console(tmp_path, monkeypatch, FILES, ["O desconto pode ficar negativo.", answer()], typed="sim")
    console.session.execute("tem algum bug em desconto()?")
    console.session.execute("corrija isso")
    assert ledger.patches(console.session.data_dir)[0]["estado"] == "VALIDADO" and "def desconto(v, p):" in console.sent[1][0]


def test_a_patch_of_another_large_file_is_refused(tmp_path, monkeypatch):
    files = FILES | {"loja/outro.py": BIG}
    wrong = answer().replace("loja/tudo.py b/", "loja/outro.py b/").replace("b/loja/tudo.py", "b/loja/outro.py").replace("a/loja/tudo.py", "a/loja/outro.py").replace('"loja/tudo.py"', '"loja/outro.py"')
    console = Console(tmp_path, monkeypatch, files, [wrong], typed="sim")
    console.session.execute("corrija a função desconto em loja/tudo.py")
    record = ledger.patches(console.session.data_dir)[0]
    assert record["estado"] == "REJEITADO" and "fora dos alvos do pedido: loja/outro.py" in record["motivo"]


def test_the_part_fits_its_budget_with_any_request():
    for asked in ("", "tarefa1 tarefa2 tarefa3", "x" * 500, "desconto " * 50, "rotina" * 9, "loja/tudo.py:999999", "loja/tudo.py:1-9999999"):
        rows = patch_sources.excerpt("loja/tudo.py", BIG, asked, patch_sources._written_lines("loja/tudo.py", asked), 20_000, None)
        assert rows == tuple(sorted(set(rows))) and 0 < sum(len(line) + 9 for line in patch_sources._lines_of(BIG, rows)) < 60_000
