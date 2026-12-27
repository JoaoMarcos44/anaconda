"""Compatibility checks for the guidance derived from pip and Git output."""

import pytest

from anaconda_harness import updater


LOCK = (" Outro Git usa a pasta da instalação, ou foi interrompido nela. "
        "Se nenhum estiver aberto, apague o arquivo .git/index.lock e tente de novo.")
SPACE = " O disco está cheio. Libere espaço e tente de novo."
FILES = (" Os arquivos da instalação estão em uso ou protegidos. "
         "Feche as outras janelas do ANACONDA e tente de novo.")
NETWORK = " Não foi possível chegar à internet ou ao GitHub. Confira a conexão e tente de novo."


@pytest.mark.parametrize(("phrase", "expected"), [
    ("index.lock", LOCK),
    ("no space left", SPACE),
    ("winerror 112", SPACE),
    ("errno 28", SPACE),
    ("not enough space", SPACE),
    ("winerror 5", FILES),
    ("winerror 32", FILES),
    ("winerror 33", FILES),
    ("access is denied", FILES),
    ("acesso negado", FILES),
    ("used by another process", FILES),
    ("errno 13", FILES),
    ("permission denied", FILES),
    ("could not resolve", NETWORK),
    ("couldn't connect", NETWORK),
    ("failed to connect", NETWORK),
    ("could not connect", NETWORK),
    ("connection timed out", NETWORK),
    ("connection reset", NETWORK),
    ("connection refused", NETWORK),
    ("connection was", NETWORK),
    ("newconnectionerror", NETWORK),
    ("max retries exceeded", NETWORK),
    ("network is unreachable", NETWORK),
    ("unable to access", NETWORK),
])
def test_case_variants_return_portuguese_guidance_without_original_output(phrase, expected):
    mixed = "".join(char.upper() if index % 2 == 0 else char.lower()
                    for index, char in enumerate(phrase))
    for written in (phrase.upper(), mixed):
        assert updater._why(f"trecho privado: {written}; fim privado") == expected


@pytest.mark.parametrize(("written", "expected"), [
    ("failed to connect; winerror 5", FILES),
    ("permission denied; not enough space", SPACE),
    ("no space left; index.lock", LOCK),
])
def test_reason_priority_is_independent_of_order_in_output(written, expected):
    assert updater._why(written) == expected


@pytest.mark.parametrize(("phrase", "expected"), [
    ("index.lock", LOCK),
    ("not enough space", SPACE),
    ("access is denied", FILES),
    ("connection refused", NETWORK),
])
def test_reason_at_the_end_of_long_output_is_not_lost(phrase, expected):
    assert updater._why("connection " * 4096 + phrase) == expected


@pytest.mark.parametrize("code", ["winerror 112", "errno 28", "winerror 5", "winerror 32", "winerror 33", "errno 13"])
@pytest.mark.parametrize("suffix", ["0", "x", "_", "é"])
def test_numeric_code_followed_by_a_word_character_is_not_a_match(code, suffix):
    assert updater._why(code + suffix) == ""


@pytest.mark.parametrize(("written", "expected"), [
    ("İNDEX.LOCK", LOCK),
    ("ındex.lock", LOCK),
    ("no ſpace left", SPACE),
    ("indexXlock", ""),
    ("connection\treset", ""),
    ("winerror  5", ""),
])
def test_existing_unicode_and_literal_matching(written, expected):
    assert updater._why(written) == expected
