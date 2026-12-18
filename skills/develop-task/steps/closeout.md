# Write the report

The run is done. Before updating the tracker or writing `report.md`, re-read the
repository's closeout/tracker reference (if any) and execute every required closeout
check for this outcome. Write the report the developer reads, and finish whatever the
repository's rules require after a pull request is ready, such as moving the ticket,
posting the closeout comment, or attaching the evidence.

You get the request, the contract, the plan, the output of every check, the review
reports and their findings, the evidence and the run's status. The develop-task skill's
Report Format section is the format: every section in its order, `none` where a section
has nothing.

A good report:

- says what changed as the user sees it, with one real example;
- puts every confirmed finding that is still open, every unverified claim and every
  decision the run took for the developer under `Needs from you` or `Accepted risks`,
  never drops one;
- puts the checks that ran on one `Checks` line in `Details`, and under `Not checked`
  only what may be broken and was not checked, with the reason and what would confirm it;
- says `partial review: not read <what>` in `Details` when a review stopped at its
  context limit;
- gives the pull request, the branch and the ticket under `State`.

Write `report.md` in the run folder; the run copies it to the repository's report
folder. Never link into `worktree/` or `review/checkout/`, which are deleted when the
run finishes: link PR files on GitHub at the pushed commit SHA, or in the main repository
checkout for local-only diffs. Then give the short chat report from the skill.
