"""Budget boundaries of local previews for questions about importers."""
import json

import pytest

from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository


def preview(scope, question, settings):
    prompts = []

    def count(text):
        prompts.append(text)
        return len(text.split())

    result = Conversation().preview(question, settings, scope, count_tokens=count)
    text, = prompts
    assert result.prompt_bytes == len(text.encode("utf-8")) <= settings.budget
    assert text.startswith(settings.instructions + "\n")
    sources, message = text.removeprefix(settings.instructions + "\n").rsplit("\n", 1)
    assert json.loads(message) == {"role": "user", "content": question}
    assert result.source_bytes == len(sources.encode("utf-8"))
    return result, sources


@pytest.mark.parametrize("suffix,folder,line", [
    pytest.param("js", ".", 'import { total } from "./total.js"; // café', id="javascript"),
    pytest.param("ts", "loja", 'import { total } from "./total"; // preço em €', id="typescript"),
    pytest.param("py", "loja", "from loja.total import total  # preço", id="python"),
])
@pytest.mark.parametrize("delta", [0, -1], ids=["exact", "one-byte-short"])
def test_numbered_import_and_legend_at_the_utf8_boundary(tmp_path, suffix, folder, line, delta):
    scope = GitScope(tmp_path / "repo", folder, tmp_path / "profile")
    importer, target = f"loja/caixa.{suffix}", f"loja/total.{suffix}"
    definition = "total = 5\n" if suffix == "py" else "export const total = 5;\n"
    fixture_repository(scope.location, {target: definition, importer: f"\n{line}\n"}, "Loja")
    question = f"quem importa {target}?"
    full, sources = preview(scope, question, ChatSettings())
    assert full.lines_by_path == ((importer, (2,)),)
    assert sources.count("Fontes: ") == 1 and "linhas omitidas" in sources
    assert f"@@ {importer} (" in sources and f"2|{line}" in sources.splitlines()
    assert sources.count("o escopo é só loja") == (1 if folder == "loja" else 0)

    result, selected = preview(scope, question, ChatSettings(budget=full.prompt_bytes + delta))
    if delta == 0:
        assert result.lines_by_path == full.lines_by_path
        assert selected == sources
    else:
        assert not result.lines_by_path
        assert line not in selected and "@@ " not in selected
        assert all(note in selected.splitlines() for note in full.notes)


def test_exact_fit_counts_the_privacy_notice_without_disclosing_the_other_importer(tmp_path):
    scope = GitScope(tmp_path / "repo", "loja", tmp_path / "profile")
    fixture_repository(scope.location, {
        "loja/total.ts": "export const total = 5;\n",
        "loja/caixa.ts": 'import { total } from "./total"; // preço\n',
        "loja/interno.ts": 'import { total as custo } from "./total";\nconst nota = "[private]margem interna[/private]";\n',
        "fora.ts": 'import { total as externo } from "./loja/total";\n',
    }, "Loja")
    question = "who imports loja/total.ts?"
    full, sources = preview(scope, question, ChatSettings())
    assert full.lines_by_path == (("loja/caixa.ts", (1,)),)
    assert "arquivos com possível segredo fora das fontes: 1" in full.notes
    assert '1|import { total } from "./total"; // preço' in sources
    for budget in (full.prompt_bytes - 1, full.prompt_bytes):
        result, selected = preview(scope, question, ChatSettings(budget=budget))
        assert all(word not in selected for word in ("interno.ts", "custo", "margem interna", "fora.ts", "externo"))
        assert all(note in selected.splitlines() for note in full.notes)
        if budget == full.prompt_bytes:
            assert result.lines_by_path == full.lines_by_path
            assert selected == sources
        else:
            assert not result.lines_by_path and "1|import" not in selected


def test_refitting_a_prepared_question_keeps_one_partial_scope_notice(tmp_path):
    scope = GitScope(tmp_path / "repo", "loja", tmp_path / "profile")
    files = {f"loja/{name}.ts": 'import { total } from "./total"; // preço final em reais\n'
             for name in ("carrinho", "cliente", "estoque", "vendas")}
    files["loja/total.ts"] = "export const total = 5;\n"
    fixture_repository(scope.location, files, "Loja")
    _, _, prompt, size = Conversation()._prepare("quem importa loja/total.ts?", ChatSettings(), scope)
    assert len(prompt.sources.lines_by_path) == 4
    notice, = (note for note in prompt.sources.notes if note.startswith("o escopo é só loja"))
    fitted = prompt.fit_history([], size - 1)
    assert fitted == len(prompt.text.encode("utf-8")) < size
    assert prompt.sources.notes.count(notice) == prompt.text.splitlines().count(notice) == 1
