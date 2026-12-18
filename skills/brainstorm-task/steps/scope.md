# Write the Scope

The Scope is what develop-task builds from and what post-scope posts to the ticket. A
builder who has not seen this conversation must be able to build the right thing from
it alone.

Choose the approach first. Compare your own with `approaches.md` when it exists: it was
written blind, from the goal only. Take the one that closes the goal's problem class;
the closest analog wins when the candidates close the goal equally. When the blind one
acts at a different place than yours, the report compares both, and a material choice
goes to the developer.

Write `scope.md` in the run folder in the canonical format of
`references/report-and-scope.md`, with its header:

```text
Base-SHA: <the Base-SHA from context.md>
Owning-modules: <space-separated paths of the modules that change>
Fresh-plan-checked: <yes when approaches.md exists, else no>
```

When `context.md` names an earlier Scope, revise it as `references/revision-and-slices.md`
says: keep the 3-line header (`Base-SHA:`, `Owning-modules:`, `Fresh-plan-checked:`) at
the very top of `scope.md` (lines 1–3) and put `## Changes from previous version`
directly below it.

A good Scope:

- states each requirement as an observable outcome with the reachable scenario that
  would break without it; a mechanism only when the developer chose it, under
  Implementation constraints;
- keeps every requirement the ticket or the developer stated; a costly safeguard,
  fallback or edge case that only the research invented goes under `Skipped by default`
  as `+1`, `+2` with what it adds and its rough cost;
- names, under Validation, the exact scenarios and the existing specs, stories or e2e
  flows to extend, by the tests criteria; no coverage tables;
- names, under Validation, a count of calls or queries base against head when the
  change touches a path the cost criteria call hot; nothing about cost otherwise;
- gives the Technical approach's five points, each `none` with the reason when nothing
  changes;
- names a part that a sibling ticket covers under Out of scope, with that ticket;
- marks, under Assumptions, every answer that neither the developer nor the repository
  supports.

The run files it under the path `context.md` names when it ends.
