from __future__ import annotations

import io
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from unittest import mock

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import review_access
import scheme
import stand_place
import steps_common as common
import steps_review
import test_steps_review as review_base

HEAD = "a" * 40
PREVIEW = {"status": "ready", "kind": "preview", "url": "https://pr-7.example.com/app", "head": HEAD}
LOCAL = {"status": "ready", "kind": "local", "url": "http://127.0.0.1:4200", "also": ["http://localhost:8080"], "head": HEAD}


class CheckTest(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = Path(tempfile.mkdtemp(prefix="place-test-"))
        self.file = self.folder / stand_place.STAND_FILE
        (self.folder / "checkout" / "back").mkdir(parents=True)
        silent = mock.patch.object(stand_place, "silent", return_value=None)
        self.silent = silent.start()
        self.addCleanup(silent.stop)

    def check(self, place: Any, pull_request: bool = False, **how: Any) -> None:
        self.file.write_text(place if isinstance(place, str) else yaml.safe_dump(place), encoding="utf-8")
        stand_place.check(self.file, HEAD, pull_request=pull_request, **how)

    def refused(self, words: str, place: Any, **how: Any) -> None:
        with self.subTest(words=words), self.assertRaisesRegex(ValueError, words):
            self.check(place, **how)

    def test_a_place_a_job_could_not_rely_on_is_refused(self) -> None:
        review = {"checkout": self.folder / "checkout"}
        self.check(PREVIEW, **review)
        self.refused("not valid YAML", "status: none\nreason: a: b: c\n", **review)
        self.refused("status must be", {"status": "maybe"}, **review)
        self.refused("none needs its reason", {"status": "none"}, **review)
        self.refused("not_needed needs its reason", {"status": "not_needed", "reason": " "}, **review)
        self.refused("kind must be", {**PREVIEW, "kind": "cloud"}, **review)
        self.refused("is not an http or https address", {**PREVIEW, "url": "pr-7.example.com"}, **review)
        self.refused("is not an http or https address", {**PREVIEW, "also": ["ftp://x.example.com"]}, **review)
        self.refused("the change under review is a+", {**PREVIEW, "head": "b" * 40}, **review)
        self.silent.return_value = "https://pr-7.example.com/app does not answer: refused"
        self.refused("does not answer", PREVIEW, **review)
        self.check({"status": "none", "reason": "no memory for a stand"}, **review)

    def test_a_local_stand_beside_a_pull_request_says_what_the_preview_cannot_do(self) -> None:
        review = {"checkout": self.folder / "checkout"}
        self.refused("whose preview is the default place", LOCAL, pull_request=True, **review)
        self.check({**LOCAL, "why": "the mail server has to refuse, which the preview cannot do"}, pull_request=True, **review)
        self.check(LOCAL, **review)

    def test_the_tests_it_names_are_commands_in_the_checkout(self) -> None:
        review = {"checkout": self.folder / "checkout"}
        for status in (PREVIEW, {"status": "none", "reason": "no memory"}, {"status": "not_needed", "reason": "no screen"}):
            self.check({**status, "tests": [{"name": "mail", "cwd": "back", "argv": ["mvn", "test"]}]}, **review)
            self.refused("needs a name and argv", {**status, "tests": [{"name": "mail", "argv": "mvn test"}]}, **review)
            self.refused("cwd is a folder of the checkout", {**status, "tests": [{"name": "x", "cwd": "..", "argv": ["ls"]}]}, **review)

    def test_a_sandbox_opens_the_address_with_its_port_and_what_the_page_calls(self) -> None:
        self.assertEqual(stand_place.hosts(LOCAL), ["127.0.0.1:4200", "localhost:8080"])
        self.assertEqual(stand_place.hosts(PREVIEW), ["pr-7.example.com"])
        self.assertEqual(stand_place.hosts(None), [])
        self.assertIsNone(review_access.address_host("file:///etc/passwd"))


class MissedTest(unittest.TestCase):
    """The first case is `stand.yaml` and the warnings of the live run of 2026-12-23 (review of UIB-7044)."""
    main = "ip-138-199-148-227.pr.uibakery.dev"
    place = {"status": "ready", "kind": "preview", "url": f"https://{main}", "also": [f"https://storybook-{main}"], "head": HEAD}

    def missed(self, line: str, place: dict[str, Any] | None = None) -> list[str]:
        return stand_place.missed(place or self.place, [line])

    def test_a_refused_host_of_the_same_place_is_found(self) -> None:
        self.assertEqual(self.missed(
            f"reviewer: The sandbox refused the public app host share-{self.main}, so the badge on that address was not seen by "
            "this review. The PR's e2e test opens the generated share link, and a PR comment reports it passed 2 of 2."),
            [f"share-{self.main}"])
        self.assertEqual(self.missed(f"reviewer: https://api.{self.main}/v1 could not be reached."), [f"api.{self.main}"])
        self.assertEqual(self.missed("verifier: the page calls http://localhost:9090/api, which is blocked", LOCAL), ["localhost:9090"])

    def test_an_open_host_another_place_and_a_host_nobody_refused_are_not(self) -> None:
        for line in (f"reviewer: The sandbox refused a POST to {self.main}.", f"reviewer: storybook-{self.main}:443 refused one request",
                     "reader: gh pr view 7861 failed: the sandbox denied api.github.com",
                     "reader: The live Cloud value was not read (network to cloud.uibakery.io denied).",
                     "reviewer: the sandbox refused ip-138-199-148-22.pr.uibakery.dev",
                     f"reviewer: The links lead to share-{self.main}.",
                     "reviewer: my own server on localhost:3000 was refused"):
            with self.subTest(line=line):
                self.assertEqual(self.missed(line), [])
        self.assertEqual(stand_place.missed(None, ["the sandbox refused x.example.com"]), [])


class SilentTest(unittest.TestCase):
    def test_an_answer_below_500_is_an_answer(self) -> None:
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                self.send_response(int(self.path.strip("/")))
                self.end_headers()

            def log_message(self, *_args: Any) -> None:
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        address = f"http://127.0.0.1:{server.server_port}"
        try:
            self.assertIsNone(stand_place.silent(f"{address}/200"))
            self.assertIsNone(stand_place.silent(f"{address}/401"))
            self.assertIn("answers 502", stand_place.silent(f"{address}/502") or "")
            # A proxy says nothing about an address of this machine.
            with mock.patch.dict(os.environ, {"http_proxy": f"{address}/403", "no_proxy": ""}):
                self.assertIn("does not answer", stand_place.silent("http://127.0.0.1:9/200") or "")
        finally:
            server.shutdown()
            server.server_close()
        self.assertIn("does not answer", stand_place.silent(address) or "")


class ReviewStandTest(review_base.ReviewRunCase):
    """The step in a review: its text goes to the chat before any job, and every job after it gets the place."""

    def start(self, **options: Any) -> tuple[Path, str]:
        folder = self.create(**options)
        with mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            scheme.drive(scheme.open_run(folder))
        return folder, out.getvalue()

    def place(self, folder: Path, **changes: Any) -> None:
        head = scheme.open_run(folder).data["review"]["head"]
        value = {**LOCAL, "head": head, "sign_in": "register at /register", **changes}
        (folder / stand_place.STAND_FILE).write_text(yaml.safe_dump(value), encoding="utf-8")

    def test_the_step_comes_before_the_review_and_never_asks(self) -> None:
        folder, printed = self.start()
        self.assertIn("## Step stand", printed)
        self.assertEqual(self.prompts, {})
        self.assertNotIn("write the question to", printed)
        self.place(folder, head="b" * 40)
        _, printed = self.drive(folder)
        self.assertIn("The last attempt was refused", printed)
        self.assertEqual(self.prompts, {})

    def test_every_job_after_it_gets_the_address_and_the_run_gives_the_stand_back(self) -> None:
        folder, _ = self.start()
        self.place(folder)
        self.answers["verify-F2"] = self.answers["verify-F1"]
        self.drive(folder)
        for name in ("review", "verify-F1", "verify-F2"):
            self.assertIn("http://127.0.0.1:4200 serves this change", self.prompts[name])
            self.assertIn("register at /register", self.prompts[name])
            self.assertEqual(self.sent[name]["read_hosts"], ["127.0.0.1:4200", "localhost:8080"])
        # The solution made without the change must not see it run.
        self.assertNotIn("4200", self.prompts["approach"])
        common.release_stands.assert_not_called()
        blocks = (folder / steps_review.BLOCKS_FILE).read_text(encoding="utf-8")
        (folder / scheme.REPORT_FILE).write_text(review_base.placed(blocks), encoding="utf-8")
        self.drive(folder)
        common.release_stands.assert_any_call([str(folder / steps_review.CHECKOUT_DIR)])

    def test_a_refused_address_of_the_place_becomes_a_warning_of_the_run(self) -> None:
        folder, _ = self.start()
        self.place(folder, **{**MissedTest.place, "head": scheme.open_run(folder).data["review"]["head"], "why": ""})
        host = f"share-{MissedTest.main}"
        self.answers["review"]["warnings"] = [f"The sandbox refused the public app host {host}, so it was not seen."]
        self.drive(folder)
        found = [line for line in scheme.open_run(folder).data["warnings"] if "stand.yaml does not name" in line]
        self.assertEqual(len(found), 1)
        self.assertIn(host, found[0])

    def test_the_texts_ask_for_every_address_of_the_place(self) -> None:
        skills = Path(__file__).resolve().parents[2] / "skills"
        for skill in ("review-task", "develop-task"):
            text = " ".join((skills / skill / "steps" / "stand.md").read_text(encoding="utf-8").split())
            self.assertIn("every other address of the place", text)
            reference = (skills / skill / "references" / "ui-bakery.md").read_text(encoding="utf-8")
            for host in ("share-ip-", "storybook-ip-"):
                self.assertIn(host, reference)
        for module in ("stand_place", "scheme", "scheme_chat", "steps_review"):
            source = (Path(stand_place.__file__).parent / f"{module}.py").read_text(encoding="utf-8")
            self.assertNotIn("uibakery.dev", source)

    def test_without_a_place_the_review_goes_on_and_says_why(self) -> None:
        folder, _ = self.start()
        (folder / stand_place.STAND_FILE).write_text("status: none\nreason: the image would not start\n", encoding="utf-8")
        self.drive(folder)
        self.assertIn("review", self.prompts)
        self.assertNotIn("## Where the change runs", self.prompts["review"])
        self.assertTrue(any("the image would not start" in line for line in scheme.open_run(folder).data["warnings"]))

    def test_the_tests_it_names_run_here_and_the_reviewer_reads_their_output(self) -> None:
        folder, _ = self.start()
        test = {"name": "EmailTest", "argv": [sys.executable, "-c", "print('needs a database: 3 passed')"]}
        (folder / stand_place.STAND_FILE).write_text(yaml.safe_dump(
            {"status": "not_needed", "reason": "no screen", "tests": [test]}), encoding="utf-8")
        self.drive(folder)
        text = (folder / "tests.md").read_text(encoding="utf-8")
        self.assertIn("EmailTest", text)
        self.assertIn("tests.md", self.prompts["review"])
        logs = folder / steps_review.TESTS_OUTPUT_DIR
        self.assertTrue(any("3 passed" in path.read_text() for path in logs.iterdir()))

    def test_a_stop_before_the_verifiers_makes_the_place_again(self) -> None:
        folder, _ = self.start()
        self.place(folder)
        self.answers["review"] = review_base.done("review", None, "usage_limited")
        with mock.patch.object(common, "stops_run", return_value=True):
            code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_STOP)
        common.release_stands.assert_any_call([str(folder / steps_review.CHECKOUT_DIR)])
        run = scheme.open_run(folder)
        index = [step.name for step in run.scheme.steps].index("stand")
        self.assertEqual(scheme.record_of(run, index, run.scheme.steps[index]), {})

    def test_a_continued_run_asks_for_a_place_again_unless_the_old_one_still_stands(self) -> None:
        for number, (changes, asked) in enumerate((
                (LOCAL, True), ({"status": "none", "reason": "no memory"}, True), (PREVIEW, False),
                ({"status": "none", "kind": "preview", "url": "", "reason": "it never came up"}, True),
                ({"status": "not_needed", "reason": "no screen"}, False))):
            with self.subTest(changes=changes):
                folder = self.create(f"stopped-{number}")
                with mock.patch("sys.stdout", new_callable=io.StringIO):
                    scheme.drive(scheme.open_run(folder))
                head = scheme.open_run(folder).data["review"]["head"]
                (folder / stand_place.STAND_FILE).write_text(yaml.safe_dump(
                    {**changes, **({"head": head} if "head" in changes else {})}), encoding="utf-8")
                self.answers["review"] = review_base.done("review", None, "usage_limited")
                with mock.patch.object(common, "stops_run", return_value=True):
                    self.assertEqual(self.drive(folder)[0], scheme.EXIT_STOP)
                self.answers["review"] = review_base.done("review", {"claims": [], "visible_change": False})
                # Somebody else's stand may answer at the address by now.
                with mock.patch("sys.stdout", new_callable=io.StringIO) as out:
                    scheme.drive(scheme.open_run(folder))
                self.assertEqual("## Step stand" in out.getvalue(), asked)

    def test_a_step_that_gave_up_leaves_no_stand_behind(self) -> None:
        folder, _ = self.start()
        run = scheme.open_run(folder)
        stand_place.without(run, "out of time")
        common.release_stands.assert_called_once_with([str(folder / steps_review.CHECKOUT_DIR)])

    def test_a_review_inside_a_develop_run_has_no_such_step(self) -> None:
        folder, printed = self.start(for_develop=True)
        self.assertNotIn("## Step stand", printed)
        self.assertIn("review", self.prompts)
        self.assertFalse(any("no place" in line for line in scheme.open_run(folder).data["warnings"]))


if __name__ == "__main__":
    unittest.main()
