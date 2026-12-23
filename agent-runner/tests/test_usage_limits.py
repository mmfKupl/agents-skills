from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import usage_limits
import vendor_claude
import vendor_gemini


class UsageLimitsTests(unittest.TestCase):
    def test_claude_windows_come_from_the_answer_to_the_usage_request(self) -> None:
        lines = [
            "not json",
            json.dumps({"type": "control_response", "response": {"request_id": "init", "subtype": "success"}}),
            json.dumps({"type": "control_response", "response": {"request_id": "usage", "subtype": "success", "response": {
                "rate_limits_available": True, "rate_limits": {
                    "five_hour": None, "seven_day": {"utilization": 88, "resets_at": "2026-12-13T06:00:00Z"},
                    "model_scoped": [{"display_name": "Fable", "utilization": 64, "resets_at": "2026-12-13T06:00:00Z"}]}}}}),
        ]

        windows = vendor_claude.parse_limits(lines)

        self.assertEqual(windows, [
            {"name": "seven_day", "left": 12.0, "resets": "2026-12-13T06:00:00Z"},
            {"name": "model", "model": "Fable", "left": 36.0, "resets": "2026-12-13T06:00:00Z"}])
        # A run on Opus is held to the week alone; one on Fable also to Fable's own cap.
        self.assertEqual(usage_limits.left(windows, "claude-opus-5-6")["left"], 12.0)
        windows[0]["left"] = 50.0
        self.assertEqual(usage_limits.left(windows, "claude-opus-5-6")["name"], "seven_day")
        self.assertEqual(usage_limits.left(windows, "claude-fable-5-2")["name"], "model")
        self.assertIsNone(usage_limits.left([], "claude-opus-5-6"))

    def test_claude_answer_without_limits_is_an_error(self) -> None:
        refused = json.dumps({"type": "control_response", "response": {"request_id": "usage", "subtype": "success",
                                                                       "response": {"rate_limits_available": False}}})
        for lines in ([], [refused]):
            with self.assertRaises(usage_limits.LimitsError):
                vendor_claude.parse_limits(lines)

    def test_claude_is_asked_with_no_api_key_and_stopped_once_it_has_answered(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            fake = Path(folder) / "claude"
            # Answers the two requests and then waits for more, as Claude Code does.
            fake.write_text(f"""#!{sys.executable}
import json, os, sys, time
asked = [json.loads(sys.stdin.readline())["request"]["subtype"] for _ in range(2)]
limits = {{"seven_day": {{"utilization": 88, "resets_at": None}}}}
print(json.dumps({{"type": "control_response", "response": {{"request_id": "usage", "subtype": "success", "response": {{
    "rate_limits_available": asked == ["initialize", "get_usage"] and "ANTHROPIC_API_KEY" not in os.environ
    and "--no-session-persistence" in sys.argv, "rate_limits": limits}}}}}}), flush=True)
time.sleep(60)
""")
            fake.chmod(0o755)
            started = time.monotonic()
            with patch.dict(os.environ, {"AGENT_RUNNER_CLAUDE_BIN": str(fake), "ANTHROPIC_API_KEY": "a key"}):
                windows = usage_limits.read("claude")

        self.assertEqual(windows, [{"name": "seven_day", "left": 12.0, "resets": None}])
        self.assertLess(time.monotonic() - started, 30)

    def test_a_vendor_the_runner_does_not_have_gives_no_limits(self) -> None:
        with self.assertRaises(usage_limits.LimitsError) as raised:
            usage_limits.read("mistral")
        self.assertIn("unknown vendor: 'mistral'", str(raised.exception))

    def test_gemini_windows_are_those_of_its_own_models(self) -> None:
        text = json.dumps({"command": {"data": {"groups": [
            {"name": "Claude and GPT models", "buckets": [{"window": "weekly", "remaining_fraction": 0.1, "reset_time": "x"}]},
            {"name": "Gemini Models", "buckets": [
                {"window": "5h", "remaining_fraction": 0, "reset_time": "2026-12-08T18:00:00Z"},
                {"window": "weekly", "remaining_fraction": 0.745, "reset_time": "2026-12-14T00:00:00Z"}]}]}}})

        self.assertEqual(vendor_gemini.parse_limits(text), [
            {"name": "five_hour", "left": 0.0, "resets": "2026-12-08T18:00:00Z"},
            {"name": "seven_day", "left": 74.5, "resets": "2026-12-14T00:00:00Z"}])
        with self.assertRaises(usage_limits.LimitsError):
            vendor_gemini.parse_limits("Not signed in")


if __name__ == "__main__":
    unittest.main()
