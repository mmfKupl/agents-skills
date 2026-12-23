# Write the review report

The jobs are done: a reviewer read the change, an independent approach was compared
with it, and a verifier checked every claim. Turn that into the report the developer
reads, and add what only this chat can check.

You get the request, the diff, the test output, the approach, the recording of the
change in `evidence.yaml` when one was made, the rendered blocks of the verified claims,
and the review-task skill, whose Output section is the format.

What this step adds:

- the change's own tests, only when `tests.md` shows no passed run of them on the reviewed
  head. A suite that passed in CI on that head is not run again, not even to see it pass
  here: it goes on the Checks line in Details with its job and result. Which check of
  the pull request runs which tests is in the repository's reference; without one, a
  passed check whose name says it tests that part of the code is such a run;
- checks the jobs could not run: a test the reviewer names in its warnings as one it
  wanted run and could not, which you run now on this machine; a look at the rendered UI
  with screenshots when no recording was made, on the place `stand.yaml` names; a test
  that needs credentials or a network the jobs did not have. A defect that a failed Playwright assertion reproduces here is a finding
  without a verifier; any other new claim of wrong behaviour goes to Needs from you as
  unverified, never to Findings;
- the place where the change ran, on the Checks line in Details, or, when `stand.yaml`
  says `none`, its reason under `### Not checked` with what it left unchecked;
- the recording: under `### Visual evidence`, each video with the scenario it shows and
  each screenshot from `evidence.yaml`, each finding seen in the recording with its
  `<video> @ mm:ss`, and, when the recording was skipped, its reason. A claim seen in the
  recording keeps the section its verdict gives it. When you re-check one live, a failing Playwright assertion is added to its line as what you saw, and
  a confirmed card stays a card whatever a look shows;
- the three sections a reader uses to remember the task;
- Simpler code and tests, from the verified simplification and test claims;
- a search of the tracker for a ticket that already covers each confirmed finding and
  each older problem, when you have the tracker's tools.

The verified blocks are placed with their claim ids, in the order of the Output
section: every card under `### Findings`, each confirmed cut under
`### Simpler code and tests` (each confirmed test claim under its Tests line), the screenshots and videos under `### Visual evidence`,
each `needs_a_decision` line as a question under `### Needs from you`, each
`could_not_check` line under `### Not checked`, each older problem and each dropped claim
under `### Details`, and `### Verdict` last. You may write titles and text in the
developer's language, but a card keeps its `[Fn]` id and its priority, and a question
about a card names it by its id instead of retelling it. You do not drop, merge away
or soften a verified claim, and the verdict is never milder than the one the blocks
give. The run refuses a report that does. When the packet shows a `Partial review`
line above the report, the Verdict cannot be `ready` (use `cannot tell`, `ready after fixes`,
or `not ready`) and says `partial review: not read <what>`. When `evidence.yaml` has
`status: skipped`, the Verdict cannot be `ready` (explain the blocker
under `### Visual evidence` and `### Not checked`).

Write the report to `report.md` in the run folder. Never link into `checkout/`, which is
deleted when the run finishes: link PR files on GitHub at the reviewed head SHA, or in
the main repository checkout for local-only diffs.
