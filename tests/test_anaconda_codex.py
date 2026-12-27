"""Provider protocol tests using only local bytes and synthetic child processes."""
from pathlib import Path
import io
import json
import sys
import tempfile
import unittest
from unittest.mock import patch

from anaconda_harness import codex, executables


def events(*items):
    stream = io.BytesIO()
    for item in items:
        stream.write(json.dumps(item).encode() + b"\n")
    return stream


class CodexTests(unittest.TestCase):
    def test_chatgpt_status_isolated_from_parent_keys_and_endpoints(self):
        overrides = {"OPENAI_API_KEY": "fixture", "OPENAI_BASE_URL": "https://example.invalid",
                     "CODEX_ACCESS_TOKEN": "fixture", "CHATGPT_BASE_URL": "https://example.invalid",
                     "ANACONDA_UNRELATED_FIXTURE_VALUE": "fixture"}
        child = ("import os, sys\n"
                 f"assert not set({list(overrides)!r}).intersection(os.environ)\n"
                 "assert sys.argv[-2:] == ['login', 'status']\n"
                 "print('Logged in using ChatGPT', file=sys.stderr)")
        with (patch.dict("os.environ", overrides),
              patch.object(codex, "executable", return_value=[sys.executable, "-I", "-c", child])):
            self.assertTrue(codex.logged_in())
            self.assertEqual(codex.os.environ["OPENAI_BASE_URL"], overrides["OPENAI_BASE_URL"])

    def test_executable_rejects_checkout_binary_without_running_it(self):
        with tempfile.TemporaryDirectory() as directory:
            checkout = Path(directory)
            binary = checkout / ("codex.exe" if codex.os.name == "nt" else "codex")
            binary.write_text("fixture that must not run", encoding="utf-8")
            binary.chmod(0o755)
            with (patch.object(Path, "cwd", return_value=checkout),
                  patch.object(executables.os, "get_exec_path", return_value=[str(checkout)]),
                  self.assertRaisesRegex(ValueError, "Codex")):
                codex.executable()

    def test_completed_text_turn(self):
        codex.check_events(events({"type": "thread.started"}, {"type": "turn.started"},
                                  {"type": "item.completed", "item": {"type": "agent_message"}},
                                  {"type": "turn.completed"}))

    def test_failed_truncated_or_non_text_turn(self):
        for event in ({"type": "turn.failed"},
                      {"type": "item.started", "item": {"type": "command_execution"}},
                      {"type": "item.completed", "item": {"type": "mcp_tool_call"}},
                      {"type": "item.updated", "item": None}, [], {"type": []}, {"type": {}}, {"type": None},
                      {"type": "item.completed", "item": {"type": []}}):
            with self.subTest(event=event), self.assertRaises(ValueError):
                codex.check_events(events(event, {"type": "turn.completed"}))
        with self.assertRaises(ValueError):
            codex.check_events(events({"type": "turn.started"}))
        with patch.object(codex, "MAX_EVENTS_BYTES", 1), self.assertRaises(ValueError):
            codex.check_events(events({"type": "turn.completed"}))

    def test_timeout_stops_owned_process(self):
        with (patch.object(codex, "verified_binary", return_value=([sys.executable, "-c", "import time; time.sleep(15)"], "a" * 64)),
              patch.object(codex, "_login_status", return_value=True),
              patch.object(codex, "TIMEOUT_SECONDS", 0.2), self.assertRaisesRegex(ValueError, "excedeu")):
            codex.native("# teste", "fixture", False, schema=codex.SCHEMA)

    def test_auth_error_explains_the_failure_without_echoing_remote_details(self):
        private = "private-upstream-detail"
        for stream, diagnostics in (
            (events({"type": "turn.failed", "error": {"message": "unexpected status 401 Unauthorized: " + private}}), ""),
            (events(), "HTTP 401 Unauthorized " + private),
        ):
            with self.subTest(diagnostics=bool(diagnostics)), self.assertRaisesRegex(ValueError, "autenticação") as exc:
                codex.check_events(stream, returncode=1, diagnostics=diagnostics)
            self.assertNotIn(private, str(exc.exception))

    def test_schema_and_no_missing_final_message(self):
        schema = json.loads(Path(codex.SCHEMA).read_text(encoding="utf-8"))
        self.assertEqual(set(schema["required"]), set(schema["properties"]))
        self.assertFalse(schema["additionalProperties"])
        # The subprocess must finish reading before it reports completion, even on a busy runner.
        command = "import sys\nassert sys.stdin.buffer.read() == b'# teste'\nprint('{\"type\":\"turn.completed\"}')"
        with (patch.object(codex, "verified_binary", return_value=([sys.executable, "-c", command], "a" * 64)),
              patch.object(codex, "_login_status", return_value=True),
              self.assertRaisesRegex(ValueError, "ausente")):
            codex.native("# teste", "fixture", False, schema=codex.SCHEMA)

    def test_a_completed_event_cannot_hide_a_closed_input_pipe(self):
        command = "import os\nos.close(0)\nprint('{\"type\":\"turn.completed\"}')"
        with (patch.object(codex, "verified_binary", return_value=([sys.executable, "-c", command], "a" * 64)),
              patch.object(codex, "_login_status", return_value=True),
              self.assertRaises(codex.ProviderError) as caught):
            # The unread question must be larger than a pipe buffer regardless of thread scheduling.
            codex.native("private marker " + "x" * (2 * 2**20), "fixture", False)
        self.assertEqual(caught.exception.kind, "provider_error")
        self.assertNotIn("private marker", str(caught.exception))

    def test_text_runner_uses_explicit_settings_for_text_review(self):
        with (patch.object(codex, "verified_binary", return_value=([sys.executable], "a" * 64)),
              patch.object(codex, "_login_status", return_value=True),
              patch.object(codex, "capture", return_value=True) as capture,
              self.assertRaisesRegex(ValueError, "ausente")):
            codex.native("pergunta sintética", "fixture", False)
        argv = capture.call_args.args[0]
        disabled = {value for flag, value in zip(argv, argv[1:]) if flag == "--disable"}
        self.assertTrue({"hooks", "shell_tool", "plugins"} <= disabled)
        settings = {value for flag, value in zip(argv, argv[1:]) if flag == "-c"}
        self.assertTrue({'service_tier="default"', "skills.include_instructions=false",
                         "project_doc_max_bytes=0"} <= settings)
