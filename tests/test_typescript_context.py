"""Exercise optional TypeScript context on committed sources without a provider."""
import pytest

from anaconda_harness import conversation, typescript_context
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.policy import ScopePolicy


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

    def unexpected_parser(*args):
        pytest.fail("The parser must run only for one explicit over-budget file with one symbol")

    monkeypatch.setattr(conversation, "typescript_excerpt", unexpected_parser)
    assert conversation._build_context(revision, 16_000, target).paths == (path,)
    with pytest.raises(ValueError, match="excede o orçamento"):
        conversation._build_context(revision, 1024, ((path,), ()))
    with pytest.raises(ValueError, match="ausente ou ambíguo"):
        conversation._build_context(revision, 1024, ((), ("render",)))

    monkeypatch.setattr(conversation, "typescript_excerpt", typescript_context.typescript_excerpt)
    monkeypatch.setattr(typescript_context, "_parser_path", lambda repo: None)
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
             ');\r\n', (1, 4, 5, 6)),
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
        assert "TypeScript" in context.text and "comentário fora" not in context.text
        assert "not a declaration" not in context.text and 'const call' not in context.text
        if suffix == ".tsx":
            assert "<main>🌿 {label}</main>" in context.text
    else:
        with pytest.raises(ValueError, match="excede o orçamento"):
            conversation._build_context(revision, 1024, target)
