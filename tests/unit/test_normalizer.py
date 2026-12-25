import unittest

from workflow_cockpit.engine.command_output import STREAM_TAIL_LINES, CommandOutput
from workflow_cockpit.engine.normalizer import OutputNormalizer


class NormalizerTests(unittest.TestCase):
    def test_splits_complete_lines_and_partial(self):
        normalizer = OutputNormalizer()
        normalizer.feed("hello\nwor")
        self.assertEqual(normalizer.lines, ["hello"])
        self.assertEqual(normalizer.partial, "wor")
        normalizer.feed("ld\n")
        self.assertEqual(normalizer.lines, ["hello", "world"])
        self.assertEqual(normalizer.partial, "")

    def test_strips_ansi_and_osc(self):
        normalizer = OutputNormalizer()
        normalizer.feed("\x1b[31mred\x1b[0m\n\x1b]0;title\x07plain\n")
        self.assertEqual(normalizer.lines, ["red", "plain"])

    def test_strips_terminal_sequences_split_across_chunks(self):
        normalizer = OutputNormalizer()
        normalizer.feed("before \x1b[")
        normalizer.feed("31mred\x1b]0;ti")
        normalizer.feed("tle\x1b")
        normalizer.feed("\\after")
        self.assertEqual(normalizer.final_tail(10), ["before redafter"])

    def test_final_tail_drops_control_only_output(self):
        normalizer = OutputNormalizer()
        normalizer.feed("\x1b[")
        normalizer.feed("31m\x1b]window title")
        self.assertEqual(normalizer.final_tail(10), [])

    def test_split_crlf_across_chunks_does_not_inject_blank_line(self):
        for chunks in ((b"first\r", b"\nsecond\n"), ("first\r", "\nsecond\n")):
            with self.subTest(kind=type(chunks[0]).__name__):
                normalizer = OutputNormalizer()
                for chunk in chunks:
                    normalizer.feed(chunk)
                self.assertEqual(normalizer.lines, ["first", "second"])
                self.assertEqual(normalizer.partial, "")

    def test_osc_escape_handles_bel_and_double_escape_terminator(self):
        normalizer = OutputNormalizer()
        normalizer.feed("\x1b]0;title\x1b\x07after-bel\n")
        normalizer.feed("\x1b]0;title\x1b\x1b\\after-st\n")
        normalizer.feed("\x1b]0;title\x1bxstill\x07after-retry\n")
        self.assertEqual(normalizer.lines, ["after-bel", "after-st", "after-retry"])

    def test_double_escape_before_csi_strips_sequence(self):
        normalizer = OutputNormalizer()
        normalizer.feed("\x1b\x1b[31mred\x1b[0m\n")
        self.assertEqual(normalizer.lines, ["red"])

    def test_finish_is_idempotent_and_final_tail_does_not_mutate_decoder(self):
        normalizer = OutputNormalizer()
        normalizer.feed(b"first\r")
        self.assertEqual(normalizer.final_tail(5), ["first"])
        self.assertEqual(normalizer.final_tail(5), ["first"])
        normalizer.feed(b"\nsecond")
        self.assertEqual(normalizer.finish(), ["second"])
        self.assertEqual(normalizer.finish(), [])
        self.assertEqual(normalizer.lines, ["first", "second"])

    def test_normalizes_carriage_returns(self):
        normalizer = OutputNormalizer()
        normalizer.feed("a\r\nb\rc")
        self.assertEqual(normalizer.lines, ["a", "b"])
        self.assertEqual(normalizer.partial, "c")

    def test_split_utf8_is_replaced(self):
        normalizer = OutputNormalizer()
        normalizer.feed(b"\xe2\x82")
        normalizer.feed(b"\xac done\n")
        self.assertEqual(normalizer.lines, ["€ done"])

    def test_bounded_tail_sets_truncated(self):
        normalizer = OutputNormalizer(max_lines=2)
        normalizer.feed("1\n2\n3\n")
        self.assertEqual(normalizer.lines, ["2", "3"])
        self.assertTrue(normalizer.truncated)
        self.assertEqual(normalizer.tail(1), ["3"])

    def test_truncation_marker_only_once(self):
        normalizer = OutputNormalizer(max_lines=1)
        normalizer.feed("1\n2\n3\n")
        self.assertTrue(normalizer.truncated)

    def test_emitted_counts_past_bounded_tail(self):
        normalizer = OutputNormalizer(max_lines=1)
        normalizer.feed("1\n2\n3\n")
        self.assertEqual(normalizer.lines, ["3"])
        self.assertEqual(normalizer.emitted, 3)


class CommandOutputTests(unittest.TestCase):
    def test_tracks_truncation_when_more_than_twenty_visible_lines_emit(self):
        history = OutputNormalizer()
        output = CommandOutput(history, structured=False)
        payload = "".join(f"line {index}\n" for index in range(STREAM_TAIL_LINES + 5))
        output.terminal(payload.encode("utf-8"))
        result = output.finish(stdout_complete=False, failed=True)
        self.assertTrue(result.truncated)
        self.assertEqual(len(result.stream_tail), STREAM_TAIL_LINES)
        self.assertEqual(result.stream_tail[0], "line 5")
        self.assertEqual(result.stream_tail[-1], f"line {STREAM_TAIL_LINES + 4}")
        self.assertEqual(len(history.lines), STREAM_TAIL_LINES + 5)

    def test_exactly_twenty_lines_are_not_marked_truncated(self):
        history = OutputNormalizer()
        output = CommandOutput(history, structured=False)
        payload = "".join(f"line {index}\n" for index in range(STREAM_TAIL_LINES))
        output.terminal(payload.encode("utf-8"))
        result = output.finish(stdout_complete=False, failed=True)
        self.assertFalse(result.truncated)
        self.assertEqual(len(result.stream_tail), STREAM_TAIL_LINES)

    def test_trailing_blank_and_invisible_lines_do_not_evict_diagnostics(self):
        history = OutputNormalizer()
        output = CommandOutput(history, structured=False)
        lines = [f"error {index}" for index in range(5)]
        lines.extend(["", "   ", "\u200b", "\ufeff"] * 7)
        output.terminal(("\n".join(lines) + "\n").encode("utf-8"))
        result = output.finish(stdout_complete=False, failed=True)
        self.assertFalse(result.truncated)
        self.assertEqual(result.stream_tail, tuple(f"error {index}" for index in range(5)))

    def test_line_formatter_formats_terminal_and_preserves_structured_stdout(self):
        def fmt(line: str) -> str | None:
            if line == "drop":
                return None
            if line.startswith("ev:"):
                return f"EVENT {line[3:]}"
            return line

        history = OutputNormalizer()
        output = CommandOutput(history, structured=True, line_formatter=fmt)
        output.terminal(b"ev:first\ndrop\nbad json")
        output.terminal(b" tail\n")
        output.stdout(b'{"error": "structured failure"}\n')
        result = output.finish(stdout_complete=True, failed=True)

        self.assertEqual(history.lines, ["EVENT first", "bad json tail", '{"error": "structured failure"}'])
        self.assertEqual(
            result.stream_tail,
            ("EVENT first", "bad json tail", '{"error": "structured failure"}'),
        )
        self.assertEqual(result.failure_detail, "structured failure")


if __name__ == "__main__":
    unittest.main()
