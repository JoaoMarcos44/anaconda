"""A review keeps the observations that quote the commit, although the model counted a line badly or wrapped the JSON."""
import json
import time

import pytest

from anaconda_harness import patch_prompt, repository_actions, review_answer

FILES = {"src/preco.py": "def total(itens):\n    return sum(itens)\n\n\ndef desconto(v, p):\n    return v - v * p / 100\n\n\ndef outro(v, p):\n\treturn  v - v * p\n",
         "src/b.py": "x = 1\nx = 1\n}\n}\n}\n"}


def finding(**changes):
    return {"path": "src/preco.py", "line": 6, "quote": "    return v - v * p / 100", "observation": "O preço fica negativo.", "recommendation": "Limite p.",
            "cause": None, "impact": None, "preconditions": [], "references": [], **changes}


def answer(*findings, **changes):
    return {"summary": "Resumo.", "limitations": [], "findings": list(findings), **changes}


def settled(*findings, **changes):
    result = review_answer.settled(answer(*findings, **changes), FILES)
    repository_actions.verify(result, FILES)  # the strict check accepts what is saved
    return result


@pytest.mark.parametrize("around", ["{}", "```json\n{}\n```", "```\n{}\n```\n", "Aqui está a revisão:\n\n{}\n\nEspero ter ajudado.", "\n\n {} \n"])
def test_the_object_is_read_inside_markdown_or_a_sentence(around):
    value = answer(finding(quote="{ a } }"))
    assert review_answer.parsed(around.replace("{}", json.dumps(value))) == value


@pytest.mark.parametrize("text", ["", "Não encontrei nada.", '{"summary": "x', "{", "}{", '{"a": 1} {"a": 2}', '{"a": 1, "a": 2}', 'antes {"a": 1, "a": 2} depois', "[" * 100_000])
def test_a_cut_or_ambiguous_answer_is_still_refused(text):
    with pytest.raises((ValueError, RecursionError)):
        review_answer.parsed(text)


def test_a_right_answer_does_not_change():
    value = answer(finding(references=[{"role": "definition", "path": "src/preco.py", "line": 5, "quote": "def desconto(v, p):"}], preconditions=["p > 100"], cause="Falta validar."), limitations=["Só este arquivo."])
    assert settled(*value["findings"], limitations=value["limitations"]) == value


@pytest.mark.parametrize("changes, line, quote", [
    ({"line": 7}, 6, None), ({"line": 0}, 6, None), ({"line": 9999}, 6, None), ({"line": 5, "path": "preco.py"}, 6, None), ({"path": "./src/preco.py"}, 6, None), ({"path": "src\\preco.py"}, 6, None),
    ({"quote": "return v - v * p / 100"}, 6, "return v - v * p / 100"), ({"line": 10, "quote": "return v - v * p"}, 6, "return v - v * p"),  # the only line with this exact text
    ({"line": 11, "quote": "def outro(v,  p):"}, 9, "def outro(v, p):"), ({"quote": "\n    return v - v * p / 100\n"}, 6, None),
    ({"line": 5, "quote": "def desconto(v, p):\n    return v - v * p / 100"}, 5, "def desconto(v, p):")])
def test_a_line_that_was_counted_badly_is_corrected_by_its_text(changes, line, quote):
    result = settled(finding(**changes))
    item, = result["findings"]
    assert (item["path"], item["line"], item["quote"]) == ("src/preco.py", line, quote or finding()["quote"])
    assert ("corrected the line number of 1 quote" in " ".join(result["limitations"])) == (changes.get("line", 6) != line)


@pytest.mark.parametrize("changes", [{"quote": "return preco"}, {"path": "outside.py"}, {"line": True}, {"line": "6"}, {"quote": "\n"}, {"quote": ""}, {"quote": None}, {"path": None}, {"observation": ""},
                                     {"path": "src/b.py", "line": 1, "quote": "x = 2"}, {"path": "src/b.py", "line": 90, "quote": "}"}, {"severity": "high"},
                                     {"references": [{"role": "sink", "path": "src/preco.py", "line": 1, "quote": "inventado"}]}, {"references": None}, {"references": [None]},
                                     {"references": [{"role": "hacker", "path": "src/preco.py", "line": 1, "quote": "def total(itens):"}]}])
def test_an_invented_quote_or_another_shape_refuses_the_whole_report(changes):
    with pytest.raises(ValueError):
        settled(finding(), finding(**changes))


def test_equal_lines_use_the_nearest_one():
    files = {"a.py": "x = 1\n" + "\n" * 8 + "x = 1\n"}
    for line, expected in ((2, 1), (8, 10), (10, 10)):
        assert review_answer._place({"path": "a.py", "line": line, "quote": "x = 1"}, files) == ("a.py", expected, "x = 1")
    assert review_answer._place({"path": "a.py", "line": 5, "quote": "x = 1"}, {"a.py": "\nx = 1\n\n\n\n\n\nx = 1\n"}) is None  # as near to one as to the other


def test_a_detail_in_excess_does_not_lose_the_report():
    references = [{"role": "call", "path": "src/preco.py", "line": 1, "quote": "def total(itens):"}] * 2 + [{"role": "sink", "path": "src/preco.py", "line": 6, "quote": "    return v - v * p / 100"}]
    result = settled(finding(cause="", impact="i" * 5000, preconditions=["a", "", *["b"] * 20], references=references), limitations=["", *["l"] * 40], summary="s" * 5000)
    item, = result["findings"]
    assert item["references"] == references[:1] and item["cause"] is None and len(item["impact"]) == 4000 and len(item["preconditions"]) == 8
    assert len(result["limitations"]) == 16 and len(result["summary"]) == 4000 and len(settled(*[finding()] * 50)["findings"]) == 32


@pytest.mark.parametrize("value", [[], None, {}, {"summary": "", "findings": [], "limitations": []}, {"summary": "x", "findings": {}, "limitations": []}])
def test_the_strict_check_explains_an_answer_of_another_shape(value):
    with pytest.raises(ValueError):
        repository_actions.verify(review_answer.settled(value, FILES), FILES)


def test_a_large_answer_is_quick():
    files = {f"f{number}.py": "".join(f"linha {line} do arquivo\n" for line in range(3000)) for number in range(8)}
    references = [{"role": "call", "path": f"f{number}.py", "line": 1, "quote": "ausente  aqui"} for number in range(8)] * 20
    start = time.perf_counter()
    review_answer.settled(answer(*[finding(path="f1.py", line=5, quote="linha 2999 do arquivo", references=references)] * 32), files)
    assert time.perf_counter() - start < 20


def test_a_patch_inside_markdown_is_read():
    fields = {"justificativa": "Corrige.", "arquivos_tocados": ["a.py"], "testes_novos": [], "riscos": [], "patch": "diff --git a/a.py b/a.py\n"}
    assert patch_prompt.extract_response("```json\n" + json.dumps(fields) + "\n```").patch == fields["patch"]
    with pytest.raises(ValueError, match="JSON válido"):
        patch_prompt.extract_response("Não consigo fazer isso.")


@pytest.mark.parametrize("field", ["summary", "limitations", "observation", "recommendation", "cause", "impact", "preconditions"])
def test_sensitive_review_keeps_only_the_failed_attempt(tmp_path, capsys, monkeypatch, field):
    from unittest.mock import Mock
    from uuid import uuid4
    from anaconda_harness import claude_code, cli, ledger
    from anaconda_harness.experiment_data import fixture_repository
    from anaconda_harness.provenance import Reply

    repo, profile = tmp_path / "repo", tmp_path / "profile"
    fixture_repository(repo, FILES, "review fixture")
    marker = "synthetic" + uuid4().hex
    content = "senha=" + marker
    report = answer(finding())
    target = report if field in report else report["findings"][0]
    target[field] = [content] if field in {"limitations", "preconditions"} else content
    model = "claude-fixture"
    transport = Mock(return_value=Reply(json.dumps(report), {"output_tokens": 5}, {"reported_model": model}))
    monkeypatch.setattr(claude_code, "complete", transport)
    status = cli.main(["auditar", "--authorized", "--repo", str(repo), "--scope", "src/preco.py",
                       "--ledger-dir", str(profile), "--provider", "claude-code", "--model", model])
    transport.assert_called_once()
    output = capsys.readouterr()
    assert status == 1
    row, = ledger.recent_attempts(profile)
    assert row["state"] == "failed" and row["audit_id"] is None
    assert row["provider_execution"]["usage"]["output_tokens"] == 5
    assert marker not in output.out + output.err + str(row)
    assert not any(marker.encode() in path.read_bytes() for path in profile.rglob("*") if path.is_file())


@pytest.mark.parametrize("reference", [True, False])
def test_a_literal_citation_can_also_be_sensitive(reference):
    quote = 'user = "synthetic@example.invalid"'
    files = {**FILES, "src/user.py": quote + "\n"}
    source = {"path": "src/user.py", "line": 1, "quote": quote}
    item = finding(references=[{"role": "source", **source}]) if reference else finding(**source)
    with pytest.raises(ValueError, match="privacidade"):
        repository_actions.verify(answer(item), files)


def test_a_citation_that_reads_a_variable_contains_no_value():
    quote = 'token = os.environ["AUTH_TOKEN"]'
    repository_actions.verify(answer(finding(line=1, quote=quote)), {"src/preco.py": quote + "\n"})
