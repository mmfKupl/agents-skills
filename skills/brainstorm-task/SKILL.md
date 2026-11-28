---
name: brainstorm-task
description: Create or revise a repository-grounded engineering scope or feasibility recommendation from notes, an idea, or a spec. Use only when the user explicitly writes `$brainstorm-task` (or `/brainstorm-task` in Claude Code).
---

# Brainstorm task

## Claude Code runtime

If you are running in Claude Code rather than Codex, read
[`../develop-task/references/claude-code.md`](../develop-task/references/claude-code.md) before
anything else, including the entry task title. It maps Codex tools, model
names, task titles, and delegation to Claude Code; every gate and rule in this
skill still applies.

## Task title

At entry, read [`../chat-title/SKILL.md`](../chat-title/SKILL.md) and follow it with
the type `brainstorm`. For interactive Bounded or Architectural work, `D` requires the approved canonical
scope. For a Spike, `D` means the requested feasibility findings and recommendation
are complete. In explicit autopilot mode it means the requested report is complete,
not approved.

## Ticket record

When the task has a ticket, read
[`../project-master/references/ticket-record.md`](../project-master/references/ticket-record.md)
and record it with the workflow `brainstorm`. The record is a file outside the
repository, so read-only work allows it.

## Outcome and boundary

Read-only: do not edit product code, tests, configuration, tickets, or
external systems, implement, write an implementation plan, or invoke an
implementation workflow. Write a scope document only if asked after scoping;
`$post-scope` posts the scope to its ticket.
Invocation authorizes read-only delegation to `repo-practice-review`,
`best-practice-review`, `test-review`, and the `code-simplicity-review` cost check. Never
delegate to a writer.

## Embedded discovery

When the user explicitly combines this skill with `$develop-task` for one task,
read [`../develop-task/references/composed-workflows.md`](../develop-task/references/composed-workflows.md).
Main runs read-only discovery inside that run, without a second orchestrator,
inheriting its backend, routing matrix, model ceiling, requirement sources, and
usage accounting before any specialist dispatch, not the standalone model
defaults below. Hand the scope to the coordinator for persistence and
implementation only under the explicit combined request. Interactive
checkpoints still apply; develop-task does not imply autopilot. A Spike does
not authorize implementation. Do not mark the outer task done when discovery
finishes.

## Modes

Use `brainstorm` unless the user explicitly requests `autopilot` through
`$brainstorm-task autopilot` or an unambiguous phrase such as "без вопросов",
"сам реши", or "пройди самостоятельно". A long or detailed input does not imply
autopilot. Autopilot does the same work internally, with no questions or
approvals.

## Scope depth

Once the initial understanding is confirmed (internally in autopilot), classify the work:

- `Spike`: a feasibility or investigation question answered with evidence and a
  recommendation from the narrowest probe, with no canonical scope.
- `Bounded`: one coherent change to an existing flow with a clear owner,
  limited blast radius, and no new subsystem or consequential interface
  redesign. A concise scope in chat.
- `Architectural`: a new subsystem, a material restructuring, or changes to
  multiple consequential interfaces or design choices whose tradeoffs affect
  later implementation. The full workflow.

Upgrade the path, saying why, when evidence exposes hidden complexity; never
pick a heavier one for ceremony.

## Shared rules

- Accept unstructured notes and voice transcripts; separate confirmed intent
  from tentative ideas, contradictions, and transcription noise.
- Exhaust read-only discovery first; never ask what the repository can answer
  (where code lives, who owns behavior, how logic works). Ask only about
  intent or a choice: behavior, user outcome, boundary, constraint, priority,
  risk tolerance, or completion evidence.
- Give the context a decision needs and nothing else: one mechanism, concept, or
  decision per message. Never drop what the user needs in order to be shorter,
  and never add what does not change their answer. Raise a speculative
  technical subproblem only when it can change the boundary, user-visible
  behavior, or approach.
- Answer the user's own question in the first sentence, then explain.
- Add no headings or numbering of your own, such as "Part 1", and do not list
  settled decisions again outside a checkpoint.
- Say what was found, not which step or reviewer of this skill found it: "both
  checks finished" tells the user nothing.
- Do not ask again about something the user decided earlier in this
  conversation.
- Name files where they help the user see the problem: the file to change and
  the chain of files that leads to it, each by its path from the repository
  root, with a few words on what it does. Put them together in one place after
  the explanation, not scattered through its sentences.
- Use the user's vocabulary and established names; coin no terms,
  abbreviations, or labels. Describe an identifier's behavior before naming it.
- Explain in prose, not formulas, arrow chains, pseudocode, or shorthand; a
  diagram may follow, never replace, a plain explanation.
- Surface only facts that affect the decision, never raw notes or reports.
- When the user corrects a premise, discard unapproved conclusions that depend
  on it and resume from the earliest affected stage.
- Show a change as a short "today / after" example with real values, not as
  internal IDs or requirement codes.
- If the user asks for context or does not understand, do not advance or open
  another fork: explain the concept plainly with a concrete example, then
  restate the same question more simply.

Keep a decision ledger of confirmed, assumed, open, rejected, and later-work
items; show it only at checkpoints or on request.

## Revising an existing scope

The baseline is the latest complete version of the spec, scope, or prior
result that the user supplied, referenced, or approved, recovered exactly from
the source or conversation history, not a summary; if none is accessible, ask
for it before claiming an exact comparison. Focus on the changes and what they
invalidate. Keep unchanged confirmed decisions unless a new detail contradicts
one, changes its consequences, or makes its evidence stale.

Keep a baseline-to-current change ledger of meaningful requirement and
contract changes: Added, Changed (old and new value), Removed, ignoring
wording, order, formatting, and section moves. An omitted baseline item is
removed only when the user removes it or an approved decision makes it
impossible.

## Repository and practice research

1. Read applicable `AGENTS.md` and repository documentation.
2. Inspect `git status --short --untracked-files=all`; existing changes are
   user-owned, not part of the task.
3. Find the owner, entry boundary, related modules, nearby production
   examples, helpers, contracts, tests, and focused validation tools; use
   recent history when it shows the pattern.
4. Distinguish strong local practice from weak, copied, inconsistent,
   outdated, or absent precedent.

- Spike: none, unless a concrete practice question can change the answer.
- Bounded: `repo-practice-review` with the intent and a focused question;
  `best-practice-review` only when local precedent is absent, weak,
  inconsistent, disputed, or creates a tradeoff that can change the scope or
  solution.
- Architectural: both; `best-practice-review` gets the intent, repository
  evidence, and repo-practice result and must say where local practice should
  be followed or challenged.

For standalone discovery, use `gpt-6.1-terra` high by default and `gpt-6.2-sol` high for novel,
cross-layer, high-risk, or difficult-to-validate questions, read-only, with no
recursive delegation. If a required role is unavailable, stop and name it;
never imitate it. A missing optional one does not block.

Then compare, as separately labeled evidence, what the repository does, what
strong general practice would do, where they agree, conflict, or leave no
precedent, and your reconciliation: the constraints and decisions that follow.
Keep the comparison in proportion: when the repository has a clear pattern and
general practice agrees with it, it is two or three sentences without labels.

## Plan validation from the affected behavior

For Bounded and Architectural work, trace each affected behavior and supported
variant along the user-visible path, even for a one-line edit, to existing
tests, fixtures, Storybook stories, integration or e2e flows, and other
required artifacts. Keep an internal plan per scenario: existing evidence,
reuse/update/add, and the focused check that proves completion. A green suite
does not cover a scenario it lacks, such as a new variant missing from the
story matrix; extend the established feature matrix for it unasked.

Require `test-review` before scope completion when changed behavior involves
permissions or billing rules, a UI flow has multiple affected supported
variants, or coverage adequacy remains uncertain after inspection. Give it the
intent, affected behavior, coverage, and proposed checks, and ask for
omissions and the smallest sufficient validation, not new behavior. Reuse a
prior test-review when behavior, variants, and evidence are unchanged; main
may plan a clear local change alone. A Spike needs test-review only when
validation can change its conclusion.

No mandatory test levels or Cartesian products of unsupported combinations.
Add tests and artifacts only to prove requested behavior, a reachable
regression, or an established contract; otherwise record why existing evidence
suffices. Missing tooling is a gap, not proof a check is needless. Keep
commands, coverage notes, and rejected checks out of the scope unless their
exact form is required. Revisit the plan after a behavior or scope change and
in the final synthesis audit.

## Decompose oversized ideas

Before the interview, look for multiple independently valuable tasks
(separate user outcomes, independently deployable subsystems, unrelated
owners, a boundary too large to validate as one change). Identify the pieces,
their order, and the smallest useful first task; keep the rest as later work. In brainstorm mode, ask the user to choose the current
task (one interview question) and repeat affected research when the boundary
changes; in autopilot, choose it and say why.

## Define delivery slices

Separate user outcomes are separate tasks. Within one coherent task, define
slices only when implementation spans separable responsibilities that must
land in dependency order. Each states:

- `Outcome`: the independently understandable result it establishes;
- `Consumes`: exact behavior or contracts required from earlier slices;
- `Produces`: exact behavior or contracts later slices may rely on;
- `Depends on`: earlier slices, or `none`;
- `Validation`: observable evidence that the slice delivered its contract.

Describe contracts with exact approved names, values, formats, and
relationships, not 2-5 minute coding steps, files, helpers, or code shape
unless the user approved them as a real constraint. Omit slices for one small
coherent implementation.

## Brainstorm mode

### 1. Confirm understanding

The first response is only a short readback in the user's terms asking to
confirm or correct it: no repository inspection, substantive question, design
fork, or solution. Wait; a correction replaces the understanding.

### 2. Classify, research, and compare

Name the path and one concrete reason, then research; this is not an approval
gate, and the user may correct it at the next checkpoint. A Spike asks one
intent question only if necessary, returns findings and a recommendation, and
stops unless the user turns it into a build request. For Bounded or
Architectural work, show the comparison and wait for the user's reaction
before the interview, without solution options.

The exception is Bounded work where the repository has a clear pattern and
general practice agrees with it: do not spend a turn on the comparison. Send one
message with the finding in two or three sentences, including what the request
missed, such as more affected cases; then the first interview question from the
template; then where the problem is in the code.

### 3. Interview one decision at a time

Interview even when the description seems detailed: one focused question per
message (this limits decisions, not explanation), no repeated settled facts.
Establish every relevant high-impact decision among:

- desired outcome and affected users;
- observable behavior and important current behavior to preserve;
- required scope, optional scope, and explicit exclusions;
- compatibility, data, permissions, rollout, failure, and operational
  constraints, only where the task touches them;
- observable evidence that would prove the task complete.

Ask only what the user can answer from the current message. Write every message
that asks for a decision from this template, in this order, so the question is
the first thing the user reads:

```markdown
**Question: <short title>**
<the decision, in one or two sentences in the user's words>

**I suggest:** <the default, phrased so a plain "yes" accepts it; or "no default", and why>

**Example:** <how it is today and how it would be, with real values>

**Why:** <the facts that decide it, in words; three is usually enough>

**Otherwise:** <what another answer would mean, or the real alternatives>
```

- Before the question, put at most one sentence that answers what the user just
  said, or the short finding when this message also reports the research. Work
  you did meanwhile gets one line after the template.
- Explain a new mechanism, label, or tradeoff plainly in the Example and Why
  lines, and recommend a default when evidence or practice supports one. Never
  ask approval of an unexplained term (a policy, marker, lifecycle, or opt-in),
  or "does that make sense?" in place of the decision.
- Keep out what does not change the answer: calculations and findings on other
  topics. Offer them in one closing line when the user may want them.
- Explain every linked premise in full; split across turns only when a premise
  itself needs a user decision.

When several decisions are open at once, use the template once per question,
numbered. A reply such as "all good except 2" accepts the rest.

Ask another question only when its answer can change the goal, boundary,
approach, risk, or acceptance criteria, but always at least one to confirm the
highest-impact assumption. If an answer changes the boundary or the
comparison's basis, redo the affected research and show the corrected
comparison before options.

### 4. Compare approaches

Start from the closest existing analog in the repository: how the same problem
is already solved for a neighboring feature (for example the SQL version of an
HTTP change). Lead with repeating it, and describe the analog in one or two
plain sentences. Propose a new mechanism only when you can name why the analog
does not fit.

Generate approaches and filter them before showing any; Bounded work needs
only materially different directions, Architectural a broader
comparison when real alternatives exist. Viable means meeting the confirmed
goal, hard constraints, required preserved behavior, and the approved
boundary; drop rejected ideas and workarounds that widen the task, change
behavior that must stay, or add risk without benefit. Never manufacture
alternatives:

- Two or more viable: present those whose tradeoffs could change the decision
  (normally two or three), lead with a recommendation, and ask the user to
  choose, combine, or revise.
- One: say the constraints leave one direction and present only it; record
  discarded ideas under Rejected only when needed, never as choices.
- None: return to the affected research or interview decision; never silently
  weaken a confirmed constraint.

A direction the user already confirmed after seeing its evidence is chosen;
ask again only when that can still change it.

When the choice is about how something looks or behaves on screen, show it: make a
mockup of the leading approaches under Mockups before code in
[`../visual-evidence/SKILL.md`](../visual-evidence/SKILL.md) and put the screenshots
next to the comparison. Mockups stay outside the repository's history.

### 5. Approve the scope

Before the first approval, run a final synthesis audit: rebuild the ledger
from all user messages and annotations since invocation (after compaction,
recover them with history tools), not from summaries. The latest explicit
correction wins. Keep exact contract decisions such as numeric limits, literal
UI copy, filenames, permissions, error behavior, and complete field or item
lists.

For Bounded and Architectural work, then dispatch a read-only
`code-simplicity-review` on the draft Goal, Requirements, and Validation with
the research evidence. Ask which requirements describe a mechanism instead of
an outcome, which have no reachable failure without them, and which add most of
the size, each with a simpler alternative. Show the user a short minimal design
with its rough production and test size, and put each expensive requirement to
them as a numbered question with what dropping it would change. Never drop a
requirement yourself. A requirement the user already decided in this
conversation is not asked again: note its cost in one line.

Before approval, map every confirmed decision to a canonical section or
Rejected (internally unless asked) and resolve contradictions. Research facts,
risks, and rejected ideas are not requirements merely because they surfaced.

- Bounded: one compact checkpoint with Goal, Requirements, Validation, and any
  necessary Output contract or open technical direction. No second checkpoint.
- Architectural: that checkpoint, then a technical direction checkpoint only
  when an unresolved implementation choice or hard technical constraint could
  materially change the result, with only the evidence it needs.

Lay a checkpoint message out in this order: the open questions, each from the
template, or one line saying that nothing is open; the scope; then the minimal
design and its rough size in two or three lines. Nothing comes before the first
question.

Never drop an exact decision for length; an Output contract may grow to the
detail implementation needs. A requirements change invalidates
dependent technical decisions. After approval, re-audit decisions changed
during it, build the canonical scope from the audited ledger, and return it as
Report says. No handoff prompt, no implementation.

## Autopilot mode

Run every stage internally, including the viability filter, coverage plan,
required test-review, and final synthesis audit against the original user
messages. Answer interview questions from, in order, the user's words,
repository evidence, and explicit assumptions; re-run research when an answer
changes the boundary.

Between equally plausible interpretations, choose the smaller independently
useful scope. Best-practice guidance never invents product requirements. Mark
every answer the user or repository does not support as an assumption.

Return the result as Report says. The recommendation is a working conclusion,
not user approval: say so in the Verdict.

## Report

The answer that returns the result, which is the approved scope, the autopilot
result, or the Spike findings, has two parts: the scope in a file, and a short
report in the chat that links to it. The developer reads the report between
other tasks and opens the file when they need the detail. A scope pasted into
the chat after a few paragraphs of findings read as two unrelated texts, and
the developer could not follow it.

**The scope file.** Write the canonical scope, and before it the revision
summary when a baseline exists, to
`.agent-reports/<date>-<ticket or two-word name>-scope.md` in the chat's working
directory, with the file tool. Each section of the scope is a heading there.
Add `.agent-reports/` to `.git/info/exclude` when it is not there, so that the
file is never committed. Under `$project-scope`, also keep the file in the
project's folder as that skill says for the files of a report. Where the scope
is saved to the ticket or to the repository as well, the same text goes there:
the file is a copy for reading, not a second source. A Spike with no scope has
no file.

**The report in the chat.** Write it from this template. Keep every heading in
this order, in English as written, whatever language the text is in, and write
`none` where a section has nothing.

```markdown
### What the task is
<what a user or a caller gets today and what they will get, with one real example>

### Why it is needed
<the problem or request behind it, and who ran into it>

### How it will be done
- **Parts that change:** <each part of the system, such as the backend, a service, or the frontend, with what changes in it in a few words>
- **Migration:** <which one and why, or none and why not>
- **Configuration:** <new settings or environment variables with their default, or none>
- **Contracts:** <what changes for other code or clients, or none>
- **Rollout:** <the order of steps and the way back, or nothing special>

<then the approach in order: what starts it, what changes at each step, and where the result ends up; at most the three or four places in the code that matter, each with what it does before its name>

**Not obvious:** <what a reader would not guess: a constraint, an order, a special case, a trade-off, what the research found that changes the plan; or none>

### Verdict
<ready to develop | ready after your answers | not worth doing | cannot tell>: <the reason in one or two sentences, the rough size in production and test lines, and whether the developer approved the scope or it is the agent's conclusion>

### Needs from you
<nothing, or each decision as a numbered question written from the interview template (Question, I suggest, Example, Why, Otherwise). Every assumption that is the developer's to decide is a question here, not a line in the file only>

### Scope
<a link to the scope file, then one line: how many requirements and validation scenarios it has, the delivery slices if any, and what is out of scope; for a revision, what changed from the previous version in one or two lines>

### Checked and not checked
<what was read or run to ground the scope, and what could not be checked and why>

### Suggestions
<as the Suggestions section says, or none>
```

Rules for it:

- Every section speaks about the same task in the same words: a thing named in
  What the task is keeps that name in How it will be done, in the questions,
  and in the scope file.
- How it will be done is the scope's Technical approach, said simply: the developer
  reads the plan here and rarely opens the file. One line per point, in plain words;
  the detail stays in the file.
- Put no requirement list, no validation list, and no file list into the chat.
  They are in the file. A requirement appears in the chat only inside a
  question about it.
- A finding of the research goes where it is used: into How it will be done
  when it shapes the approach, into Not obvious when it would surprise, into a
  question when the developer must decide. A finding that is used nowhere
  stays out.
- A question in Needs from you follows the interview rules too, also in
  autopilot, where nobody has seen the research: before asking about a
  mechanism, a term, or a part of the code, say in plain words what it is and
  how it works today, and show the Example with real values. A question such
  as "keep the vector check?" or "which key to pass?" with no word on what the
  vector or the key is was asked again by the developer three times out of
  four.
- A checkpoint during the interview is not this report: it keeps its own
  layout.

## Suggestions

End the report with `### Suggestions`, as
[`../develop-task/references/suggestions.md`](../develop-task/references/suggestions.md)
says: what this run showed could be better in this skill, the repository's instructions,
or its checks, or `none`. It is the last section of the report and never part of the
scope: keep it out of a checkpoint, the scope file, and a ticket. Under embedded discovery the outer
workflow writes it.

## Revision summary

Show `Changes from previous version` from the audited change ledger, not a
prose diff: meaningful Added, Changed (`old -> new`), and Removed items with
exact names, values, limits, and contract details, omitting empty categories,
or say nothing material changed. The scope stays authoritative; the summary
holds no requirement missing from it.

## Canonical scope

The canonical scope is an implementation task specification, not a research
record. Always include Goal, Requirements, and Validation; add the others only
when their condition applies:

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

- Goal: one outcome sentence.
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

  At most the three or four places in the code that matter, as in How it will be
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
