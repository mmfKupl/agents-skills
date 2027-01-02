# Write the Scope

The Scope is what develop-task builds from, what its reviewers judge the change by, and
what post-scope posts to the ticket. A builder who has not seen this conversation must be
able to build the right thing from it alone.

A Scope says what has to be true after the change, for everyone and everything the change
touches, and how to check it: a user, the code or service that calls the changed code,
stored data, whoever deploys it. It does not say how to write the code. The builder
follows a Scope to the letter and the reviewers check the code against it, so a line that
names the method to change or the shape of a fix becomes a defect nobody questions: two
returned defects of one ticket were lines of its Scope.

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
says, keeping the 3-line header at lines 1–3 with `## Changes from previous version` below it.

A good Scope:

- states each requirement as an outcome that can be checked from outside, without knowing
  how the code does it, for the one it concerns (a user, a caller, the data, a deploy),
  with the reachable scenario that would break without it: "both switches are on and one
  request fails: the other one still finishes", not "method X completes on action Y";
- keeps the names of files, classes, functions, actions, selectors and tests out of
  Requirements and Validation. They belong to the places in the code of Technical
  approach, which are hints: they help the builder start and bind nobody. The test of a
  line: when the builder does it another way and every requirement still holds, is that a
  mistake? If not, the line is a hint. A mechanism is a requirement only when the
  developer chose it, and then it stands under Implementation constraints;
- keeps every requirement the ticket or the developer stated; a costly safeguard,
  fallback or edge case that only the research invented goes under `Skipped by default`
  as `+1`, `+2` with what it adds and its rough cost;
- names, under Validation, the scenarios to prove, each as what is done and what must
  come out, with real values, and the level that proves it, by the tests criteria. An
  existing spec, story or e2e flow to extend is a hint. No coverage tables;
- names, under Validation, a count of calls or queries base against head when the
  change touches a path the cost criteria call hot; nothing about cost otherwise;
- gives the Technical approach's five points, each `none` with the reason when nothing
  changes. What they say about data, configuration, contracts and rollout is part of the
  task: a rollout step that nobody does is a defect;
- proposes separate pull requests only when each part can be merged by itself without
  complications: it works alone, with no temporary flag, no stub and no branch on top of
  another pull request. Otherwise the task stays one pull request, whatever its size.
  Each part states what it owns (the modules or paths it changes), and the ones that
  depend on none and change no same code are named as buildable at the same time;
- names a part that a sibling ticket covers under Out of scope, with that ticket;
- marks, under Assumptions, every answer that neither the developer nor the repository
  supports.

The run files it under the path `context.md` names when it ends.
