"""A new function needs an unambiguous destination and the same confirmation and undo as a replacement."""
import os
import subprocess

import pytest

from anaconda_harness import apply_answer, i18n, question_focus, terminal
from anaconda_harness.display import Cancelled
from anaconda_harness.experiment_data import fixture_repository
from tests.test_apply_answer import FILES, FIX, TS, console


ADD = "export function dobro(n: number): number {\n  return n * 2;\n}\n"
ANSWER = "Em `web/preco.ts`:\n\n```typescript\n" + ADD + "```"


@pytest.mark.parametrize("lang, apply, undo, hint", [
    ("pt", "aplique isso", "desfaça", "Para inserir"),
    ("en", "apply this", "undo", "To insert"),
])
def test_one_new_function_diff_confirm_undo(tmp_path, monkeypatch, capsys, lang, apply, undo, hint):
    files = {**FILES, "web/preco.ts": "\ufeff" + TS.replace("\n", "\r\n")}
    with i18n.using(lang):
        made = console(tmp_path, monkeypatch, answer=ANSWER, files=files, typed="yes" if lang == "en" else "sim")
        target = tmp_path / "repo/web/preco.ts"
        before = target.read_bytes()
        assert hint in capsys.readouterr().out
        made.session.execute(apply)
        assert "+export function dobro" in capsys.readouterr().out
        assert target.read_bytes() == before + ("\n" + ADD).replace("\n", "\r\n").encode()
        assert len(made.sent) == 1 and made.typed
        made.session.execute(undo)
        assert target.read_bytes() == before


def test_a_unique_source_and_an_explicit_target(tmp_path, monkeypatch):
    made = console(tmp_path, monkeypatch, answer="```ts\n" + ADD + "```", files={"web/preco.ts": TS})
    assert set(apply_answer.plan(made.session).files) == {"web/preco.ts"}
    monkeypatch.setattr(apply_answer.console_ui, "agreed", lambda *_: False)
    with pytest.raises(Cancelled):
        made.session.execute("apply code 1 to web/preco.ts")
    assert (tmp_path / "repo/web/preco.ts").read_text() == TS and made.session.applied_code is None


def test_ambiguous_destination_needs_the_file(tmp_path, monkeypatch, capsys):
    made = console(tmp_path, monkeypatch, answer="```ts\n" + ADD + "```", question="compare web/preco.ts e web/taxa.ts")
    assert {"web/preco.ts", "web/taxa.ts"} <= set(made.session.chat.context.paths)
    capsys.readouterr()
    with i18n.using("en"):
        made.session.execute("apply this")
    assert "apply code 1 to" in " ".join(capsys.readouterr().out.split())
    assert made.session.applied_code is None
    made.session.execute("aplique o código 1 em web/taxa.ts")
    assert (tmp_path / "repo/web/taxa.ts").read_text().endswith("\n\n" + ADD)
    assert (tmp_path / "repo/web/preco.ts").read_text() == TS


@pytest.mark.parametrize("quote, spelling", [
    ("`", "./projeto com espaço/web/preço.ts:4:7"),
    ("`", "projeto com espaço/web/preço.ts#L4-L7"),
    ('"', r".\projeto com espaço\web\preço.ts"),
    ("'", "projeto com espaço/web/preço.ts:4"),
])
@pytest.mark.parametrize("answer", [FIX, ANSWER], ids=["replace", "insert"])
def test_a_quoted_path_is_not_shortened_to_another_file(tmp_path, monkeypatch, quote, spelling, answer):
    path, other = "projeto com espaço/web/preço.ts", "espaço/web/preço.ts"
    block = answer[answer.index("```"):]
    made = console(tmp_path, monkeypatch, answer=f"Em {quote}{spelling}{quote}:\n\n{block}",
                   files={path: TS, other: TS}, question=f'compare "{path}" e "{other}"')
    assert {path, other} <= set(made.session.chat.context.paths)
    assert set(apply_answer.plan(made.session).files) == {path}
    target, untouched = (tmp_path / "repo" / name for name in (path, other))
    made.session.execute("aplique isso")
    assert target.read_bytes() != TS.encode() and untouched.read_bytes() == TS.encode()
    made.session.execute("desfaça")
    assert target.read_bytes() == untouched.read_bytes() == TS.encode()


@pytest.mark.parametrize("reference", [
    "`outro projeto/web/preco.ts`", r'"X:\Meu Projeto\web\preco.ts"', "../web/preco.ts", "/web/preco.ts",
])
def test_a_missing_reference_does_not_redirect_a_replacement(tmp_path, monkeypatch, capsys, reference):
    made = console(tmp_path, monkeypatch, answer=FIX.replace("web/preco.ts:5", reference), files={"web/preco.ts": TS})
    capsys.readouterr()
    with i18n.using("en"):
        made.session.execute("apply this")
    assert (tmp_path / "repo/web/preco.ts").read_bytes() == TS.encode() and len(made.sent) == 1
    assert "apply code 1 to" in " ".join(capsys.readouterr().out.split())
    made.session.execute("aplique o código 1 em web/preco.ts")
    assert (tmp_path / "repo/web/preco.ts").read_bytes() != TS.encode()


def test_a_refused_citation_in_a_mixed_project_stays_local(tmp_path, monkeypatch, capsys):
    made = console(tmp_path, monkeypatch, answer=FIX.replace("web/preco.ts:5", "`outro/preco.ts`"),
                   question="compare web/preco.ts e loja/preco.py")
    assert {"web/preco.ts", "loja/preco.py"} <= set(made.session.chat.context.paths)
    capsys.readouterr()
    with i18n.using("pt"):
        made.session.execute("aplique isso")
    assert "aplique o código 1 em" in " ".join(capsys.readouterr().out.split())
    assert made.session.applied_code is None and len(made.sent) == 1


@pytest.mark.parametrize("path, before, code, owner", [
    ("a.ts", TS, "dobro(n: number) { return n * 2; }", "Loja"),
    ("a.js", "const k = 2;", "const dobro = n => n * k;", ""),
    ("a.c", "#include <stdlib.h>\n", "int dobro(int n) { return n * 2; }", ""),
    ("A.java", "class A {\n    int a() { return 1; }\n}\n", "int dobro(int n) { return n * 2; }", "A"),
    ("a.go", "package a\n", "func (x *A) dobro(n int) int { return n * 2 }", "A"),
    ("a.rs", "impl A {\n    fn a(&self) {}\n}\n", "impl A {\n    fn dobro(&self, n: i32) -> i32 { n * 2 }\n}", "A"),
    ("a.php", "<?php\nclass A {\n    public function a() {}\n}\n", "public function dobro($n) { return $n * 2; }", "A"),
    ("a.rb", "# Ruby\n", "def dobro(n)\n  n * 2\nend", ""),
])
def test_new_functions_keep_their_scope_and_final_newline(path, before, code, owner):
    text, change = apply_answer.replaced(path, before, code, allow_insert=True)
    assert [(d.owner, d.leaf) for d in question_focus.definitions(path, text) if d.leaf == "dobro"] == [(owner, "dobro")]
    assert text.endswith("\n") == before.endswith("\n") and change.names == ("dobro",)


@pytest.mark.parametrize("path, before, code, expected", [
    ("a.ts", "export class A {\n}\n", "total() { return 3; }", "  total() { return 3; }"),
    ("a.ts", "export class A {\n    price = 2;\n}\n", "total() { return this.price; }", "    total() { return this.price; }"),
    ("A.java", "class A\n{\n}", "int total() { return 3; }", "    int total() { return 3; }"),
    ("A.cs", "class A {\n\tprivate int x;\n}", "public int Total() { return x; }", "\tpublic int Total() { return x; }"),
    ("a.php", "<?php\nclass A {\n}\n", "public function total() { return 3; }", "    public function total() { return 3; }"),
])
def test_add_the_first_method_before_a_standalone_closing_brace(path, before, code, expected):
    changed, _ = apply_answer.replaced(path, before, code, allow_insert=True)
    assert expected in changed.splitlines()
    assert changed.endswith("\n") == before.endswith("\n")
    assert [d.owner for d in question_focus.definitions(path, changed)] == ["A"]


@pytest.mark.parametrize("before", [
    "class A {\n  a() {}\n}\nclass A {\n}\n",
    "class A { a = 1; }\n",
    "interface A {\n}\n",
    "class A {\n    a = { nested: 1 }; }\n",
])
def test_no_method_without_one_clear_class_body(before):
    with pytest.raises(ValueError):
        apply_answer.replaced("a.ts", before, "class A {\n  total() { return 3; }\n}", allow_insert=True)


@pytest.mark.parametrize("path, before, code", [
    ("a.ts", "class A {\n  total() { return 2; }\n}\n", "function total() { return 3; }"),
    ("a.go", "package a\nfunc (x A) total() int { return 2 }\n", "func total() int { return 3 }"),
    ("a.rs", "impl A {\n    fn total(&self) -> i32 { 2 }\n}\n", "fn total() -> i32 { 3 }"),
])
def test_a_free_function_and_a_method_with_the_same_name_are_distinct(path, before, code):
    changed, change = apply_answer.replaced(path, before, code, allow_insert=True)
    assert changed.startswith(before) and code in changed and change.inserts
    assert [d.owner for d in question_focus.definitions(path, changed)] == ["A", ""]


def script_plan(tmp_path, text, code, suffix="ts"):
    repo, path = tmp_path / "repo", "src/shop." + suffix
    fixture_repository(repo, {path: text}, "script")
    session = terminal.Session(repo=repo, data_dir=tmp_path / "profile", last_answer=f"```{suffix}\n{code}\n```")
    result = apply_answer.plan(session, 1, path)
    assert (repo / path).read_text() == text
    return result


@pytest.mark.parametrize("suffix, text, code", [
    ("go", "package shop\n", "func dobro(x int) int { return x + }"),
    ("rs", "const X: i32 = 3;\n", "fn dobro(x: i32) -> i32 { x + }"),
    ("java", "class Shop {\n}\n", "int dobro(int x) { return x + ; }"),
])
def test_a_new_function_with_invalid_syntax_is_not_offered_for_writing(tmp_path, suffix, text, code):
    result = script_plan(tmp_path, text, code, suffix)
    assert not result.files and "sintaxe" in result.refused[0][1]


@pytest.mark.parametrize("declaration", [
    'import dobro "fmt"', 'import ("fmt"\n dobro "io")', "const dobro = 4", "type dobro = int",
    "var (\n outro, dobro int\n)", "type dobro struct { n int }",
])
def test_new_go_function_cannot_shadow_a_file_binding(tmp_path, declaration):
    result = script_plan(tmp_path, f"package shop\n{declaration}\n", "func dobro(x int) int { return x * 2 }", "go")
    assert not result.files and "nome único" in result.refused[0][1]


@pytest.mark.parametrize("field", ["preco, dobro int", "dobro", "*dobro", "mod.dobro", "dobro[int]"])
def test_new_go_method_cannot_hide_a_field_of_its_receiver(tmp_path, field):
    result = script_plan(tmp_path, f"package shop\ntype Shop struct {{ {field} }}\n",
                         "func (s *Shop) dobro(x int) int { return x * 2 }", "go")
    assert not result.files and "nome único" in result.refused[0][1]


@pytest.mark.parametrize("declaration", [
    "const dobro: i32 = 3;", "static dobro: i32 = 3;", "struct dobro;", "struct dobro(i32);",
    "use store::{preco as dobro, venda};", "use calculation::dobro;",
])
def test_new_rust_function_cannot_shadow_a_binding_in_its_module(tmp_path, declaration):
    result = script_plan(tmp_path, declaration + "\n", "fn dobro(x: i32) -> i32 { x * 2 }", "rs")
    assert not result.files and "nome único" in result.refused[0][1]


def test_inherent_rust_method_cannot_land_in_a_trait_implementation(tmp_path):
    before = "impl Price for A {\n    fn price(&self) -> i32 { 2 }\n}\n"
    result = script_plan(tmp_path, before, "impl A {\n    fn dobro(&self) {}\n}", "rs")
    assert not result.files and result.refused


@pytest.mark.parametrize("receiver", ["&self", "&'a mut self", "self: Box<Self>"])
def test_multiline_rust_receiver_is_not_a_free_function(tmp_path, receiver):
    source = "struct A;\nimpl A {\n    fn value(&self) -> i32 { 1 }\n}\n"
    params = "<'a>" if "'a" in receiver else ""
    code = f"fn dobro{params}(\n    {receiver},\n) -> i32 {{ self.value() * 2 }}"
    result = script_plan(tmp_path, source, code, "rs")
    assert result.changes[0].inserted == (("A", "dobro"),)
    assert result.files["src/shop.rs"][1].endswith("}\n}\n")


def test_rust_module_paths_and_comments_do_not_make_a_receiver(tmp_path):
    source = "struct A;\nimpl A {\n    fn value(&self) -> i32 { 1 }\n}\n"
    code = "fn dobro(/* (self) */ x: i32) -> i32 { self::value(x) * 2 }"
    result = script_plan(tmp_path, source, code, "rs")
    assert result.changes[0].inserted == (("", "dobro"),)
    assert result.files["src/shop.rs"][1].endswith(code + "\n")


@pytest.mark.parametrize("suffix, text, code", [
    ("java", "class Shop {\n    int dobro;\n}\n", "int dobro() { return dobro * 2; }"),
    ("go", "package a\nfunc value() int { dobro := 3; return dobro }\n", "func dobro() int { return 4 }"),
    ("go", "package a\ntype A struct { dobro int }\ntype B struct {}\n", "func (b B) dobro() int { return 3 }"),
    ("rs", "type dobro = i32;\n", "fn dobro(n: i32) -> i32 { 2 * n }"),
    ("rs", "struct A;\nimpl A {\n    fn valor(&self) {}\n}\n", "impl A {\n    fn dobro(&self) {}\n}"),
])
def test_new_function_can_share_a_name_in_a_different_scope_or_namespace(tmp_path, suffix, text, code):
    result = script_plan(tmp_path, text, code, suffix)
    assert result.files and not result.refused and result.changes[0].inserts


@pytest.mark.parametrize("text", [
    "import { price as dobro } from './catalog';\n",
    "import {\n  dobro,\n  other,\n} from './catalog';\n",
    "import dobro from './catalog';\n",
    "import * as dobro from './catalog';\n",
    "const n = 1, dobro = 2;\n",
    "let n = 1; const dobro = n + 1;\n",
    "const { price: dobro = 1 } = shop;\n",
    "const [, dobro] = fields;\n",
    "const { dobro } = require('./catalog');\n",
    "const price = 3; function dobro() { return price; }\n",
])
def test_new_functions_cannot_redeclare_a_script_binding(tmp_path, text):
    result = script_plan(tmp_path, text, ADD)
    assert not result.files and "nome" in result.refused[0][1]


@pytest.mark.parametrize("field", ["dobro = 1;", "private dobro?: number;", "'dobro' = 1;", "['dobro'] = 1;"])
def test_a_new_method_cannot_replace_an_existing_field(tmp_path, field):
    result = script_plan(tmp_path, "class Shop {\n  " + field + "\n  open() {}\n}\n", "dobro() { return 2; }")
    assert not result.files and "nome" in result.refused[0][1]


@pytest.mark.parametrize("suffix, text, code", [
    ("ts", "import { dobro as two } from './catalog';\n", ADD),
    ("ts", "const { dobro: two } = shop;\n", ADD),
    ("js", "function local() { const dobro = 1; }\n", "function dobro() { return 3; }"),
    ("js", "function local() {\n  const dobro = 1;\n}\n", "function dobro() { return 3; }"),
    ("js", "export const view = <p>dobro</p>;\n", "function dobro() { return 3; }"),
    ("jsx", "export const view = <p>dobro</p>;\n", "function dobro() { return 3; }"),
    ("tsx", "const value = dobro(2);\n", ADD),
    ("ts", "class Shop {\n  price = 2;\n}\nclass List {\n  dobro = 3;\n}\n",
     "class Shop {\n  dobro() { return this.price * 2; }\n}"),
])
def test_references_and_other_scopes_do_not_block_new_names(tmp_path, suffix, text, code):
    result = script_plan(tmp_path, text, code, suffix)
    assert result.files and not result.refused


def test_an_invalid_new_body_never_reaches_the_confirmation(tmp_path):
    result = script_plan(tmp_path, "const value = 1;\n", "function dobro() { return value + ; }")
    assert not result.files and "sintaxe" in result.refused[0][1]


def test_missing_parser_does_not_turn_into_approval(tmp_path, monkeypatch):
    from anaconda_harness import typescript_context
    monkeypatch.setattr(typescript_context, "_parser_path", lambda repo: None)
    result = script_plan(tmp_path, "const value = 1;\n", ADD)
    assert not result.files and "parser" in result.refused[0][1]


def test_only_the_verdict_for_the_same_source_and_names_can_be_reused(tmp_path, monkeypatch):
    from anaconda_harness import git_cache, processes, typescript_context
    calls, capture = [], processes.capture

    def counted(*args, **kwargs):
        calls.append(1)
        return capture(*args, **kwargs)

    monkeypatch.setattr(processes, "capture", counted)
    cache = git_cache.GitCache()
    repo = tmp_path / "repo"
    with git_cache.during(cache):
        for _ in range(2):
            assert typescript_context.insertion_status(repo, ".ts", ADD, [("", "dobro")]) == "ok"
        assert typescript_context.insertion_status(repo, ".ts", ADD, [("", "outra")]) == "conflict"
        assert typescript_context.insertion_status(repo, ".ts", ADD * 2, [("", "dobro")]) == "conflict"
        assert len(calls) == 3 and "dobro" not in repr(cache.answers)


def test_several_new_helpers_stay_in_answer_order_between_adjacent_replacements():
    before = "function a() { return 1; }\nfunction b() { return 2; }\n"
    code = "\n".join("function " + name + "() { return 3; }" for name in ("a", "x", "y", "b"))
    changed, _ = apply_answer.replaced("x.js", before, code)
    assert changed.replace("\n\n", "\n") == code + "\n"


@pytest.mark.parametrize("text, code", [
    (TS + "class B {\n  x() {}\n}\n", "dobro(n: number) { return n * 2; }"),
    (TS, "class Unknown {\n  dobro() {}\n}"),
    (TS, "function dobro() { return 2;"),
    (TS, "function dobro() { /* ... */ }"),
    (TS, ADD + ADD),
    ("export const dobro = 3;\n", ADD),
    (TS, "function dobro() {} function other() {}"),
    ("function a() {} const keep = 2;\n", "function a() { return 1; }"),
])
def test_unclear_insertions_are_refused(text, code):
    with pytest.raises(ValueError):
        apply_answer.replaced("x.ts", text, code, allow_insert=True)


def test_a_mismatched_language_is_never_appended(tmp_path, monkeypatch):
    made = console(tmp_path, monkeypatch, answer="```java\nint dobro(int n) { return n * 2; }\n```")
    assert not apply_answer.plan(made.session, 1, "web/preco.ts").files


def test_an_open_fence_is_not_an_instruction_to_write(tmp_path, monkeypatch):
    made = console(tmp_path, monkeypatch, answer=ANSWER[:-3])
    assert not apply_answer.plan(made.session, 1, "web/preco.ts").files


def test_deleting_a_function_after_the_commit_does_not_turn_replacement_into_insertion(tmp_path, monkeypatch):
    made = console(tmp_path, monkeypatch)
    target = tmp_path / "repo/web/preco.ts"
    target.write_text(TS[TS.index("export class"):])
    planned = apply_answer.plan(made.session)
    assert not planned.files and "abater mudou" in planned.refused[0][1]


@pytest.mark.parametrize("switch", ["commit", "repo"])
def test_the_same_bytes_in_another_revision_do_not_reuse_a_preview(tmp_path, monkeypatch, switch):
    made = console(tmp_path, monkeypatch, answer=ANSWER)
    root = tmp_path / "repo"
    other = tmp_path / "other"
    fixture_repository(other, FILES, "other")
    before = (root / "web/preco.ts").read_bytes()

    def approve(_):
        if switch == "commit":
            subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@localhost",
                            "commit", "--quiet", "--allow-empty", "-m", "elsewhere"], cwd=root, check=True)
        else:
            made.session.repo = other
        return True

    monkeypatch.setattr(apply_answer.console_ui, "agreed", approve)
    with pytest.raises(ValueError, match="prévia"):
        made.session.execute("aplique isso")
    assert all((repo / "web/preco.ts").read_bytes() == before for repo in (root, other))
    assert made.session.applied_code is None


def test_undo_cannot_change_the_previous_project_from_another_repo(tmp_path, monkeypatch):
    made = console(tmp_path, monkeypatch, answer=ANSWER)
    root, other = tmp_path / "repo", tmp_path / "other"
    fixture_repository(other, FILES, "other")
    made.session.execute("aplique isso")
    made.session.execute(f'/repo "{other}"')
    with pytest.raises(ValueError, match="repositório"):
        made.session.execute("undo")
    assert "dobro" in (root / "web/preco.ts").read_text()
    made.session.execute(f'/repo "{root}"')
    made.session.execute("undo")
    assert (root / "web/preco.ts").read_text() == TS


def test_two_versions_require_a_block_number_before_either_can_be_written(tmp_path, monkeypatch):
    made = console(tmp_path, monkeypatch, answer=ANSWER + "\n" + ANSWER.replace("* 2", "* 3"))
    proposed = apply_answer.plan(made.session)
    assert not proposed.files and not proposed.changes and "mais de uma versão" in proposed.refused[0][1]
    made.session.execute("aplique o código 2 em web/preco.ts")
    assert "n * 3" in (tmp_path / "repo/web/preco.ts").read_text()


@pytest.mark.parametrize("existing", [True, False])
def test_two_classes_may_receive_their_own_method_with_the_same_name(tmp_path, existing):
    original = "  total() { return 0; }\n" if existing else ""
    text = "".join(f"class {owner} {{\n{original}}}\n" for owner in ("A", "B"))
    answer = "".join(f"```ts\nclass {owner} {{\n  total() {{ return {number}; }}\n}}\n```\n"
                     for number, owner in enumerate(("A", "B"), 1))
    repo = tmp_path / "repo"
    fixture_repository(repo, {"shop.ts": text}, "owners")
    session = terminal.Session(repo=repo, data_dir=tmp_path / "profile", last_answer=answer)
    proposed = apply_answer.plan(session, path="shop.ts")
    assert not proposed.refused and len(proposed.changes) == 2
    apply_answer.write(session, repo, proposed)
    assert (repo / "shop.ts").read_text() == (
        "class A {\n  total() { return 1; }\n}\nclass B {\n  total() { return 2; }\n}\n")
    assert apply_answer.undo(session) and (repo / "shop.ts").read_text() == text


def test_a_later_block_cannot_break_the_file_after_a_checked_insertion(tmp_path):
    repo = tmp_path / "repo"
    text = "export function original() { return 1; }\n"
    fixture_repository(repo, {"shop.ts": text}, "many")
    answer = (f"```ts\n{ADD}```\n"
              "```ts\nexport function original() { return 2 + ; }\n```\n")
    session = terminal.Session(repo=repo, data_dir=tmp_path / "profile", last_answer=answer)
    proposed = apply_answer.plan(session, path="shop.ts")
    assert proposed.refused[0][0] == 2 and "sintaxe" in proposed.refused[0][1]
    assert proposed.files["shop.ts"][1] == text + "\n" + ADD
    assert (repo / "shop.ts").read_text() == text


@pytest.mark.parametrize("interruption", [None, KeyboardInterrupt, PermissionError])
def test_failing_undo_restores_all_changes_and_can_be_retried(tmp_path, monkeypatch, interruption):
    made = console(tmp_path, monkeypatch, answer=ANSWER + "\n" + ANSWER.replace("preco.ts", "taxa.ts"),
                   question="compare web/preco.ts e web/taxa.ts")
    made.session.execute("aplique isso")
    root, before, after = made.session.applied_code
    assert len(after) == 2
    write = apply_answer._replace
    calls = 0

    def fail_second(stream, contents):
        nonlocal calls
        calls += 1
        if calls == 2:
            write(stream, b"partial")
            raise OSError("interrupted")
        if interruption and calls in (3, 4):
            write(stream, b"partial rollback")
            raise interruption
        write(stream, contents)

    monkeypatch.setattr(apply_answer, "_replace", fail_second)
    with pytest.raises((OSError, KeyboardInterrupt)) as failure:
        made.session.execute("undo")
    assert all((root / path).read_bytes() == data for path, data in after.items())
    assert str(failure.value) == "interrupted"
    made.session.execute("undo")
    assert all((root / path).read_bytes() == data for path, data in before.items())


def test_a_permanent_restore_failure_names_the_file_and_restores_the_others(tmp_path, monkeypatch):
    made = console(tmp_path, monkeypatch, answer=ANSWER + "\n" + ANSWER.replace("preco.ts", "taxa.ts"),
                   question="compare web/preco.ts e web/taxa.ts")
    plan = apply_answer.plan(made.session)
    root = tmp_path / "repo"
    assert list(plan.files) == ["web/preco.ts", "web/taxa.ts"]
    original = (root / "web/preco.ts").read_bytes()
    write = apply_answer._replace
    damaged = None

    def fail_second(stream, contents):
        nonlocal damaged
        if b"export const taxa" in contents:
            damaged = stream
        if stream is damaged:
            write(stream, b"partial")
            raise OSError("disk error")
        write(stream, contents)

    monkeypatch.setattr(apply_answer, "_replace", fail_second)
    with pytest.raises(RuntimeError) as failure:
        apply_answer.write(made.session, root, plan)
    assert (root / "web/preco.ts").read_bytes() == original
    assert "web/taxa.ts" in str(failure.value) and "web/preco.ts" not in str(failure.value)
    with i18n.using("en"):
        assert "Could not restore web/taxa.ts" in i18n.tr(str(failure.value))
    assert made.session.applied_code is None


@pytest.mark.skipif(os.name == "nt", reason="requires links")
@pytest.mark.parametrize("link", ["symlink", "parent", "hardlink"])
def test_a_link_swapped_after_the_preview_is_not_written(tmp_path, monkeypatch, link):
    made = console(tmp_path, monkeypatch, answer=ANSWER)
    root = tmp_path / "repo"
    planned = apply_answer.plan(made.session)
    assert planned.files
    path = root / "web/preco.ts"
    if link == "parent":
        path.parent.rename(tmp_path / "outside")
        path.parent.symlink_to(tmp_path / "outside", target_is_directory=True)
    else:
        path.rename(tmp_path / "other.ts")
        (path.symlink_to if link == "symlink" else path.hardlink_to)(tmp_path / "other.ts")
    with pytest.raises(ValueError):
        apply_answer.write(made.session, root, planned)
    assert path.read_text() == TS
