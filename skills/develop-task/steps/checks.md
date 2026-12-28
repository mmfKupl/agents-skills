# Decide on the pull request's checks

The scenarios are walked and the fix is checked; what is left is the wait.

The wait for the pull request's checks has ended: the repository's own command for it, or
the run's poll, which found red checks after the developer answered about them. The output
is in the file below. Decide what the run does next, from what the output
says and from the repository's rules for this wait.

- `wait`: the checks are still going, or the command ended before they finished; the
  run waits again.
- `fix`: a check failed because of this change. It goes to the worker in one round with what
  the other checks of the pushed head found, and after the push the run waits again. Wait
  until the other checks have ended too, so that one round holds all that is red. Say in the
  reason each failed check and what it reports.
- `done`: every check the repository requires is green, or the rest is not this
  change's to fix (say which and why).
- `sync`: GitHub reports a merge conflict (or branch protection blocks on behind-base);
  the run merges the base, runs checks, pushes, and waits again. Do not sync merely
  because the base moved without conflicts; a conflict after sync is another `sync`.
- `stop`: the developer has to decide or act; the reason is the question to them.

A failure that the change did not cause, such as a flaky test or a broken base branch,
is `done` with the evidence in the reason when the repository's rules allow that or the
developer's answer accepts it, else `stop`.

While you decide, you may reply to and resolve the pull request's review threads, the way
the repository's own rules say. The ticket shows what the run does now, the way those rules
say, when they have a state for it.

Write the decision as YAML, the reason in quotes:
`{decision: wait | fix | sync | done | stop, reason: "<one line>"}`.
