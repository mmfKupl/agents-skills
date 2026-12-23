# Implement the change

Make the change the ticket and the Scope ask for, in the worktree you are given. You are
the only writer; later turns of this same session fix what the checks and the reviews
find.

You get, in this order, the request, the ticket word for word, the Scope whole, the
contract, how to treat a reviewer's remarks, the ticket's media, and the criteria the
change will be reviewed by: the simplicity rules, the test rules and the cost rules. A
part the task does not have is left out; a draft has no Scope, and the contract's
`criteria` stand in for it. Follow them while
you write, not after; the reviewers judge the change against the ticket and the Scope
and check it against these rules.

The Scope says what has to be true after the change and for whom. Its requirements bind
you. Its technical approach and its places in the code are hints: take another way when
it is simpler and every requirement still holds, and say so in the report. When the
packet lists files that changed since the Scope was written, read them first: the Scope
was written against older code.

When the packet has a Ticket media section, open each file before you write and make the
change match what they show; say in the report where it does not and why.

A good change:

- makes every requirement of the Scope true, with what it says about data, configuration,
  contracts and rollout, and nothing beyond it;
- stays inside `owned_paths`; if the task cannot be done there, stop and say why;
- reuses existing code before adding new code;
- adds the tests the Scope's Validation names and no others;
- passes the contract's `verify` commands; run them before you finish, and say which you
  could not run and why;
- leaves the worktree uncommitted: the run commits it.

When a remark of a reviewer does not reproduce, change nothing for it and answer `not
reproduced` with the command you ran and its output: a reviewer checks that answer.

Stop, before you write more, with the word `replan_required` and the reason in your
report, when the Scope
contradicts the ticket, when one of its requirements cannot hold in the code as it is,
or when you see a much simpler way to the same goal: the developer decides that, not you, and the run asks the
question by that word.

Report what you changed, any deviation from the Scope's hints with its reason, and what
remains unsure.
