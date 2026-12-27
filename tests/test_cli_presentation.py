"""Presentation of the CLI: sectioned help, short errors and human views on a rich terminal.

Plain output (pipes, capsys) and ``--format json`` keep the legacy bytes; the parse
semantics extend origin/main 715b809 with aliases, compact search, model discovery, review excerpts and patch options.
Rich mode needs a real TTY (D1): tests
force it with the ``rich_tty`` fixture of ``conftest.py``; FORCE_COLOR changes nothing.
"""
from __future__ import annotations

import argparse
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import pytest

from anaconda_harness import cli, cli_help, cli_views, theme
from anaconda_harness.review import DEFAULT_MODELS, SKILLS
from anaconda_harness.static_rules import BY_ID

ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_RULES, _SKILLS, _PROVIDERS = tuple(BY_ID), tuple(SKILLS), tuple(DEFAULT_MODELS)

# Parser contract including model discovery, focused implementation and local source investigations.
# Keep every prior format, option, destination, type, default and action. English metavars
# replace inline choices, which are still validated and listed in the help text.
FROZEN_ACTIONS = (
    ((), 'words', None, None, '*', None, None, '_StoreAction', 'TEXT'),
    (('--allow-path',), 'allow_path', None, None, None, None, None, '_AppendAction', 'PATH'),
    (('--alvo',), 'alvo', None, None, None, None, None, '_AppendAction', 'PATH'),
    (('--analyze', '--forense', '--forensic'), 'analyze', False, None, 0, True, None, '_StoreTrueAction', None),
    (('--attempts',), 'attempts', None, None, '?', '', None, '_StoreAction', 'ATTEMPT_ID'),
    (('--authorized',), 'authorized', False, None, 0, True, None, '_StoreTrueAction', None),
    (('--batch', '--lote'), 'batch', None, None, None, None, 'int', '_StoreAction', 'N'),
    (('--benchmark',), 'benchmark', None, None, None, None, 'Path', '_StoreAction', 'RESULTS_JSON'),
    (('--benchmark-cases',), 'benchmark_cases', False, None, 0, True, None, '_StoreTrueAction', None),
    (('--blue',), 'blue', False, None, 0, True, None, '_StoreTrueAction', None),
    (('--budget-bytes', '--budget-tokens'), 'budget_tokens', 32000, None, None, None, 'int', '_StoreAction', 'BYTES'),
    (('--case-id',), 'case_id', None, None, None, None, None, '_StoreAction', 'ID'),
    (('--claims',), 'claims', None, None, None, None, None, '_StoreAction', 'AUDIT_ID'),
    (('--cobertura', '--coverage'), 'cobertura', False, None, 0, True, None, '_StoreTrueAction', None),
    (('--compare',), 'compare', None, None, None, None, None, '_StoreAction', 'AUDIT_ID'),
    (('--config-path',), 'config_path', None, None, None, None, None, '_AppendAction', 'PATH'),
    (('--console',), 'console', False, None, 0, True, None, '_StoreTrueAction', None),
    (('--corrigir', '--repair'), 'corrigir', None, None, None, None, None, '_AppendAction', 'PATCH_ID'),
    (('--deny-path',), 'deny_path', None, None, None, None, None, '_AppendAction', 'PATH'),
    (('--doctor',), 'doctor', False, None, 0, True, None, '_StoreTrueAction', None),
    (('--effort', '--esforco'), 'effort', None, None, None, None, None, '_StoreAction', 'LEVEL'),
    (('--encrypt-profile',), 'encrypt_profile', False, None, 0, True, None, '_StoreTrueAction', None),
    (('--evidence-file',), 'evidence_file', None, None, None, None, 'Path', '_StoreAction', 'JSON_FILE'),
    (('--expect-selection',), 'expect_selection', None, None, None, None, None, '_StoreAction', 'SHA256'),
    (('--expected-root',), 'expected_root', None, None, None, None, None, '_StoreAction', 'ROOT'),
    (('--format',), 'format', None, ('json', 'markdown', 'text', 'sarif', 'compact'), None, None, None, '_StoreAction', 'FORMAT'),
    (('--from-line', '--da-linha'), 'from_line', None, None, None, None, 'int', '_StoreAction', 'N'),
    (('--include-config',), 'include_config', False, None, 0, True, None, '_StoreTrueAction', None),
    (('--index',), 'index', False, None, 0, True, None, '_StoreTrueAction', None),
    (('--language', '--linguagem'), 'language', None, None, None, None, None, '_AppendAction', 'NAME'),
    (('--ledger-dir',), 'ledger_dir', '.anaconda', None, None, None, 'Path', '_StoreAction', 'DIRECTORY'),
    (('--lente', '--lens'), 'lente', None, None, None, None, None, '_AppendAction', 'ID'),
    (('--lentes-auto', '--auto-lenses'), 'lentes_auto', False, None, 0, True, None, '_StoreTrueAction', None),
    (('--minimize',), 'minimize', None, None, None, None, 'Path', '_StoreAction', 'JSON'),
    (('--model',), 'model', None, None, None, None, None, '_StoreAction', 'MODEL'),
    (('--models',), 'models', False, None, 0, True, None, '_StoreTrueAction', None),
    (('--note',), 'note', None, None, None, None, None, '_StoreAction', 'NOTE'),
    (('--novo', '--new-file'), 'novo', None, None, None, None, None, '_AppendAction', 'PATH.py'),
    (('--ochiai',), 'ochiai', None, None, None, None, 'Path', '_StoreAction', 'JSON'),
    (('--plan',), 'plan', False, None, 0, True, None, '_StoreTrueAction', None),
    (('--policy',), 'policy', False, None, 0, True, None, '_StoreTrueAction', None),
    (('--previa', '--preview'), 'previa', False, None, 0, True, None, '_StoreTrueAction', None),
    (('--privacy',), 'privacy', False, None, 0, True, None, '_StoreTrueAction', None),
    (('--prompt',), 'prompt', None, None, None, None, None, '_StoreAction', 'TEXT'),
    (('--provider',), 'provider', 'codex', _PROVIDERS, None, None, None, '_StoreAction', 'PROVIDER'),
    (('--repo',), 'repo', None, None, None, None, 'Path', '_StoreAction', 'PATH'),
    (('--report',), 'report', None, None, None, None, None, '_StoreAction', 'AUDIT_ID'),
    (('--review-bytes',), 'review_bytes', None, None, None, None, 'int', '_StoreAction', 'BYTES'),
    (('--rule',), 'rule', None, _RULES, None, None, None, '_AppendAction', 'RULE'),
    (('--rules',), 'rules', False, None, 0, True, None, '_StoreTrueAction', None),
    (('--scope',), 'scope', None, None, None, None, None, '_StoreAction', 'PATH'),
    (('--search',), 'search', None, None, None, None, None, '_StoreAction', 'QUERY'),
    (('--send-mode',), 'send_mode', None, ('allow', 'deny'), None, None, None, '_StoreAction', 'MODE'),
    (('--set-policy',), 'set_policy', False, None, 0, True, None, '_StoreTrueAction', None),
    (('--skill',), 'skill', None, _SKILLS, None, None, None, '_StoreAction', 'FOCUS'),
    (('--skills',), 'skills', False, None, 0, True, None, '_StoreTrueAction', None),
    (('--slice',), 'slice', None, None, None, None, 'int', '_StoreAction', 'LINE'),
    (('--status',), 'status', None, None, None, None, None, '_StoreAction', 'FINDING_ID'),
    (('--target',), 'target', None, None, None, None, None, '_AppendAction', 'PATH'),
    (('--test-results',), 'test_results', None, None, None, None, 'Path', '_StoreAction', 'JSON_FILE'),
    (('--testes', '--tests'), 'testes', None, None, None, None, None, '_AppendAction', 'PATH'),
    (('--to',), 'to', None, None, None, None, None, '_StoreAction', 'STATE'),
    (('--transition',), 'transition', None, None, None, None, None, '_StoreAction', 'FINDING_ID'),
    (('--verify-evidence',), 'verify_evidence', None, None, None, None, None, '_StoreAction', 'AUDIT_ID'),
    (('--yes-i-reviewed',), 'yes_i_reviewed', None, None, None, None, None, '_StoreAction', 'PATCH_ID'),
)
FROZEN_EXCLUSIVE = [
    ('--analyze', '--compare', '--index', '--plan', '--policy', '--privacy', '--prompt', '--search',
     '--set-policy'),
    ('--attempts', '--benchmark', '--benchmark-cases', '--claims', '--console', '--doctor', '--encrypt-profile',
     '--minimize', '--models', '--ochiai', '--report', '--rules', '--skills', '--status', '--transition', '--verify-evidence'),
]
SECTIONS = ("Modes (choose one)", "Repository actions (choose one)", "Repository and selection", "Local analysis",
            "Review and provider", "Lenses", "Send policy", "Decisions and patches", "Output and data")


@pytest.fixture
def plain(monkeypatch):
    monkeypatch.setenv("COLUMNS", "100")


@pytest.fixture
def rich(rich_tty):
    """Rich layout without colour on a 100-column terminal: the text a colourless terminal shows."""
    return rich_tty(width=100)


@pytest.fixture
def color(rich_tty):
    return rich_tty(width=100, color=True)


def _describe(action):
    default = action.default
    return (tuple(action.option_strings), action.dest, str(default) if isinstance(default, Path) else default,
            tuple(action.choices) if action.choices else None, action.nargs, action.const,
            getattr(action.type, "__name__", None), type(action).__name__, action.metavar)


def _help(capsys):
    with pytest.raises(SystemExit) as stopped:
        cli.main(["--help"])
    assert stopped.value.code == 0
    return capsys.readouterr()


def _error(args, capsys):
    with pytest.raises(SystemExit) as stopped:
        cli.main(args)
    captured = capsys.readouterr()
    assert stopped.value.code == 2 and captured.out == ""
    return captured.err


# ---------------------------------------------------------------- parse semantics

def test_parse_semantics_match_origin_main():
    parser = cli._build_parser()
    actions = [a for a in parser._actions if not isinstance(a, (argparse._HelpAction, argparse._VersionAction))]
    assert sorted(_describe(a) for a in actions) == sorted(FROZEN_ACTIONS)
    exclusive = sorted(tuple(sorted(a.option_strings[0] for a in g._group_actions))
                       for g in parser._mutually_exclusive_groups)
    assert exclusive == sorted(FROZEN_EXCLUSIVE)
    assert parser.allow_abbrev is False
    assert [a.option_strings for a in parser._actions if isinstance(a, argparse._HelpAction)] == [["-h", "--help"]]


def test_skill_choices_are_still_validated(capsys):
    err = _error(["--skill", "inexistente", "--skills"], capsys)
    assert "invalid choice" in err and "context-builder" in err
    args = cli._build_parser().parse_intermixed_args(["--skill", "code-review", "/ajuda", "--budget-tokens", "7"])
    assert (args.skill, args.words, args.budget_tokens) == ("code-review", ["/ajuda"], 7)


# ---------------------------------------------------------------- help

EXAMPLE_COMMANDS = ("anaconda skill", "anaconda update", "anaconda forensics .", "anaconda help forensics",
                    "anaconda rsi status", 'anaconda --console "How does the cache work?"')


def test_help_is_sectioned_english_and_short(plain, capsys):
    out = _help(capsys).out
    usage = out.split("\n\n", 1)[0].splitlines()
    assert usage[0].startswith("Usage: anaconda ") and len(usage) == 3
    assert [line.split()[0] for line in usage[1:]] == ["anaconda", "anaconda"]
    for title in ("Arguments", "Options", *SECTIONS, "Examples"):
        assert f"\n{title}:\n" in out
    assert "show this help and exit" in out and "show the version and exit" in out
    for portuguese in ("Uso:", "Argumentos:", "Opções:", "Exemplos:", "mostrar esta ajuda"):
        assert portuguese not in out
    assert "--skill FOCUS" in out and "{context-builder" not in out and "--skills" in out
    for example in EXAMPLE_COMMANDS:
        assert f"\n  {example}  " in out
    examples = out.split("\nExamples:\n", 1)[1]
    assert examples.index("anaconda skill") < examples.index("anaconda update")
    assert max(len(line) for line in out.splitlines()) <= 98
    assert "\x1b" not in out


def test_help_metavars_are_english_and_choices_are_listed(plain, capsys):
    out = _help(capsys).out
    flat = " ".join(out.split())
    for invocation in ("--repo PATH", "--scope PATH", "--model MODEL", "--review-bytes BYTES",
                       "--test-results JSON_FILE", "--allow-path PATH", "--deny-path PATH", "--to STATE",
                       "--note NOTE", "--ledger-dir DIRECTORY", "--evidence-file JSON_FILE",
                       "--expected-root ROOT", "--case-id ID", "--provider PROVIDER", "--format FORMAT",
                       "--rule RULE", "--send-mode MODE"):
        assert invocation in out, invocation
    assert "{" not in out and "CAMINHO" not in out
    assert "codex or claude-code" in flat and "json, markdown, text or sarif" in flat and "allow or deny" in flat
    assert "compact with --search" in flat
    assert all(rule in flat for rule in _RULES)


def test_help_explains_major_options_in_english(plain, capsys):
    out = " ".join(_help(capsys).out.split())
    for description in (
        "open a session and apply an optional initial command",
        "list Codex models as JSON for ChatGPT login",
        "record a local source analysis",
        "confirm authorization for the scope",
        "filter --forensic, --search, or --index",
        "model requested from the provider",
        "select lenses using signals from the authorized inventory",
        "provider send policy: allow or deny",
        "confirm the review by repeating the full patch ID",
        "directory where ANACONDA stores reviews",
    ):
        assert description in out
    assert all(action.help.isascii() for action in cli._build_parser()._actions if action.help)


@pytest.mark.parametrize("columns", [80, 60, 40])
def test_narrow_help_stacks_usage_and_examples_instead_of_dropping(monkeypatch, capsys, columns):
    monkeypatch.setenv("COLUMNS", str(columns))
    out = _help(capsys).out
    flat = " ".join(out.split())
    for _, description in (*cli_help.USAGE, *cli_help.EXAMPLES):
        assert description in flat, description
    assert " ".join(EXAMPLE_COMMANDS[-1].split()) in flat
    # argparse never breaks an option invocation (3.12 prints "--budget-bytes BYTES, --budget-tokens BYTES").
    assert max(len(line) for line in out.splitlines() if not line.startswith("  -")) <= max(40, columns - 2)
    examples = out.split("\nExamples:\n", 1)[1].splitlines()
    assert examples[:2] == ["  anaconda skill", "      open the skill tutorial"]
    assert out.startswith("Usage: anaconda\n           open the console\n")


def test_help_description_column_follows_width(monkeypatch, capsys):
    monkeypatch.setenv("COLUMNS", "40")
    narrow = _help(capsys).out
    assert "\n  --doctor        check" in narrow  # max_help_position 18 at 40 columns
    monkeypatch.setenv("COLUMNS", "100")
    wide = _help(capsys).out
    assert "\n  --doctor                      check" in wide  # 32 from 96 columns on


def test_help_lists_every_option_string(plain, capsys):
    out = _help(capsys).out
    words = set(re.findall(r"--?[\w-]+", out))
    for action in cli._build_parser()._actions:
        assert set(action.option_strings) <= words, action.option_strings


def test_rich_help_has_same_text_and_colours(color, capsys):
    colored = _help(capsys).out
    assert "\x1b[" in colored
    text = ANSI.sub("", colored).replace("\r\n", "\n")
    assert text == cli._build_parser().format_help(color)


def test_help_fragments_style_options_metavars_and_titles():
    text = cli._build_parser().format_help(theme.Mode(False, False, True, 100))
    fragments = cli_help.help_fragments(text)
    assert "".join(t for _, t in fragments) == text
    styles = {(s, t) for s, t in fragments}
    assert ("class:title", "Lenses:") in styles and ("class:accent", "--lente") in styles
    assert ("class:muted", "ID") in styles and ("class:accent", "--help") in styles
    assert ("class:title", "Usage: ") in styles and ("class:title", "Examples:") in styles
    # Example descriptions use the default colour (muted vanishes on some themes).
    assert ("class:accent", "anaconda skill") in styles and ("class:accent", "anaconda update") in styles
    assert not any(style == "class:muted" and "update the installation" in t for style, t in fragments)


def test_narrow_help_fragments_keep_text_and_colour_descriptions_by_default():
    text = cli._build_parser().format_help(theme.Mode(True, False, True, 40))
    fragments = cli_help.help_fragments(text)
    assert "".join(t for _, t in fragments) == text
    assert ("", "      open the skill tutorial") in fragments
    assert ("", "    open the console") in fragments
    assert ("class:accent", "anaconda --console \"How does the cache") in fragments
    assert ("class:accent", "work?\"") in fragments


@pytest.mark.parametrize("width", [40, 42, 44, 56])
def test_rich_help_fits_terminal_and_preserves_aliases(width):
    text = cli._build_parser().format_help(theme.Mode(True, False, True, width))
    assert all(theme.cells(line) <= width for line in text.splitlines())
    # Argparse can print a shared metavar or repeat it after every alias.
    assert re.search(r"--budget-bytes(?: BYTES)?,\s+--budget-tokens BYTES", text)


# ---------------------------------------------------------------- argparse errors

@pytest.mark.parametrize("args, message", [
    (["--bogus"], "unrecognized arguments: --bogus"),
    (["--bogus", "--zzz"], "unrecognized arguments: --bogus --zzz"),
    (["--repo"], "argument --repo: expected one argument"),
    (["--format", "xml"], "argument --format: invalid choice: 'xml'"),
    (["--plan", "--analyze"], "argument --analyze/--forense/--forensic: not allowed with argument --plan"),
    (["--plan", "--forense"], "argument --analyze/--forense/--forensic: not allowed with argument --plan"),
    (["--slice", "abc"], "argument --slice: invalid int value: 'abc'"),
])
def test_argparse_errors_are_short_and_in_english(plain, capsys, args, message):
    err = _error(args, capsys)
    lines = err.splitlines()
    assert len(lines) == 2 and lines[0].startswith(f"anaconda: error: {message}")
    assert lines[1] == "Use anaconda --help to see the options."
    assert "uso:" not in err.casefold() and "usage" not in err


@pytest.mark.parametrize("args", [["--skill"], ["--skill", "code-revew"]])
def test_invalid_focus_directs_users_to_the_english_tutorial(plain, capsys, args):
    error = _error(args, capsys)
    assert "argument --skill:" in error
    assert error.splitlines()[-1] == "Use anaconda skill to see the available review focuses."


@pytest.mark.parametrize("message", [
    "the following arguments are required: --to",
    "ambiguous option: --re could match --repo, --report",
    "unrecognized arguments: --a",
    "unrecognized arguments: --a b",
])
def test_english_errors_preserve_argparse_details(plain, capsys, message):
    with pytest.raises(SystemExit) as exit_info:
        cli._build_parser().error(message)
    assert exit_info.value.code == 2
    assert capsys.readouterr().err.splitlines()[0] == f"anaconda: error: {message}"


def test_unknown_option_suggests_closest_on_the_hint_line(plain, capsys):
    assert _error(["--rep", "x"], capsys).splitlines() == [
        "anaconda: error: unrecognized arguments: --rep",
        "Did you mean --repo?  Use anaconda --help."]
    assert _error(["--auth", "/ajuda"], capsys).splitlines()[1] == "Did you mean --authorized?  Use anaconda --help."
    assert "did you mean" not in _error(["--bogus"], capsys).casefold()


def test_error_message_stays_terminal_safe(plain, capsys):
    err = _error(["--bogus\x1b[2J\u202e"], capsys)
    assert "\x1b" not in err and "\u202e" not in err and "\\u001b" in err


def test_rich_error_is_a_mark_and_an_indented_hint(rich, capsys):
    assert _error(["--rep"], capsys) == ("✗ unrecognized arguments: --rep\n"
                                         "  Did you mean --repo?  Use anaconda --help.\n")
    assert _error(["--bogus"], capsys) == ("✗ unrecognized arguments: --bogus\n"
                                           "  Use anaconda --help to see the options.\n")


def test_rich_error_hint_styles_commands_as_accent():
    parts = cli_help.hint_parts("--repo")
    assert ("accent", "--repo") in parts and ("accent", "anaconda --help") in parts
    assert all(style in ("", "accent") for style, _ in parts)  # never muted
    fragments = theme.render([theme.Spans((("", "  "), *parts), hang=2)], theme.Mode(True, True, True, 80))
    assert ("class:accent", "--repo") in fragments and ("class:accent", "anaconda --help") in fragments


def test_rich_error_with_colour_keeps_exit_code(color, capsys):
    err = _error(["--rep"], capsys)
    assert "\x1b[" in err and "unrecognized arguments: --rep" in ANSI.sub("", err)


# ---------------------------------------------------------------- runtime errors

def test_runtime_error_plain_is_legacy_and_rich_has_glyph(request, monkeypatch, capsys, tmp_path):
    args = ["--plan", "--repo", str(tmp_path), "--ledger-dir", str(tmp_path / "p")]
    monkeypatch.setenv("FORCE_COLOR", "1")  # ignored (D1): only a TTY is rich
    assert cli.main(args) == 1
    assert capsys.readouterr().err == "ANACONDA: Informe --authorized para usar o repositório indicado.\n"
    request.getfixturevalue("rich_tty")
    assert cli.main(args) == 1
    assert capsys.readouterr().err == "✗ ANACONDA: Informe --authorized para usar o repositório indicado.\n"


def test_interrupt_keeps_code_130(monkeypatch, capsys):
    def stop():
        raise KeyboardInterrupt
    monkeypatch.setattr(cli, "catalog", stop)
    assert cli.main(["--rules"]) == 130
    assert capsys.readouterr().err == "ANACONDA: comando interrompido.\n"


@pytest.mark.parametrize("words, target, message", [
    (["lentes", "auto"], "anaconda_harness.terminal.session", "ANACONDA: Signal search cancelled."), (["buscar", "x"], "anaconda_harness.terminal.session", "ANACONDA: Search cancelled."),
    (["historico"], "anaconda_harness.terminal.session", "ANACONDA: comando interrompido.")])
def test_an_interrupted_command_says_which_one(monkeypatch, capsys, words, target, message):
    monkeypatch.setattr(target, lambda *args, **kwargs: (_ for _ in ()).throw(KeyboardInterrupt))
    assert cli.main(words) == 130 and capsys.readouterr().err == message + "\n"


def test_ctrl_c_while_the_program_starts_has_no_traceback(monkeypatch, capsys):
    from anaconda_harness import launcher
    monkeypatch.setattr(launcher, "_run", lambda: (_ for _ in ()).throw(KeyboardInterrupt))
    assert launcher.main() == 130 and capsys.readouterr().err == "ANACONDA: comando interrompido.\n"


def test_rsi_explains_a_history_that_does_not_open(monkeypatch, capsys):
    from review_ledger.models import LedgerError
    from anaconda_harness import rsi
    monkeypatch.setattr(rsi, "_status", lambda args: (_ for _ in ()).throw(LedgerError("storage_busy", "ocupado")))
    assert rsi.main_cli(["status"]) == 1 and "Error: ocupado" in capsys.readouterr().err


# ---------------------------------------------------------------- JSON on a TTY

ATTACK = {"repo\u202e": ["\x1b[2J", "a\x85b", "\ud800", "lin\u2028ha", "zw\u200bj", "\U000e0041"],
          "texto": "padrão ç", "n": 3, "ok": True, "nada": None}


def test_readable_json_escapes_controls_and_round_trips():
    text = cli_views.readable_json(ATTACK)
    assert json.loads(text) == ATTACK
    assert "padrão ç" in text
    for raw in ("\x1b", "\u202e", "\x85", "\ud800", "\u2028", "\u200b", "\U000e0041"):
        assert raw not in text
    assert text.isprintable() or set(c for c in text if not c.isprintable()) <= {"\n"}


def test_json_fragments_keep_text_and_style_tokens():
    text = cli_views.readable_json(ATTACK)
    fragments = cli_views.json_fragments(text)
    assert "".join(t for _, t in fragments) == text
    styles = set(fragments)
    assert ("class:accent", '"texto"') in styles and ("class:info", "3") in styles
    assert ("class:warn", "true") in styles and ("class:warn", "null") in styles


@pytest.mark.parametrize("rich_tty", [{"width": 100}, {"width": 100, "color": True}], indirect=True)
def test_tty_json_is_valid_readable_and_safe(rich_tty, monkeypatch, capsys):
    # On a TTY, --rules uses a text list.
    monkeypatch.setattr(cli, "benchmark_cases", lambda: {"rules": ATTACK})
    assert cli.main(["--benchmark-cases"]) == 0
    out = capsys.readouterr().out
    text = ANSI.sub("", out).replace("\r\n", "\n")
    assert json.loads(text) == {"rules": ATTACK}
    assert "padrão" in text
    for raw in ("\x1b[2J", "\u202e", "\x85", "\u2028"):
        assert raw not in out


HOSTILE_RULES = [{"id": "ANA\x1b[2J", "name": "nome\u202e oculto", "severity": "MEDIUM",
                  "recommendation": "linha\u2028quebrada \x85 fim"},
                 {"id": "X", "name": "padrão ç", "severity": "OUTRA", "recommendation": ""}]


@pytest.mark.parametrize("rich_tty", [{"width": 100}, {"width": 100, "color": True}], indirect=True)
def test_tty_rules_are_a_safe_text_list(rich_tty, monkeypatch, capsys):
    monkeypatch.setattr(cli, "catalog", lambda: HOSTILE_RULES)
    assert cli.main(["--rules"]) == 0
    out = capsys.readouterr().out
    text = ANSI.sub("", out)
    assert "ANA\\u001b[2J  nome\\u202e oculto  (média)" in text and "padrão ç  (OUTRA)" in text
    for raw in ("\x1b[2J", "\u202e", "\x85", "\u2028"):
        assert raw not in out
    assert not text.lstrip().startswith("{")


def test_tty_json_on_a_non_utf_terminal_stays_ascii(rich_tty):
    stream = io.TextIOWrapper(io.BytesIO(), encoding="cp1252", newline="")
    cli_views.print_json({"texto": "padrão 日本", "x": "\x1b[2J\u202e"}, stream)
    stream.flush()
    data = stream.buffer.getvalue()
    assert data.isascii() and json.loads(data) == {"texto": "padrão 日本", "x": "\x1b[2J\u202e"}
    assert b"\\u00e3" in data and b"\x1b" not in data


@pytest.mark.parametrize("encoding, unicode", [("utf-8", True), ("UTF8", True), ("utf-16-le", True),
                                              ("cp1252", False), ("ascii", False), (None, True)])
def test_unicode_stream_detection(encoding, unicode):
    class Stream:
        pass
    stream = Stream()
    stream.encoding = encoding
    assert cli_views._unicode_stream(stream) is unicode


def test_explicit_json_and_plain_stdout_keep_ascii_bytes(monkeypatch, capsys):
    monkeypatch.setattr(cli, "catalog", lambda: ATTACK)
    expected = json.dumps({"rules": ATTACK}, ensure_ascii=True, indent=2) + "\n"
    assert cli.main(["--rules"]) == 0
    assert capsys.readouterr().out == expected
    monkeypatch.setenv("FORCE_COLOR", "1")
    assert cli.main(["--rules"]) == 0
    assert capsys.readouterr().out == expected
    assert cli.main(["--rules", "--format", "json"]) == 0
    assert capsys.readouterr().out == expected


def test_force_color_into_a_real_pipe_keeps_main_json_bytes(tmp_path):
    """D1: FORCE_COLOR with stdout in a pipe printed ANSI JSON; now it is origin/main's bytes."""
    env = {**os.environ, "FORCE_COLOR": "1", "TERM": "xterm", "COLUMNS": "100"}
    env.pop("NO_COLOR", None)
    code = ("import sys; from anaconda_harness import cli; "
            "sys.exit(cli.main(['--skills']) or cli.main(['--skills', '--format', 'json']))")
    done = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, env=env, capture_output=True, timeout=120,
                          check=False)
    main_bytes = (json.dumps(SKILLS, ensure_ascii=True, indent=2) + "\n").replace("\n", os.linesep).encode("ascii")
    assert done.returncode == 0, done.stderr
    assert done.stdout == main_bytes * 2


def test_on_json_hook_wins_over_tty_view(rich, capsys):
    seen = []
    assert cli.main(["--skills"], on_json=seen.append) == 0
    assert seen == [SKILLS] and capsys.readouterr().out == ""


# ---------------------------------------------------------------- doctor and skills

REPORT = {
    "python": {"version": "3.12.9", "executable": "/opt/py/bin/python\x1b[2J"},
    "package": {"version": None},
    "executables": {"git": {"available": True, "path": "/usr/bin/git"},
                    "codex": {"available": False, "path": None}},
    "providers": {"codex": {"cli_available": False, "checksum_configured": False, "capabilities": {
        "conversation": {"supported": True, "identity_check": "unavailable",
                         "reason": "O Codex não informa o modelo efetivo na resposta; a identidade "
                                   "permanece inconclusiva e esta frase é longa o bastante para quebrar."},
        "formal_audit": {"supported": False, "identity_check": "preflight", "reason": "Bloqueada antes do envio."}}}},
}


def test_doctor_on_tty_is_a_checklist(rich, monkeypatch, capsys):
    monkeypatch.setattr(cli, "doctor", lambda: REPORT)
    assert cli.main(["--doctor"]) == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert lines[:4] == ["▸ Instalação", "  Python      ✓ 3.12.9", "  Executável  /opt/py/bin/python\\u001b[2J",
                         "  Pacote      ! checkout local, sem distribuição instalada"]
    assert "  git    ✓ /usr/bin/git" in lines and "  codex  ✗ não encontrado" in lines
    assert "  codex  ✗ CLI não encontrada · checksum não configurado" in lines
    assert "    conversa          ✓ suportada · identidade indisponível" in lines
    # A capability that is not supported is a known limitation, not a failure.
    assert "    auditoria formal  ! não suportada · identidade conferida antes do envio" in lines
    assert "      Bloqueada antes do envio." in lines and "{" not in out
    assert "\x1b" not in out
    assert max(len(line) for line in lines) <= 100
    assert " ".join(out.split()).count("frase é longa o bastante para quebrar.") == 1


@pytest.mark.parametrize("rich_tty", [{"width": 30}, {"width": 12}], indirect=True)
def test_doctor_on_a_narrow_tty_wraps_without_dropping(rich_tty, monkeypatch, capsys):
    monkeypatch.setattr(cli, "doctor", lambda: REPORT)
    assert cli.main(["--doctor"]) == 0
    out = capsys.readouterr().out
    assert max(theme.cells(line) for line in out.splitlines()) <= rich_tty().width
    flat = "".join(out.split())  # words may break by cell at 12 columns: compare without spaces
    assert "/usr/bin/git" in flat and "fraseélongaobastanteparaquebrar." in flat


def test_doctor_ascii_fallback(rich_tty, monkeypatch, capsys):
    rich_tty(width=100, unicode=False)
    monkeypatch.setattr(cli, "doctor", lambda: REPORT)
    assert cli.main(["--doctor"]) == 0
    out = capsys.readouterr().out
    assert not set(out) & set("▸✓✗•·─…")
    assert "  codex  x não encontrado" in out and "auditoria formal  ! não suportada | identidade" in out


def test_doctor_on_tty_with_colour_uses_ansi(color, monkeypatch, capsys):
    monkeypatch.setattr(cli, "doctor", lambda: REPORT)
    assert cli.main(["--doctor"]) == 0
    out = capsys.readouterr().out
    assert "\x1b[" in out and "\x1b[2J" not in out


def test_skills_on_tty_is_a_two_column_list(rich, capsys):
    assert cli.main(["--skills"]) == 0
    out = capsys.readouterr().out
    flat = " ".join(out.split())
    for name, description in SKILLS.items():
        assert f"  {name} " in out and description in flat
    assert "{" not in out and "\\u00" not in out


def test_skills_on_tty_uses_english_presentation(rich, capsys):
    assert cli.main(["--skills"]) == 0
    out = " ".join(capsys.readouterr().out.split())
    assert "Review focuses" in out and "use --skill FOCUS" in out
    assert "Identify the relevant contracts" in out


def test_skill_flags_have_english_help(plain, capsys):
    out = " ".join(_help(capsys).out.split())
    assert "list the available review focuses" in out
    assert "review focus to apply. See --skills for available focuses" in out


def test_doctor_and_skills_plain_stay_json(monkeypatch, capsys):
    monkeypatch.setattr(cli, "doctor", lambda: REPORT)
    assert cli.main(["--doctor"]) == 0
    assert capsys.readouterr().out == json.dumps(REPORT, ensure_ascii=True, indent=2) + "\n"
    assert cli.main(["--skills"]) == 0
    assert capsys.readouterr().out == json.dumps(SKILLS, ensure_ascii=True, indent=2) + "\n"
    monkeypatch.setenv("FORCE_COLOR", "1")
    assert cli.main(["--skills", "--format", "json"]) == 0
    assert capsys.readouterr().out == json.dumps(SKILLS, ensure_ascii=True, indent=2) + "\n"
