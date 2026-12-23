# Choose how deep the review goes

Nobody named a size for this review. Read the request and the diff, and choose one by
what the task is. Change nothing, run nothing, review nothing: say only how deep the
review has to go.

Judge by what a mistake in this change would cost, never by how many lines it has. One
changed line can lose data or open access; three hundred lines can be a harmless move of
code.

- `small`: a mistake would be seen at once and hurts little. The change is narrow and
  touches no stored data, money, access, sign-in, security, shared contracts or
  background work: a style or layout fix, a text, a local fix of one screen's behaviour,
  a test, a comment, a renaming inside one module.
- `standard`: everything between. New behaviour or a fix with logic of its own, where a
  mistake stays inside one feature and can be rolled back with the code.
- `hard`: a mistake would be costly or hard to see or undo. Access rights, sign-in,
  secrets, tenant boundaries; billing, credits, limits; stored data, migrations, deletion;
  work that runs in parallel, queues, retries; a contract others depend on, such as a
  public API, a stored format, a release or deployment step; a change that reaches into
  several parts of the product at once.

When the request and the diff disagree about what the change does, judge by the diff.
When you hesitate between two sizes, take the deeper one.

Answer with `size` and `reason`: one sentence that names what in this task decided it.
