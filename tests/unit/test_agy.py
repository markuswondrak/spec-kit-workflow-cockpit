import json
import tempfile
import unittest
from pathlib import Path

from workflow_cockpit.engine.agy import (
    ALLOW_ALL_TOOLS_VAR,
    EXTRA_ARGS_VAR,
    INTEGRATION_ALLOW_ALL_TOOLS_VAR,
    configure_agy_env,
    format_agy_stream_line,
)
from workflow_cockpit.engine.normalizer import MAX_LINE_CHARS


class ConfigureAgyEnvTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.specify_dir = self.root / ".specify"
        self.specify_dir.mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def _write_integration(self, payload: dict[str, object] | str) -> None:
        path = self.specify_dir / "integration.json"
        if isinstance(payload, str):
            path.write_text(payload, encoding="utf-8")
        else:
            path.write_text(json.dumps(payload), encoding="utf-8")

    def test_enables_allow_all_and_stream_json_for_agy(self):
        self._write_integration({"default_integration": "agy"})
        original = {"PATH": "/usr/bin"}
        child_env, stream_json = configure_agy_env(original, self.root)

        self.assertTrue(stream_json)
        self.assertEqual(child_env[ALLOW_ALL_TOOLS_VAR], "1")
        self.assertEqual(child_env[EXTRA_ARGS_VAR], "--output-format stream-json")
        self.assertNotIn(ALLOW_ALL_TOOLS_VAR, original)
        self.assertNotIn(EXTRA_ARGS_VAR, original)

    def test_matches_bare_integration_key_case_insensitively(self):
        self._write_integration({"integration": "  AGY  "})
        child_env, stream_json = configure_agy_env({}, self.root)

        self.assertTrue(stream_json)
        self.assertEqual(child_env[ALLOW_ALL_TOOLS_VAR], "1")
        self.assertEqual(child_env[EXTRA_ARGS_VAR], "--output-format stream-json")

    def test_leaves_non_agy_integrations_untouched(self):
        self._write_integration({"default_integration": "claude"})
        original = {"PATH": "/usr/bin"}
        child_env, stream_json = configure_agy_env(original, self.root)

        self.assertFalse(stream_json)
        self.assertEqual(child_env, original)

    def test_missing_or_invalid_descriptor_is_neutral(self):
        for content in (None, "{bad json", "[]", "{}"):
            with self.subTest(content=content):
                if content is None:
                    (self.specify_dir / "integration.json").unlink(missing_ok=True)
                else:
                    self._write_integration(content)
                child_env, stream_json = configure_agy_env({"PATH": "/bin"}, self.root)
                self.assertFalse(stream_json)
                self.assertEqual(child_env, {"PATH": "/bin"})

    def test_respects_explicit_allow_all_opt_outs(self):
        self._write_integration({"default_integration": "agy"})

        env_a, stream_a = configure_agy_env({ALLOW_ALL_TOOLS_VAR: "0"}, self.root)
        self.assertTrue(stream_a)
        self.assertEqual(env_a[ALLOW_ALL_TOOLS_VAR], "0")

        env_b, stream_b = configure_agy_env({INTEGRATION_ALLOW_ALL_TOOLS_VAR: "0"}, self.root)
        self.assertTrue(stream_b)
        self.assertNotIn(ALLOW_ALL_TOOLS_VAR, env_b)
        self.assertEqual(env_b[INTEGRATION_ALLOW_ALL_TOOLS_VAR], "0")

    def test_preserves_empty_string_override(self):
        self._write_integration({"default_integration": "agy"})
        child_env, _ = configure_agy_env({ALLOW_ALL_TOOLS_VAR: ""}, self.root)
        self.assertEqual(child_env[ALLOW_ALL_TOOLS_VAR], "")

    def test_appends_stream_json_preserving_existing_extra_args(self):
        self._write_integration({"default_integration": "agy"})
        child_env, stream_json = configure_agy_env(
            {EXTRA_ARGS_VAR: "--model gemini-4-neon-high --label 'two words'"},
            self.root,
        )
        self.assertTrue(stream_json)
        self.assertEqual(
            child_env[EXTRA_ARGS_VAR],
            "--model gemini-4-neon-high --label 'two words' --output-format stream-json",
        )

    def test_inserts_stream_json_before_double_dash_separator(self):
        self._write_integration({"default_integration": "agy"})
        child_env, stream_json = configure_agy_env(
            {EXTRA_ARGS_VAR: "--flag -- --output-format text"},
            self.root,
        )
        self.assertTrue(stream_json)
        self.assertEqual(
            child_env[EXTRA_ARGS_VAR],
            "--flag --output-format stream-json -- --output-format text",
        )

    def test_respects_explicit_output_format_space_and_equals(self):
        self._write_integration({"default_integration": "agy"})

        for raw, expected_stream in (
            ("--output-format text", False),
            ("--output-format=json", False),
            ("--model m --output-format stream-json", True),
            ("--output-format=stream-json", True),
            ("--output-format text --output-format stream-json", True),
            ("--output-format", False),
        ):
            with self.subTest(raw=raw):
                child_env, stream_json = configure_agy_env({EXTRA_ARGS_VAR: raw}, self.root)
                self.assertEqual(child_env[EXTRA_ARGS_VAR], raw)
                self.assertIs(stream_json, expected_stream)

    def test_leaves_unparseable_extra_args_untouched(self):
        self._write_integration({"default_integration": "agy"})
        raw = "--model 'unterminated"
        child_env, stream_json = configure_agy_env({EXTRA_ARGS_VAR: raw}, self.root)

        self.assertFalse(stream_json)
        self.assertEqual(child_env[EXTRA_ARGS_VAR], raw)
        self.assertEqual(child_env[ALLOW_ALL_TOOLS_VAR], "1")


class FormatAgyStreamLineTests(unittest.TestCase):
    def test_non_json_and_blank_lines_pass_through(self):
        self.assertEqual(format_agy_stream_line("plain log line"), "plain log line")
        self.assertEqual(format_agy_stream_line(""), "")

    def test_malformed_json_passes_through_without_crashing(self):
        bad = '{"type": "assistant", "text": '
        self.assertEqual(format_agy_stream_line(bad), bad)

    def test_formats_init_and_status_events(self):
        self.assertEqual(
            format_agy_stream_line(json.dumps({"type": "init", "model": "gemini-4-neon-high"})),
            "[agy] init (model: gemini-4-neon-high)",
        )
        self.assertEqual(
            format_agy_stream_line(json.dumps({"type": "status", "message": "Thinking"})),
            "[agy] Thinking",
        )
        self.assertIsNone(format_agy_stream_line(json.dumps({"type": "status"})))

    def test_formats_assistant_text_and_delta_events(self):
        self.assertEqual(
            format_agy_stream_line(
                json.dumps(
                    {
                        "type": "assistant",
                        "message": {
                            "role": "assistant",
                            "content": [{"type": "text", "text": "Checking\nfiles"}],
                        },
                    }
                )
            ),
            "Checking files",
        )
        self.assertEqual(
            format_agy_stream_line(
                json.dumps({"type": "content_block_delta", "delta": {"type": "text_delta", "text": "hi"}})
            ),
            "hi",
        )
        self.assertIsNone(
            format_agy_stream_line(
                json.dumps({"type": "content_block_delta", "delta": {"type": "text_delta", "text": "   "}})
            )
        )
        self.assertIsNone(
            format_agy_stream_line(
                json.dumps({"type": "content_block_delta", "delta": {"type": "input_json_delta", "partial_json": "{"}})
            )
        )
        self.assertIsNone(format_agy_stream_line(json.dumps({"type": "ping"})))
        self.assertIsNone(
            format_agy_stream_line(json.dumps({"type": "message", "role": "user", "text": "prompt"}))
        )
        self.assertIsNone(format_agy_stream_line(json.dumps({"type": "text", "text": "   "})))

    def test_formats_tool_use_and_result_events(self):
        self.assertEqual(
            format_agy_stream_line(
                json.dumps({"type": "tool_use", "name": "read_file", "input": {"path": "README.md"}})
            ),
            "[tool] read_file: README.md",
        )
        self.assertEqual(
            format_agy_stream_line(
                json.dumps({"type": "tool_result", "name": "read_file", "status": "ok"})
            ),
            "[tool result] read_file: ok",
        )
        self.assertEqual(
            format_agy_stream_line(
                json.dumps({"type": "tool_result", "name": "run", "is_error": True, "error": "boom"})
            ),
            "[tool result] run: error: boom",
        )

    def test_formats_error_and_result_events(self):
        self.assertEqual(
            format_agy_stream_line(json.dumps({"type": "error", "error": {"message": "denied"}})),
            "[error] denied",
        )
        self.assertEqual(
            format_agy_stream_line(
                json.dumps({"type": "result", "subtype": "success", "duration_ms": 2340, "result": "done"})
            ),
            "[done] success | 2.3s | done",
        )
        self.assertEqual(
            format_agy_stream_line(
                json.dumps({"type": "result", "is_error": True, "error": {"message": "rate limit"}})
            ),
            "[done] error | error: rate limit",
        )
        self.assertEqual(
            format_agy_stream_line(
                json.dumps({"type": "result", "subtype": "error", "error": "quota exceeded"})
            ),
            "[done] error | error: quota exceeded",
        )

    def test_unknown_json_falls_back_safely_and_is_bounded(self):
        unknown = json.dumps({"custom": "value", "type": 123})
        self.assertEqual(format_agy_stream_line(unknown), unknown)

        huge = json.dumps({"type": "text", "text": "x" * (MAX_LINE_CHARS + 500)})
        formatted = format_agy_stream_line(huge)
        self.assertIsNotNone(formatted)
        assert formatted is not None
        self.assertEqual(len(formatted), MAX_LINE_CHARS)
        self.assertTrue(formatted.endswith("…"))

        huge_plain = "y" * (MAX_LINE_CHARS + 500)
        bounded_plain = format_agy_stream_line(huge_plain)
        assert bounded_plain is not None
        self.assertEqual(len(bounded_plain), MAX_LINE_CHARS)


if __name__ == "__main__":
    unittest.main()
