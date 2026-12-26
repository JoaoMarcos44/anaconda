"""Literal source locations survive canonical spelling, case folding and repeated queries."""
from unicodedata import normalize

import pytest

from anaconda_harness import i18n, retrieval, snapshot
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.terminal import Session


def project(tmp_path, files):
    repo = tmp_path / "repo"
    fixture_repository(repo, files, "Unicode search")
    return snapshot.inventory(repo, "src")


@pytest.mark.parametrize("word, plain, fragments", [
    ("ação", "acao", "ac a o"),
    ("café", "cafe", "caf e"),
    ("rápido", "rapido", "ra pido"),
])
def test_canonical_forms_match_without_losing_the_accent(tmp_path, word, plain, fragments):
    decomposed = normalize("NFD", word.upper())
    lines = [fragments, plain, word + "_local", decomposed, word, decomposed + "_local"]
    index = project(tmp_path, {"src/a.go": "".join("// " + line + "\r\n" for line in lines)})
    expected = [(4, True), (5, True), (3, False), (6, False)]
    for query in (word, decomposed, f"{word} {decomposed}"):
        report = retrieval.search_index(index, query)
        assert report["coverage"]["candidate_results"] == len(expected)
        assert [(hit["start_line"], hit["exact_match"]) for hit in report["results"]] == expected
        for hit in report["results"]:
            assert hit["snippet"] == "// " + lines[hit["start_line"] - 1]
            assert hit["signals"]["lexical"] == 4
    plain_hits = retrieval.search_index(index, plain)["results"]
    assert [(hit["start_line"], hit["exact_match"]) for hit in plain_hits] == [(2, True)]


def test_composed_and_decomposed_words_outside_the_capture_keep_their_paths_and_pages(tmp_path):
    name = normalize("NFD", "ação")
    files = {f"src/m{n:02}.go": f"// ac a o\n// {name} {name}\n" for n in range(41)}
    path = f"src/{name}_local.go"
    files[path] = "package main\n"
    index = project(tmp_path, files)
    expected = {(p, 2, True) for p in files if p != path} | {(path, 1, False)}
    for query in ("AÇÃO", name):
        hits = []
        for page, count in enumerate((20, 20, 2), 1):
            report = retrieval.search_index(index, query, page=page)
            coverage = report["coverage"]
            assert coverage["candidate_results"] == coverage["read_files"] == len(expected)
            assert coverage["returned_results"] == count
            assert coverage["unread_files"] == 0
            hits.extend(report["results"])
        assert [(h["path"], h["start_line"], h["exact_match"]) for h in hits][-1] == (path, 1, False)
        assert {(h["path"], h["start_line"], h["exact_match"]) for h in hits} == expected
        assert all(h["snippet"] == f"// {name} {name}" and h["score"] == 4 for h in hits[:-1])


def test_repeated_term_preserves_the_whole_name_and_its_direct_callee_at_the_cutoff(tmp_path):
    index = project(tmp_path, {
        "src/a.py": "# ação_anual\n" * 24,
        "src/b.py": "def taxa(): return 1\n\ndef ação(): return taxa()\n",
    })
    first = retrieval.search_index(index, "ação")
    definition, called = first["results"][:2]
    assert definition["declares"] and definition["exact_match"] and definition["start_line"] == 3
    assert called["called_by_match"] and called["start_line"] == 1
    assert first["coverage"]["candidate_results"] == 26
    assert retrieval.search_index(index, "ação AÇÃO ação") == first
    assert retrieval.search_index(index, normalize("NFD", "ação ação")) == first


@pytest.mark.parametrize("whole", [True, False])
def test_long_excerpt_uses_original_code_points_after_mixed_normalization_and_casefold(tmp_path, whole):
    word = normalize("NFD", "AÇÃO")
    prefix = "# " + ("ação_anual " if whole else "") + ("ß café " + normalize("NFD", "café ") + "İ ") * 80
    line = prefix + (word if whole else word + "_mensal") + " fim" * 80
    index = project(tmp_path, {"src/nota.py": line + "\n"})
    for query in ("ação", word):
        hit, = retrieval.search_index(index, query)["results"]
        offset = len(prefix) - (retrieval.MAX_SNIPPET_CHARS - len(word)) // 2
        assert hit["exact_match"] is whole and hit["snippet_truncated"]
        assert hit["snippet_start_column"] == offset + 1
        assert hit["snippet"] == line[offset:offset + retrieval.MAX_SNIPPET_CHARS]


@pytest.mark.parametrize("language, command, label, hint", [
    ("pt", "/buscar", "trecho", "/ler CAMINHO:LINHA"),
    ("en", "/search", "excerpt", "/read PATH:LINE"),
])
def test_console_localizes_the_excerpt_label_but_keeps_path_and_source(tmp_path, capsys, language, command, label, hint):
    path, word = "src/relatório.py", normalize("NFD", "ação")
    prefix = "# " + normalize("NFD", "estação ") * 60
    line = prefix + word + " fim" * 80
    index = project(tmp_path, {path: "# ac a o\n" + line + "\n"})
    offset = len(prefix) - (retrieval.MAX_SNIPPET_CHARS - len(word)) // 2
    with i18n.using(language):
        Session(repo=index.repo, scope="src", data_dir=tmp_path / "profile").execute(f"{command} ação")
    text = capsys.readouterr().out
    assert f"{path}:2  ({label}, col. {offset + 1})  {line[offset:offset + retrieval.MAX_SNIPPET_CHARS]}" in text
    assert hint in text and f"{path}:1 " not in text


@pytest.mark.parametrize("compound, word", [("caféDiário", "café"), ("verÍndice", "Índice")])
def test_accented_letters_can_border_a_camel_case_component(tmp_path, compound, word):
    name = normalize("NFD", compound)
    prefix = "// " + "texto " * 55
    line = prefix + name + " fim" * 80
    index = project(tmp_path, {"src/m.go": line + "\n"})
    hit, = retrieval.search_index(index, word.lower())["results"]
    part = normalize("NFD", word)
    offset = line.index(part) - (retrieval.MAX_SNIPPET_CHARS - len(part)) // 2
    assert not hit["exact_match"] and hit["snippet_start_column"] == offset + 1
    assert hit["snippet"] == line[offset:offset + retrieval.MAX_SNIPPET_CHARS]


def test_unicode_match_does_not_bypass_scope_or_withheld_content(tmp_path):
    word = normalize("NFD", "ação")
    files = {f"src/a{n:02}.go": "// normal\n" for n in range(40)}
    files.update({
        "src/b.go": f"// {word}\n",
        "src/z.py": f"# {word}\nprivate_token = 'synthetic-sensitive-value'\n",
        "elsewhere/other.py": f"# {word}\n",
    })
    report = retrieval.search_index(project(tmp_path, files), "ação")
    assert report["coverage"]["withheld_files"] == 1
    assert report["coverage"]["candidate_results"] == 1
    assert report["results"][0]["path"] == "src/b.go"
    assert all(text not in str(report) for text in ("src/z.py", "elsewhere/", "synthetic-sensitive-value"))


def test_call_selector_uses_original_ast_columns_and_literal_paths(tmp_path):
    path = normalize("NFD", "src/café.py")
    prefix = 'def main(): label = "' + normalize("NFD", "ação ") * 75 + '"; return '
    line = prefix + 'valor() + "' + " " * 300 + '"'
    index = project(tmp_path, {path: "def valor(): return 1\n" + line + "\n"})
    hit, = retrieval.search_index(index, "callers:valor@" + path)["results"]
    offset = len(prefix) - (retrieval.MAX_SNIPPET_CHARS - len("valor")) // 2
    assert hit["path"] == path and hit["start_line"] == 2
    assert hit["snippet_start_column"] == offset + 1
    assert hit["snippet"] == line[offset:offset + retrieval.MAX_SNIPPET_CHARS]
    assert not retrieval.search_index(index, "callers:valor@" + normalize("NFC", path))["results"]
