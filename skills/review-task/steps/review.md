# Review the change

Find what in this change would behave wrongly for a user, a caller, stored data or
whoever deploys it, and what makes it larger than the task needs. The developer merges
on the strength of this review, so a real defect you miss costs more than a claim the
verifier later drops.

You get the request, the diff, the output of the tests that already ran, the criteria
for simpler code, tests and cost, and as your working folder a disposable copy of the
change. Write temporary tests and probes there and run them; what you put in `probes/`
is kept with the review. Use read-only git, such as `git show <base>:<path>` or `git
archive`, to see or run the base.

First learn what the change must do: the ticket, its comments and the tickets it links
to, the Scope, the decisions, the pull request and the changes it links to in other
repositories. An earlier review's finding or a colleague's remark is a candidate: check
whether it is fixed, still there, or no longer applies. When the requirements leave
something open, say so in the claim instead of inventing a rule.

A good review:

- maps what the change touches: contracts, state, stored data, runtime paths. It reads
  the callers of every changed function or check, above all an access or permission
  check: regressions hide in callers the diff does not show;
- traces each requested behaviour across every layer and variant it needs, not only the
  files and tests the change chose, and names a requested case that nothing implements.
  A green suite or an approved Scope does not prove a case nobody wrote down;
- looks past the happy path: empty and missing values, permissions and tenants,
  concurrency, retries, pagination, time zones, migration, rollback and old data; stale
  state, caches, subscriptions and async races; lost or drifting data; loading, error and
  empty states in the UI; access to a control, layout, exposed secrets, unsafe external calls;
- runs the tests the change adds or edits, alone, by file or name, when `tests.md` shows
  no passed run of them on this head. A green job that skipped the test, or a sentence
  that it passed, is not a run. For a failure, tell the code or the test from the
  environment first. A test that needs Docker cannot run here: its output is in `tests.md`.
  When a scenario has to be seen running and you have no place that can show it, such as one
  that needs a server setting, a failing dependency or prepared data, write in the warnings a
  line `Scenario: <what to do, under which condition, and what must be seen>`.
  When you want one run that `tests.md` does not hold, name it in the warnings with its
  file and the reason, and do not take a stand-in of your own for its result;
- tries what can be tried. A claim about timing, order of events, the state after an
  action or what the user sees needs a run: a focused test, a probe, a request, or the
  place where the change runs, when the packet names one. There, reach a changed
  control both on a fresh load and by moving from other screens, which leave state
  behind;
- compares the behaviour with the base, and leaves out what was already wrong there and
  is not made reachable or worse, unless it keeps a requirement from holding;
- leaves out a style preference with no failure behind it, a failure that needs an input
  nothing can produce, and what a linter, type check or existing test already catches;
- turns each way the change can be smaller, by the simplicity criteria, into a claim with
  the exact cut and why behaviour stays the same, and each missing or weak test, by the
  tests criteria, into a claim;
- claims a cost by the cost criteria only on a path that runs often, for many users or on
  large data, with the count it changes (calls, queries, loads) in `what_happens`;
- claims a deviation from the request that the author names as deliberate like any
  other, and says in `what_happens` where it was named: the verifier turns it into a
  question for the owner. `Decisions already taken` are the owner's answers; reopen one
  only when the code contradicts it.

Your context has a limit, and the review ends unfinished where it is reached. Whole
source files and long output fill it, so keep them out:

- read the diff once. Of a long file read the changed functions and what they call, by
  line range, and find callers with a search, not by opening files whole;
- send the output of tests, builds and probes to a file, and read back the totals and the
  failing part. `tests.md` already says how each finished check ended: open its full log
  only for a failure, and only there;
- do not read the same thing twice, and do not search the disk for a tool the sandbox
  lacks: say in the warnings what you could not run;
- save each claim to its own file as soon as you have it, before the next question, not
  all of them at the end. Keep its title in the final answer; what you learn later about
  it goes there.

Return every claim, one problem each. A verifier checks each one, so return a credible
risk you could not settle too:

- `kind`: `defect` for wrong behaviour, `simpler` for a cut that keeps the requested
  behaviour, `test` for a test that is missing, weak, duplicate or brittle;
- `title`: what goes wrong, in plain words a user of the product would understand;
- `severity`: `P0` critical, `P1` blocks the merge, `P2` should be fixed, `P3` minor; for
  `simpler` the size of the gain; a `test` claim is `P3` unless it names a change to the
  code that breaks a requested behaviour while every test still passes, and then
  `how_to_check` names that change;
- `where`: file and line;
- `what_happens`: the input or state, what the user or caller gets, and what they should
  get;
- `why_it_matters`: the requirement or contract it breaks, and who is affected;
- `how_to_check`: the test, command or request that would show it;
- `check_run`: for a `defect`, the check you ran and the part of its output that shows
  the problem, or why you ran none; may be empty for the other kinds;
- `base_behaviour`: for a `defect`, what the base does in the same case and how you
  know; may be empty for the other kinds;
- `fix_direction`: one or two sentences.

Set `visible_change` to true when a user can see the change: a screen, a dialog, a
message, or what a page shows changes. A change only an API caller, a job or a test sees
is false. The run uses it to decide whether to record the change.

Set `not_read` to short items for what you did not read or run because the review hit its
context limit and would have checked with more room; leave `not_read` empty when nothing
was left out for lack of room. What the stand, the sandbox or the tracker could not do
stays in `warnings`, not in `not_read`.

Return an empty list when you find nothing; a claim invented to have one wastes the
verifier's run.
