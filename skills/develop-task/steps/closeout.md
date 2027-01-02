# Write the report

The final check of the pushed head found nothing open, or only cuts at a limit, which
`not-fixed.yaml` lists. Re-read the repository's closeout/tracker reference (if any) and run
every required closeout check before writing `report.md` and finishing tracker updates
(moving the ticket, posting the closeout comment, attaching evidence).

You get the request, the Scope, the contract, the output of every check, the findings of
every review, `not-fixed.yaml`, the evidence and the run's status. The develop-task skill's
Report Format section is the format: every section in its order, `none` where a section
has nothing.

A good report:

- says what changed as the user sees it, with one real example;
- puts every confirmed finding that is still open, every unverified claim and every
  decision the run or chat took without asking under `Needs from you` (each chat decision
  starting with `Decided without you:`) or `Accepted risks`, never drops one;
- lists every row of `not-fixed.yaml` (`id`, `kind`, `severity`, `title`, `where`, `why`)
  under `Not fixed` in `Final review`, one entry each with its full id, such as
  `review-2/F3`, its severity, its title as the review wrote it (in English; the reason may
  be in the developer's language) and place, and why it stayed: these are the confirmed
  findings the run does not fix by itself, and the developer names the ones to fix by their
  ids. The run refuses a report that leaves one out;
- gives as the whole `Verdict` of `Final review` the line of `final-review.md`, which the
  run counted from the findings still open, and begins the verdict of the short chat report
  with the same line; explanations stand in the entries below it. The run refuses another
  one;
- puts the checks that ran on one `Checks` line in `Details` (report each contract check
  once per verified commit with its result and note when sibling reviews or `settle`
  reused it, rather than listing duplicate runs), and under `Not checked`
  only what may be broken and was not checked, with the reason and what would confirm it;
- says under `How to see it` which scenario ran where, from the `evidence.yaml` and
  `stand.yaml` you are given, and for one on a local stand why the preview was not enough.
  Attach the media of the folder whose `evidence.yaml` you are given with `status: done`,
  never those of another `final-*/` folder, whose recording was incomplete or shows an
  earlier head. One that says `skipped` or `not_needed` tells why there is no newer walk:
  name that reason. With no `done` one the pushed head has no recording: attach none;
- says `partial review: not read <what>` in `Details` when a review was marked partial
  after stopping at its context limit with items left unread;
- gives the pull request, the branch and the ticket under `State`, and for a run with a
  ticket a line `- **Tracker:** <what the ticket shows after the closeout>`. The run refuses
  the report of a ticket without that line.

Write `report.md` in the run folder; the run copies it to the repository's report
folder. Never link into `worktree/` or the `checkout/` of a review (`review/`, `review-2/`,
`review-3/` and the `*-round-*-review-*/` and `final-*-recording/` folders of the later reviews), which are
deleted when the run finishes: link PR files on GitHub at the pushed commit SHA, or in the main repository
checkout for local-only diffs. Then give the short chat report from the skill.
