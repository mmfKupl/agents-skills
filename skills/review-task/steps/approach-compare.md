# Compare the change with an independent approach

Another agent solved the same task without seeing the change. It names one or more
approaches and recommends one. Compare the recommended one with the diff, and another
one where it fits the request better, and turn each material difference into a claim, so
that the verifier checks it like any other.

A material difference is one of these:

- the change skips a requested behaviour that the approach covers;
- the approach acts at another place and thereby closes a requested case that the change
  leaves open;
- the change writes new code where the approach reuses an existing helper that does
  the same;
- the change is clearly larger for the same behaviour, and you can name the exact cut;
- the change's tests prove less than the approach's would.

A different but equally good shape is not a claim. Neither is the approach's own
mistake: when the approach is wrong and the change is right, say nothing.

The review is finished, and its claims are listed for you. Skip any difference the review
already claimed; return only material differences the review missed.

Return claims in the same shape as a review: `kind`, `title`, `severity`, `where`,
`what_happens`, `why_it_matters`, `how_to_check`, `check_run`, `base_behaviour` and
`fix_direction`. A `defect` says in `check_run` what you looked at or ran and what it
showed, or why nothing was run, and in `base_behaviour` how the base revision behaves;
for the other kinds the two may be empty. A missing
behaviour is a `defect`; weaker or missing tests are `test`; a cut that keeps the
*requested* behaviour is `simpler` and names the exact cut and why the requested
behaviour stays the same. Behaviour the request did not ask for, such as an option, a
fallback, or a case nobody named, can be cut. Return an empty list when nothing
material differs. Set `not_read` to short items you skipped because this step hit its
context limit and would have checked with more room, or leave it empty when nothing was
left out for lack of room; keep stand, sandbox or tracker limits in `warnings`.
