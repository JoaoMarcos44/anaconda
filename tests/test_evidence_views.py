"""Rich /evidencias, /critico, /comparar and /tokens: the evidence first, short IDs and safe text at any width."""
import pytest
from prompt_toolkit.utils import get_cwidth

from anaconda_harness import evidence_views, i18n, theme

ATTACK = "x\x1b[2J\u202eoculto\ud800"
AUDIT = "audit_" + "1a2b3c4d" * 4
FIRST, SECOND = "finding_" + "11aa22bb" * 8, "finding_" + "99ff88ee" * 8
SEAL = "5e" * 32
BASE = {"audit_id": AUDIT, "repository": "/repo/loja"}
REFERENCE = {"role": "sink", "path": "src/banco.py", "line": 7, "quote": "    db.run(sql)"}

EVIDENCE = {**BASE, "evidencias": [
    {"finding_id": SECOND, "path": "src/m10.py", "line": 3, "quote": "  return b"},
    {"finding_id": FIRST, "path": "src/m2.py", "line": 12, "quote": "  return total(itens)", "references": [REFERENCE]}],
    "provenance": {"audit_id": AUDIT, "attempt_id": "attempt_" + "ab" * 16, "commit": "c" * 40, "provider": "claude-code-cli",
                   "requested_model": "modelo-1", "reported_model": "modelo-1", "session_id": "s", "invocation_id": "i",
                   "configuration_sha256": SEAL, "request_configuration_sha256": SEAL, "response_sha256": SEAL, "binary_sha256": None,
                   "identity_status": "matched"}}
REPORT = {"findings": [{"finding_id": FIRST, "path": "src/m2.py", "line": 12, "observation": "Falta conferir a lista."},
                       {"finding_id": SECOND, "path": "src/m10.py", "line": 3, "observation": "Outra."}]}


def _finding(ident, state="HYPOTHESIS", **extra):
    return {"finding_id": ident, "hypothesis": "h", "state": state, "questions": ["O contexto sustenta?"], "records": [],
            "human_decisions": [], "independent_reviews": [], **extra}


CRITIC = {**BASE, "evidence_check": {"method": "literal_source_line", "recorded": True, "notice": "Conferida."},
          "findings": [_finding(FIRST, "UNDER_REVIEW", human_decisions=[
              {"id": "d", "kind": "human_decision", "from": "HYPOTHESIS", "to": "UNDER_REVIEW", "note": "Ver com a equipe",
               "timestamp": "2026-12-25T01:11:00+00:00"}],
              records=[{"id": "record:1", "kind": "independent_review", "source": "Ana", "text": "Confirma a falta.",
                        "relation": "supports", "target": FIRST}]), _finding(SECOND)],
          "limitations": ["Só o commit foi lido."], "limitations_recorded": True, "notice": "Declarações manuais.",
          "coverage": {"submitted_count": 6, "skipped": {"extension": 2}, "scanned_count": None, "analyzed_bytes": None,
                       "selection_status": "partial"}}


def _quote(ident, status, path, line, matching):
    return {"finding_id": ident, "path": path, "original_line": line, "quote": "return x", "status": status, "matching_lines": matching,
            "matching_occurrences": len(matching)}


COMPARED = {**BASE, "original_commit": "a" * 40, "current_commit": "b" * 40, "original_scope": ".", "current_scope": "src",
            "coverage": {"submitted": ["src/a.py", "src/b.py"], "skipped": {}}, "limitations": ["Só presença literal."],
            "findings": [_quote(FIRST, "same_line", "src/a.py", 4, [4]),
                         {**_quote(SECOND, "moved_line", "src/b.py", 5, [9]), "references": [
                             {"role": "guard", **{k: v for k, v in _quote("", "evidence_changed", "src/c.py", 2, []).items() if k != "finding_id"}}]}]}
USAGE = {**BASE, "provider": "claude-code-cli", "model": "modelo-1", "provider_execution": {"provider_calls": 1, "outcome": "completed"},
         "provider_usage": {"input_tokens": 900, "cached_input_tokens": None, "output_tokens": 120}}
GRAPH = {"audit_id": AUDIT, "commit": "c" * 40, "graph_seal": {"root": SEAL}, "report_integrity": {"status": "verified", "root": SEAL}, "nodes": [
    {"id": SECOND, "kind": "hypothesis", "text": "Outra.", "state": "HYPOTHESIS"},
    {"id": "source:" + SECOND, "kind": "source_quote", "path": "src/m10.py", "line": 3, "quote": "return b"},
    {"id": FIRST, "kind": "hypothesis", "text": "Falta conferir a lista.", "state": "UNDER_REVIEW"},
    {"id": "source:" + FIRST, "kind": "source_quote", "path": "src/m2.py", "line": 12, "quote": "return total(itens)"},
    {"id": "source:x:0", "kind": "source_quote", **REFERENCE},
    {"id": "coverage:" + FIRST, "kind": "imported_test_coverage", "path": "src/m2.py", "line": 12, "ef": 2, "ep": 5, "score": 0.5},
    {"id": "decision:x:0", "kind": "human_decision", "from": "HYPOTHESIS", "to": "UNDER_REVIEW", "note": "Ver com a equipe",
     "timestamp": "2026-12-25T01:11:00+00:00"},
    {"id": "record:alt", "kind": "alternative", "source": "Ana", "text": "O cliente barra a lista vazia."},
    {"id": "record:r2", "kind": "independent_review", "source": "Caio", "text": "O cliente aceita."},
    {"id": "execution:x", "kind": "review_execution"}],
    "edges": [{"from": SECOND, "to": "source:" + SECOND, "relation": "cites"}, {"from": FIRST, "to": "source:" + FIRST, "relation": "cites"},
              {"from": FIRST, "to": "source:x:0", "relation": "cites"}, {"from": "coverage:" + FIRST, "to": "source:" + FIRST, "relation": "covers"},
              {"from": "decision:x:0", "to": FIRST, "relation": "assesses"}, {"from": "record:alt", "to": FIRST, "relation": "alternative_to"},
              {"from": "record:r2", "to": "record:alt", "relation": "contradicts"}, {"from": "source:" + FIRST, "to": "execution:x", "relation": "observed_in"}]}
SCREENS = [lambda: evidence_views.evidence(EVIDENCE), lambda: evidence_views.critic(CRITIC, REPORT),
           lambda: evidence_views.comparison(COMPARED), lambda: evidence_views.usage(USAGE), lambda: evidence_views.links(GRAPH)]


def shown(rich_tty, blocks, width=100, unicode=True):
    mode = rich_tty(width=width, unicode=unicode)  # the screens ask for the terminal while they are built
    return "".join(text for _, text in theme.render(blocks(), mode))


def test_the_quotes_come_before_their_origin(rich_tty):
    text = shown(rich_tty, SCREENS[0])
    assert text.index("src/m2.py:12") < text.index("return total(itens)") < text.index("src/banco.py:7") < text.index("src/m10.py:3")
    assert text.index("src/m10.py:3") < text.index("Origem")
    assert "11aa22bb  src/m2.py:12" in text and "11aa22bb11aa" not in text and SEAL not in text and "attempt_abababab…" in text


def test_the_critic_shows_what_was_recorded_and_asks_once(rich_tty):
    text = shown(rich_tty, SCREENS[1])
    assert text.count("O contexto sustenta?") == 1
    assert "hipótese → em revisão · Ver com a equipe" in text and "Ana: Confirma a falta." in text
    assert text.count("Nenhuma decisão, registro ou revisão independente.") == 1  # only the second finding
    assert "Só o commit foi lido." in text and "Arquivos omitidos" in text and "2" in text


@pytest.mark.parametrize(("lang", "expected"), [("pt", "arquivo grande demais: 1"), ("en", "file too large: 1")])
def test_comparison_translates_each_reason_before_combining_them(rich_tty, lang, expected):
    result = {**COMPARED, "coverage": {**COMPARED["coverage"], "skipped": {"extension": 2, "file_size": 1}}}
    with i18n.using(lang):
        text = shown(rich_tty, lambda: evidence_views.comparison(result))
    assert expected in text


def test_the_changed_quotes_come_first(rich_tty):
    text = shown(rich_tty, SCREENS[2])
    assert text.index("99ff88ee") < text.index("11aa22bb")
    assert "src/b.py:5 → 9" in text and "aaaaaaaaaaaa → bbbbbbbbbbbb" in text and "raiz → src" in text
    assert "src/a.py:4 →" not in text and "o mesmo da análise" not in text
    same = shown(rich_tty, lambda: evidence_views.comparison({**COMPARED, "current_commit": "a" * 40, "findings": []}))
    assert "é o mesmo da análise" in same and "não tem citações" in same


def test_missing_counts_are_not_zero(rich_tty):
    text = shown(rich_tty, SCREENS[3])
    assert "900" in text and "120" in text and "cache" not in text and "Nada foi estimado" in text
    local = shown(rich_tty, lambda: evidence_views.usage({**USAGE, "provider": "local", "model": "anaconda-ast/1"}))
    assert "nenhum token foi usado" in local and "900" not in local


def test_the_graph_is_a_tree_with_the_seals_at_the_end(rich_tty):
    with i18n.using("pt"):
        text = shown(rich_tty, SCREENS[4])
    order = ["src/m2.py:12", "return total(itens)", "src/banco.py:7", "2 com falha, 5 sem falha", "hipótese → em revisão · Ver com a equipe",
             "explicação alternativa · Ana", "revisão independente (contradiz) · Caio", "src/m10.py:3", "Nenhuma decisão", "Selos", SEAL]
    places = [text.index(item) for item in order]
    assert places == sorted(places) and text.count(SEAL) == 1
    empty = shown(rich_tty, lambda: evidence_views.links({**GRAPH, "nodes": [], "edges": []}))
    assert "Nenhum achado" in empty and SEAL in empty


@pytest.mark.parametrize("language", ["source", "pt", "en"])
@pytest.mark.parametrize("width", [24, 40, 80])
@pytest.mark.parametrize("unicode", [True, False])
def test_every_width_and_language(rich_tty, language, width, unicode):
    with i18n.using(language):
        for screen in SCREENS:
            text = shown(rich_tty, screen, width, unicode)
            assert all(get_cwidth(line) <= width for line in text.splitlines())
            assert unicode or "→" not in text and "…" not in text
            if language == "en":
                assert not any(word in text for word in ("Análise", "Evidências", "Origem", "Tokens de", "Próximo", "Nenhuma", "Selos", "raiz"))


def test_hostile_records_are_inert(rich_tty):
    def spoiled(value):
        if isinstance(value, dict):
            return {key: spoiled(item) if key not in {"audit_id", "finding_id", "from", "to", "timestamp", "status", "attempt_id", "id", "kind", "relation",
                                                      "selection_status", "role", "identity_status", "state"} else item for key, item in value.items()}
        if isinstance(value, list):
            return [spoiled(item) for item in value]
        return value + ATTACK if isinstance(value, str) else value

    for blocks in (lambda: evidence_views.evidence(spoiled(EVIDENCE)), lambda: evidence_views.critic(spoiled(CRITIC), spoiled(REPORT)),
                   lambda: evidence_views.comparison(spoiled(COMPARED)), lambda: evidence_views.usage(spoiled(USAGE)),
                   lambda: evidence_views.links({**spoiled(GRAPH), "edges": GRAPH["edges"]})):
        text = shown(rich_tty, blocks, 60)
        assert not any(char in text for char in "\x1b\u202e\ud800")


def test_empty_records(rich_tty):
    text = shown(rich_tty, lambda: evidence_views.evidence({**BASE, "evidencias": []}))
    assert "Nenhuma evidência" in text and "Origem" not in text
    empty = {**CRITIC, "findings": [], "limitations": [], "limitations_recorded": False}
    text = shown(rich_tty, lambda: evidence_views.critic(empty, {"findings": []}))
    assert "Nenhum achado" in text and "Perguntas" not in text and "não registrou limitações" in text
