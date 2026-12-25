"""Exercise optional TypeScript context on committed sources without a provider."""
import hashlib
import os

import pytest

from anaconda_harness import providers
from anaconda_harness import conversation, envelope, processes, typescript_context
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.ledger import recent_attempts
from anaconda_harness.policy import ScopePolicy


@pytest.fixture
def parser_site(tmp_path, monkeypatch):
    site = tmp_path / "site-packages"
    for module in ("tree_sitter", "tree_sitter_typescript"):
        package = site / module
        package.mkdir(parents=True)
        (package / "__init__.py").touch()
    monkeypatch.setattr(typescript_context.sysconfig, "get_path", lambda name: str(site))
    return site


@pytest.mark.parametrize("relative,usable", [
    (".", False),
    ("site-packages", False),
    ("site-packages/tree_sitter", False),
    ("site-packages/tree_sitter_typescript/checkout", False),
    ("site-packages/tree_sitter/../tree_sitter", False),
    ("site-packages/unrelated", True),
])
def test_parser_path_separates_packages_from_target(parser_site, relative, usable):
    repo = parser_site.parent / relative
    repo.mkdir(parents=True, exist_ok=True)
    assert typescript_context._parser_path(repo) == (str(parser_site.resolve()) if usable else None)


def test_parser_path_rejects_linked_package(parser_site):
    repo = parser_site.parent / "repo"
    repo.mkdir()
    package = parser_site / "tree_sitter"
    target = package.rename(repo / package.name)
    try:
        package.symlink_to(target, target_is_directory=True)
    except (NotImplementedError, OSError):
        if os.name != "nt":
            pytest.skip("Symlinks indisponíveis")
        import _winapi
        try:
            _winapi.CreateJunction(str(target), str(package))
        except OSError:
            pytest.skip("Links de diretório indisponíveis")
    assert package.resolve() == target.resolve()
    assert typescript_context._parser_path(repo) is None


def _revision(tmp_path, path, source):
    repo = tmp_path / "repo"
    filler = "// comentário fora da função para exceder o orçamento\n" * 80
    commit = fixture_repository(repo, {path: source + filler, "other.ts": "export const render = () => 0;\n"},
                                "TypeScript scope")
    return conversation.Revision(repo, repo, commit, ".", tmp_path / "profile", ScopePolicy())


def test_keeps_full_file_or_budget_failure_without_parser(tmp_path, monkeypatch):
    path = "src/example.ts"
    revision = _revision(tmp_path, path, "export async function render() { return 1; }\n")
    target = conversation._question_target(f"Examine render() no arquivo `{path}`.")

    def unexpected_parser(*args, **kwargs):
        pytest.fail("The parser must run only for one explicit file with one symbol")

    monkeypatch.setattr("anaconda_harness.target_context.typescript_excerpt_variants", unexpected_parser)
    with pytest.raises(ValueError, match="excede o orçamento"):
        conversation._build_context(revision, 1024, ((path,), ()))
    # R8 fail-soft: the name absent from the searched files routes as a question naming nothing.
    unnamed = conversation._build_context(revision, 1024, ((), ()))
    assert conversation._build_context(revision, 1024, ((), ("render",))).text == unnamed.text

    monkeypatch.setattr("anaconda_harness.target_context.typescript_excerpt_variants", typescript_context.typescript_excerpt_variants)
    monkeypatch.setattr(typescript_context, "_parser_path", lambda repo: None)
    full = conversation._build_context(revision, 16_000, target)
    assert full.paths == (path,) and full.lines == ()  # Keep comments when the full-file fallback has nothing to omit.
    with pytest.raises(ValueError, match="excede o orçamento"):
        conversation._build_context(revision, 1024, target)


@pytest.mark.parametrize("suffix,source,lines", [
    (".ts", 'import type { Locale } from "./missing";\n'
            '// render("not a declaration");\n'
            'const call = () => render(0);\n'
            'export function render(value: number): string;\n'
            'export function render(value: string, locale?: Locale): string;\n'
            'export function render(value: number | string) { return String(value); }\n', (1, 4, 5, 6)),
    (".tsx", 'import type { Options } from "./missing";\r\n'
             '// 🌿 function render() {}\r\n'
             'const call = () => render({ label: "🌿" });\r\n'
             'export const render = ({ label }: Options) => (\r\n'
             '    <main>🌿 {label}</main>\r\n'
             ');\r\n', (1, 4, 5)),  # C4 omits a standalone closing parenthesis and semicolon.
    (".ts", 'export const render = async function() { return 1; };\n', (1,)),
    (".ts", 'export async function render() { return 1; }\n', (1,)),
    (".ts", 'export class Example { render() {} }\nrender();\n// render()\n', ()),
    (".ts", 'export function render() {}\nexport const render = () => 0;\n', ()),
    (".ts", 'export function render( {\n', ()),
])
def test_typescript_excerpt_from_commit(tmp_path, suffix, source, lines):
    path = "src/example" + suffix
    revision = _revision(tmp_path, path, source)
    if not typescript_context._parser_path(revision.root):
        pytest.skip("Extra typescript indisponível")
    target = conversation._question_target(f"Examine render() no arquivo `{path}`.")
    if lines:
        context = conversation._build_context(revision, 1024, target)
        assert context.paths == (path,)
        assert context.lines == lines
        assert f"@@ {path} (alvo)" in context.text and "comentário fora" not in context.text
        assert "not a declaration" not in context.text and 'const call' not in context.text
        if suffix == ".tsx":
            assert "<main>🌿 {label}</main>" in context.text
    else:
        with pytest.raises(ValueError, match="excede o orçamento"):
            conversation._build_context(revision, 1024, target)


def _declaration_text(path, source, lines):
    return envelope.framed(conversation._numbered_source("alvo", {
        "path": path, "lines": [[line, source.splitlines()[line - 1]] for line in lines]}))


def _prompt_text(revision, path, text, question, history=()):
    context = conversation.SourceContext(revision, (path,), text)
    return conversation.Prompt(conversation.ChatSettings().instructions, context,
                               conversation._messages(history, question)).text


def test_typescript_relevant_imports_select_local_names_and_keep_side_effects(tmp_path):
    path = "src/example.ts"
    source = (
        'import "./register";\n'
        'import {} from "./init";\n'
        'import { run as apply } from "./apply";\n'
        'import type * as Models from "./models";\n'
        'import { run, value, Options } from "./unused";\n'
        'export function render(x: Models.Options) { return apply(x).value; }\n'
    )
    revision = _revision(tmp_path, path, source)
    if not typescript_context._parser_path(revision.root):
        pytest.skip("Extra typescript indisponível")
    target = conversation._question_target(f"Confira render() em {path}.")
    relevant = (1, 2, 3, 4, 6)
    exact = _declaration_text(path, source, relevant)
    context = conversation._build_context(revision, len(exact.encode("utf-8")), target)

    assert context.lines == relevant and context.text == exact
    assert context.base_context is None
    all_rows = (1, 2, 3, 4, 5, 6)
    full = conversation._build_context(revision, len(_declaration_text(path, source, all_rows).encode("utf-8")), target)
    assert full.lines == all_rows
    assert full.base_context is None


def test_typescript_followup_never_drops_used_imports_to_fit(tmp_path, monkeypatch):
    path = "src/formatar.ts"
    source = (
        'import { format } from "./locale/arquivo-com-nome-comprido";\n'
        'import type { Locale } from "./shared"; export function render(value: number): string;\n'
        'export function render(value: string, locale?: Locale): string;\n'
        'export function render(value: number | string) { return format(String(value)); }\n'
    )
    revision = _revision(tmp_path, path, source)
    if not typescript_context._parser_path(revision.root):
        pytest.skip("Extra typescript indisponível")
    scope = conversation.GitScope(revision.root, revision.scope, revision.profile)
    revision = scope.revision()
    first = f"Confira render() em {path}."
    follow = "Explique quais valores são aceitos, como são convertidos e onde ficaria a formatação. 🌱"
    expanded = _declaration_text(path, source, (1, 2, 3, 4))
    base = _declaration_text(path, source, (2, 3, 4))
    first_wire = _prompt_text(revision, path, expanded, first)
    next_wire = _prompt_text(revision, path, base, follow)
    budget = len(first_wire.encode())
    assert len(next_wire.encode()) <= budget < len(_prompt_text(revision, path, expanded, follow).encode())
    assert len(_prompt_text(revision, path, base, follow, ((first, "Simulado."),)).encode()) > budget
    sent, confirms, parses = [], [], []
    capture = processes.capture

    def capture_once(argv, work, data, read, deadline, **kwargs):
        if kwargs.get("label") == "TypeScript":
            parses.append(data)
        return capture(argv, work, data, read, deadline, **kwargs)

    def complete(prompt, *_args, **_kwargs):
        sent.append(prompt)
        return "Simulado.", None

    def confirm(context):
        confirms.append(context.lines)
        return True

    monkeypatch.setattr(processes, "capture", capture_once)
    monkeypatch.setattr(providers.codex, "complete", complete)
    chat = conversation.Conversation()
    settings = conversation.ChatSettings(budget=budget)
    first_result = chat.ask(first, settings, scope, confirm=confirm)
    # Without the `format` import the declarations would omit a dependency the target calls.
    with pytest.raises(ValueError, match="excede o orçamento"):
        chat.ask(follow, settings, scope, confirm=confirm)

    assert sent == [first_wire]
    assert confirms == [(1, 2, 3, 4)]
    assert len(parses) == 1 and parses[0].startswith(source.encode())
    assert chat.history == [(first, "Simulado.")]
    assert first_result["selected"] == [path] and first_result["prompt_bytes"] == len(first_wire.encode())
    receipt, = recent_attempts(revision.profile, first_result["attempt_id"])
    assert receipt["selection_id"] == hashlib.sha256(expanded.encode()).hexdigest()


def test_typescript_jsx_declaration_fits_first_question_without_imports(tmp_path):
    path = "src/card.tsx"
    source = (
        'import type { Options } from "./components/options";\r\n'
        'export const render = ({ label }: Options) => (\r\n'
        '    <main>🌱 {label}</main>\r\n'
        ');\r\n'
    )
    revision = _revision(tmp_path, path, source)
    if not typescript_context._parser_path(revision.root):
        pytest.skip("Extra typescript indisponível")
    target = conversation._question_target(f"Confira render() em {path}.")
    budget = len(_declaration_text(path, source, (2, 3, 4)).encode())
    context = conversation._build_context(revision, budget, target)

    # C4 omits a standalone closing parenthesis and semicolon.
    assert context.paths == (path,) and context.lines == (2, 3)
    assert context.text == _declaration_text(path, source, (2, 3))
    assert context.base_context is None


@pytest.mark.parametrize("suffix", [".ts", ".tsx"])
def test_typescript_symbol_uses_exact_file_scope_on_first_question(tmp_path, monkeypatch, suffix):
    path = "src/Rotulo" + suffix
    whole_file = suffix == ".ts"
    if whole_file:
        source = "export function render() { return 'rótulo'; }\n"
        lines = ()
        monkeypatch.setattr(typescript_context, "_parser_path", lambda repo: None)
    else:
        source = (
            "export const render = () => (\r\n"
            "    <main>🌱 rótulo</main>\r\n"
            ");\r\n"
        ) + "// linha fora da declaração\r\n" * 150
        lines = (1, 2)  # Omit a standalone closing parenthesis and semicolon.
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    commit = fixture_repository(repo, {path: source, "src/outro.ts": "export const render = () => 'vizinho';\n"},
                                "Escolha de arquivo TypeScript")
    if not whole_file and not typescript_context._parser_path(repo):
        pytest.skip("Extra typescript indisponível")
    sent, previews = [], []

    def complete(prompt, *_args, **_kwargs):
        sent.append(prompt)
        return "Simulado.", None

    def confirm(context):
        previews.append(context)
        return True

    monkeypatch.setattr(providers.codex, "complete", complete)
    settings = conversation.ChatSettings(budget=2800)
    scope = conversation.GitScope(repo, path, profile)
    session = conversation.Conversation()
    result = session.ask("Explique render().", settings, scope, confirm=confirm)

    preview, = previews
    prompt, = sent
    assert result["commit"] == commit and result["selected"] == [path]
    assert result["prompt_bytes"] == len(prompt.encode()) <= settings.budget
    assert preview.paths == (path,) and preview.lines == lines and preview.text in prompt
    assert "rótulo" in prompt and "vizinho" not in prompt and "linha fora" not in prompt

    with pytest.raises(ValueError, match="src/outro.ts fica fora do escopo atual"):
        session.ask("Explique render() em src/outro.ts.", settings, scope, confirm=confirm)
    # R8 fail-soft: the unresolved name in scope `src` sends only what `src` sends for a general question.
    conversation.Conversation().ask("Explique render().", settings,
        conversation.GitScope(repo, "src", profile), confirm=confirm)
    assert len(previews) == len(sent) == 2
    assert all(p.startswith("src/") for p in previews[-1].paths)


TS_DECORATED = b"""const ARGS = ["$event"];
const OUTRO = 1;
export class A {
  @HostListener("click", ARGS)
  onClick(e: Event) {
    return e;
  }
  plain() { return 2; }
}
"""


def test_method_decorator_and_its_arguments_enter_the_selection():
    pytest.importorskip("tree_sitter_typescript")
    _, widest = typescript_context._selected_lines(TS_DECORATED, b"A.onClick", False)
    assert {1, 4} <= set(widest) and not {2, 8} & set(widest)


@pytest.mark.parametrize("source", [
    b'const TPL = "<p></p>";\nconst OUTRO = 1;\n@Component({template: TPL})\nexport class A {\n  onClick() { return 1; }\n}\n',
    b'const TPL = "<p></p>";\nconst OUTRO = 1;\n@Component({template: TPL}) export class A {\n  onClick() { return 1; }\n}\n',
])
def test_class_decorator_arguments_enter_the_selection(source):
    pytest.importorskip("tree_sitter_typescript")
    _, widest = typescript_context._selected_lines(source, b"A.onClick", False)
    assert 1 in widest and 3 in widest and 2 not in widest


TS_OVERLOADS = b"""export class A {
  other() { return 0; }
  foo(a: string): string;
  foo(a: number): number;
  foo(a: any): any { return a; }
}
"""


def test_method_overloads_enter_the_selection():
    pytest.importorskip("tree_sitter_typescript")
    core, widest = typescript_context._selected_lines(TS_OVERLOADS, b"A.foo", False)
    assert {3, 4, 5} <= set(core) and 2 not in widest


def test_class_with_only_overloads_is_not_reduced():
    pytest.importorskip("tree_sitter_typescript")
    source = b"export declare class A {\n  foo(a: string): string;\n  foo(a: number): number;\n}\n"
    assert typescript_context._selected_lines(source, b"A.foo", False) == ([], [])


def test_undecorated_method_selection_is_unchanged():
    pytest.importorskip("tree_sitter_typescript")
    assert typescript_context._selected_lines(TS_DECORATED, b"A.plain", False) == ([3, 8], [3, 8])
