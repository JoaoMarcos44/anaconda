"""Long diagnostics keep real locations without joining unrelated lines."""

import pytest

from anaconda_harness import error_places, error_text
from anaconda_harness.conversation import _index
from tests.test_error_places import CAIXA, JS_PATH, ROOT, prepared, project as project


def _python_log(padding):
    return "\n".join([
        "Traceback (most recent call last):",
        *(["test output"] * padding),
        f'  File "{ROOT}src\\loja\\caixa.py", line 19, in fechar',
        "    z = x + 77",
        *(["test output"] * padding),
        "TypeError: x",
    ])


def _eslint_log(padding):
    return "\n".join([
        "Linting",
        *(["build output"] * padding),
        f"{ROOT}web\\total.js",
        "  7:5  error  'x' is not defined  no-undef",
        *(["build output"] * padding),
        "✖ 1 problem (1 error, 0 warnings)",
    ])


@pytest.mark.parametrize("padding", [0, 198, 199])
def test_python_frame_in_the_middle_matches_the_short_log(padding):
    expected = list(error_text.written(_python_log(0)))
    assert len(expected) == 1
    assert (expected[0].line, expected[0].code, expected[0].name) == (19, "z = x + 77", "fechar")
    assert list(error_text.written(_python_log(padding))) == expected


def test_middle_python_frame_remaps_to_the_same_committed_code(project):
    short = prepared(project, _python_log(0))[2].sources
    long = prepared(project, _python_log(199))[2].sources
    assert short.paths == (CAIXA,)
    assert 12 in short.lines_by_path[0][1]
    assert f"linhas do erro que ficam em outro lugar no commit: 19 → {CAIXA}:12" in short.notes
    assert (long.paths, long.lines_by_path, long.notes) == (short.paths, short.lines_by_path, short.notes)


@pytest.mark.parametrize("padding", [0, 198, 199])
def test_eslint_file_and_diagnostic_in_the_middle_match_the_short_log(padding):
    expected = list(error_text.written(_eslint_log(0)))
    assert len(expected) == 1
    assert expected[0].path.replace("\\", "/").endswith(JS_PATH)
    assert expected[0].line == 7
    assert list(error_text.written(_eslint_log(padding))) == expected


def test_middle_eslint_diagnostic_selects_the_same_source(project):
    short = prepared(project, _eslint_log(0))[2].sources
    long = prepared(project, _eslint_log(199))[2].sources
    assert short.paths == (JS_PATH,)
    assert 7 in short.lines_by_path[0][1]
    assert (long.paths, long.lines_by_path, long.notes) == (short.paths, short.lines_by_path, short.notes)


def test_source_line_after_a_large_gap_is_not_attached_to_a_frame():
    frame = f'  File "{ROOT}src\\loja\\caixa.py", line 19, in fechar'
    code = "    z = x + 77"
    assert next(error_text.written(frame + "\n" + code)).code == "z = x + 77"
    text = "\n".join([*(["test output"] * 199), frame, *(["test output"] * 50),
                      code, *(["test output"] * 198), "TypeError: x"])
    places = list(error_text.written(text))
    assert len(places) == 1 and places[0].line == 19 and places[0].code == ""


def test_eslint_lines_separated_by_a_large_gap_are_not_combined():
    path = "web/total.js"
    diagnostic = "  7:5  error  'x' is not defined  no-undef"
    assert len(list(error_text.written(path + "\n" + diagnostic))) == 1
    text = "\n".join([*(["build output"] * 199), path, *(["build output"] * 50),
                      diagnostic, *(["build output"] * 199)])
    assert list(error_text.written(text)) == []


def test_many_diagnostics_still_limit_selected_places(project):
    text = "\n".join(f"{CAIXA}:{number}: error: invalid operation" for number in range(1, 601))
    assert len(text) < error_text.LONGEST
    index = _index(project.revision())
    places = error_places.cited(text, lambda: index)
    assert 1 <= len(places) <= 8
    assert {place.path for place in places} == {CAIXA}
    assert len({(place.path, place.line) for place in places}) == len(places)


def test_the_longest_question_limit_still_avoids_reading_the_index():
    text = "x" * (error_text.LONGEST + 1) + f"\n{CAIXA}:7: error: invalid operation"
    assert error_places.cited(text, lambda: pytest.fail("the oversized question must not read the index")) == []


def test_loggers_with_dotted_names_do_not_consume_the_diagnostic_limit():
    log = "INFO app.loaders.products completed operation\n" * 220
    frame = _python_log(0)
    assert list(error_text.written(log + frame + "\n" + log)) == list(error_text.written(frame))


def test_repeated_last_python_frame_has_priority_after_middle_frames(project):
    frame = [f'  File "{ROOT}src\\loja\\caixa.py", line 7, in abrir', "    y = x + 11"]
    library_frames = [line for n in range(110) for line in (
        f'  File "C:\\venv\\Lib\\site-packages\\dep{n}.py", line 1, in run', "    run()",
    )]
    middle_frames = [line for n in range(9) for line in (
        f'  File "{ROOT}m{n}.py", line 2, in f{n}', f"    return {n}",
    )]
    text = "\n".join(["Traceback (most recent call last):", *frame, *library_frames,
                      *middle_frames, *library_frames, *frame, "TypeError: x"])
    index = _index(project.revision())

    places = error_places.cited(text, lambda: index)

    assert len(places) == 8
    assert places[0] == error_places.Place(CAIXA, 7)


def test_eslint_keeps_last_diagnostics_after_a_long_run():
    path = f"{ROOT}web\\total.js"
    diagnostics = [f"  {n}:1  error  'x' is not defined  no-undef" for n in range(1, 601)]
    text = "\n".join([path, *diagnostics, "", "✖ 600 problems (600 errors, 0 warnings)"])

    places = list(error_text.written(text))

    assert places[0].line == 1
    assert places[-1].line == 600
    assert all(place.path == path for place in places)


def test_eslint_recovers_header_omitted_before_last_diagnostics():
    other = f"{ROOT}web\\other.js"
    path = f"{ROOT}web\\total.js"
    warnings = [f"  {n}:1  warning  'x' is assigned a value but never used  no-unused-vars" for n in range(1, 201)]
    errors = [f"  {n}:1  error  'x' is not defined  no-undef" for n in range(1, 201)]
    text = "\n".join([other, *warnings, "", path, *errors, "", "✖ 400 problems (200 errors, 200 warnings)"])

    places = {(place.path, place.line) for place in error_text.written(text)}

    assert {(path, 1), (path, 200)} <= places


def test_eslint_does_not_carry_header_across_a_report_separator():
    path = f"{ROOT}web\\total.js"
    diagnostics = [f"  {n}:1  error  'x' is not defined  no-undef" for n in range(1, 221)]
    orphaned = [f"  {n}:1  error  'y' is not defined  no-undef" for n in range(221, 421)]
    text = "\n".join([path, *diagnostics, "", "✖ 220 problems (220 errors, 0 warnings)", *orphaned])

    places = list(error_text.written(text))

    assert places
    assert all(place.path == path and place.line <= 220 for place in places)


def test_longer_middle_log_line_does_not_hide_a_wrapped_python_frame():
    first = '  File "src/' + "a" * 30
    second = '.py", line 7, in fail'
    text = "\n".join([*(["INFO job started"] * 200),
                      "INFO 2026-12-27 12:00:00,000 request processing completed",
                      *(["INFO job started"] * 200),
                      "Traceback (most recent call last):", first, second,
                      "    return value", "TypeError: x"])

    place, = error_text.written(text)

    assert (place.path, place.line, place.code, place.name) == ("src/" + "a" * 30 + ".py", 7, "return value", "fail")
