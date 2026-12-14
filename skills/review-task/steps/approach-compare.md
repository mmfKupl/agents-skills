# Compare the change with an independent approach

Another agent solved the same task without seeing the change. Compare its approach with
the diff and turn each material difference into a claim, so that the verifier checks it
like any other.

A material difference is one of these:

- the change skips a requested behaviour that the approach covers;
- the change writes new code where the approach reuses an existing helper that does
  the same;
- the change is clearly larger for the same behaviour, and you can name the exact cut;
- the change's tests prove less than the approach's would.

A different but equally good shape is not a claim. Neither is the approach's own
mistake: when the approach is wrong and the change is right, say nothing.

Return claims in the same shape as a review: `kind`, `title`, `severity`, `where`,
`what_happens`, `why_it_matters`, `how_to_check`, `fix_direction`. A missing behaviour
or weaker tests are a `defect`; a cut that keeps the behaviour is `simpler` and names
the exact cut and why behaviour stays the same. Return an empty list when nothing material differs.
