# Have the Scope made

This run has no Scope yet. The Scope says what has to be true after the change, for whom, and how to check
it; the worker builds from it and the reviewers judge by it, so the run does not go on without one.

First look at the ticket. When it, or a comment on it, already holds a Scope, that is the Scope, however old
and also without its `Base-SHA` and `Owning-modules` lines: save it whole and word for word to `scope.md` in
the run folder, and this step is done. Put one line above it that says where it stands, and add nothing else:
`Scope-source: <the link to the description or the comment that holds it>`. A summary, or a text without a goal
and requirements, is no Scope; without a ticket there is none to take.

Otherwise make one with the brainstorm-task skill, in this same chat and without asking anybody:

```bash
agent-brainstorm start <the ticket, or without one a short topic> --workspace <workspace> \
  --size <size> --mode autopilot --request-file <run folder>/request.md --run-dir <run folder>/brainstorm
agent-brainstorm next <run folder>/brainstorm     # after each packet, until it says it finished
```

`workspace`, `size` and `ticket` are in the run's `run.yaml`. The size is this run's own: on `small`
brainstorm-task takes its short form. Its packets come to you: write what each one asks for and call `next`
again. Start it once; when `<run folder>/brainstorm` is already there, continue it with `next`. When it has
finished, copy `<run folder>/brainstorm/scope.md` whole to `scope.md` in the run folder. Its report stays in
its own folder; do not give it in the chat (decisions taken without asking in that brainstorm run are carried into this
run's report under `Decided without you`).

Then go on by yourself with what else this packet asks for. The Scope does not wait for an approval.

When the inner brainstorm-task run (which runs in `autopilot`) ends with exit code 3, decide by yourself with
`agent-brainstorm next <run folder>/brainstorm --chat-decision "<decision>"` when one option meets every written
requirement and its cost is small — or after repairing an environment failure without changing the task — and tell the
developer in your next message.

The developer decides only what nobody else can. Write a question to this run's question file and stop when:

- brainstorm-task ended with a question (exit code 3) that needs the developer (requirements contradict each other, the
  choice is costly, or it changes what the ticket asks for). Pass on its question with your recommendation. Once it is
  answered, continue it with `agent-brainstorm next <run folder>/brainstorm --answer "<the answer>"`;
- a requirement of the ticket, or a decision the developer already took, would have to change;
- the Scope proposes several pull requests. This run makes one: ask which part it is, and name the one you
  would start with.
