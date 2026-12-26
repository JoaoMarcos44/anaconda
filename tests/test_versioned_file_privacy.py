"""Keep literal versioned Git file names usable without accepting addresses in free text."""
from __future__ import annotations

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document

from anaconda_harness import console_ui, privacy, prompt_privacy


@pytest.mark.parametrize("path", [
    "src/cálculo mensal@v2.py", "lib/Mês atual@V12.ts", "runtime/util com espaços@rev17.go",
    "docs/ci/passo dois@r5.rs", "new/relatório local@v3.PY",
])
@pytest.mark.parametrize("command", ["/ler ", "/read ", "/buscar defs:calcular@", "search callers:price()@"])
def test_versioned_path_is_visible_and_can_be_used_by_the_editor(path, command):
    assert privacy.display_path(path) == path
    assert privacy.privacy_flags({path: "x = 1\n"}) == []
    assert not prompt_privacy.sensitive_entry(command + path)


@pytest.mark.parametrize("address", [
    "pessoas/contato nome@dominio.com.py", "src/contato email@servico.py",
    "src/contato nome@empresa.org", "src/contato nome@v2.com.py", "src/contato nome@v2.py.org",
    "src/contato nome%40empresa.org", "src/aviso pessoa@empresa.co/arquivo@v3.py",
    "src/api_key=Sentinel9Hh5@v2.py", "src/nome pessoa@v2.py e outra@empresa.io",
])
def test_ambiguous_or_private_data_in_a_path_is_withheld(address):
    assert privacy.display_path(address) == "[caminho oculto]"
    assert prompt_privacy.sensitive_entry("/ler " + address)
    assert privacy.privacy_flags({address: "x = 1\n"}) == [
        {"path": "[caminho oculto]", "line": None, "rule": privacy.SENSITIVE_PATH_RULE}
    ]


@pytest.mark.parametrize("text", [
    "Envie para ana@v2.py", "Nome completo: Ana@v2.py", "Equipe / nome@v1.py",
    "escreva para equipe/teste maria@v3.py", "Pessoas da pasta/total nome@v2.ts", "nome@v4.go",
])
def test_version_like_domain_outside_a_file_operand_stays_private(text):
    assert prompt_privacy.sensitive(text)


def test_only_the_safe_versioned_candidate_is_offered_and_the_result_can_be_submitted():
    completer = console_ui._ConsoleCompleter({"/buscar": "Busca"})
    completer.paths = ("src/arquivo mês@v22.py", "src/arquivo nome@example.com.py", "src/arquivo nome@example.py")
    line = "/buscar calls:preco@src/arquivo "
    options = list(completer.get_completions(Document(line), CompleteEvent(completion_requested=True)))
    assert len(options) == 1
    choice, = options
    result = line[:len(line) + choice.start_position] + choice.text
    assert result == "/buscar calls:preco@src/arquivo mês@v22.py"
    assert not prompt_privacy.sensitive_entry(result)
