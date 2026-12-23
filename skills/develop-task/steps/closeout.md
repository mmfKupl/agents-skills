# Write the report

The run is done. Re-read the repository's closeout/tracker reference (if any) and run
every required closeout check before writing `report.md` and finishing tracker updates
(moving the ticket, posting the closeout comment, attaching evidence).

You get the request, the Scope, the contract, the output of every check, the findings of
every review, `not-fixed.yaml`, the evidence and the run's status. The develop-task skill's
Report Format section is the format: every section in its order, `none` where a section
has nothing.

A good report:

- says what changed as the user sees it, with one real example;
- puts every confirmed finding that is still open, every unverified claim and every
  decision the run took for the developer under `Needs from you` or `Accepted risks`,
  never drops one;
- lists every row of `not-fixed.yaml` (`id`, `kind`, `severity`, `title`, `where`, `why`)
  under `Not fixed` in `Final review`, each with its full id, such as `review-2/F3`, its
  severity, title and place, and why it stayed: these are the confirmed findings the run
  does not fix by itself, and the developer names the ones to fix by their ids. The run
  refuses a report that leaves one out;
- puts the checks that ran on one `Checks` line in `Details`, and under `Not checked`
  only what may be broken and was not checked, with the reason and what would confirm it;
- says `partial review: not read <what>` in `Details` when a review stopped at its
  context limit;
- gives the pull request, the branch and the ticket under `State`.

Write `report.md` in the run folder; the run copies it to the repository's report
folder. Never link into `worktree/` or the `checkout/` of a review (`review/`, `review-2/`,
`review-3/` and the `*-round-*-review-*/` folders of the reviews of a fix), which are
deleted when the run finishes: link PR files on GitHub at the pushed commit SHA, or in the main repository
checkout for local-only diffs. Then give the short chat report from the skill.
