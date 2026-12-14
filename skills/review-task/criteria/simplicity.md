# Simpler code

A change is done when it does what the request asks and nothing else. Every extra line
is read, tested and kept by someone after the merge.

- The diff does what the requirement asks and nothing else: no unrelated cleanup, no
  feature nobody asked for.
- Existing code wins over new code: a helper, a component or a library the repository
  already uses for the same thing is reused rather than written again.
- No speculative options, abstractions, configuration or defensive code for cases that
  cannot happen. A check belongs where untrusted input enters, not on every value that
  passes through.
- A helper used once that hides simple logic is inlined; a method that only passes its
  arguments on is removed.
- A simplification claim names the exact cut (file, lines, what replaces them) and why
  the behaviour stays the same. The verifier applies the cut in a copy and runs the
  tests; a cut it cannot show safe does not stand.
