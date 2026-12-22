"""Byte ceilings for the fixed text sent to providers, without losing what the model needs."""
import json
import re

from anaconda_harness import claude_code, conversation
from anaconda_harness.commands import COMMANDS
from anaconda_harness.review import INSTRUCTIONS, SCHEMA

# The original guide used 1,929 bytes, including 1,205 bytes of commands.
GUIDE_CEILING = 1700
INSTRUCTIONS_CEILING = 950
OPAQUE = re.compile(r"\b(?:[A-Z]+_)?ID\b|JSON|\bARQUIVO\b")


def _command_rows():
    return conversation._GUIDE.split("detalhes):\n", 1)[1].splitlines()


def test_guide_fits_its_byte_ceiling_and_is_deterministic():
    assert len(conversation._GUIDE.encode("utf-8")) <= GUIDE_CEILING
    assert conversation.ChatSettings().instructions == conversation.ChatSettings(budget=1).instructions


def test_every_command_stays_recommendable_by_name():
    tokens = set(" ".join(_command_rows()).split())
    assert set(COMMANDS) <= tokens


def test_fillable_arguments_keep_their_exact_syntax():
    rows = _command_rows()
    for name, (arguments, _) in COMMANDS.items():
        if arguments and not OPAQUE.search(arguments):
            assert f"{name} {arguments}" in rows


def test_opaque_local_identifiers_point_to_local_help():
    rows = _command_rows()
    assert "/ajuda COMANDO" in conversation._GUIDE
    for name, (arguments, _) in COMMANDS.items():
        if OPAQUE.search(arguments):
            assert f"{name} {arguments}" not in "\n".join(rows)


def test_audit_instructions_fit_ceiling_and_keep_behaviour_limits():
    assert len(INSTRUCTIONS.encode("utf-8")) <= INSTRUCTIONS_CEILING
    for limit in ("eight", "4000", "2000", "32", "16", "1-based", "null", "Portuguese",
                  "exploits", "empty findings", "missing dependencies", "uncertainty"):
        assert INSTRUCTIONS.count(limit) >= 1, limit


def test_schema_constraints_are_stated_once_in_the_audit_prompt():
    prompt = claude_code.audit_prompt({})
    schema = json.loads(SCHEMA.read_bytes())
    references = schema["properties"]["findings"]["items"]["properties"]["references"]["items"]
    for role in references["properties"]["role"]["enum"]:
        assert prompt.count(f'"{role}"') == 1, role
    for restated in ("sink", "guard", "definition", "as strings", "references: []", "path,"):
        assert restated not in INSTRUCTIONS, restated
    for limit in ("4000", "2000", "32", "16"):
        assert prompt.count(limit) == 1, limit
