"""A benchmarked request must be the one intended for the case."""
from dataclasses import replace
import importlib.util
from pathlib import Path
import unicodedata

import pytest

from anaconda_harness import chat_context, conversation


# Match the sibling tests when pytest imports the installed wheel outside the checkout.
_SPEC = importlib.util.spec_from_file_location(
    "_rsi_prompt_request_helpers", Path(__file__).with_name("test_rsi_prompt_line_grounding.py")
)
_helpers = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_helpers)

ab = _helpers.ab
PATH = _helpers.PATH
BUDGET = _helpers.BUDGET
INSTRUCTIONS = "Instrução sintética CANARIO_INSTRUCAO_42."
QUESTION_MARK = "CANARIO_PERGUNTA_42"
REPLACEMENT = "Pergunta sintética CANARIO_SUBSTITUTA_42?"
HISTORY_QUESTION = "Pergunta anterior CANARIO_HISTORICO_42?"
HISTORY_ANSWER = "Resposta anterior CANARIO_RESPOSTA_42."
OTHER_INSTRUCTIONS = "Instrução alternativa CANARIO_ALTERNATIVA_42."


@pytest.fixture
def case(monkeypatch):
    monkeypatch.setattr(chat_context, "_GUIDE", INSTRUCTIONS)
    original = _helpers._case(_helpers.SOURCE, {(PATH, 5)})
    return replace(original, query=f'  Explique total() em `{PATH}` — "café" {QUESTION_MARK}.  ')


def _assert_coherent(prompt):
    assert prompt.sources is not None
    assert prompt.text == "\n".join([
        prompt.system, prompt.sources.text, *(chat_context._json(message) for message in prompt.messages),
    ])


def _assert_rejected(metrics, case):
    assert "erro" in metrics
    assert metrics["completo"] is False
    assert all(metrics[key] == 0 for key in (
        "recall_essenciais", "recall_relevantes", "precisao_relevantes",
        "linhas", "bytes", "bytes_linhas", "tokens_aprox",
    ))
    if "bytes_prompt" in metrics:
        assert metrics["bytes_prompt"] == 0
    assert all(private not in repr(metrics) for private in (
        INSTRUCTIONS, "CANARIO_INSTRUCAO_42", case.query, QUESTION_MARK,
        REPLACEMENT, "CANARIO_SUBSTITUTA_42", HISTORY_QUESTION, "CANARIO_HISTORICO_42",
        HISTORY_ANSWER, "CANARIO_RESPOSTA_42", OTHER_INSTRUCTIONS, "CANARIO_ALTERNATIVA_42",
    ))


def _change_request(monkeypatch, change):
    observed = []
    original = ab._capture_request

    def capture_request(captures):
        submit = original(captures)

        def record(prompt, settings, **options):
            change(prompt, settings)
            observed.append((prompt, settings))
            return submit(prompt, settings, **options)

        return record

    monkeypatch.setattr(ab, "_capture_request", capture_request)
    return observed


def _render(prompt):
    prompt.text = prompt._render(chat_context._json(message) for message in prompt.messages)


def test_authentic_unicode_question_and_instructions_are_measured_in_utf8(case, tmp_path, monkeypatch):
    prompts = _helpers._capture_prompts(monkeypatch)

    metrics = _helpers._measure(case, tmp_path)

    prompt, = prompts
    _assert_coherent(prompt)
    assert prompt.system == ab.ChatSettings(budget=BUDGET).instructions == INSTRUCTIONS
    assert prompt.messages == [{"role": "user", "content": case.query}]
    assert prompt.messages[0]["content"].encode("utf-8") == case.query.encode("utf-8")
    assert len(prompt.text.encode("utf-8")) > len(prompt.text)
    assert "erro" not in metrics and metrics["completo"] is True
    assert metrics["bytes_prompt"] == len(prompt.text.encode("utf-8")) <= BUDGET


@pytest.mark.parametrize("variant", [
    "substituted-question", "normalized-question", "trimmed-question", "duplicated-question",
    "history-pair", "assistant-history", "removed-instructions", "substituted-instructions",
])
def test_self_consistent_request_must_match_the_case_and_settings(case, tmp_path, monkeypatch, variant):
    def change(prompt, settings):
        user = {"role": "user", "content": case.query}
        if variant == "substituted-question":
            prompt.messages = [{"role": "user", "content": REPLACEMENT}]
        elif variant == "normalized-question":
            prompt.messages = [{"role": "user", "content": unicodedata.normalize("NFD", case.query)}]
        elif variant == "trimmed-question":
            prompt.messages = [{"role": "user", "content": case.query.strip()}]
        elif variant == "duplicated-question":
            prompt.messages = [user, user.copy()]
        elif variant == "history-pair":
            prompt.messages = [
                {"role": "user", "content": HISTORY_QUESTION},
                {"role": "assistant", "content": HISTORY_ANSWER}, user,
            ]
        elif variant == "assistant-history":
            prompt.messages = [{"role": "assistant", "content": HISTORY_ANSWER}, user]
        elif variant == "removed-instructions":
            prompt.system = ""
        else:
            prompt.system = OTHER_INSTRUCTIONS
        _render(prompt)

    observed = _change_request(monkeypatch, change)
    metrics = _helpers._measure(case, tmp_path)

    (prompt, settings), = observed
    _assert_coherent(prompt)
    assert settings.instructions == INSTRUCTIONS and settings.budget == BUDGET
    assert len(prompt.text.encode("utf-8")) <= BUDGET
    if variant.endswith("instructions"):
        assert prompt.system != settings.instructions
        assert prompt.messages == [{"role": "user", "content": case.query}]
    else:
        assert prompt.system == settings.instructions
        assert prompt.messages != [{"role": "user", "content": case.query}]
        if variant == "normalized-question":
            assert unicodedata.normalize("NFC", prompt.messages[0]["content"]) == case.query
            assert prompt.messages[0]["content"].encode("utf-8") != case.query.encode("utf-8")
    _assert_rejected(metrics, case)


def test_two_simulated_submissions_are_not_one_measurement(case, tmp_path, monkeypatch):
    prompts = _helpers._capture_prompts(monkeypatch)
    original_ask = conversation.Conversation.ask

    def ask_twice(self, question, settings, source=None, **options):
        result = original_ask(self, question, settings, source, **options)
        prompts[-1].submit(settings, authorized=True)
        return result

    monkeypatch.setattr(conversation.Conversation, "ask", ask_twice)
    metrics = _helpers._measure(case, tmp_path)

    assert len(prompts) == 2 and prompts[0] is prompts[1]
    _assert_coherent(prompts[0])
    assert prompts[0].messages == [{"role": "user", "content": case.query}]
    assert prompts[0].system == INSTRUCTIONS
    _assert_rejected(metrics, case)


@pytest.mark.parametrize("wrong_at_submit", [True, False], ids=["later-repaired", "later-changed"])
def test_measure_the_request_at_submission_time(case, tmp_path, monkeypatch, wrong_at_submit):
    original = ab._capture_request
    submitted = []

    def capture_request(captures):
        submit = original(captures)

        def record(prompt, settings, **options):
            message, = prompt.messages
            message["content"] = REPLACEMENT if wrong_at_submit else case.query
            _render(prompt)
            submitted.append(prompt.text)
            result = submit(prompt, settings, **options)
            message["content"] = case.query if wrong_at_submit else REPLACEMENT
            _render(prompt)
            return result

        return record

    monkeypatch.setattr(ab, "_capture_request", capture_request)
    metrics = _helpers._measure(case, tmp_path)

    wire, = submitted
    assert (QUESTION_MARK in wire) is not wrong_at_submit
    if wrong_at_submit:
        _assert_rejected(metrics, case)
    else:
        assert "erro" not in metrics and metrics["completo"] is True
        assert metrics["bytes_prompt"] == len(wire.encode("utf-8"))


def test_request_cannot_silently_use_another_budget(case, tmp_path, monkeypatch):
    original = ab._capture_request
    budgets = []

    def capture_request(captures):
        submit = original(captures)

        def record(prompt, settings, **options):
            changed = replace(settings, budget=settings.budget + 1)
            budgets.append(changed.budget)
            return submit(prompt, changed, **options)

        return record

    monkeypatch.setattr(ab, "_capture_request", capture_request)
    metrics = _helpers._measure(case, tmp_path)
    assert budgets == [BUDGET + 1]
    _assert_rejected(metrics, case)


def test_missing_capture_cannot_be_measured(case, tmp_path, monkeypatch):
    observed = []
    capture_lists = []

    def capture_request(captures):
        capture_lists.append(captures)

        def omit(prompt, settings, **options):
            observed.append((prompt, settings))
            return "Resposta local.", None, {}

        return omit

    monkeypatch.setattr(ab, "_capture_request", capture_request)
    metrics = _helpers._measure(case, tmp_path)

    (prompt, settings), = observed
    assert capture_lists == [[]]
    _assert_coherent(prompt)
    assert prompt.system == settings.instructions == INSTRUCTIONS
    assert prompt.messages == [{"role": "user", "content": case.query}]
    _assert_rejected(metrics, case)


@pytest.mark.parametrize("variant", ["off-by-one", "characters"])
def test_reported_size_must_equal_the_actual_utf8_text(case, tmp_path, monkeypatch, variant):
    reported = []

    def change(prompt, settings):
        actual = len(prompt.text.encode("utf-8"))
        wrong = actual - 1 if variant == "off-by-one" else len(prompt.text)
        reported.append(wrong)
        prompt.size = lambda: wrong

    observed = _change_request(monkeypatch, change)
    metrics = _helpers._measure(case, tmp_path)

    (prompt, settings), = observed
    _assert_coherent(prompt)
    assert prompt.system == settings.instructions == INSTRUCTIONS
    assert prompt.messages == [{"role": "user", "content": case.query}]
    assert 0 <= reported[0] < len(prompt.text.encode("utf-8")) <= BUDGET
    assert prompt.size() == reported[0]
    _assert_rejected(metrics, case)


def test_actual_prompt_must_fit_the_budget_even_when_size_is_truthful(case, tmp_path, monkeypatch):
    def change(prompt, settings):
        prompt.sources = replace(prompt.sources, text=prompt.sources.text + "\n" + "NOTA_SINTETICA " * BUDGET)
        _render(prompt)

    observed = _change_request(monkeypatch, change)
    metrics = _helpers._measure(case, tmp_path)

    (prompt, settings), = observed
    _assert_coherent(prompt)
    assert prompt.system == settings.instructions == INSTRUCTIONS
    assert prompt.messages == [{"role": "user", "content": case.query}]
    assert prompt.size() == len(prompt.text.encode("utf-8")) > BUDGET
    _assert_rejected(metrics, case)
