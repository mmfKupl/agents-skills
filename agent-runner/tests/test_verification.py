from __future__ import annotations

import sys
import threading
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import findings
import scheme
import steps_common as common
import temp_folder
import vendor_routing
import verification


def claim(claim_id: str, where: str) -> dict[str, Any]:
    return {"id": claim_id, "kind": "defect", "title": f"claim {claim_id}", "severity": "P2", "where": where,
            "what_happens": f"{claim_id} happens", "why_it_matters": "edits are lost", "how_to_check": "run it", "fix_direction": "x"}


def verdict(evidence: str, name: str = "confirmed") -> dict[str, Any]:
    return {"verdict": name, "evidence": evidence, "on_base": False, "check": "run it"}


class GroupsTest(unittest.TestCase):
    def ids(self, claims: list[dict[str, Any]], **how: Any) -> list[list[str]]:
        return [[item["id"] for item in group] for group in findings.verifier_groups(claims, **how)]

    def test_the_claims_of_a_file_stay_together_in_a_few_groups(self) -> None:
        files = ["back/mail/Service.java:4", "front/login/form.ts:9", "back/mail/Service.java:80", "front/login/page.ts:2",
                 "docs/mail.md:1", "back/mail/Controller.java:7", "front/login/form.ts:40", "back/mail/Service.java:120"]
        claims = [claim(f"F{number}", where) for number, where in enumerate(files, 1)]
        groups = self.ids(claims)
        self.assertEqual(sorted(sum(groups, [])), sorted(item["id"] for item in claims))
        self.assertEqual(len(groups), 2)
        self.assertTrue(any({"F1", "F3", "F6", "F8"} <= set(group) for group in groups), groups)
        self.assertTrue(any({"F2", "F4", "F7"} <= set(group) for group in groups), groups)

    def test_many_claims_make_no_more_than_the_most_groups(self) -> None:
        for number in (1, 4, 5, 16, 30):
            groups = self.ids([claim(f"F{item}", f"a/b{item % 7}.py:{item}") for item in range(number)])
            self.assertLessEqual(len(groups), findings.MAX_GROUPS)
            self.assertEqual(len(sum(groups, [])), number)
        self.assertEqual(self.ids([]), [])


class AskTest(unittest.TestCase):
    def setUp(self) -> None:
        self.jobs_dir = temp_folder.make(self, "ask-test-")
        self.run_ = scheme.Run(self.jobs_dir, {"vendor": "claude", "options": {}}, None, None)
        self.calls: list[tuple[str, list[str]]] = []
        self.low: tuple[str, ...] = ()
        self.vendors: dict[str, str] = {}
        for patcher in (
            mock.patch.object(vendor_routing, "is_vendor_installed", return_value=True),
            mock.patch.object(common, "below_reserve", side_effect=lambda vendor, model: {
                "vendor": vendor, "left": 4.0, "reserve": 15} if vendor in self.low else None)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def ask(self, claims: list[dict[str, Any]], answer: Any, vendor: str = "claude") -> verification.Asked:
        def dispatch(jobs_dir: Path, job: Any, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            ids = kwargs["output_schema"]["required"]
            self.assertTrue(kwargs["ephemeral_copy"])
            self.calls.append((name, ids))
            self.vendors[name] = job.vendor
            given = answer(name, ids)
            return {"code": 0, "job": name, "role": "finding-verifier", "execution_status": "completed", "output": given} \
                if "execution_status" not in given else {"code": 3, "job": name, "role": "finding-verifier", "output": None, **given}

        job = common.Job("finding-verifier", vendor, common.model_for(vendor, "T3", "high", None)[0], "high", "standard", Path("x"))
        with mock.patch.object(common, "dispatch", side_effect=dispatch):
            return verification.ask(self.run_, job, self.jobs_dir, "verify", claims,
                                    lambda name, group: {"prompt": " ".join(item["id"] for item in group), "workspace": "."})

    def test_every_group_starts_at_once_and_every_claim_gets_its_own_verdict(self) -> None:
        claims = [claim(f"F{number}", f"{folder}/x.py:{number}") for number, folder in enumerate("aaaabbbb", 1)]
        together = threading.Barrier(2, timeout=10)

        def answer(name: str, ids: list[str]) -> dict[str, Any]:
            together.wait()
            return {claim_id: verdict(f"ran {claim_id}") for claim_id in ids}

        asked = self.ask(claims, answer)
        self.assertEqual(sorted(self.calls), [("verify-1", ["F1", "F2", "F3", "F4"]), ("verify-2", ["F5", "F6", "F7", "F8"])])
        self.assertEqual({key: value["evidence"] for key, value in asked.verdicts.items()},
                         {item["id"]: f"ran {item['id']}" for item in claims})

    LIMIT = {"execution_status": "failed", "error": {"type": "worker_turn", "message": "You've hit your usage limit."}}

    def test_groups_that_hit_the_usage_limit_go_to_another_vendor_and_the_report_says_so(self) -> None:
        self.run_.data["options"]["main_vendor"] = "claude"
        claims = [claim(f"F{number}", f"{folder}/x.py:{number}") for number, folder in enumerate("aaaabbbb", 1)]
        asked = self.ask(claims, lambda name, ids: self.LIMIT if self.vendors[name] == "codex" and "F5" in ids
                         else {claim_id: verdict(f"ran {claim_id}") for claim_id in ids}, vendor="codex")
        self.assertEqual({name: self.vendors[name] for name, _ids in self.calls},
                         {"verify-1": "codex", "verify-2": "codex", "verify-gemini-1": "gemini"})
        self.assertEqual(self.calls[-1], ("verify-gemini-1", ["F5", "F6", "F7", "F8"]))
        self.assertEqual((len(asked.verdicts), asked.stopped), (8, []))
        self.assertEqual(len(self.run_.data["marks"]), 1)
        self.assertIn("The check of the findings ran on Antigravity, because Codex did not finish it", self.run_.data["marks"][0])
        self.assertIn("usage limit", self.run_.data["marks"][0])

    def test_a_vendor_under_its_reserve_is_passed_over_and_the_authors_own_comes_last(self) -> None:
        self.low = ("gemini",)
        self.run_.data["options"]["main_vendor"] = "claude"
        asked = self.ask([claim("F1", "a.py:1")], lambda name, ids: {"F1": verdict("ran it")} if self.vendors[name] == "claude"
                         else self.LIMIT, vendor="codex")
        self.assertEqual(list(self.vendors.values()), ["codex", "claude"])
        self.assertEqual(asked.verdicts["F1"]["verdict"], "confirmed")

    def test_with_no_vendor_left_the_claims_have_no_verdict_and_the_reason_is_told(self) -> None:
        claims = [claim(f"F{number}", f"{folder}/x.py:{number}") for number, folder in enumerate("aaaabbbb", 1)]
        asked = self.ask(claims, lambda name, ids: self.LIMIT if "F5" in ids else {item: verdict(f"ran {item}") for item in ids})
        self.assertEqual(sorted(asked.verdicts), ["F1", "F2", "F3", "F4"])
        self.assertEqual(sorted(self.vendors.values()), ["claude", "claude", "codex", "gemini"])
        self.assertEqual(len(asked.stopped), 1)
        self.assertIn("no vendor is left to check F5, F6, F7, F8", asked.stopped[0])
        self.assertIn("usage limit", asked.stopped[0])

    def test_could_not_check_is_kept_when_the_verifier_says_it(self) -> None:
        asked = self.ask([claim("F1", "a.py:1")], lambda name, ids: {"F1": verdict("`docker ps`: permission denied", "could_not_check")})
        self.assertEqual((asked.verdicts["F1"]["verdict"], len(self.calls)), ("could_not_check", 1))

    def test_a_claim_with_no_evidence_of_its_own_is_asked_again_alone(self) -> None:
        claims = [claim("F1", "a.py:1"), claim("F2", "a.py:50"), claim("F3", "a.py:90")]

        def answer(name: str, ids: list[str]) -> dict[str, Any]:
            if name == "verify-1":
                return {"F1": verdict("ran F1"), "F2": verdict("same words"), "F3": verdict("same words")}
            return {ids[0]: verdict("ran it alone") if ids == ["F2"] else verdict(" ")}

        asked = self.ask(claims, answer)
        self.assertEqual(sorted(self.calls), [
            ("verify-1", ["F1", "F2", "F3"]), ("verify-codex-1", ["F3"]), ("verify-codex-again-1", ["F3"]), ("verify-gemini-1", ["F2"]),
            ("verify-gemini-2", ["F3"])])
        self.assertEqual({key: value["verdict"] for key, value in asked.verdicts.items()}, {"F1": "confirmed", "F2": "confirmed"})
        self.assertIn("no vendor is left to check F3", asked.stopped[0])
        self.assertEqual(len(asked.jobs), 5)

    def test_without_another_vendor_an_unusable_answer_is_asked_for_once_more(self) -> None:
        self.low = ("codex", "gemini")
        asked = self.ask([claim("F1", "a.py:1")], lambda name, ids: {"F1": verdict("ran it" if "again" in name else " ")})
        self.assertEqual([name for name, _ids in self.calls], ["verify-1", "verify-again-1"])
        self.assertEqual(asked.verdicts["F1"]["verdict"], "confirmed")

    def test_a_full_context_splits_the_group_and_a_job_that_needs_approval_leaves_its_claims_waiting(self) -> None:
        claims = [claim("F1", "a.py:1"), claim("F2", "a.py:50")]
        asked = self.ask(claims, lambda name, ids: {"execution_status": "context_exhausted"} if len(ids) > 1
                         else {ids[0]: verdict(f"ran {ids[0]}")})
        self.assertEqual(sorted(asked.verdicts), ["F1", "F2"])
        self.assertEqual(asked.stopped, [])
        self.calls.clear()
        asked = self.ask(claims, lambda name, ids: {"execution_status": "needs_approval"})
        self.assertEqual((asked.verdicts, len(asked.stopped), len(self.calls)), ({}, 1, 1))

    def test_an_id_with_a_folder_is_a_property_the_vendors_take(self) -> None:
        claims = [claim("review-2/F1", "a.py:1")]
        asked = self.ask(claims, lambda name, ids: {ids[0]: verdict("ran it")})
        self.assertEqual(self.calls, [("verify-1", ["review-2.F1"])])
        self.assertEqual(list(asked.verdicts), ["review-2/F1"])

    def test_failed_verifier_tries_other_non_raiser_before_falling_back_to_raiser(self) -> None:
        self.run_.data["options"]["main_vendor"] = "claude"
        tried: list[str] = []

        def dispatch(jobs_dir: Path, job: Any, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            tried.append(job.vendor)
            if job.vendor != "gemini":
                return {"code": 3, "job": name, "role": "finding-verifier", "output": None, **self.LIMIT}
            return {"code": 0, "job": name, "role": "finding-verifier", "execution_status": "completed",
                    "output": {"F1": verdict("ran it")}}

        job = common.Job("finding-verifier", "claude", common.model_for("claude", "T3", "high", None)[0], "high", "standard", Path("x"))
        with mock.patch.object(common, "dispatch", side_effect=dispatch):
            asked = verification.ask(self.run_, job, self.jobs_dir, "verify", [claim("F1", "a.py:1")],
                                     lambda name, group: {"prompt": "F1", "workspace": "."}, own="gemini")
        self.assertEqual(tried, ["claude", "codex", "gemini"])
        self.assertEqual(asked.verdicts["F1"]["verdict"], "confirmed")

    def test_stopped_at_limit_splits_multi_claim_group_and_marks_single_claim(self) -> None:
        claims = [claim("F1", "a.py:1"), claim("F2", "a.py:50")]
        calls: list[tuple[str, list[str]]] = []

        def dispatch(jobs_dir: Path, job: Any, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            ids = kwargs["output_schema"]["required"]
            calls.append((name, ids))
            if len(ids) > 1:
                return {"code": 0, "job": name, "role": "finding-verifier", "execution_status": "completed",
                        "stopped_at_limit": True, "output": {cid: verdict(f"rushed {cid}") for cid in ids}}
            return {"code": 0, "job": name, "role": "finding-verifier", "execution_status": "completed",
                    "stopped_at_limit": ids == ["F2"], "output": {ids[0]: verdict(f"checked {ids[0]}")}}

        job = common.Job("finding-verifier", "claude", common.model_for("claude", "T3", "high", None)[0], "high", "fast", Path("x"))
        with mock.patch.object(common, "dispatch", side_effect=dispatch):
            asked = verification.ask(self.run_, job, self.jobs_dir, "verify", claims,
                                     lambda name, group: {"prompt": " ".join(item["id"] for item in group), "workspace": "."})
        self.assertEqual(sorted(calls), [("verify-1", ["F1", "F2"]), ("verify-again-1", ["F1"]), ("verify-again-2", ["F2"])])
        self.assertEqual({cid: v["evidence"] for cid, v in asked.verdicts.items()},
                         {"F1": "checked F1", "F2": "checked F2"})
        marks = self.run_.data.get("marks") or []
        self.assertEqual(len(marks), 1)
        self.assertIn("Partial verification", marks[0])
        self.assertIn("F2", marks[0])

    def test_stopped_at_limit_does_not_split_when_job_has_its_own_problem(self) -> None:
        claims = [claim("F1", "a.py:1"), claim("F2", "a.py:50")]
        asked = self.ask(claims, lambda name, ids: {"execution_status": "blocked", "stopped_at_limit": True})
        self.assertEqual((len(self.calls), len(asked.stopped), asked.verdicts), (1, 1, {}))

        self.calls.clear()
        self.vendors.clear()
        asked = self.ask(
            claims,
            lambda name, ids: ({**self.LIMIT, "stopped_at_limit": True} if self.vendors[name] == "claude"
                               else {cid: verdict(f"checked {cid}") for cid in ids}),
            vendor="claude",
        )
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(sorted(asked.verdicts), ["F1", "F2"])
        self.assertEqual(asked.stopped, [])


class ProbesCopyTest(unittest.TestCase):
    def test_copy_probes_skips_symlinks_and_dependency_dirs_and_enforces_caps(self) -> None:
        root = temp_folder.make(self, "probes-test-")
        outside = root / "outside.txt"
        outside.write_text("secret\n", encoding="utf-8")
        outside_dir = root / "outside-dir"
        outside_dir.mkdir()
        (outside_dir / "leak.py").write_text("leak\n", encoding="utf-8")

        src = root / "src"
        (src / "sub").mkdir(parents=True)
        (src / "probe.spec.ts").write_text("console.log('first');\n", encoding="utf-8")
        (src / "sub" / "helper.py").write_text("x = 1\n", encoding="utf-8")
        (src / "huge.log").write_bytes(b"L" * 5000)
        (src / "link.txt").symlink_to(outside)
        (src / "dangling.txt").symlink_to(root / "missing")
        (src / "linked-dir").symlink_to(outside_dir)
        for skipped_dir in verification.PROBES_SKIP_DIRS:
            (src / skipped_dir).mkdir()
            (src / skipped_dir / "ignored.js").write_text("x\n", encoding="utf-8")

        dst = root / "dst"
        result = verification.copy_probes(src, dst, max_bytes=200, max_files=50)
        rel = sorted(str(path.relative_to(dst)) for path in result.copied)
        self.assertEqual(rel, ["probe.spec.ts", "sub/helper.py"])
        self.assertEqual(result.skipped, 1)
        self.assertEqual(result.skipped_dirs, tuple(sorted(verification.PROBES_SKIP_DIRS)))
        self.assertFalse((dst / "huge.log").exists())
        self.assertFalse((dst / "link.txt").exists())
        self.assertFalse((dst / "dangling.txt").exists())
        self.assertFalse((dst / "linked-dir").exists())
        for skipped_dir in verification.PROBES_SKIP_DIRS:
            self.assertFalse((dst / skipped_dir).exists())

        dst_capped = root / "dst-capped"
        capped = verification.copy_probes(src, dst_capped, max_bytes=10_000, max_files=1)
        self.assertEqual(len(capped.copied), 1)
        self.assertEqual(capped.skipped, 2)

    def test_copy_probes_catches_error_per_file_and_counts_failed_file_as_left_out(self) -> None:
        root = temp_folder.make(self, "probes-err-")
        src = root / "src"
        src.mkdir()
        (src / "a.py").write_text("a = 1\n", encoding="utf-8")
        (src / "b.py").write_text("b = 2\n", encoding="utf-8")
        (src / "c.py").write_text("c = 3\n", encoding="utf-8")
        dst = root / "dst"
        real_copy = verification.shutil.copyfile

        def fail_b(s: Any, d: Any, *args: Any, **kwargs: Any) -> Any:
            if Path(s).name == "b.py":
                raise OSError("disk error")
            return real_copy(s, d, *args, **kwargs)

        with mock.patch.object(verification.shutil, "copyfile", side_effect=fail_b):
            result = verification.copy_probes(src, dst)
        self.assertEqual([p.name for p in result.copied], ["a.py", "c.py"])
        self.assertFalse((dst / "b.py").exists())
        self.assertEqual(result.skipped, 1)
        self.assertTrue(any("disk error" in err for err in result.errors), result.errors)

    def test_stage_probes_splits_limits_evenly_across_contributing_attempts(self) -> None:
        root = temp_folder.make(self, "probes-split-")
        run_dir = root / "run"
        run_dir.mkdir()
        run = scheme.Run(run_dir, {"vendor": "claude", "options": {}}, None, None)
        src = root / "saved"
        for att in ("review", "review-gemini"):
            (src / att).mkdir(parents=True)
            for idx in range(8):
                (src / att / f"{att}-{idx:02d}.py").write_text(f"x = {idx}\n", encoding="utf-8")
        meta = {"attempt": "review-gemini", "attempts": ["review", "review-gemini"]}
        dst_files = root / "dst-files"
        res_files = verification.stage_probes(run, src, dst_files, probes_meta=meta, max_files=10, max_bytes=100_000)
        self.assertEqual(len(list((dst_files / "review").glob("*.py"))), 5)
        self.assertEqual(len(list((dst_files / "review-gemini").glob("*.py"))), 5)
        self.assertEqual(res_files.skipped, 6)

        src_bytes = root / "saved-bytes"
        for att in ("review", "review-gemini"):
            (src_bytes / att).mkdir(parents=True)
            (src_bytes / att / "one.bin").write_bytes(b"a" * 100)
            (src_bytes / att / "two.bin").write_bytes(b"b" * 100)
        dst_bytes = root / "dst-bytes"
        res_bytes = verification.stage_probes(run, src_bytes, dst_bytes, probes_meta=meta, max_files=50, max_bytes=200)
        self.assertEqual(len(list((dst_bytes / "review").glob("*.bin"))), 1)
        self.assertEqual(len(list((dst_bytes / "review-gemini").glob("*.bin"))), 1)
        self.assertEqual(res_bytes.skipped, 2)

        src_uneven = root / "saved-uneven"
        (src_uneven / "review").mkdir(parents=True)
        (src_uneven / "review" / "only.py").write_text("x = 1\n", encoding="utf-8")
        (src_uneven / "review-gemini").mkdir(parents=True)
        for idx in range(8):
            (src_uneven / "review-gemini" / f"g-{idx:02d}.py").write_text("y = 2\n", encoding="utf-8")
        dst_uneven = root / "dst-uneven"
        res_uneven = verification.stage_probes(run, src_uneven, dst_uneven, probes_meta=meta, max_files=10, max_bytes=100_000)
        self.assertEqual(len(list((dst_uneven / "review").glob("*.py"))), 1)
        self.assertEqual(len(list((dst_uneven / "review-gemini").glob("*.py"))), 8)
        self.assertEqual(res_uneven.skipped, 0)

    def test_save_attempt_probes_clears_stale_counts_on_restart(self) -> None:
        root = temp_folder.make(self, "probes-clear-")
        run_dir = root / "run"
        run_dir.mkdir()
        run = scheme.Run(run_dir, {"vendor": "claude", "options": {}}, None, None)
        first = root / "first"
        (first / "build").mkdir(parents=True)
        (first / "huge.bin").write_bytes(b"x" * (verification.PROBES_MAX_BYTES + 1))
        (first / "build" / "repro.py").write_text("assert False\n", encoding="utf-8")
        verification.save_attempt_probes(run, str(first), "review")
        self.assertEqual(run.data["probes"]["skipped"], {"review": 1})
        self.assertEqual(run.data["probes"]["skipped_dirs"], {"review": ["build"]})

        second = root / "second"
        second.mkdir()
        (second / "ok.py").write_text("ok = True\n", encoding="utf-8")
        verification.save_attempt_probes(run, str(second), "review")
        self.assertNotIn("skipped", run.data["probes"])
        self.assertNotIn("skipped_dirs", run.data["probes"])

    def test_probes_note_names_winning_attempt_and_left_out_count(self) -> None:
        root = temp_folder.make(self, "probes-note-")
        (root / "review").mkdir()
        (root / "review-gemini").mkdir()
        (root / "review" / "old.py").write_text("old\n", encoding="utf-8")
        (root / "review-gemini" / "new.py").write_text("new\n", encoding="utf-8")

        note = verification.probes_note(root, attempt="review-gemini", skipped=7)[0]
        self.assertIn("reviewer attempt `review-gemini`", note)
        self.assertIn(str(root / "review-gemini" / "new.py"), note)
        self.assertIn("7 files were left out", note)

        multi = verification.probes_note(
            root, attempts=["review", "review-gemini"], skipped=2, skipped_dirs=("build",)
        )[0]
        self.assertNotIn("The claims come from reviewer attempt", multi)
        self.assertIn("The claims may come from any of these reviewer attempts: `review`, `review-gemini`.", multi)
        self.assertIn("### `review`", multi)
        self.assertIn("### `review-gemini`", multi)
        self.assertIn(str(root / "review" / "old.py"), multi)
        self.assertIn(str(root / "review-gemini" / "new.py"), multi)
        self.assertIn("Folder skipped by name: `build`.", multi)

        empty_dir = root / "empty"
        empty_dir.mkdir()
        only_skipped = verification.probes_note(empty_dir, attempt="review", skipped=1)[0]
        self.assertIn("reviewer attempt `review`", only_skipped)
        self.assertIn("1 file was left out", only_skipped)


if __name__ == "__main__":
    unittest.main()
