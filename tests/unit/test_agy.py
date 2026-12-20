import json
import tempfile
import unittest
from pathlib import Path

from workflow_cockpit.engine.agy import (
    ALLOW_ALL_TOOLS_VAR,
    EXTRA_ARGS_VAR,
    INTEGRATION_ALLOW_ALL_TOOLS_VAR,
    format_agy_stream_line,
    prepare_agy_spawn,
)
from workflow_cockpit.engine.integrations import prepare_integration_spawn
from workflow_cockpit.engine.normalizer import MAX_LINE_CHARS


class PrepareAgySpawnTests(unittest.TestCase):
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
        profile = prepare_integration_spawn(original, self.root)

        self.assertIs(profile.line_formatter, format_agy_stream_line)
        self.assertEqual(profile.env[ALLOW_ALL_TOOLS_VAR], "1")
        self.assertEqual(profile.env[EXTRA_ARGS_VAR], "--output-format stream-json")
        self.assertNotIn(ALLOW_ALL_TOOLS_VAR, original)
        self.assertNotIn(EXTRA_ARGS_VAR, original)

    def test_matches_bare_integration_key_case_insensitively(self):
        self._write_integration({"integration": "  AGY  "})
        profile = prepare_integration_spawn({}, self.root)

        self.assertIs(profile.line_formatter, format_agy_stream_line)
        self.assertEqual(profile.env[ALLOW_ALL_TOOLS_VAR], "1")
        self.assertEqual(profile.env[EXTRA_ARGS_VAR], "--output-format stream-json")

    def test_leaves_non_agy_integrations_untouched(self):
        self._write_integration({"default_integration": "claude"})
        original = {"PATH": "/usr/bin"}
        profile = prepare_integration_spawn(original, self.root)

        self.assertIsNone(profile.line_formatter)
        self.assertEqual(profile.env, original)

    def test_missing_or_invalid_descriptor_is_neutral(self):
        for content in (None, "{bad json", "[]", "{}"):
            with self.subTest(content=content):
                if content is None:
                    (self.specify_dir / "integration.json").unlink(missing_ok=True)
                else:
                    self._write_integration(content)
                profile = prepare_integration_spawn({"PATH": "/bin"}, self.root)
                self.assertIsNone(profile.line_formatter)
                self.assertEqual(profile.env, {"PATH": "/bin"})

    def test_respects_explicit_allow_all_opt_outs(self):
        profile_a = prepare_agy_spawn({ALLOW_ALL_TOOLS_VAR: "0"}, self.root)
        self.assertIs(profile_a.line_formatter, format_agy_stream_line)
        self.assertEqual(profile_a.env[ALLOW_ALL_TOOLS_VAR], "0")

        profile_b = prepare_agy_spawn({INTEGRATION_ALLOW_ALL_TOOLS_VAR: "0"}, self.root)
        self.assertIs(profile_b.line_formatter, format_agy_stream_line)
        self.assertNotIn(ALLOW_ALL_TOOLS_VAR, profile_b.env)
        self.assertEqual(profile_b.env[INTEGRATION_ALLOW_ALL_TOOLS_VAR], "0")

    def test_preserves_empty_string_override(self):
        profile = prepare_agy_spawn({ALLOW_ALL_TOOLS_VAR: ""}, self.root)
        self.assertEqual(profile.env[ALLOW_ALL_TOOLS_VAR], "")

    def test_appends_stream_json_preserving_existing_extra_args(self):
        profile = prepare_agy_spawn(
            {EXTRA_ARGS_VAR: "--model gemini-4-neon-high --label 'two words'"},
            self.root,
        )
        self.assertIs(profile.line_formatter, format_agy_stream_line)
        self.assertEqual(
            profile.env[EXTRA_ARGS_VAR],
            "--model gemini-4-neon-high --label 'two words' --output-format stream-json",
        )

    def test_inserts_stream_json_before_double_dash_separator(self):
        profile = prepare_agy_spawn(
            {EXTRA_ARGS_VAR: "--flag -- --output-format text"},
            self.root,
        )
        self.assertIs(profile.line_formatter, format_agy_stream_line)
        self.assertEqual(
            profile.env[EXTRA_ARGS_VAR],
            "--flag --output-format stream-json -- --output-format text",
        )

    def test_respects_explicit_output_format_space_and_equals(self):
        for raw, expected_stream in (
            ("--output-format text", False),
            ("--output-format=json", False),
            ("--model m --output-format stream-json", True),
            ("--output-format=stream-json", True),
            ("--output-format text --output-format stream-json", True),
            ("--output-format", False),
        ):
            with self.subTest(raw=raw):
                profile = prepare_agy_spawn({EXTRA_ARGS_VAR: raw}, self.root)
                self.assertEqual(profile.env[EXTRA_ARGS_VAR], raw)
                if expected_stream:
                    self.assertIs(profile.line_formatter, format_agy_stream_line)
                else:
                    self.assertIsNone(profile.line_formatter)

    def test_leaves_unparseable_extra_args_untouched(self):
        raw = "--model 'unterminated"
        profile = prepare_agy_spawn({EXTRA_ARGS_VAR: raw}, self.root)

        self.assertIsNone(profile.line_formatter)
        self.assertEqual(profile.env[EXTRA_ARGS_VAR], raw)
        self.assertEqual(profile.env[ALLOW_ALL_TOOLS_VAR], "1")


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
