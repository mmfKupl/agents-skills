# Name the goal

Say what the task is for before anyone looks for how to build it. A goal written as a
mechanism closes the search too early: scopes that named a table, an endpoint or a check
as their goal kept that shape through many reviews, and the better way came from the
developer after the work was done.

Read the request, the notes and the ticket with its comments in the tracker, with your
own tools. When `context.md` names an earlier Scope of this ticket, this run revises it;
read it too.

Write `goal.md` with three parts:

- **Goal**: one sentence on what becomes possible or impossible, and for whom, with no
  table, endpoint, header, check or list in it. «A visitor of an app cannot read or
  change data that the app does not show them» is a goal; «a table action runs only for
  the datasource and table that a step uses» is the mechanism that served it.
- **Problem class**: the cause this ticket is one case of, and where else in the product
  the same cause shows.
- **Siblings**: open and recent tickets with the same cause or in the same code, each
  with what it covers, found in the tracker and the ticket records; or `none found`.

Separate what the developer confirmed from tentative ideas, contradictions and noise of a
voice transcript. In the interactive mode the first message to the developer is a short
readback of this understanding in their words, and a correction replaces it.
