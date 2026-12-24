"""Exercise an explicit Python reference for a qualified Java method."""
import hashlib
import json
import shutil

import pytest

from anaconda_harness import providers
from anaconda_harness import conversation, envelope, terminal
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.ledger import recent_attempts
from anaconda_harness.snapshot import MAX_FILE_BYTES


JAVA_PATH = "src/contas/Total.java"
PYTHON_PATH = "src/referencia.py"
JAVA = """package contas;
public class Total {
    public static int calcular(int valor) {
        return valor;
    }
    int outra() { return 42; }
}
"""
PYTHON = 'def calcular(valor):\n    return max(0, valor)\n# referência "ação 🌱"\n'
QUESTION = f"Implemente o método `Total.calcular` em {JAVA_PATH} usando {PYTHON_PATH}."


@pytest.fixture
def mixed_repo(tmp_path, monkeypatch):
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    commit = fixture_repository(repo, {JAVA_PATH: JAVA, PYTHON_PATH: PYTHON}, "Mixed references")
    sent = []
    monkeypatch.setattr(providers.codex, "complete", lambda prompt, *_args, **_kwargs: (sent.append(prompt) or "OK", None))
    return repo, profile, commit, sent


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_mixed_reference_preview_and_exact_utf8_budget(mixed_repo, monkeypatch, capsys):
    repo, profile, commit, sent = mixed_repo
    scope = conversation.GitScope(repo, "src", profile)
    operator = terminal.Session(data_dir=profile)
    monkeypatch.setattr("builtins.input", lambda _: "sim")
    previews = []

    def confirm(context):
        previews.append(context)
        return operator.confirm_sources(context)

    result = conversation.Conversation().ask(QUESTION, conversation.ChatSettings(), scope, confirm=confirm)
    preview, = previews
    objects = [json.loads(line) for line in preview.text.splitlines() if line.startswith("{")]
    assert preview.revision.commit == commit
    assert preview.paths == (JAVA_PATH, PYTHON_PATH)
    assert preview.reference_paths == (PYTHON_PATH,)
    assert preview.lines == (1, 2, 3, 4)  # C4 omits standalone closing braces.
    assert objects == [{PYTHON_PATH: PYTHON}]
    assert envelope.blocks(preview.text, (JAVA_PATH,))[JAVA_PATH].rows == {
        n: JAVA.splitlines()[n - 1] for n in (1, 2, 3, 4)}
    assert preview.text.startswith(envelope.legend(preview.text.partition("\n")[2]) + "\n@@ " + JAVA_PATH + " (alvo)")
    assert "referência" in preview.text.casefold() and f"{PYTHON_PATH} (reference)" in capsys.readouterr().out
    assert "int outra()" not in preview.text
    assert result["selected"] == [JAVA_PATH, PYTHON_PATH]
    assert preview.text in sent[0]
    assert result["prompt_bytes"] == len(sent[0].encode("utf-8"))
    assert recent_attempts(profile)[0]["selection_id"] == hashlib.sha256(preview.text.encode("utf-8")).hexdigest()

    exact = result["prompt_bytes"]
    again = conversation.Conversation().ask(QUESTION, conversation.ChatSettings(budget=exact), scope, confirm=confirm)
    assert again["prompt_bytes"] == exact == len(sent[1].encode("utf-8"))
    assert previews[1].text == preview.text
    with pytest.raises(ValueError, match="orçamento"):
        conversation.Conversation().ask(QUESTION, conversation.ChatSettings(budget=exact - 1), scope, confirm=confirm)
    assert len(previews) == len(sent) == len(recent_attempts(profile)) == 2


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_mixed_reference_decline_sends_nothing(mixed_repo):
    repo, profile, _commit, sent = mixed_repo
    chat = conversation.Conversation()
    previews = []
    with pytest.raises(ValueError, match="(?i)cancelado"):
        chat.ask(QUESTION, conversation.ChatSettings(), conversation.GitScope(repo, "src", profile),
                 confirm=lambda context: previews.append(context) or False)
    assert previews[0].paths == (JAVA_PATH, PYTHON_PATH)
    assert previews[0].reference_paths == (PYTHON_PATH,)
    assert not sent and not chat.history and not recent_attempts(profile)


def test_mixed_capture_does_not_expand_java_file_limit(tmp_path, monkeypatch):
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    oversized = JAVA + "//" + "a" * (MAX_FILE_BYTES - len(JAVA.encode("utf-8"))) + "\n"
    assert MAX_FILE_BYTES < len(oversized.encode("utf-8")) < 96 * 1024
    fixture_repository(repo, {JAVA_PATH: oversized, PYTHON_PATH: PYTHON}, "Mixed capture limit")
    monkeypatch.setattr("anaconda_harness.java_context.find_methods", lambda *_: pytest.fail("Arquivo excessivo não deve ser analisado"))
    previews = []
    with pytest.raises(ValueError, match="Arquivo citado ausente"):
        conversation.Conversation().ask(QUESTION, conversation.ChatSettings(budget=200_000),
                                        conversation.GitScope(repo, "src", profile),
                                        confirm=lambda context: previews.append(context) or True)
    assert not previews and not recent_attempts(profile)


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_unqualified_mixed_question_does_not_infer_java_target(mixed_repo):
    repo, profile, _commit, sent = mixed_repo
    previews = []
    question = f"Confira calcular() em {JAVA_PATH} e {PYTHON_PATH}."
    conversation.Conversation().ask(question, conversation.ChatSettings(), conversation.GitScope(repo, "src", profile),
                                    confirm=lambda context: previews.append(context) or True)
    assert not getattr(previews[0], "reference_paths", ())
    assert not previews[0].lines
    assert "Use Java nas propostas de código." not in sent[0]
