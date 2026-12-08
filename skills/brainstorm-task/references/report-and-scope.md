# Report and canonical scope

Read once, before drafting the report. The First-read check and Suggestions sections of `SKILL.md` apply to the report below.

## Report

The answer that returns the result, in both modes, has two parts: the report in
the chat, and the scope in a file. The result is the approved scope, the
autopilot result, or the Spike findings. The report is where the developer
understands the task: they read it between other tasks and rarely open the
file. So the report explains, as Explaining says, and the file holds the lists:
the requirements, the validation, and the full technical approach.

**The scope file.** Write the canonical scope, and before it the revision
summary when a baseline exists, to
`.agent-reports/<date>-<ticket or two-word name>-scope.md` in the chat's working
directory, with the file tool. Each section of the scope is a heading there.
Add `.agent-reports/` to `.git/info/exclude` when it is not there, so that the
file is never committed.

When the working directory is a worktree of the chat's own, which is any
path under `.claude/worktrees/`, write the file to `.agent-reports/` of the
repository's main folder instead, and link that path. This skill changes no
file of the repository, so such a worktree is removed when the chat ends, and the
scope would go with it. The main folder is the parent of what
`git rev-parse --path-format=absolute --git-common-dir` prints, and the
`info/exclude` to add the line to is in that git directory. Write one file, not
a copy in each place.

Under `$project-scope`, also keep the file in the
project's folder as that skill says for the files of a report. Where the scope
is saved to the ticket or to the repository as well, the same text goes there:
the file is a copy for reading, not a second source. A Spike with no scope has
no file.

**The report in the chat.** Write it from this template, which follows the
report of `$review-task`. Keep every heading and field in this order, in English
as written, whatever language the text is in, and write `none` where a section
has nothing. A field marked `only when` is left out when it does not apply.
Before you send it, run the First-read check below.

```markdown
### What the task is
<how it works today, on one example with real values, and what a user, an operator, or a caller will get after the task>

### Why it is needed
<what is wrong today, on the same example: who is harmed or blocked, and how it happens, step by step; then who ran into it or asked>

### How it will work
<the path in order, on the same example: what starts it, what happens at each step, and where the result ends up. For each new thing the task adds: who makes it and when, where it is kept, and who reads it and how. Then what happens to the data and the installs that exist today>

**Not obvious:** <what a reader would not guess: a constraint, an order, a special case, a trade-off, what the research found that changes the plan; or none>

### Verdict
<ready to develop | ready after your answers | not worth doing | cannot tell>: <the reason in one or two sentences, the rough size in production and test lines, and whether the developer approved the scope or it is the agent's conclusion>

### Needs from you
<nothing, or each decision as a numbered question written from the interview template (Question, I suggest, Example, Why, Otherwise). Every assumption that is the developer's to decide is a question here, not a line in the file only>

### What has to be done
1. **<a change, in plain words>.** <what this part of the system does today, when the developer may not know it; then what it will do; then the place in the code>
2. <the next change, the same way>

- **Migration:** <which one and why, or none and why not>
- **Configuration:** <only when a setting, an environment variable, or a feature flag is added or changed: its name, its default, and what it does when unset>
- **Contracts:** <only when something changes for other code or clients: what, and how old callers keep working>
- **Rollout:** <only when the order of steps or the way back matters: the steps, and what going back does>

### Why this way
- **The problem behind it:** <the cause this task is one case of, where else it shows, and the sibling tickets with what each covers; or that it stands alone>
- **Not <another way, in plain words>.** <what it would be, in one sentence; then what goes wrong with it, as a concrete case>

**Does not solve:** <what stays as it is after the task, and what can break during or after the rollout, each as a concrete case; or none>

### Checked and not checked
- **Checked:** <what the plan and the questions rest on: what was read or run, in two or three lines>
- **Not checked:** <what, why, and what would check it; or none>

### Details
- **Scope:** <a link to the scope file, then one line: how many requirements and validation scenarios it has, the delivery slices if any, and what is out of scope; for a revision, what changed from the previous version in one or two lines>
- **How the brainstorm ran:** <the model and effort of this chat, as its runtime names them, then the agents used with model and effort>

### Suggestions
<as the Suggestions section says, or none>
```

Rules for it:

- The first three sections are what the developer reads to understand the task.
  Write them for someone who knows the product but has not seen this code and
  does not remember the ticket. They take as many lines as the explanation
  needs.
- Every section speaks about the same task in the same words and on the same
  example: a thing named in What the task is keeps that name in How it will
  work, in the questions, and in the scope file.
- How it will work is the mechanism, not the work list. A developer who reads
  only it can retell how the feature behaves after the task: what makes each
  new thing, where it lives, and how it is read back.
- What has to be done is the scope's Technical approach, said simply. Each
  change says what its part does today before what changes in it, so that no
  line rests on a name alone. Name at most the three or four places in the code
  that matter; the rest stays in the file.
- Why this way names the other ways a developer would ask about: the one the
  ticket or the developer suggested when the plan departs from it, the simplest
  obvious way, and the way a neighboring feature does it. Start each with
  "Not", so that nobody reads a way that was dropped as the plan. Leave out a
  way nobody would think of. Never write that there is one approach without naming
  what was dropped and why; when nothing was, name the existing analog the plan
  repeats.
- Put no requirement list and no validation list into the chat. They are in the
  file. A requirement appears in the chat only inside a question about it.
- A finding of the research goes where it is used: into How it will work when
  it shapes the mechanism, into Not obvious when it would surprise, into Why
  this way when it rules out another way, into a question when the developer
  must decide. A finding that is used nowhere stays out.
- Checked and not checked names what the plan and the questions rest on, not
  every file that was read.
- A question in Needs from you follows the interview rules too, also in
  autopilot, where nobody has seen the research: before asking about a
  mechanism, a term, or a part of the code, say in plain words what it is and
  how it works today, and show the Example with real values. A question such
  as "keep the vector check?" or "which key to pass?" with no word on what the
  vector or the key is was asked again by the developer three times out of
  four.
- A checkpoint during the interview is not this report: it keeps its own
  layout.

## Canonical scope

The canonical scope is an implementation task specification, not a research
record. Always include Goal, Requirements, Validation, and Technical approach; add the
others only when their condition applies:

```text
Goal:
Requirements:
Validation:
Technical approach:
Output contract:            [only for a substantial exact artifact or contract]
Implementation constraints: [only for approved constraints that prevent a wrong implementation]
Delivery slices:            [only for one coherent task with separable dependent responsibilities]
Out of scope:               [only for explicit or credible boundary ambiguities]
Later work:                 [only for explicitly deferred work]
Open questions:             [only when unresolved]
Assumptions:                [only in autopilot or when a decision could not be obtained]
```

A requirement states an observable outcome, not a mechanism. How data is
matched, stored, locked, cached, batched, or kept consistent is a requirement
only when the user chose it, and then it goes in Implementation constraints.
Every requirement names the reachable scenario that would break without it.
Protection against a hypothetical race, an optimization, and a fix for an
existing bug next to the task go in Later work or a separate ticket unless the
user explicitly asks for them now.

- Goal: one outcome sentence with no mechanism in it, as The goal before the
  solution says.
- Requirements: user-visible behavior, permissions, compatibility rules,
  boundaries, and other accepted behavior.
- Validation: the agreed exact scenarios and artifacts, required test levels,
  permission matrices, and edge cases, not "add tests"; include stories or
  fixtures for a new supported variant, but no coverage table or
  justification of excluded test levels.
- Technical approach: how the task will be built, at the level of the system's
  parts, not of files. It is the plan `develop-task` starts from: there a fresh plan
  from the requirements and a check of this one against the code are compared with
  it, and an important difference goes to the developer before any code. Unlike
  Implementation constraints it binds nothing by itself. Always these five points,
  each `none` with the reason when nothing changes:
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

  At most the three or four places in the code that matter, as in What has to be
  done. Not a file list and not code.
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
