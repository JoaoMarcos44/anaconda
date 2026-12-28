"""Localized patch history keeps complete rejection reasons and literal paths."""
from types import SimpleNamespace

import pytest

from anaconda_harness import i18n, implementation, patch_ui


@pytest.mark.parametrize("source, english", [
    pytest.param(
        "diff com fim de linha CRLF recusado; envie com LF",
        "diff with CRLF line endings refused. Send it with LF",
        id="crlf",
    ),
    pytest.param(
        "quebra de linha escondida ('\\x0b' na linha 3 do diff): o Python a lê como linha nova, "
        "mas a revisão mostraria uma linha só; remova o caractere",
        "hidden line break ('\\x0b' on line 3 of the diff): Python reads it as a new line, "
        "but the review would show a single line. Remove the character",
        id="hidden-line-break",
    ),
])
@pytest.mark.parametrize("placement", ["alone", "before-path", "after-path"])
@pytest.mark.parametrize("language", ["en", "pt"])
@pytest.mark.parametrize("detail", [False, True], ids=["history", "detail"])
@pytest.mark.parametrize("rich", [False, True], ids=["plain", "rich"])
@pytest.mark.parametrize("structured", [False, True], ids=["legacy", "with-reasons"])
def test_patch_reason_language(source, english, placement, language, detail, rich, structured, monkeypatch, request, capsys):
    if rich:
        request.getfixturevalue("rich_tty")

    path = "src/ação.py"
    path_reason = f"arquivo fora do inventário: {path}"
    shown_reason = english if language == "en" else source
    shown_path = f"file outside the inventory: {path}" if language == "en" else path_reason
    if placement == "before-path":
        reasons, displayed = [source, path_reason], [shown_reason, shown_path]
    elif placement == "after-path":
        reasons, displayed = [path_reason, source], [shown_path, shown_reason]
    else:
        reasons, displayed = [source], [shown_reason]
    stored, expected = "; ".join(reasons), "; ".join(displayed)

    record = {
        "id": "patch_" + "a" * 32,
        "estado": "REJEITADO",
        "commit_base": "b" * 40,
        "motivo": stored,
        "arquivos": [],
        "criado_em": "2026-01-01T00:00:00Z",
        "desfechos": {"motivos": list(reasons)} if structured else {},
        "recibo_provedor": None,
    }
    monkeypatch.setattr(patch_ui, "patches", lambda _: [record])
    monkeypatch.setattr(patch_ui, "patch_record", lambda *_: record)
    monkeypatch.setattr(implementation, "resolve_id", lambda *_: record["id"])

    with i18n.using(language):
        patch_ui.handle_patch(SimpleNamespace(data_dir=None), "/patches", record["id"] if detail else "")

    output = " ".join(capsys.readouterr().out.split())
    if not detail and len(expected) > 120:
        expected = expected[:119].rstrip() + "…"
    assert expected in output
    assert record["motivo"] == stored


@pytest.mark.parametrize("stored, reasons, expected", [
    ("arquivo fora do inventário: src/ação.py; diff vazio",
     ["arquivo fora do inventário: src/ação.py; diff vazio"],
     "file outside the inventory: src/ação.py; diff vazio"),
    ("arquivo fora do inventário: src/ação.py; diff vazio",
     ["arquivo fora do inventário: src/ação.py", "diff vazio"],
     "file outside the inventory: src/ação.py; empty diff"),
    ("diff vazio", ["arquivo fora do inventário: old.py"], "empty diff"),
    ("diff vazio", [None], "empty diff"),
])
def test_recorded_reason_boundaries_preserve_paths_without_showing_an_older_failure(
        stored, reasons, expected, monkeypatch, capsys):
    record = {
        "id": "patch_" + "a" * 32, "estado": "REJEITADO", "motivo": stored, "arquivos": [],
        "criado_em": "2026-01-01T00:00:00Z", "desfechos": {"motivos": reasons},
    }
    monkeypatch.setattr(patch_ui, "patches", lambda _: [record])
    with i18n.using("en"):
        patch_ui.handle_patch(SimpleNamespace(data_dir=None), "/patches", "")
    shown = " ".join(capsys.readouterr().out.split())
    assert expected in shown and "old.py" not in shown
    assert record["motivo"] == stored
