"""A reviewed test keeps its real output tail and reports historical truncation honestly."""
import sys

import pytest

from anaconda_harness import i18n, implementation, patch_checks, sandbox_git


def test_reviewed_pytest_keeps_the_real_utf8_tail_through_record_and_screen(tmp_path, capsys):
    test_name = "test_synthetic_failure.py"
    (tmp_path / test_name).write_text(
        "import sys\n"
        "def test_failure():\n"
        "    line = ('\\u6c34\\U0001f332' * 10000) + ' LONG_END_\\u6c34\\U0001f332\\n'\n"
        "    sys.stdout.buffer.write(line.encode('utf-8'))\n"
        "    sys.stdout.buffer.write(b'1 passed, 0 failed (synthetic output)\\n')\n"
        "    sys.stdout.buffer.flush()\n"
        "    assert False, 'SYNTHETIC_FAILURE_CAUSE'\n",
        encoding="utf-8",
    )
    (tmp_path / "conftest.py").write_text(
        "def pytest_unconfigure(config):\n"
        "    print('FINAL_OUTPUT_SENTINEL', flush=True)\n",
        encoding="utf-8",
    )
    command = [sys.executable, "-m", "pytest", "-q", "-s", "--tb=short", "-p", "no:cacheprovider", test_name]

    result = sandbox_git.execute_reviewed(command, tmp_path, 60, must_pass=(test_name,), case_files=(test_name,))

    assert not result.timed_out
    assert result.code == 1  # Printed success text cannot change pytest's real result.
    expected = ("LONG_END_\u6c34\U0001f332", "SYNTHETIC_FAILURE_CAUSE", "FINAL_OUTPUT_SENTINEL")
    for text in expected:
        assert text in result.output
    assert len(result.output.encode("utf-8")) <= 64_000 + 200  # Existing bounded marker allowance.

    recorded = implementation._outcome(result, command)
    assert len(recorded["saida"]) <= 4_000
    assert recorded["codigo"] == 1
    for text in expected:
        assert text in recorded["saida"]

    with i18n.using("en"):
        patch_checks.show_output(recorded, "Candidate tests")
    screen = capsys.readouterr().out
    for text in expected:
        assert text in screen


@pytest.mark.parametrize("language, warning", [
    ("en", "end of the output"), ("pt", "fim da saída"),
])
@pytest.mark.parametrize("visual", [False, True], ids=["plain", "rich"])
def test_historical_prefix_is_not_described_as_the_real_end(capsys, request, language, warning, visual):
    if visual:
        request.getfixturevalue("rich_tty")
    marker = "\n[saída truncada]\n"
    output = "z" * (4_000 - len(marker)) + marker
    assert len(output) == 4_000
    recorded = {"codigo": 1, "saida": output, "tempo": 1.0, "estourou_prazo": False}

    with i18n.using(language):
        patch_checks.show_output(recorded, "Candidate tests")

    screen = " ".join(capsys.readouterr().out.split()).lower()
    assert warning in screen
    assert "last 1500 characters" not in screen
    assert "últimos 1500 caracteres" not in screen


def recorded(text, code=1, *, timed_out=False):
    return {"codigo": code, "saida": text, "tempo": 1.0, "estourou_prazo": timed_out}


@pytest.mark.parametrize("visual", [False, True], ids=["plain", "rich"])
@pytest.mark.parametrize("text, clipped", [
    ("line\r\n" * 290, False),
    ("\t" * 376, True),
    ("x" * 1500, False),
    ("x" * 1501, True),
])
def test_output_cutoff_is_measured_after_formatting(text, clipped, visual, request, capsys):
    if visual:
        request.getfixturevalue("rich_tty")
    patch_checks.show_output(recorded(text), "Tests")
    assert ("(last 1500 characters)" in capsys.readouterr().out) is clipped


@pytest.mark.parametrize("visual", [False, True], ids=["plain", "rich"])
@pytest.mark.parametrize("language, text", [("pt", "Last local check"), ("en", "Arquivo")])
def test_test_output_is_data_in_either_language(visual, language, text, request, capsys):
    if visual:
        request.getfixturevalue("rich_tty")
    with i18n.using(language):
        patch_checks.show_output(recorded(text), "Tests")
    assert text in capsys.readouterr().out


@pytest.mark.parametrize("visual", [False, True], ids=["plain", "rich"])
def test_output_escapes_non_newline_controls_instead_of_breaking_the_line(visual, request, capsys):
    if visual:
        request.getfixturevalue("rich_tty")
    patch_checks.show_output(recorded("start\rmiddle\u2028end\x1b[2J"), "Tests")
    text = capsys.readouterr().out
    assert "start\\u000dmiddle\\u2028end\\u001b[2J" in text


@pytest.mark.parametrize("language, status", [("en", "before pytest finished"), ("pt", "antes de o pytest concluir")])
def test_incomplete_process_diagnostic_follows_the_ui_language_without_altering_the_record(language, status, capsys):
    marker = "\n[saída truncada]\n"
    note = "\n[o processo terminou com código 0 antes de o pytest concluir]"
    original = "z" * (4000 - len(marker) - len(note)) + marker + note
    tests = recorded(original, sandbox_git.UNFINISHED_CODE)
    with i18n.using(language):
        patch_checks.show_output(tests, "Tests")
    screen = " ".join(capsys.readouterr().out.split())
    assert ("end of the output" if language == "en" else "fim da saída") in screen
    assert status in screen
    assert "last 1500 characters" not in screen and "últimos 1500 caracteres" not in screen
    assert tests["saida"] == original


@pytest.mark.parametrize("error", [OSError, ValueError])
def test_read_error_cannot_turn_partial_output_into_a_pass(monkeypatch, tmp_path, error):
    def partial(stream, parts):
        stream.read()
        parts.append(b"1 passed\n")
        raise error("synthetic pipe read failure")

    path = tmp_path / "test_valid.py"
    path.write_text("def test_valid(): pass\n", encoding="utf-8")
    monkeypatch.setattr(sandbox_git, "_read_tail", partial)
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", path.name]
    with pytest.raises(sandbox_git.SandboxError, match="saída"):
        sandbox_git.execute_reviewed(command, tmp_path, 60)


def test_reviewed_output_combines_stderr_and_stdout_in_order(tmp_path):
    path = tmp_path / "test_diagnostics.py"
    path.write_text(
        "import sys\n"
        "def test_diagnostics():\n"
        "    print('HEADER' + 'A' * 90000, flush=True)\n"
        "    print('OUT_FIRST', flush=True)\n"
        "    print('ERR_SECOND', file=sys.stderr, flush=True)\n"
        "    print('OUT_LAST', flush=True)\n",
        encoding="utf-8",
    )
    command = [sys.executable, "-m", "pytest", "-qs", "-p", "no:cacheprovider", path.name]
    result = sandbox_git.execute_reviewed(command, tmp_path, 60)
    assert not result.timed_out and result.code == 0
    assert "HEADER" not in result.output
    assert "OUT_FIRST\nERR_SECOND\nOUT_LAST" in result.output.replace("\r\n", "\n")


@pytest.mark.parametrize("language, hint", [("en", "last 1500 captured characters"), ("pt", "últimos 1500 caracteres capturados")])
@pytest.mark.parametrize("visual", [False, True], ids=["plain", "rich"])
def test_timeout_describes_captured_output_without_claiming_completion(language, hint, visual, request, capsys):
    if visual:
        request.getfixturevalue("rich_tty")
    tests = recorded("x" * 3986 + "\nSTILL_RUNNING", -1, timed_out=True)
    with i18n.using(language):
        patch_checks.show_output(tests, "Tests")
    screen = " ".join(capsys.readouterr().out.split())
    assert hint in screen and "STILL_RUNNING" in screen
    assert ("timed out" if language == "en" else "prazo esgotado") in screen


@pytest.mark.parametrize("code", [0, 1, sandbox_git.UNFINISHED_CODE])
def test_marker_text_inside_the_output_is_never_mistaken_for_runner_metadata(code, capsys):
    literal = "\n[saída truncada]\n\n[o processo terminou com código 0 antes de o pytest concluir]"
    body = literal + ("more output" if code == sandbox_git.UNFINISHED_CODE else "")
    patch_checks.show_output(recorded("x" * (4000 - len(body)) + body, code), "Tests")
    screen = capsys.readouterr().out
    assert "saída truncada" in screen and "antes de o pytest concluir" in screen
    assert "older record" not in screen and "before pytest finished" not in screen
