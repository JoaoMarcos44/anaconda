"""A longer question can reuse an approved, partial Git scope with less room for sources."""
import pytest

from anaconda_harness.chat_prompt import Prompt
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository


@pytest.mark.parametrize("names", [("carrinho",), ("carrinho", "cliente", "estoque", "vendas")],
                         ids=["one-importer", "several-importers"])
def test_longer_question_refits_the_approved_imports(tmp_path, monkeypatch, names):
    scope = GitScope(tmp_path / "repo", "loja", tmp_path / "profile")
    files = {f"loja/{name}.ts": 'import { total } from "./total"; // preço final em reais\n' for name in names}
    files["loja/total.ts"] = "export const total = 5;\n"
    fixture_repository(scope.location, files, "Loja")
    question = "quem importa loja/total.ts?"
    longer = (
        question
        + " Estou revisando a venda de café em uma loja e quero entender o impacto de uma mudança no cálculo dos preços."
        " A equipe percebeu que uma atualização recente mudou o preço final de algumas bebidas em dias de promoção."
        " Minha intenção é separar os efeitos diretos daqueles que ainda exigem uma conferência com outros colegas."
        " Gostaria de uma resposta em português, com frases curtas, clara e objetiva."
        " Considere somente as informações disponíveis e deixe claro o que ainda depende de confirmação antes de tomarmos uma decisão."
        " Há algo mais que valha a pena observar antes de uma revisão manual?"
    )
    full = Conversation().preview(longer, ChatSettings(), scope)
    assert len(full.lines_by_path) == len(names)
    notice, = (note for note in full.notes if note.startswith("o escopo é só loja"))
    settings = ChatSettings(budget=full.prompt_bytes - 1)
    fresh = Conversation().preview(longer, settings, scope)
    assert fresh.notes.count(notice) == 1 and len(fresh.lines_by_path) < len(names)

    prompts = []

    def submit(prompt, settings, *, authorized, data_dir):
        assert authorized
        prompts.append(prompt.text)
        return "Conferido.", None, {}

    monkeypatch.setattr(Prompt, "submit", submit)
    chat = Conversation()
    initial = chat.ask(question, settings, scope, confirm=lambda _: True)
    assert initial["selected"] == [path for path, _ in full.lines_by_path]
    resumed = chat.ask(longer, settings, scope)
    _, text = prompts
    assert resumed["prompt_bytes"] == len(text.encode("utf-8")) <= settings.budget
    assert resumed["selected"] == [path for path, _ in fresh.lines_by_path]
    assert resumed["source_notes"].count(notice) == text.splitlines().count(notice) == 1
