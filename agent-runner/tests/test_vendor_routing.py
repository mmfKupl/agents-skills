from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import agent_vendors
import main_chat
import vendor_routing
from agent_models import RunnerError


class VendorRoutingTests(unittest.TestCase):
    def test_session_vendor_covers_all_env_markers(self) -> None:
        self.assertIsNone(agent_vendors.session_vendor({}))
        self.assertEqual(agent_vendors.session_vendor({"CODEX_THREAD_ID": "t1"}), "codex")
        self.assertEqual(agent_vendors.session_vendor({"CLAUDECODE": "1", "CODEX_THREAD_ID": "t1"}), "codex")
        self.assertEqual(agent_vendors.session_vendor({"ANTIGRAVITY_AGENT": "1"}), "gemini")
        self.assertEqual(agent_vendors.session_vendor({"ANTIGRAVITY_CONVERSATION_ID": "c1"}), "gemini")
        self.assertEqual(agent_vendors.session_vendor({"CLAUDECODE": "1"}), "claude")
        self.assertEqual(agent_vendors.session_vendor({"CLAUDE_CODE_SESSION_ID": "s1"}), "claude")
        # An Antigravity chat may itself be started from a Claude Code terminal.
        self.assertEqual(agent_vendors.session_vendor({"CLAUDECODE": "1", "ANTIGRAVITY_AGENT": "1"}), "gemini")

    def test_every_vendor_module_has_the_whole_interface(self) -> None:
        for name, vendor in agent_vendors.VENDORS.items():
            missing = [one for group in agent_vendors.INTERFACE.values() for one in group if not hasattr(vendor, one)]
            self.assertEqual(missing, [], name)

    def test_vendors_come_in_one_order_and_an_unknown_one_is_refused(self) -> None:
        self.assertEqual(agent_vendors.NAMES, ("claude", "gemini", "codex"))
        with self.assertRaisesRegex(RunnerError, "unknown vendor: 'mistral'"):
            agent_vendors.get("mistral")
        self.assertEqual(vendor_routing.normalize_order("codex,claude"), ["codex", "claude"])
        self.assertEqual(vendor_routing.normalize_order("antigravity,claude"), ["gemini", "claude"])

    def test_the_default_order_puts_claude_first(self) -> None:
        with patch.dict(os.environ, {vendor_routing.VENDOR_ORDER_ENV: ""}):
            self.assertEqual(vendor_routing.normalize_order(), ["claude", "gemini"])

    def test_select_vendor_skips_unreadable_and_low_reserve_and_fast_paths(self) -> None:
        probed: list[tuple[str, str]] = []

        def fake_binary(vendor: str) -> str:
            return f"/usr/bin/{vendor}"

        def fake_window(vendor: str, model: str, state: dict) -> tuple[dict | None, bool]:
            probed.append((vendor, model))
            if vendor == "gemini":
                return gemini_answer
            return {"name": "five_hour", "left": 82.0, "resets": None}, True

        with (
            patch.dict(os.environ, {}, clear=True),
            patch("agent_vendors.binary", side_effect=fake_binary),
            patch("usage_limits.vendor_limiting_window", side_effect=fake_window),
            patch("usage_limits._watch_state", return_value={}),
        ):
            # A broken or unauthenticated CLI must not look healthy, and neither must one below the 15% reserve.
            for gemini_answer in ((None, False), ({"name": "five_hour", "left": 8.0, "resets": None}, True)):
                probed.clear()
                picked = vendor_routing.select_vendor("t3", order=("gemini", "claude"), reserve=15)

                self.assertEqual(picked["status"], "selected")
                self.assertEqual(picked["vendor"], "claude")
                self.assertEqual(picked["model"], "claude-opus-5-6")
                # Each vendor received its own mapped peer model.
                self.assertEqual(probed, [("gemini", "gemini-4-neon"), ("claude", "claude-opus-5-6")])

    def test_select_vendor_fast_paths_on_first_healthy_vendor(self) -> None:
        probed: list[str] = []

        def fake_window(vendor: str, model: str, state: dict) -> tuple[dict | None, bool]:
            probed.append(vendor)
            return {"name": "five_hour", "left": 65.0, "resets": None}, True

        with (
            patch.dict(os.environ, {}, clear=True),
            patch("agent_vendors.binary", return_value="/usr/bin/agy"),
            patch("usage_limits.vendor_limiting_window", side_effect=fake_window),
            patch("usage_limits._watch_state", return_value={}),
        ):
            picked = vendor_routing.select_vendor("t2", order=("gemini", "claude"), reserve=15)

        self.assertEqual(picked["vendor"], "gemini")
        self.assertEqual(probed, ["gemini"])

    def test_select_vendor_strict_vs_fallback_when_all_low(self) -> None:
        def fake_window(vendor: str, model: str, state: dict) -> tuple[dict | None, bool]:
            left = {"gemini": 4.0, "claude": 11.0}[vendor]
            return {"name": "five_hour", "left": left, "resets": None}, True

        with (
            patch.dict(os.environ, {}, clear=True),
            patch("agent_vendors.binary", return_value="/usr/bin/fake"),
            patch("usage_limits.vendor_limiting_window", side_effect=fake_window),
            patch("usage_limits._watch_state", return_value={}),
        ):
            strict = vendor_routing.select_vendor("t3", order=("gemini", "claude"), reserve=15, strict_reserve=True)
            fallback = vendor_routing.select_vendor("t3", order=("gemini", "claude"), reserve=15, strict_reserve=False)

        self.assertEqual(strict["status"], "below_reserve")
        self.assertIsNone(strict["vendor"])
        self.assertEqual(fallback["status"], "fallback")
        self.assertEqual(fallback["vendor"], "claude")  # highest remaining (11%)

    def test_select_cross_vendor_picks_distinct_healthy_or_skips_reserve(self) -> None:
        def fake_binary(vendor: str) -> str:
            return f"/usr/bin/{vendor}"

        def fake_window_ok(vendor: str, model: str, state: dict) -> tuple[dict | None, bool]:
            return {"name": "five_hour", "left": 55.0, "resets": None}, True

        def fake_window_low(vendor: str, model: str, state: dict) -> tuple[dict | None, bool]:
            return {"name": "five_hour", "left": 5.0, "resets": None}, True

        with (
            patch("agent_vendors.binary", side_effect=fake_binary),
            patch("usage_limits.vendor_limiting_window", side_effect=fake_window_ok),
            patch("usage_limits._watch_state", return_value={}),
        ):
            ok = vendor_routing.select_cross_vendor("gemini", "t3", reserve=15)
        self.assertEqual(ok["status"], "selected")
        self.assertEqual(ok["vendor"], "claude")
        self.assertEqual(ok["model"], "claude-opus-5-6")

        with (
            patch("agent_vendors.binary", side_effect=fake_binary),
            patch("usage_limits.vendor_limiting_window", side_effect=fake_window_low),
            patch("usage_limits._watch_state", return_value={}),
        ):
            skipped = vendor_routing.select_cross_vendor("gemini", "t3", reserve=15)
        self.assertEqual(skipped["status"], "skipped_reserve")
        self.assertIsNone(skipped["vendor"])

    def test_preferred_validation_home_strictness_and_env_order_precedence(self) -> None:
        with self.assertRaises(ValueError):
            vendor_routing.select_vendor("t3", preferred="claud")

        def fake_window(vendor: str, model: str, state: dict) -> tuple[dict | None, bool]:
            left = {"gemini": 5.0, "claude": 80.0}[vendor]
            return {"name": "five_hour", "left": left, "resets": None}, True

        # preferred="home" in Gemini session with strict_reserve stays on gemini (below_reserve), never drifts to claude.
        with (
            patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}, clear=True),
            patch("agent_vendors.binary", return_value="/usr/bin/fake"),
            patch("usage_limits.vendor_limiting_window", side_effect=fake_window),
            patch("usage_limits._watch_state", return_value={}),
        ):
            home_res = vendor_routing.select_vendor("t3", preferred="home", reserve=15, strict_reserve=True)
        self.assertEqual(home_res["status"], "below_reserve")
        self.assertIsNone(home_res["vendor"])

        # AGENT_RUNNER_VENDOR_ORDER wins over session_vendor in auto mode.
        with (
            patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1", "AGENT_RUNNER_VENDOR_ORDER": "claude,gemini"}, clear=True),
            patch("agent_vendors.binary", return_value="/usr/bin/fake"),
            patch("usage_limits.vendor_limiting_window", return_value=({"name": "five_hour", "left": 80.0, "resets": None}, True)),
            patch("usage_limits._watch_state", return_value={}),
        ):
            auto_res = vendor_routing.select_vendor("t3", preferred="auto", reserve=15)
            cross_res = vendor_routing.select_cross_vendor("gemini", "t3", reserve=15)
        self.assertEqual(auto_res["vendor"], "claude")
        self.assertEqual(cross_res["vendor"], "claude")

    def test_main_model_check_across_skills_vendors_and_guards(self) -> None:
        import io
        import json
        import tempfile
        from contextlib import redirect_stdout
        import yaml
        import agent_projects

        # develop-task: T2 ok, T1 too_weak, T3/T4 too_high, main_ceiling skipped
        self.assertEqual(
            vendor_routing.check_main_model_for_skill("develop-task", model="gemini-helium-medium")["fit"],
            "ok",
        )
        self.assertEqual(
            vendor_routing.check_main_model_for_skill("develop-task", model="gemini-4-hydrogen-medium")["fit"],
            "ok",
        )
        weak_dev = vendor_routing.check_main_model_for_skill("develop-task", model="gemini-helium-low")
        self.assertEqual(weak_dev["fit"], "too_weak")
        self.assertIn("gemini-helium-medium", weak_dev["message"])
        self.assertIn("/develop-task", weak_dev["message"])

        # Without a Scope this chat writes it first, so the tiers of brainstorm-task fit; the same while nobody knows yet.
        def dev(model: str, has_scope: bool | None) -> dict[str, object]:
            return vendor_routing.check_main_model_for_skill("develop-task", model=model, has_scope=has_scope)

        self.assertEqual(dev("claude-opus-5-6", False)["fit"], "ok")
        self.assertEqual(dev("claude-opus-5-6", True)["fit"], "too_high")
        self.assertNotIn("Scope", dev("claude-opus-5-6", True)["message"])
        self.assertIn("claude-sonnet-5-6", dev("claude-opus-5-6", True)["message"])
        self.assertEqual((dev("claude-opus-5-6", None)["fit"], dev("claude-opus-5-6", None)["message"]), ("ok", None))
        self.assertIn("Если у тикета ещё нет Scope", dev("claude-fable-5-2", None)["message"])
        self.assertIn("T2–T3 (claude-sonnet-5-6 / claude-opus-5-6)", dev("claude-fable-5-2", None)["message"])
        self.assertEqual(dev("claude-fable-5-2", False)["fit"], "too_high")
        self.assertIn("claude-opus-5-6", dev("claude-fable-5-2", False)["message"])
        self.assertEqual(dev("claude-haiku-5-5", False)["fit"], "too_weak")

        carbon = vendor_routing.check_main_model_for_skill("review-task", model="gemini-4-carbon-high")
        self.assertEqual(carbon["fit"], "too_high")
        self.assertEqual(carbon["current_tier"], "T4")
        self.assertIn("gemini-helium-low", carbon["message"])

        ceiling = vendor_routing.check_main_model_for_skill(
            "develop-task", model="claude-opus-5-6", policy_mode="main_ceiling"
        )
        self.assertEqual(ceiling["fit"], "ok")
        self.assertEqual(ceiling["skipped"], "main_ceiling")

        # review-task & project-master: T1/T2 ok, T3/T4 too_high
        self.assertEqual(vendor_routing.check_main_model_for_skill("review-task", model="claude-haiku-5-5")["fit"], "ok")
        self.assertEqual(vendor_routing.check_main_model_for_skill("project-master", model="gemini-helium-low")["fit"], "ok")
        self.assertEqual(vendor_routing.check_main_model_for_skill("project-master", model="gemini-4-neon-medium")["fit"], "too_high")

        # brainstorm-task: T1 too_weak, T2/T3 ok, T4 too_high unless architectural
        self.assertEqual(vendor_routing.check_main_model_for_skill("brainstorm-task", model="claude-haiku-5-5")["fit"], "too_weak")
        self.assertEqual(vendor_routing.check_main_model_for_skill("brainstorm-task", model="claude-opus-5-6")["fit"], "ok")
        self.assertEqual(vendor_routing.check_main_model_for_skill("brainstorm-task", model="gemini-4-neon-xhigh")["fit"], "ok")
        self.assertEqual(vendor_routing.check_main_model_for_skill("brainstorm-task", model="gemini-pro-orchestrator-neon")["fit"], "ok")
        self.assertEqual(vendor_routing.check_main_model_for_skill("brainstorm-task", model="gemini-4-carbon-high")["fit"], "too_high")
        orchestrator_carbon = vendor_routing.check_main_model_for_skill("brainstorm-task", model="gemini-pro-orchestrator")
        self.assertEqual((orchestrator_carbon["fit"], orchestrator_carbon["current_tier"]), ("too_high", "T4"))
        self.assertEqual(
            vendor_routing.check_main_model_for_skill("brainstorm-task", model="gemini-4-carbon-high", depth="architectural")["fit"],
            "ok",
        )

        # triage-review: T1 too_weak, T2/T3 ok, T4 too_high
        self.assertEqual(vendor_routing.check_main_model_for_skill("triage-review", model="claude-haiku-5-5")["fit"], "too_weak")
        self.assertEqual(vendor_routing.check_main_model_for_skill("triage-review", model="gemini-helium-medium")["fit"], "ok")
        self.assertEqual(vendor_routing.check_main_model_for_skill("triage-review", model="claude-opus-5-6")["fit"], "ok")
        self.assertEqual(vendor_routing.check_main_model_for_skill("triage-review", model="claude-fable-5-2")["fit"], "too_high")
        self.assertEqual(vendor_routing.check_main_model_for_skill("triage-review", model="gemini-4-carbon-high")["fit"], "too_high")

        # ui-mockup: T1 too_weak, T2/T3 ok, T4 too_high
        self.assertEqual(vendor_routing.check_main_model_for_skill("ui-mockup", model="claude-haiku-5-5")["fit"], "too_weak")
        self.assertEqual(vendor_routing.check_main_model_for_skill("ui-mockup", model="gemini-helium-medium")["fit"], "ok")
        self.assertEqual(vendor_routing.check_main_model_for_skill("ui-mockup", model="claude-opus-5-6")["fit"], "ok")
        self.assertEqual(vendor_routing.check_main_model_for_skill("ui-mockup", model="claude-fable-5-2")["fit"], "too_high")
        self.assertEqual(vendor_routing.check_main_model_for_skill("ui-mockup", model="gemini-4-carbon-high")["fit"], "too_high")

        # Headless / inner runs suppress interactive model recommendations
        suppressed = vendor_routing.check_main_model_for_skill("review-task", env={"AGENT_WORKFLOW_INNER": "1"})
        self.assertEqual(suppressed["fit"], "ok")
        self.assertEqual(suppressed["skipped"], "headless_or_inner")

        # Live Antigravity transcript detection preserves effort suffix + CLI `agent-projects model-check`
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = Path(tmp) / "agy"
            logs = app_dir / "brain" / "conv-42" / ".system_generated" / "logs"
            logs.mkdir(parents=True)
            (logs / "transcript.jsonl").write_text(
                json.dumps({"type": "PLANNER_RESPONSE", "model": "gemini-4-neon-xhigh"}) + "\n",
                encoding="utf-8",
            )
            env = {"ANTIGRAVITY_AGENT": "1", "ANTIGRAVITY_CONVERSATION_ID": "conv-42", "ANTIGRAVITY_APP_DATA_DIR": str(app_dir)}
            with patch.dict(os.environ, env, clear=True):
                info = main_chat.model_info()
                self.assertEqual(info, {
                    "vendor": "gemini",
                    "model": "gemini-4-neon",
                    "raw_model": "gemini-4-neon-xhigh",
                    "effort": "xhigh",
                })
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = agent_projects.main(["model-check", "review-task"])
                self.assertEqual(rc, 0)
                parsed = yaml.safe_load(buf.getvalue())
                self.assertEqual(parsed["fit"], "too_high")
                self.assertEqual(parsed["current_model"], "gemini-4-neon-xhigh")
                self.assertIn("gemini-helium-low", parsed["message"])

    def test_every_skill_recommends_a_model_for_each_vendor(self) -> None:
        for skill, policy in vendor_routing.SKILL_MAIN_MODEL_POLICIES.items():
            self.assertLessEqual({*agent_vendors.NAMES, "codex"}, set(policy["recommended"]), skill)
        tiers = [vendor_routing._classify_main_model(model, effort)["tier_label"] for model, effort in
                 (("gpt-6.1-terra", "low"), ("gpt-6.3-astra", "medium"), ("gpt-6.3-astra", "high"), ("gpt-6.3-astra", "xhigh"))]
        self.assertEqual(tiers, ["T1", "T2", "T3", "T4"])


class ReviewSeatsTest(unittest.TestCase):
    """The table of who reviews what, with the vendors the runner has today and with a third one."""

    THREE = ("claude", "gemini", "codex")

    def seats(self, own: str, count: int, *, names: tuple[str, ...] = THREE, low: tuple[str, ...] = (),
              missing: tuple[str, ...] = (), spare: bool = True, **more: object) -> list[vendor_routing.Seat]:
        asked: list[str] = []

        def limit(vendor: str) -> str | None:
            asked.append(vendor)
            return f"{vendor} is low" if vendor in low else None

        with patch.object(agent_vendors, "NAMES", names), \
                patch.object(agent_vendors, "label", side_effect=str.title), \
                patch.object(vendor_routing, "is_vendor_installed", side_effect=lambda vendor: vendor not in missing):
            seats = vendor_routing.review_seats(own, count, limit, lambda vendor: spare, **more)
        self.assertNotIn(own, asked)
        self.assertEqual(len(asked), len(set(asked)))
        return seats

    def vendors(self, *args: object, **more: object) -> list[tuple[str | None, bool]]:
        return [(seat.vendor, seat.lower) for seat in self.seats(*args, **more)]

    def test_the_table_with_three_vendors(self) -> None:
        for own, order in (("claude", ("gemini", "codex", "claude")), ("gemini", ("claude", "codex", "gemini")),
                           ("codex", ("claude", "gemini", "codex"))):
            seats = self.seats(own, 3)
            self.assertEqual([(seat.vendor, seat.lower, seat.moved) for seat in seats], [(name, False, "") for name in order])

    def test_with_two_vendors_the_second_review_stays_on_the_own_one(self) -> None:
        seats = self.seats("claude", 3, names=("claude", "gemini"))
        self.assertEqual([(seat.vendor, seat.lower) for seat in seats], [("gemini", False), ("claude", False), ("claude", True)])
        self.assertEqual(vendor_routing.seat_note(seats[1], "claude"),
                         "on Claude in a clean session: no other vendor is left for it.")

    def test_a_low_or_missing_vendor_gives_its_review_to_the_next_unused_one(self) -> None:
        self.assertEqual(self.vendors("claude", 2, low=("gemini",)), [("codex", False), ("claude", False)])
        self.assertEqual(self.vendors("claude", 2, missing=("gemini",)), [("codex", False), ("claude", False)])
        self.assertEqual(self.seats("claude", 1, low=("gemini",))[0].moved, "gemini is low")

    def test_the_own_vendor_is_used_once_per_model_and_then_a_review_drops(self) -> None:
        both = ("gemini", "codex")
        self.assertEqual(self.vendors("claude", 3, low=both), [("claude", False), ("claude", True), (None, False)])
        self.assertEqual(self.vendors("claude", 2, low=both, spare=False), [("claude", False), (None, False)])
        self.assertEqual(self.vendors("claude", 2, missing=self.THREE), [(None, False), (None, False)])

    def test_a_review_of_a_fix_starts_from_the_vendors_that_reviewed_the_change(self) -> None:
        self.assertEqual(self.vendors("claude", 2, lead=("codex", "claude")), [("codex", False), ("claude", False)])
        self.assertEqual(self.vendors("claude", 1, lead=("gemini",), used=("claude",), low=("gemini", "codex")),
                         [("claude", True)])


if __name__ == "__main__":
    unittest.main()
