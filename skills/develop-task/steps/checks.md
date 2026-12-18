# Decide on the pull request's checks

The repository's own command for waiting on the pull request's checks has ended. Its
raw output is in the file below. Decide what the run does next, from what the output
says and from the repository's rules for this wait.

- `wait`: the checks are still going, or the command ended before they finished; the
  run starts the command again.
- `fix`: a check failed because of this change; the run gives the worker one round to
  fix it, then waits again. Say in the reason which check and what it reports.
- `done`: every check the repository requires is green, or the rest is not this
  change's to fix (say which and why).
- `sync`: GitHub reports a merge conflict (or branch protection blocks merge because
  the branch is behind its base); the run merges the base into the branch, runs the
  contract's checks, pushes and waits again. Do not sync merely because the base moved
  without conflicts while CI is running, and never run `git merge` by hand in the chat
  — a conflict after sync is another `sync`.
- `stop`: the developer has to decide or act; the reason is the question to them.

A failure that the change did not cause, such as a flaky test or a broken base branch,
is `done` with the evidence in the reason when the repository's rules allow that, else
`stop`.

While you decide, you may reply to and resolve the pull request's review threads and
update the tracker, the way the repository's own rules say.

Write the decision as YAML, the reason in quotes:
`{decision: wait | fix | sync | done | stop, reason: "<one line>"}`.
