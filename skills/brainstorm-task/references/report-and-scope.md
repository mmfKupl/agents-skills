# Report and canonical scope

The format of the report and of the Scope. The report is where the developer
understands the task: they read it between other tasks and rarely open the file. So the
report explains, and the Scope holds the lists: the requirements, the validation, and the
full technical approach. The run files the Scope in the repository's `.agent-reports/`,
where develop-task and post-scope find it; a question with no Scope has no file.

**The report in the chat.** Write it from this condensed 5-section template so the
developer can read and decide in a single pass without the same mechanism being retold
across four overlapping blocks. Keep every heading in English as written, in this exact
order (`### Verdict` first, answer-first!), with the body in the developer's language, and
write `none` where a section has nothing. Use concrete examples with real values wherever
a concept is non-trivial (give a couple of examples if one does not make a tricky rule
clear, without padding simple points).

```markdown
### Verdict
<ready to develop | ready after your answers | not worth doing | cannot tell>: <one or two sentences on the conclusion, rough production and test lines, whether user-approved or autopilot conclusion, and a clickable link to the `.agent-reports/...-scope.md` file>

### Problem and how it will work
<one cohesive explanation without repetition, using concrete real-value example(s):
1. Today vs problem: how it works today, what breaks or blocks whom, and why.
2. How it will work & what changes: end-to-end flow on the same example (for any new field/state/job/setting: who writes it, where it lives, who reads it, and what happens to existing data/installs), naming the 2–4 key places in the codebase that change.
Include bullet lines for **Migration**, **Configuration**, **Contracts**, or **Rollout** ONLY when the task actually changes them.>

- **Closest analog in repo:** <how the nearest neighboring feature solves this today in 1–2 sentences, and whether this plan reuses or departs from it>
- **UI mockups (`[Mockup]`):** <ONLY when mockups were captured via `ui-mockup`: link to the mockup artifact/screenshots and video(s) showing the proposed UI or compared variants; omit when no mockup was made>
- **Not obvious:** <only what would genuinely surprise a careful reader; omit when nothing is surprising>

### Why this way
- **Problem class & siblings:** <broader cause if any, and open/recent sibling tickets with what they cover, or `stands alone`>
- **Not <dropped alternative, in plain words>:** <one sentence on what it would be, and the concrete case that breaks or costs too much with it>
- **Does not solve:** <only concrete remaining boundaries or rollout caveats that matter; or `none`>

### Needs from you
<If decisions are needed, numbered `1.`, `2.` from the question template of `interactive.md` (`Question`, `I suggest`, `Example`, `Why`, `Otherwise`). If no blocking decisions are needed, write `No blocking decisions.` (or `none` when there are no `+N` items either).
When costly agent-proposed edge cases or safeguards were kept out of the default Scope, list them right below under **Skipped by default (reply `+1`, `+2` to include in Scope):**
- **+1:** <what it would handle and rough cost — why we skip it by default>>

### Suggestions
<what this run showed could be better in this skill, the repository's instructions or its checks, as `../develop-task/references/suggestions.md` says, or `none`; never part of the Scope>
```

Rules for it:

- `Verdict` stands first so the developer immediately sees readiness, size, and the scope
  file link.
- `Problem and how it will work` tells the story **once** from today's failure to the new
  mechanism and the 2–4 key code locations — never split and retell the same flow four
  times. Take as many lines and examples as a non-obvious concept needs, and cut filler
  that would fit another ticket.
- Keep the full requirement list and validation list in the `*-scope.md` file, not in the
  chat message.
- `Why this way` names only realistic alternatives the developer would actually ask about
  (what the ticket suggested if departed from, the simplest obvious shortcut, or the
  neighboring analog if not chosen), each starting with `Not ...`.
- In `Needs from you`, keep real product/architecture choices numbered (`1.`, `2.`), and
  put expensive agent-invented edge-case protections under `+1`, `+2` (`Skipped by
  default`) so the default Scope stays lean unless the developer opts in.
- Before asking about any term or mechanism in `Needs from you`, make sure `Problem and
  how it will work` (or the question's `Example`) already explained what it does today
  with real values.
- A checkpoint during an interactive interview is not this report: it keeps its own layout.

## Canonical scope

The canonical scope is an implementation task specification, not a research
record. Always include Goal, Requirements, Validation, and Technical approach; add the
others only when their condition applies:

```text
Base-SHA:                   [git rev-parse origin/<base> at discovery time]
Owning-modules:             [space-separated owning module paths, e.g. front/projects/chat back/projects/bakery]
Fresh-plan-checked:         [yes | no — whether the blind approaches step ran]
Goal:
Requirements:
Validation:
Technical approach:
Output contract:            [only for a substantial exact artifact or contract]
Implementation constraints: [only for approved constraints that prevent a wrong implementation]
Delivery slices:            [only when each part can be merged by itself without complications; what each owns, and which can be built at the same time]
Out of scope:               [only for explicit or credible boundary ambiguities]
Skipped by default (+N):    [optional agent-identified edge cases excluded unless developer replies +N]
Later work:                 [only for explicitly deferred work]
Open questions:             [only when unresolved]
Assumptions:                [only in autopilot or when a decision could not be obtained]
UI mockups ([Mockup]):      [only when mockups were captured via ui-mockup: media/artifact link and optional non-binding .patch reference]
```

A Scope says what has to be true after the change, for everyone and everything
the change touches, and how to check it: a user, the code or service that calls
the changed code, stored data, whoever deploys it. A requirement states an
outcome that can be checked from outside, not a mechanism. How data is
matched, stored, locked, cached, batched, or kept consistent is a requirement
only when the user chose it, and then it goes in Implementation constraints.
Every requirement names the reachable scenario that would break without it.
The names of files, classes, functions, actions, selectors and tests stay out
of Requirements and Validation: the builder follows them to the letter and the
reviewers check the code against them, so such a line becomes a defect nobody
questions. The test of a line: when the builder does it another way and every
requirement still holds, is that a mistake? If not, it is a hint.
Protection against a hypothetical race, an optimization, and a fix for an
existing bug next to the task go in Later work or a separate ticket unless the
user explicitly asks for them now.

- Goal: one outcome sentence with no mechanism in it, as the goal step says.
- Requirements: what a user sees, what a caller of the changed code gets, what
  is stored, what a deploy needs: behavior, permissions, compatibility rules,
  boundaries, and other accepted behavior.
- Validation: the agreed exact scenarios, each as what is done and what must
  come out, with the required test levels, permission matrices, and edge
  cases, not "add tests" and not assertions on the code's internals; include
  stories or fixtures for a new supported variant, but no coverage table or
  justification of excluded test levels. An existing spec, story or e2e flow
  to extend is a hint.
- Technical approach: how the task will be built, at the level of the system's
  parts, not of files. It is what the builder of `develop-task` starts from. What its
  five points say about data, configuration, contracts and rollout is part of the
  task: a rollout step that nobody does is a defect. How the code is shaped binds
  nobody, unlike Implementation constraints. Always these five points, each `none`
  with the reason when nothing changes:
  - **Parts that change**: the backend, a service, the frontend, a build, a job, a
    library, each with what changes in it in one line; and a part a reader would
    expect to change but that does not;
  - **Data and migrations**: whether the schema or stored data changes; when it does,
    which migration, schema or data, why it is needed, whether it can be undone, and
    how long it runs on a large table; when it does not, why not;
  - **Configuration**: new or changed settings, environment variables, and feature
    flags, with the default and what it does when unset;
  - **Contracts**: what changes in an API, an event, a stored format, or a type that
    other code or clients use, and how old callers keep working;
  - **Rollout**: the order of deploys and steps, what works while old and new
    versions run together, and how to roll back.

  At most the three or four places in the code that matter, as hints: where to
  start, never what to write there (not a file list and not code).
- Implementation constraints: only approved technical rules whose omission
  could cause a materially wrong solution. An owner, file, class, helper, or
  test location only when the user required it or it is part of the approved
  boundary.
- Out of scope: only explicit user decisions or credible ambiguities raised
  during the brainstorm.

Leave out repository evidence, practice commentary, rejected approaches,
generic risks, and untouched files or subsystems, apart from what Technical
approach says. State each decision once, in
the most specific section, apart from assumptions. The scope must be
reviewable without the discovery conversation.
