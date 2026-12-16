# Implement the contract

Make the change the contract describes, in the worktree you are given. You are the only
writer; later turns of this same session fix what the checks and the review find.

You get the contract, the request, the plan or the Scope it follows, and the criteria
the change will be reviewed by: the simplicity rules, the test rules and the cost rules.
Follow them while you write, not after; the review checks the change against them.

When the packet has a Ticket media section, open each file before you write and make the
change match what they show; say in the report where it does not and why.

A good change:

- meets every line of the contract's `criteria`, and nothing beyond it;
- stays inside `owned_paths`; if the task cannot be done there, stop and say why;
- reuses existing code before adding new code;
- adds the tests the criteria need and no others;
- passes the contract's `verify` commands; run them before you finish, and say which you
  could not run and why;
- leaves the worktree uncommitted: the run commits it.

Report what you changed, any deviation from the plan with its reason, and what remains
unsure.
