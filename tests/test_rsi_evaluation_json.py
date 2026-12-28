"""Require unambiguous evaluator JSON and diagnostics that do not disclose its contents."""
from __future__ import annotations

import json
from pathlib import Path
import traceback
from types import SimpleNamespace

import pytest

from anaconda_harness import rsi, rsi_cases
from tests.test_rsi_cases import draft


JSON_ERROR = "A saída do avaliador não é um objeto JSON válido."
PRIVATE_MARKER = "SEGREDO_X"
ESCAPED_DUPLICATE = br'{"SEGREDO_X": 1, "\u0053EGREDO_X": 2}'


def _evaluate_bytes(tmp_path, monkeypatch, payload):
    def run(_command, _worktree, _limit, *, evaluation):
        _evaluator, _dataset, output = evaluation
        Path(output).write_bytes(payload)
        return SimpleNamespace(code=0, timed_out=False)

    monkeypatch.setattr(rsi, "_run_timed", run)
    return rsi.evaluate_with_ab(tmp_path / "evaluator.py", tmp_path, tmp_path)


def _assert_private_error(error):
    assert str(error) == JSON_ERROR
    assert PRIVATE_MARKER not in "".join(traceback.format_exception(error))


@pytest.mark.parametrize("payload", [
    pytest.param(br'{"SEGREDO_X": 1, "SEGREDO_X": 2}', id="duplicate-root"),
    pytest.param(br'{"outer": {"SEGREDO_X": 1, "SEGREDO_X": 2}}', id="duplicate-nested-object"),
    pytest.param(br'{"items": [{"SEGREDO_X": 1, "SEGREDO_X": 2}]}', id="duplicate-object-in-array"),
    pytest.param(ESCAPED_DUPLICATE, id="duplicate-escaped-name"),
    pytest.param(r'{"items": [{"SEGREDO_X_ñ": 1, "SEGREDO_X_\u00f1": 2}]}'.encode("utf-8"),
                 id="duplicate-unicode-name"),
    pytest.param(br'{"outer": [0, {"SEGREDO_X": NaN}]}', id="nan"),
    pytest.param(br'{"SEGREDO_X": Infinity}', id="positive-infinity"),
    pytest.param(br'{"SEGREDO_X": -Infinity}', id="negative-infinity"),
    pytest.param(br'{"outer": [1e400], "SEGREDO_X": 1}', id="positive-float-overflow"),
    pytest.param(br'{"SEGREDO_X": -1e400}', id="negative-float-overflow"),
    pytest.param(br'["SEGREDO_X"]', id="root-array"),
    pytest.param(br'"SEGREDO_X"', id="root-string"),
    pytest.param(b"null", id="root-null"),
    pytest.param(b"true", id="root-boolean"),
    pytest.param(b"42", id="root-number"),
    pytest.param(b"", id="empty"),
    pytest.param(br'{"SEGREDO_X": }', id="missing-value"),
    pytest.param(br'{"SEGREDO_X": 1,}', id="trailing-comma"),
    pytest.param(br'{"SEGREDO_X": 1} SEGREDO_X', id="trailing-text"),
    pytest.param(b'{"SEGREDO_X": "\xff"}', id="invalid-utf8"),
    pytest.param(b'{"SEGREDO_X": "\xc3"}', id="incomplete-utf8"),
    pytest.param(b'{"SEGREDO_X":' + b"[" * 10_000 + b"0" + b"]" * 10_000 + b"}",
                 id="excessive-array-depth"),
    pytest.param(b'{"SEGREDO_X":' + b'{"inner":' * 10_000 + b"0" + b"}" * 10_001,
                 id="excessive-object-depth"),
])
def test_invalid_evaluator_json_has_a_fixed_private_error(tmp_path, monkeypatch, payload):
    with pytest.raises(ValueError) as error:
        _evaluate_bytes(tmp_path, monkeypatch, payload)
    _assert_private_error(error.value)


def _nested(depth, kind):
    value = 'quote " \\ escaped \\" ' + ('[{]}' * 100) + '\\'
    for index in range(depth - 1):
        value = [value] if kind == 'array' or kind == 'mixed' and index % 2 else {"inner": value}
    return {PRIVATE_MARKER: value}


@pytest.mark.parametrize("kind", ["array", "object", "mixed"])
def test_depth_counts_containers_only_and_includes_the_root(tmp_path, monkeypatch, kind):
    allowed = _nested(64, kind)
    assert _evaluate_bytes(tmp_path, monkeypatch, json.dumps(allowed).encode()) == allowed
    with pytest.raises(ValueError) as error:
        _evaluate_bytes(tmp_path, monkeypatch, json.dumps(_nested(65, kind)).encode())
    _assert_private_error(error.value)


@pytest.mark.parametrize("name", ["casos.jsonl", "gabarito.jsonl"])
def test_extra_metadata_cannot_hide_excessive_depth(draft, name):
    root, _, _ = draft
    document = root / name
    lines = document.read_text(encoding="utf-8").splitlines()
    record = json.loads(lines[0])
    for depth in (64, 65):
        lines[0] = json.dumps({**record, **_nested(depth, "mixed")})
        document.write_text("\n".join(lines) + "\n", encoding="utf-8")
        if depth == 64:
            assert rsi_cases.inspect_cases(root).by_id
        else:
            with pytest.raises(rsi_cases.CaseError) as error:
                rsi_cases.inspect_cases(root)
            assert (error.value.code, error.value.source, error.value.line) == ("invalid_record", name, 1)
            assert PRIVATE_MARKER not in repr(error.value)


def test_valid_json_accepts_finite_numbers_separate_keys_and_unicode(tmp_path, monkeypatch):
    payload = (
        '{"primeiro": {"mesma": 1}, "segundo": {"mesma": 2}, '
        '"lista": [{"mesma": 3}, {"mesma": 4}], '
        '"números": [0, -2, 3.25, 6e2, 1e308, -1e308], '
        '"mensagem": "ação 🚀", "escape": "\\u00e7", "outros": [true, false, null]}'
    ).encode("utf-8")

    result = _evaluate_bytes(tmp_path, monkeypatch, payload)

    assert result == {
        "primeiro": {"mesma": 1}, "segundo": {"mesma": 2},
        "lista": [{"mesma": 3}, {"mesma": 4}],
        "números": [0, -2, 3.25, 600.0, 1e308, -1e308],
        "mensagem": "ação 🚀", "escape": "ç", "outros": [True, False, None],
    }


def test_real_evaluator_rejects_escaped_duplicate_name(tmp_path):
    worktree = tmp_path / "worktree"
    package = worktree / "anaconda_harness"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    dataset = tmp_path / "dataset"
    dataset.mkdir()
    evaluator = tmp_path / "evaluator.py"
    evaluator.write_text(
        "from pathlib import Path\n"
        "import sys\n"
        f"Path(sys.argv[2]).write_bytes({ESCAPED_DUPLICATE!r})\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError) as error:
        rsi.evaluate_with_ab(evaluator, worktree, dataset)
    _assert_private_error(error.value)


@pytest.mark.parametrize("name", ["casos.jsonl", "gabarito.jsonl"])
@pytest.mark.parametrize("number", ["NaN", "Infinity", "-Infinity", "1e400", "-1e400"])
def test_metadata_and_result_must_both_reject_nonfinite_numbers(draft, name, number):
    root, _, _ = draft
    document = root / name
    text = document.read_text(encoding="utf-8")
    document.write_text(text.replace("{", '{"SEGREDO_X": [' + number + '], ', 1), encoding="utf-8")
    with pytest.raises(rsi_cases.CaseError) as error:
        rsi_cases.inspect_cases(root)
    assert (error.value.code, error.value.source, error.value.line) == ("invalid_record", name, 1)
    assert PRIVATE_MARKER not in repr(error.value)
