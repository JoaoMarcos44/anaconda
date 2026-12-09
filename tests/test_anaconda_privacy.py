"""Offline privacy detection using exclusively synthetic, in-memory source."""
from __future__ import annotations

import json
import socket
import unittest
from unittest.mock import patch

from anaconda_harness import claude_code, codex, privacy
from anaconda_harness.privacy import privacy_flags


def flag(path: str, line: int, rule: str) -> dict:
    return {"path": path, "line": line, "rule": rule}


class PrivacyTests(unittest.TestCase):
    def test_private_key_header_variants_are_detected_without_key_material(self):
        kinds = ("", "RSA ", "EC ", "DSA ", "OPENSSH ", "ENCRYPTED ", "PGP ")
        source = "\n".join(
            "-----BEGIN " + kind + "PRIVATE KEY" + (" BLOCK" if kind == "PGP " else "") + "-----"
            for kind in kinds
        )
        self.assertEqual(
            privacy_flags({"source.py": source}),
            [flag("source.py", line, "private_key_header") for line in range(1, 8)],
        )
        self.assertEqual(privacy_flags({"source.py": "-----BEGIN PUBLIC KEY-----"}), [])

    def test_recognized_prefixes_are_detected_anywhere_in_the_text(self):
        payload = "SYNTHETIC0123456789abcdefghij"
        tokens = [
            "gh" + "p_" + payload,
            "github" + "_pat_" + payload,
            "gl" + "pat-" + payload,
            "xo" + "xb-" + payload,
            "s" + "k-" + payload,
            "s" + "k_live_" + payload,
            "AK" + "IA" + "SYNTHETIC0123456",
        ]
        files = {"src/sample.txt": "\n".join("literal: " + token for token in tokens)}
        self.assertEqual(
            privacy_flags(files),
            [flag("src/sample.txt", line, "recognized_token") for line in range(1, 8)],
        )

    def test_ordinary_lines_skip_token_and_assignment_regexes(self):
        source = '# Relatório de revisão 🌱\napoio_local = "evidência auxiliar"'
        with patch.object(privacy, "_TOKEN") as token, patch.object(privacy, "_ASSIGNMENT") as assignment:
            self.assertEqual(privacy_flags({"source.py": source}), [])
            token.finditer.assert_not_called()
            assignment.finditer.assert_not_called()

    def test_token_prefilter_preserves_case_and_path_boundaries(self):
        payload = "SYNTHETIC0123456789abcdefghij"
        generic = "s" + "k-" + payload
        specific = "s" + "k-proj-" + payload
        self.assertEqual(
            privacy_flags({"source.py": f"{generic.upper()}\n<{generic}>\n{generic}\nmodel{specific}"}),
            [flag("source.py", 3, "recognized_token")],
        )
        self.assertEqual(privacy.display_path(f"model{generic}.py"), f"model{generic}.py")
        self.assertEqual(privacy.display_path(f"model{specific}.py"), "[caminho oculto]")

    def test_sensitive_string_literals_cover_common_source_syntaxes(self):
        files = {
            "examples.py": "\n".join([
                'password = "synthetic-value-password"',
                'const apiKey = "synthetic-value-api";',
                '{"client_secret": "synthetic-value-client"}',
                'access_token: str = "synthetic-value-access"',
                "dbPassword = 'synthetic-value-database'",
                'SECRET_KEY = "synthetic-value-secret"',
            ]),
            "examples.sh": "export DB_PASSWORD=synthetic-unquoted-value\n"
                           "API_TOKEN=synthetic-shell-literal\n",
            "examples.js": "const apiKey = `synthetic-template-literal`;\n"
                           "const password = `${process.env.PASSWORD}`;\n",
            "examples.yaml": "password: synthetic-yaml-literal\n",
        }
        expected = [flag("examples.js", 1, "sensitive_assignment")]
        expected += [flag("examples.py", line, "sensitive_assignment") for line in range(1, 7)]
        expected += [flag("examples.sh", line, "sensitive_assignment") for line in (1, 2)]
        expected += [flag("examples.yaml", 1, "sensitive_assignment")]
        self.assertEqual(privacy_flags(files), expected)

    def test_assignment_prefilter_preserves_case_and_name_separators(self):
        files = {
            "example.py": "const $App-CrEdEnTiA_LS: str = 'inert-marker-value'",
            "example.SH": "APP_A_U_T_H_K_E_Y=inert-marker-value",
            "example.YML": "- API-_K-E-Y: inert-marker-value",
        }
        self.assertEqual(
            privacy_flags(files),
            [flag(path, 1, "sensitive_assignment") for path in sorted(files)],
        )

    def test_environment_references_placeholders_and_unrelated_names_are_safe(self):
        source = "\n".join([
            "password = os.environ['DB_PASSWORD']",
            "apiKey = process.env.SERVICE_API_KEY",
            "token = os.getenv('ACCESS_TOKEN')",
            "client_secret = get_secret('CLIENT_SECRET')",
            "password = other_password",
            "api_key = ''",
            "api_key = '<YOUR_API_KEY>'",
            "api_key = '${API_KEY}'",
            "api_key = '$API_KEY'",
            "api_key = '{{ secrets.API_KEY }}'",
            "api_key = 'YOUR_API_KEY_HERE'",
            "api_key = 'replace-me'",
            "api_key = 'change-me'",
            "api_key = 'INSERT_API_KEY_HERE'",
            "api_key = 'REDACTED'",
            "api_key = '***'",
            "api_key = 'example'",
            "api_key = 'not-a-real-token'",
            "api_key = 's" + "k-" + "x" * 40 + "'",
            "token = None",
            "max_tokens = '1000'",
            "token_count = '12'",
            "password_field = 'visible label'",
        ])
        self.assertEqual(privacy_flags({"safe.py": source}), [])
        self.assertEqual(
            privacy_flags({"safe.sh": "export API_KEY=$API_KEY\nTOKEN=${ACCESS_TOKEN}\n"
                                     "TOKEN=$(printenv ACCESS_TOKEN)\n"
                                     "TOKEN=`get_token`\n"}), []
        )

    def test_placeholder_words_inside_a_longer_literal_do_not_hide_it(self):
        source = "password = 'synthetic-example-value'\n"
        self.assertEqual(privacy_flags({"source.py": source}),
                         [flag("source.py", 1, "sensitive_assignment")])

    def test_sensitive_configuration_lists_are_detected(self):
        marker = "inert-marker-value"
        sources = {
            "direct.json": '{"api_key": ["inert-marker-value"]}',
            "nested.json": '{"api_key": [[[false, 7, "inert-marker-value"]]]}',
            "objects.json": '{"services": [{"api_key": [["inert-marker-value"]]}]}',
            "mixed.json": '{"token": ["${API_KEY}", "inert-marker-value"]}',
            "escaped.json": r'{"api_\u006bey": ["inert-marker-value"]}',
            "direct.toml": 'api_key = ["inert-marker-value"]\n',
            "nested.toml": 'api_key = [[["inert-marker-value"]]]\n',
            "objects.toml": '[[services]]\napi_key = [["inert-marker-value"]]\n',
        }
        for path, source in sources.items():
            with self.subTest(path=path):
                flags = privacy_flags({path: source})
                self.assertEqual(flags, [flag(path, None, "sensitive_assignment")])
                self.assertNotIn(marker, json.dumps(flags))

    def test_configuration_list_placeholders_and_object_fields_are_safe(self):
        sources = {
            "safe.json": (
                '{"credentials": [[{"label": ["inert-marker-value"]}]], '
                '"names": ["inert-marker-value", ["inert-marker-value"]], '
                '"api_key": [["$API_KEY", "${API_KEY}", "{{ secrets.API_KEY }}", '
                '"%API_KEY%", "<API_KEY>", "***", "xxxx", "example", null, false, 17], '
                '{"description": "inert-marker-value"}]}'
            ),
            "safe.toml": (
                'api_key = [["$API_KEY", "${API_KEY}", "{{ secrets.API_KEY }}", '
                '"%API_KEY%", "<API_KEY>", "***", "xxxx", "example", false, 17], '
                '{description = "inert-marker-value"}]\n'
                'credentials = [[{label = ["inert-marker-value"]}]]\n'
                'names = ["inert-marker-value", ["inert-marker-value"]]\n'
            ),
            "root.json": '["inert-marker-value", {"label": ["inert-marker-value"]}]',
        }
        for path, source in sources.items():
            with self.subTest(path=path):
                self.assertEqual(privacy_flags({path: source}), [])

    def test_configuration_scalars_keep_existing_behavior(self):
        sources = {
            "scalar.json": (r'{"pass\u0077ord": "inert-marker-value"}',
                            [flag("scalar.json", None, "sensitive_assignment")]),
            "scalar.toml": ('password = "inert-marker-value"\n',
                            [flag("scalar.toml", 1, "sensitive_assignment")]),
            "nonstrings.json": ('{"password": 0, "token": false, "api_key": null}', []),
            "nonstrings.toml": ('password = 0\ntoken = false\n', []),
        }
        for path, (source, expected) in sources.items():
            with self.subTest(path=path):
                self.assertEqual(privacy_flags({path: source}), expected)

    def test_output_never_contains_source_text_and_deduplicates_a_rule_per_line(self):
        synthetic = "SYNTHETIC0123456789abcdefghij"
        token = "gh" + "p_" + synthetic
        files = {"b.py": f'token = "{token}"; print("{token}")',
                 "a.py": "# safe\npassword = 'synthetic-private-value'\n"}
        expected = [flag("a.py", 2, "sensitive_assignment"),
                    flag("b.py", 1, "recognized_token"),
                    flag("b.py", 1, "sensitive_assignment")]
        flags = privacy_flags(files)
        self.assertEqual(flags, expected)
        self.assertEqual(privacy_flags(dict(reversed(list(files.items())))), flags)
        self.assertNotIn(synthetic, json.dumps(flags))
        self.assertNotIn("synthetic-private-value", json.dumps(flags))
        self.assertTrue(all(set(item) == {"path", "line", "rule"} for item in flags))

    def test_lines_and_capture_sized_adversarial_input(self):
        source = "a\r\n\r\npassword = 'synthetic-local-value'\r\n"
        self.assertEqual(privacy_flags({"a.py": source}), [flag("a.py", 3, "sensitive_assignment")])
        adversarial = ("api_key" + " " * 1492 + "\n") * 64
        self.assertEqual(privacy_flags({"large.py": adversarial}), [])
        self.assertEqual(privacy_flags({}), [])

    def test_nested_embedded_path_is_blocked_at_both_source_adapters(self):
        marker = "gh" + "p_" + "SYNTHETIC0123456789abcdefghij"
        files = {"src/report_" + marker + "/part.py": ""}
        flags = privacy_flags(files)
        self.assertEqual([item["rule"] for item in flags], ["sensitive_path"])
        self.assertNotIn(marker, json.dumps(flags))
        for adapter, method, extra in ((codex, "native", [False]), (claude_code, "complete", [])):
            with self.subTest(adapter=adapter.__name__), patch.object(adapter, method) as transport:
                with self.assertRaisesRegex(ValueError, "privacidade"):
                    adapter.review(files, "fixture", *extra)
                transport.assert_not_called()
        self.assertEqual(privacy_flags({
            "src/credentials_parser.py": "count = 1",
            "task-configuration-validation.py": "count = 2",
        }), [])
        self.assertEqual(privacy_flags({"task-configuration-validation_" + marker + ".py": ""}), flags)

    def test_specific_key_families_remain_recognizable_inside_a_filename(self):
        for family in ("proj", "svcacct", "admin", "ant"):
            marker = "s" + "k-" + family + "-" + "SYNTHETIC0123456789abcdefghij"
            files = {"src/model" + marker + ".py": "count = 1"}
            with self.subTest(family=family), patch.object(codex, "native") as transport:
                with self.assertRaisesRegex(ValueError, "privacidade") as error:
                    codex.review(files, "fixture", False)
                self.assertNotIn(marker, str(error.exception))
                transport.assert_not_called()

    def test_inspection_does_not_access_files_or_network(self):
        with patch("builtins.open", side_effect=AssertionError("unexpected file access")), \
             patch.object(socket, "socket", side_effect=AssertionError("unexpected network access")):
            self.assertEqual(privacy_flags({"source.py": "no sensitive content"}), [])


if __name__ == "__main__":
    unittest.main()
