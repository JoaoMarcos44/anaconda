"""A request about a file that no Python test can run goes as a question, in a project that also has Python."""
import pytest

from anaconda_harness import cli, patch_kind, snapshot
from anaconda_harness.experiment_data import fixture_repository
from tests.test_patch_follow_up import Console, FILES, proposal

WEB = {**FILES, "web/preco.ts": "export function abater(v: number, p: number): number {\r\n  return v - v * p / 100;\r\n}\r\n",
       "web/preco.test.ts": 'import { abater } from "./preco";\ntest("zero", () => expect(abater(10, 0)).toBe(10));\n',
       "ext/rapido.c": "int soma(int a, int b) { return a + b; }\n", "tests/test_rapido.py": "import rapido\n\n\ndef test_soma():\n    assert rapido.soma(1, 2) == 3\n"}


def test_which_files_pytest_cannot_run(tmp_path):
    fixture_repository(tmp_path / "repo", WEB, "Base")
    index = snapshot.inventory(tmp_path / "repo", ".")
    reached = {("web/preco.ts",): True, ("web/preco.ts", "web/preco.test.ts"): True, ("ext/rapido.c",): False, ("loja/preco.py",): False,
               ("web/preco.ts", "loja/preco.py"): False, ("web/preco.ts", "ext/rapido.c"): False, ("README.md",): False, (): False}
    assert {targets: patch_kind.out_of_reach(index, targets) for targets in reached} == reached


def test_a_test_that_names_the_file_reaches_it(tmp_path):
    fixture_repository(tmp_path / "repo", {**WEB, "tests/test_web.py": "from pathlib import Path\n\n\ndef test_web():\n    assert 'abater' in Path('web/preco.ts').read_text()\n"}, "Base")
    assert not patch_kind.out_of_reach(snapshot.inventory(tmp_path / "repo", "."), ("web/preco.ts",))


def test_tests_that_do_not_fit_say_nothing(tmp_path, monkeypatch):
    fixture_repository(tmp_path / "repo", WEB, "Base")
    index = snapshot.inventory(tmp_path / "repo", ".")
    monkeypatch.setattr(snapshot, "read_inventory", lambda _index, paths: type("Read", (), {"files": {}}))
    assert not patch_kind.out_of_reach(index, ("web/preco.ts",))


def test_the_request_goes_as_a_question(tmp_path, monkeypatch, capsys):
    console = Console(tmp_path, monkeypatch, WEB, ["Use Math.max.", "Assim.", proposal()])
    console.session.execute("corrija o desconto em web/preco.ts para não ficar negativo")
    prompt, patch = console.sent[0]
    assert not patch and "web/preco.ts" in prompt and "no Python test uses the files of this request" in capsys.readouterr().out
    console.session.execute("corrija isso")
    assert not console.sent[1][1]
    console.session.execute("corrija desconto em loja/preco.py")
    assert console.sent[2][1] and "TARGET: loja/preco.py" in console.sent[2][0]


@pytest.mark.parametrize("request_text, warned", [("limite abater em web/preco.ts", True), ("limite abater em web\\preco.ts", True), ("limite desconto em loja/preco.py", False), ("limite o desconto", False)])
def test_the_command_only_warns(tmp_path, monkeypatch, capsys, request_text, warned):
    fixture_repository(tmp_path / "repo", WEB, "Base")
    monkeypatch.chdir(tmp_path / "repo")
    assert cli.main(["implementar", "--previa", request_text]) == 0
    assert ("no Python test uses the files" in capsys.readouterr().out) is warned
