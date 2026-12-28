"""`aplique isso` puts a function of the answer in its file, in the languages whose tests pytest cannot run."""
import subprocess
import sys

import pytest

from anaconda_harness import apply_answer, terminal
from anaconda_harness.display import Cancelled
from anaconda_harness.experiment_data import fixture_repository
from tests.test_patch_follow_up import Console

TS = "import { taxa } from \"./taxa\";\n\n// aplica o desconto\nexport function abater(v: number, p: number): number {\n  return v - v * p / 100;\n}\n\nexport class Loja {\n  vender(item: number): number {\n    return this.total() + item;\n  }\n\n  total(): number {\n    return 3;\n  }\n}\n"
FILES = {"web/preco.ts": TS, "web/taxa.ts": "export const taxa = 1;\n", "loja/__init__.py": "", "loja/preco.py": "def total(itens):\n    return sum(itens)\n", "tests/test_total.py": "from loja.preco import total\n\n\ndef test_total():\n    assert total([1]) == 1\n"}
FIX = "Pode passar de 100% (web/preco.ts:5):\n\n```ts\nexport function abater(v: number, p: number): number {\n  return Math.max(0, v - v * p / 100);\n}\n```\n"


def console(tmp_path, monkeypatch, answer=FIX, files=FILES, typed="sim", question="corrija o desconto em web/preco.ts"):
    made = Console(tmp_path, monkeypatch, files, [answer] * 4, typed=typed)
    made.session.execute(question)
    return made


LANGUAGES = {
    "a.ts": ("class A {\n  soma(a: number): number {\n    return a;\n  }\n}\n", "soma(a: number): number {\n  return a + 1;\n}\n", "class A {\n  soma(a: number): number {\n    return a + 1;\n  }\n}\n"),
    "a.js": ("const soma = (a) => {\n  return a;\n};\nconst b = 1;\n", "const soma = (a) => {\n  return a + 1;\n};\n", "const soma = (a) => {\n  return a + 1;\n};\nconst b = 1;\n"),
    "A.java": ("class A {\n    @Override\n    int soma(int a) {\n        return a;\n    }\n}\n", "@Override\nint soma(int a) {\n    return a + 1;\n}\n", "class A {\n    @Override\n    int soma(int a) {\n        return a + 1;\n    }\n}\n"),
    "A.cs": ("class A\n{\n    public int Soma(int a) => a;\n\n    public int B() => 1;\n}\n", "public int Soma(int a)\n{\n    return a + 1;\n}\n", "class A\n{\n    public int Soma(int a)\n    {\n        return a + 1;\n    }\n\n    public int B() => 1;\n}\n"),
    "a.go": ("package a\n\nfunc (l *Loja) Soma(a int) int {\n\treturn a\n}\n", "func (l *Loja) Soma(a int) int {\n    if a > 0 {\n        return a + 1\n    }\n    return a\n}\n", "package a\n\nfunc (l *Loja) Soma(a int) int {\n\tif a > 0 {\n\t\treturn a + 1\n\t}\n\treturn a\n}\n"),
    "a.kt": ("class A {\n    fun soma(a: Int): Int = a\n}\n", "fun soma(a: Int): Int {\n    return a + 1\n}\n", "class A {\n    fun soma(a: Int): Int {\n        return a + 1\n    }\n}\n"),
    "a.php": ("<?php\nclass A {\n    public function soma($a) {\n        return $a;\n    }\n}\n", "public function soma($a) {\n    return $a + 1;\n}\n", "<?php\nclass A {\n    public function soma($a) {\n        return $a + 1;\n    }\n}\n"),
    "a.rs": ("impl Loja {\n    fn soma(&self, a: i32) -> i32 {\n        a\n    }\n}\n", "impl Loja {\n    fn soma(&self, a: i32) -> i32 {\n        a + 1\n    }\n}\n", "impl Loja {\n    fn soma(&self, a: i32) -> i32 {\n        a + 1\n    }\n}\n"),
    "a.rb": ("class A\n  def soma(a)\n    a\n  end\nend\n", "def soma(a)\n  a + 1\nend\n", "class A\n  def soma(a)\n    a + 1\n  end\nend\n"),
    "a.cpp": ("int A::soma(int a) {\n  return a;\n}\n", "int A::soma(int a) {\n  return a + 1;\n}\n", "int A::soma(int a) {\n  return a + 1;\n}\n"),
    "a.swift": ("class A {\n    func soma(a: Int) -> Int {\n        return a\n    }\n}\n", "func soma(a: Int) -> Int {\n    return a + 1\n}\n", "class A {\n    func soma(a: Int) -> Int {\n        return a + 1\n    }\n}\n"),
    "a.dart": ("class A {\n  int soma(int a) => a;\n}\n", "int soma(int a) => a + 1;\n", "class A {\n  int soma(int a) => a + 1;\n}\n"),
}


@pytest.mark.parametrize("path", LANGUAGES)
def test_the_function_takes_the_place_of_its_own(path):
    before, code, after = LANGUAGES[path]
    changed, change = apply_answer.replaced(path, before, code)
    assert changed == after and change.names in {("soma",), ("Soma",)} and change.left_out == ()


def test_a_new_helper_goes_after_the_function_and_the_rest_is_named():
    code = "import { teto } from \"./teto\";\n\nexport function abater(v: number, p: number): number {\n  return teto(menor(v, p));\n}\n\nfunction menor(v: number, p: number): number {\n  return v - p;\n}\n"
    changed, change = apply_answer.replaced("web/preco.ts", TS, code)
    assert "return teto(menor(v, p));\n}\n\nfunction menor(v: number, p: number): number {\n  return v - p;\n}\n\nexport class Loja" in changed and "// aplica o desconto\nexport function abater" in changed
    assert change.names == ("abater", "menor") and change.left_out == ('import { teto } from "./teto";',)


@pytest.mark.parametrize("code, reason", [
    ("export function abater(v: number): number {\n  // ...\n  return 1;\n}\n", "abreviado"), ("export function abater(v: number): number {\n  // resto do código\n}\n", "abreviado"), ("function abater(v) {\n  /* existing code */\n  return 1;\n}\n", "abreviado"),
    ("export function outra(): number {\n  return 1;\n}\n", "Nenhuma função"), ("abater(10, 150);\n", "não tem uma função inteira"), ("total(): number {\n  return 1;\n", "não tem uma função inteira"),
])
def test_what_leaves_a_doubt_is_refused(code, reason):
    with pytest.raises(ValueError, match=reason):
        apply_answer.replaced("web/preco.ts", TS, code)


def test_two_functions_with_the_name_are_refused_unless_the_class_tells():
    text = "class A {\n  total(): number {\n    return 1;\n  }\n}\nclass B {\n  total(): number {\n    return 2;\n  }\n}\n"
    with pytest.raises(ValueError, match="tem 2 funções"):
        apply_answer.replaced("a.ts", text, "total(): number {\n  return 3;\n}\n")
    changed, _ = apply_answer.replaced("a.ts", text, "class B {\n  total(): number {\n    return 3;\n  }\n}\n")
    assert "return 1;" in changed and "return 3;" in changed and "return 2;" not in changed


def test_the_journey_shows_the_diff_writes_and_goes_back(tmp_path, monkeypatch, capsys):
    made = console(tmp_path, monkeypatch, files={**FILES, "web/preco.ts": TS.replace("\n", "\r\n")})
    target = tmp_path / "repo/web/preco.ts"
    before = target.read_bytes()
    assert before.count(b"\r\n") > 5 and "Para trocar a função em web/preco.ts, escreva aplique isso" in " ".join(capsys.readouterr().out.split())
    made.session.execute("aplique isso")
    out = capsys.readouterr().out
    assert "+  return Math.max(0, v - v * p / 100);" in out and "Nenhum teste rodou" in out and any("No test runs on this code" in question for question in made.typed)
    assert target.read_bytes() == before.replace(b"return v - v * p / 100;", b"return Math.max(0, v - v * p / 100);") and len(made.sent) == 1
    made.session.execute("desfaça")
    assert target.read_bytes() == before and "De volta ao que era antes: web/preco.ts" in capsys.readouterr().out


@pytest.mark.parametrize("endings", [("\r\n", "\n"), ("\r",), ("\n", "\r\n", "\r")])
def test_mixed_newlines_and_missing_final_newline_survive_apply_and_undo(tmp_path, monkeypatch, endings):
    made = console(tmp_path, monkeypatch)
    target = tmp_path / "repo/web/preco.ts"
    rows = TS.rstrip("\n").split("\n")
    content = "".join(row + endings[i % len(endings)] for i, row in enumerate(rows[:-1])) + rows[-1]
    before = content.encode("utf-8-sig")
    target.write_bytes(before)
    made.session.execute("aplique isso")
    assert target.read_bytes() == before.replace(b"return v - v * p / 100;", b"return Math.max(0, v - v * p / 100);")
    made.session.execute("desfaça")
    assert target.read_bytes() == before


@pytest.mark.parametrize("eof", ["", "\r\n"])
def test_growing_a_function_and_inserting_another_keep_surrounding_lines(eof):
    prefix = "// licença\n// domínio\r\n"
    suffix = "// registro\nconst chave = 4;" + eof
    before = prefix + "function a() { return 1; }\r\n" + suffix
    change = "function a() {\n  return 2;\n}\nfunction b() { return 3; }"
    changed, _ = apply_answer.replaced("a.js", before, change, allow_insert=True)
    assert changed == prefix + "function a() {\r\n  return 2;\r\n}\r\n\r\nfunction b() { return 3; }\r\n" + suffix


def test_appending_without_a_final_newline_keeps_the_same_convention():
    before = "// nome\r\nconst a = 0;"
    changed, _ = apply_answer.replaced("a.js", before, "function b() { return 1; }", allow_insert=True)
    assert changed == before + "\r\n\r\nfunction b() { return 1; }"


def test_a_new_blank_line_does_not_merge_a_cr_and_an_lf():
    before = "function a() {\r  return 1;\n}\n"
    change = "function a() {\n\n  return 2;\n}"
    changed, _ = apply_answer.replaced("a.js", before, change)
    assert changed.splitlines() == change.splitlines()


def test_without_the_word_yes_nothing_is_written(tmp_path, monkeypatch):
    made = console(tmp_path, monkeypatch, question="o que faz abater() em web/preco.ts?")
    monkeypatch.setattr(apply_answer.console_ui, "agreed", lambda *_: False)
    with pytest.raises(Cancelled):
        made.session.execute("aplique o código 1 em web/preco.ts")
    assert (tmp_path / "repo/web/preco.ts").read_text(encoding="utf-8") == TS and made.session.applied_code is None


def test_a_function_that_changed_after_the_commit_is_not_overwritten(tmp_path, monkeypatch, capsys):
    made, target = console(tmp_path, monkeypatch), tmp_path / "repo/web/preco.ts"
    mine = TS.replace("v - v * p / 100", "v - v * p / 200")
    target.write_text(mine, encoding="utf-8")
    made.session.execute("aplique isso")
    assert "abater mudou em web/preco.ts depois do commit" in capsys.readouterr().out and target.read_text(encoding="utf-8") == mine
    target.write_text(TS.replace("return 3;", "return 4;"), encoding="utf-8")  # another function is no obstacle, and keeps its edit
    made.session.execute("aplique isso")
    assert "return 4;" in target.read_text(encoding="utf-8") and "Math.max" in target.read_text(encoding="utf-8")


def test_spaces_inside_a_multiline_string_are_a_local_edit(tmp_path, monkeypatch):
    before = "export function label() {\n  return `uma\nlinha`;\n}\n"
    answer = "Em `label.ts`:\n```ts\nexport function label() { return 'texto'; }\n```"
    made = console(tmp_path, monkeypatch, answer=answer, files={"label.ts": before}, question="corrija label.ts")
    target = tmp_path / "repo/label.ts"
    mine = before.replace("uma\n", "uma  \n").encode()
    target.write_bytes(mine)
    made.session.execute("aplique isso")
    assert target.read_bytes() == mine and made.session.applied_code is None


@pytest.mark.parametrize("path, first, second", [
    ("a.ts", "class A {\n  total() { return 1; }\n}\n", "class B {\n  total() { return 2; }\n}\n"),
    ("a.go", "func (a A) total() int { return 1 }\n", "func (b B) total() int { return 2 }\n"),
    ("A.java", "class A {\n  int total() { return 1; }\n}\n", "class B {\n  int total() { return 2; }\n}\n"),
], ids=["typescript", "go", "java"])
def test_a_local_edit_to_another_owners_method_is_preserved(tmp_path, monkeypatch, path, first, second):
    prefix = "package loja\n" if path.endswith(".go") else ""
    new, mine = first.replace("1", "3"), second.replace("2", "4")
    answer = f"Em `{path}`:\n```{path.split('.')[-1]}\n{new}```"
    made = console(tmp_path, monkeypatch, answer=answer, files={path: prefix + first + second},
                   question=f"corrija o desconto em {path}")
    target = tmp_path / "repo" / path
    target.write_bytes((prefix + first + mine).encode())
    made.session.execute("aplique isso")
    assert target.read_bytes() == (prefix + new + mine).encode()
    made.session.execute("desfaça")
    assert target.read_bytes() == (prefix + first + mine).encode()
    target.write_bytes((prefix + first.replace("1", "6") + mine).encode())
    planned = apply_answer.plan(made.session)
    assert not planned.files and "total mudou" in planned.refused[0][1]


@pytest.mark.parametrize("removed", [
    "class B {\n  int total() { return 4; }\n}\n",
    "  int total(int n) { return n; }\n",
], ids=["other-class", "overload"])
def test_removing_a_possible_target_does_not_make_an_ambiguous_answer_safe(tmp_path, monkeypatch, removed):
    remaining = "class A {\n  int total() { return 1; }\n}\n"
    original = removed + remaining if removed.startswith("class") else remaining.replace("{\n", "{\n" + removed)
    answer = "Em `A.java`:\n```java\nint total() { return 3; }\n```"
    made = console(tmp_path, monkeypatch, answer=answer, files={"A.java": original}, question="corrija A.java")
    target = tmp_path / "repo/A.java"
    target.write_bytes(remaining.encode())
    planned = apply_answer.plan(made.session)
    assert not planned.files and "total mudou" in planned.refused[0][1]
    assert target.read_bytes() == remaining.encode()


def test_undo_never_deletes_a_later_edit(tmp_path, monkeypatch):
    made, target = console(tmp_path, monkeypatch), tmp_path / "repo/web/preco.ts"
    made.session.execute("aplique isso")
    target.write_text(target.read_text(encoding="utf-8") + "// minha linha\n", encoding="utf-8")
    with pytest.raises(ValueError, match="desfazer apagaria essa mudança"):
        made.session.execute("desfaça")
    assert "// minha linha" in target.read_text(encoding="utf-8")


def test_a_change_while_the_question_waits_stops_the_write(tmp_path, monkeypatch):
    made, target = console(tmp_path, monkeypatch), tmp_path / "repo/web/preco.ts"
    monkeypatch.setattr(apply_answer.console_ui, "agreed", lambda *_: target.write_text(TS + "// outro programa\n", encoding="utf-8") or True)
    with pytest.raises(ValueError, match="mudou agora há pouco"):
        made.session.execute("aplique isso")
    assert target.read_text(encoding="utf-8") == TS + "// outro programa\n"


def test_a_write_that_fails_leaves_the_files_as_they_were(tmp_path, monkeypatch):
    made, target = console(tmp_path, monkeypatch), tmp_path / "repo/web/preco.ts"

    def broken(action):
        target.write_bytes(b"metade")
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(apply_answer, "when_free", broken)
    with pytest.raises(OSError):
        made.session.execute("aplique isso")
    assert target.read_text(encoding="utf-8") == TS and made.session.applied_code is None


def test_python_stays_a_patch_with_tests(tmp_path, monkeypatch):
    made = Console(tmp_path, monkeypatch, FILES, ["```python\ndef total(itens):\n    return 1\n```"] * 3, typed="")
    made.session.execute("tem bug em total() de loja/preco.py?")
    assert apply_answer.plan(made.session) is None
    with pytest.raises(Cancelled):
        made.session.execute("aplique isso")  # the patch request asks before it goes
    assert len(made.sent) == 1 and "def total(itens):\n    return sum(itens)\n" == (tmp_path / "repo/loja/preco.py").read_text(encoding="utf-8")


def create_link(path, target, kind="symlink"):
    try:
        if kind == "hardlink":
            path.hardlink_to(target)
        else:
            path.symlink_to(target, target_is_directory=kind == "parent")
    except OSError as exc:
        if getattr(exc, "winerror", None) in (1, 50, 1314):
            pytest.skip(f"Windows cannot create this link: {exc}")
        raise
    if sys.platform == "win32" and kind != "hardlink" and not path.is_symlink():
        pytest.skip("Windows did not create a symbolic link")
    assert path.samefile(target)


@pytest.mark.parametrize("path", ["../fora.ts", ".git/config", "/etc/hosts", "web/nada.ts", "web/ligado.ts"])
def test_only_files_of_the_project_change(tmp_path, monkeypatch, capsys, path):
    made = console(tmp_path, monkeypatch)
    (tmp_path / "fora.ts").write_text(TS, encoding="utf-8")
    if path == "web/ligado.ts":
        create_link(tmp_path / "repo" / path, tmp_path / "fora.ts")
    made.session.execute(f"aplique o código 1 em {path}")
    assert (tmp_path / "fora.ts").read_text(encoding="utf-8") == TS and made.session.applied_code is None and len(made.sent) <= 2


def test_saving_the_code_in_a_new_folder_and_over_a_file(tmp_path, monkeypatch, capsys):
    made = console(tmp_path, monkeypatch)
    monkeypatch.chdir(tmp_path / "repo")
    made.session.execute("salve o código em web/novo/preco.ts")
    assert "Math.max" in (tmp_path / "repo/web/novo/preco.ts").read_text(encoding="utf-8")
    with pytest.raises(ValueError, match="escreva: aplique o código 1 em web/preco.ts"):
        made.session.execute("/copiar 1 web/preco.ts")
    with pytest.raises(ValueError, match="já existe|already exists"):
        made.session.execute("/copiar 1 loja/preco.py")
    assert (tmp_path / "repo/web/preco.ts").read_text(encoding="utf-8") == TS


def test_the_offer_comes_once_and_only_with_a_place(tmp_path, monkeypatch, capsys):
    made = console(tmp_path, monkeypatch, answer=FIX)
    made.session.execute("e agora, o que muda?")
    assert capsys.readouterr().out.count("escreva aplique isso") == 1
    (tmp_path / "b").mkdir()
    other = Console(tmp_path / "b", monkeypatch, FILES, ["```ts\nconsole.log(1);\n```"])
    other.session.execute("o que faz abater() em web/preco.ts?")
    assert "aplique isso" not in capsys.readouterr().out


@pytest.mark.parametrize("answer, expected", [
    ("Veja `web/a.ts`:\n\n```typescript\nx\n```\nE em web/b.test.ts\n~~~\ny\n~~~\n", [(".ts", "x\n", "web/a.ts"), ("", "y\n", "web/b.test.ts")]), ("```c#\nz\n```", [(".cs", "z\n", "")]), ("sem código", []),
    ("```ts\naberto", [(".ts", "aberto\n", "")]),
    ("```ts\naberto\n", [(".ts", "aberto\n", "")]),
    ("```ts\naberto\n\n", [(".ts", "aberto\n\n", "")]),
])
def test_the_blocks_keep_the_numbers_of_the_answer(answer, expected):
    assert apply_answer._blocks(answer) == expected


def test_hostile_code_is_fast():
    import time
    started = time.perf_counter()
    for piece in ("//", "// ...", "function f() {", "{", "abater(", "/*", "\n", " " * 50, "a.b/"):
        code = piece * 4000
        with pytest.raises(ValueError):
            apply_answer.replaced("web/preco.ts", TS, code + "\n")
        apply_answer._blocks((piece + "\n```ts\n") * 300)
    assert apply_answer._blocks("@user+" * 20_000 + " web/preco.ts:\n```ts\nx\n```") == [(".ts", "x\n", "web/preco.ts")]
    assert time.perf_counter() - started < 8


def test_git_sees_only_the_change(tmp_path, monkeypatch):
    fixture_repository(tmp_path / "x", {"a.py": ""}, "Base")  # Git is there
    made = console(tmp_path, monkeypatch)
    made.session.execute("aplique isso")
    stat = subprocess.run(["git", "-C", str(tmp_path / "repo"), "diff", "--numstat"], capture_output=True, text=True, check=True).stdout
    assert stat.split() == ["1", "1", "web/preco.ts"] and isinstance(made.session, terminal.Session)
