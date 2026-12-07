"""Provider protocol tests using only local bytes and synthetic child processes."""
from pathlib import Path
import io
import json
import subprocess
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
    def test_chatgpt_login_excludes_key_and_endpoint_overrides(self):
        with (patch.dict("os.environ", {"OPENAI_API_KEY": "fixture", "OPENAI_BASE_URL": "fixture"}),
              patch.object(codex, "executable", return_value=["codex"]),
              patch("subprocess.run") as run):
            run.return_value = subprocess.CompletedProcess([], 0, b"", b"Logged in using an API key")
            self.assertFalse(codex.logged_in())
            args, options = run.call_args
            self.assertIn('forced_login_method="chatgpt"', args[0])
            self.assertNotIn("OPENAI_API_KEY", options["env"])
            self.assertNotIn("OPENAI_BASE_URL", options["env"])

    def test_executable_rejects_checkout_binary_without_running_it(self):
        with tempfile.TemporaryDirectory() as directory:
            checkout = Path(directory)
            binary = checkout / ("codex.exe" if codex.os.name == "nt" else "codex")
            binary.write_text("fixture that must not run", encoding="utf-8")
            binary.chmod(0o755)
            with (patch.object(Path, "cwd", return_value=checkout),
                  patch.object(executables.os, "get_exec_path", return_value=[str(checkout)]),
                  self.assertRaisesRegex(ValueError, "codex")):
                codex.executable()

    def test_completed_text_turn(self):
        codex.check_events(events({"type": "thread.started"}, {"type": "turn.started"},
                                  {"type": "item.completed", "item": {"type": "agent_message"}},
                                  {"type": "turn.completed"}))

    def test_failed_truncated_or_non_text_turn(self):
        for event in ({"type": "turn.failed"}, {"type": "error"},
                      {"type": "item.started", "item": {"type": "command_execution"}},
                      {"type": "item.completed", "item": {"type": "mcp_tool_call"}},
                      {"type": "item.updated", "item": None}, []):
            with self.subTest(event=event), self.assertRaises(ValueError):
                codex.check_events(events(event, {"type": "turn.completed"}))
        with self.assertRaises(ValueError):
            codex.check_events(events({"type": "turn.started"}))
        with patch.object(codex, "MAX_EVENTS_BYTES", 1), self.assertRaises(ValueError):
            codex.check_events(events({"type": "turn.completed"}))

    def test_timeout_stops_owned_process(self):
        with (patch.object(codex, "executable", return_value=[sys.executable, "-c", "import time; time.sleep(15)"]),
              patch.object(codex, "TIMEOUT_SECONDS", 0.2), self.assertRaisesRegex(ValueError, "excedeu")):
            codex.review({"a.py": "# teste"}, "fixture", False)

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
        command = "print('{\"type\":\"turn.completed\"}')"
        with (patch.object(codex, "executable", return_value=[sys.executable, "-c", command]),
              self.assertRaisesRegex(ValueError, "ausente")):
            codex.review({"a.py": "# teste"}, "fixture", False)
