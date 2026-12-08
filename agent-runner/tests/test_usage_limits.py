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

        windows = usage_limits.parse_claude(lines)

        self.assertEqual(windows, [
            {"name": "seven_day", "left": 12.0, "resets": "2026-12-13T06:00:00Z"},
            {"name": "model", "model": "Fable", "left": 36.0, "resets": "2026-12-13T06:00:00Z"}])
        # A run on Opus is held to the week alone; one on Fable also to Fable's own cap.
        self.assertEqual(usage_limits.left(windows, "claude-opus-5-5")["left"], 12.0)
        windows[0]["left"] = 50.0
        self.assertEqual(usage_limits.left(windows, "claude-opus-5-5")["name"], "seven_day")
        self.assertEqual(usage_limits.left(windows, "claude-fable-5-2")["name"], "model")
        self.assertIsNone(usage_limits.left([], "claude-opus-5-5"))

    def test_claude_answer_without_limits_is_an_error(self) -> None:
        refused = json.dumps({"type": "control_response", "response": {"request_id": "usage", "subtype": "success",
                                                                       "response": {"rate_limits_available": False}}})
        for lines in ([], [refused]):
            with self.assertRaises(usage_limits.LimitsError):
                usage_limits.parse_claude(lines)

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

    def test_codex_windows_come_from_either_shape_of_its_answer_and_an_error_is_short(self) -> None:
        snapshot = {"limitId": "codex", "primary": {"usedPercent": 9, "windowDurationMins": 300, "resetsAt": 1796749641},
                    "secondary": {"usedPercent": 100, "windowDurationMins": 10080, "resetsAt": 1797197706}}
        expected = [{"name": "five_hour", "left": 91.0, "resets": "2026-12-08T17:07:21Z"},
                    {"name": "seven_day", "left": 0.0, "resets": "2026-12-13T21:35:06Z"}]

        other = {"limitId": "other", "primary": {"usedPercent": 50, "windowDurationMins": 300, "resetsAt": None}}
        self.assertEqual(usage_limits.parse_codex(
            {"id": 2, "result": {"rateLimitsByLimitId": {"other": other, "codex": snapshot}}}), expected)
        self.assertEqual(usage_limits.parse_codex({"id": 2, "result": {"rateLimitsByLimitId": {"other": other}}}),
                         [{"name": "five_hour", "left": 50.0, "resets": None}])
        self.assertEqual(usage_limits.parse_codex({"id": 2, "result": {"rateLimits": snapshot}}), expected)
        with self.assertRaises(usage_limits.LimitsError) as raised:
            usage_limits.parse_codex({"id": 2, "error": {"code": -32603, "message": (
                "failed to fetch codex rate limits: GET https://chatgpt.com/backend-api/wham/usage failed: 401 Unauthorized; "
                "content-type=application/json; body={\"error\": {\"code\": \"token_expired\"}}")}})
        self.assertEqual(str(raised.exception), "Codex did not give its limits: failed to fetch codex rate limits: GET "
                                                "https://chatgpt.com/backend-api/wham/usage failed: 401 Unauthorized")

    def test_codex_is_asked_one_request_after_the_other_and_its_own_requests_are_refused(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            fake = Path(folder) / "codex"
            # Answers `initialize`, asks its client for something, and gives the limits
            # only once that was refused; then it waits for more, as the app server does.
            fake.write_text(f"""#!{sys.executable}
import json, sys, time
def say(message): print(json.dumps(message), flush=True)
first = json.loads(sys.stdin.readline())
say({{"method": "notice"}})
say({{"id": 1, "result": {{}}}})
second = json.loads(sys.stdin.readline())
say({{"id": 77, "method": "ask/client"}})
refusal = json.loads(sys.stdin.readline())
fine = (sys.argv[1:], first["method"], second["method"], refusal["id"], refusal["error"]["code"]) == (
    ["app-server"], "initialize", "account/rateLimits/read", 77, -32601)
say({{"id": 2, "result": {{"rateLimits": {{"primary": {{"usedPercent": 9 if fine else 99, "windowDurationMins": 300}}}}}}}})
time.sleep(60)
""")
            fake.chmod(0o755)
            started = time.monotonic()
            with patch.dict(os.environ, {"AGENT_RUNNER_CODEX_BIN": str(fake)}):
                windows = usage_limits.read("codex")

        self.assertEqual(windows, [{"name": "five_hour", "left": 91.0, "resets": None}])
        self.assertLess(time.monotonic() - started, 30)

    def test_antigravity_windows_are_those_of_its_own_models(self) -> None:
        text = json.dumps({"command": {"data": {"groups": [
            {"name": "Claude and GPT models", "buckets": [{"window": "weekly", "remaining_fraction": 0.1, "reset_time": "x"}]},
            {"name": "Gemini Models", "buckets": [
                {"window": "5h", "remaining_fraction": 0, "reset_time": "2026-12-08T18:00:00Z"},
                {"window": "weekly", "remaining_fraction": 0.745, "reset_time": "2026-12-14T00:00:00Z"}]}]}}})

        self.assertEqual(usage_limits.parse_antigravity(text), [
            {"name": "five_hour", "left": 0.0, "resets": "2026-12-08T18:00:00Z"},
            {"name": "seven_day", "left": 74.5, "resets": "2026-12-14T00:00:00Z"}])
        with self.assertRaises(usage_limits.LimitsError):
            usage_limits.parse_antigravity("Not signed in")


if __name__ == "__main__":
    unittest.main()
