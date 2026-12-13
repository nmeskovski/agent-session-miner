from __future__ import annotations

import json
import sys
import unittest
from collections import deque
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from antigravity_logs import feed_step
from batches import BATCH_LIMIT_TOKENS, cap_payload, pack, paginate, session_parts
from claude_logs import TranscriptReader, user_event
from findings import normalise
from redaction import REDACTED, scrub
from session_trace import AssistantText, Event, Marker, MarkerKind, Session, Source, ToolCall, UserTurn
from telemetry import compute_telemetry

SAMPLE_HEX = bytes(range(16)).hex()


def make_session(*events: Event) -> Session:
    return Session("uuid-1", Source.CLAUDE_CODE, "/work/demo", "log", events=list(events))


class Redaction(unittest.TestCase):
    def test_hides_credentials(self) -> None:
        for leaked, secret in (
            (f'echo "DEMO_KEY={SAMPLE_HEX}"', SAMPLE_HEX),
            ("Authorization: Bearer abcdefghijklmnop123456", "abcdefghijklmnop"),
            ("sk-ant-api03-abcdefghijklmnopqrstuv", "api03"),
            ("postgres://me:hunter2pass@db.local/x", "hunter2pass"),
            ("your social security number is: 1234 010190 Since", "010190"),
            ("Sozialversicherungsnummer: 1234010190", "1234010190"),
            ("SSN 123-45-6789", "6789"),
            ("AT61 1904 3002 3457 3201", "1904"),
            (json.dumps({"api_key": SAMPLE_HEX}), SAMPLE_HEX),
        ):
            with self.subTest(leaked=leaked):
                cleaned = scrub(leaked)
                self.assertNotIn(secret, cleaned)
                self.assertIn(REDACTED, cleaned)

    def test_keeps_ordinary_text(self) -> None:
        for text in (
            "token count: 12000",
            "the key = value pairs",
            f"commit {SAMPLE_HEX}",
        ):
            with self.subTest(text=text):
                self.assertEqual(scrub(text), text)


class CompletionSignals(unittest.TestCase):
    def test_lost_connections_are_not_usage_limits(self) -> None:
        session = make_session(
            Marker(None, MarkerKind.API_ERROR, "Can't reach the API server (ENOTFOUND) retry 429"),
            Marker(None, MarkerKind.API_ERROR, "You've hit your 5-hour limit · resets 3am"),
            AssistantText(None, "You've hit your session limit · resets 4:10am"),
            AssistantText(None, "The report explains what a usage limit is"),
        )
        signals = compute_telemetry(session)["completion_signals"]
        assert isinstance(signals, dict)
        self.assertEqual((signals["usage_limit_hits"], signals["connection_losses"]), (2, 1))


class ClaudeReader(unittest.TestCase):
    def test_separates_people_from_harness_messages(self) -> None:
        self.assertIsInstance(user_event("fix my flight search", None), UserTurn)
        self.assertIsInstance(user_event("[Request interrupted by user]", None), Marker)
        self.assertIsInstance(user_event("<task-notification><summary>done</summary>", None), Marker)
        self.assertIsNone(user_event("<system-reminder>x</system-reminder>", None))

    def test_pairs_results_and_skips_forked_history(self) -> None:
        session = make_session()
        reader = TranscriptReader(session)
        call = {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ls"}}
        reader.feed({"type": "assistant", "requestId": "r", "message": {"content": [call]}})
        result = {"type": "tool_result", "tool_use_id": "t1", "content": "Exit code 2\nno such file"}
        reader.feed({"type": "user", "message": {"content": [result]}})
        reader.feed({"type": "user", "forkedFrom": {"sessionId": "old"}, "message": {"content": "copied"}})
        self.assertTrue(session.tool_calls[0].is_error)
        self.assertEqual(session.user_turns, [])
        self.assertEqual(session.forked_from, "old")


class AntigravityReader(unittest.TestCase):
    def test_matches_results_to_calls_in_order(self) -> None:
        session = make_session()
        pending: deque[ToolCall] = deque()
        calls = [{"name": "read_file", "args": {"Path": "a"}}, {"name": "run_command", "args": {}}]
        feed_step(session, pending, {"type": "PLANNER_RESPONSE", "tool_calls": calls})
        feed_step(session, pending, {"type": "GENERIC", "status": "DONE", "content": "text"})
        feed_step(
            session,
            pending,
            {"type": "GENERIC", "status": "DONE", "content": "Command exited with code 128."},
        )
        self.assertEqual([call.is_error for call in session.tool_calls], [False, True])


class Packing(unittest.TestCase):
    def test_cap_reports_original_size(self) -> None:
        self.assertIn("original_chars=9000", cap_payload("x" * 9000))

    def test_oversized_session_is_split_without_loss(self) -> None:
        turns = [UserTurn(None, f"marker-{index} " + "lorem ipsum " * 900) for index in range(60)]
        session = make_session(*turns)
        parts = session_parts(session, compute_telemetry(session))
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(batch.tokens <= BATCH_LIMIT_TOKENS for batch in pack(parts)))
        joined = "".join(page for batch in pack(parts) for page in paginate(batch))
        self.assertTrue(all(f"marker-{index} " in joined for index in range(60)))


class Grounding(unittest.TestCase):
    def test_normalisation_ignores_whitespace_and_glyphs(self) -> None:
        self.assertEqual(normalise("I don’t\n  like ⏎ it"), normalise("I don't like it"))


if __name__ == "__main__":
    unittest.main()
