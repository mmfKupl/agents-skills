# Review the change

Find what in this change would behave wrongly for a user or a caller, and what makes the
change larger than the request needs. The developer merges on the strength of this
review, so a real defect you miss costs more than a claim the verifier later drops.

You get the request, the diff, the change checked out as your working folder, the
output of the tests that already ran, and the criteria for simpler code and for tests.

A good review:

- reads the callers of every changed function or check, above all an access or
  permission check: regressions hide in callers the diff does not show;
- traces the requested behaviour across every layer it touches, not only the files the
  change chose, and names a requested case that nothing implements;
- runs a read-only check, such as a focused test, when reading alone cannot settle a
  claim;
- leaves out what was wrong before the change and is not made reachable or worse by it,
  a style preference with no failure behind it, a failure that needs an input nothing
  can produce, and what a linter, type check or existing test already catches;
- turns each way the change can be smaller, by the simplicity criteria, into a claim
  that names the exact cut and why behaviour stays the same.

Return every claim, one problem each:

- `kind`: `defect` for wrong behaviour, `simpler` for a cut that keeps the behaviour;
- `title`: what goes wrong, in plain words a user of the product would understand;
- `severity`: `P0` critical, `P1` blocks the merge, `P2` should be fixed, `P3` minor; a
  `simpler` claim never changes the verdict, so give it the size of the gain;
- `where`: file and line;
- `what_happens`: the input or state, what the user or caller gets, and what they
  should get;
- `why_it_matters`: the requirement or contract it breaks, and who is affected;
- `how_to_check`: the test, command or request that would show it;
- `fix_direction`: one or two sentences.

Return an empty list when you find nothing; a review that invents a claim to have one
wastes the verifier's run.
