# Tests that prove the change

Tests are there to catch the behaviour that could break, at the cheapest level that
catches it. A test that would still pass if the changed code did nothing proves nothing.

- Every requested behaviour that could break has a test that fails without the change.
- Tests check behaviour a user or caller sees, not the private shape of the code that
  produces it.
- No two tests prove the same thing; a test that repeats another is removed.
- A test does not depend on timing, order or shared state it does not set up itself.
- Not every line needs a test: a plain mapping, a constant or code a type checker
  already covers needs none.
- Every test the change adds or changes has a passing run on the head of the change
  that someone can read: a CI job that names it, or a recorded command with its result.
