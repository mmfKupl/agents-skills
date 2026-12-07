---
name: brainstorm-task
description: Create or revise a repository-grounded engineering scope or feasibility recommendation from notes, an idea, or a spec. Runs without questions by default (autopilot); `interactive` or "с вопросами" asks the developer. Use only when the user explicitly writes `$brainstorm-task` (or `/brainstorm-task` in Claude Code).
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
are complete. In autopilot, the default, it means the requested report is complete,
not approved.

## Ticket record

When the task has a ticket, read
[`../project-master/references/ticket-record.md`](../project-master/references/ticket-record.md)
and record it with the workflow `brainstorm`. The record is a file outside the
repository, so read-only work allows it.

## Outcome and boundary

The skill has two results, the first more important than the second:

1. An explanation the developer understands on the first read: how it works
   today, what is wrong, how it will work, what has to be done, and why this
   way. It is the report in the chat, and Explaining says how to write it.
2. A scope that `$develop-task` builds from: requirements, validation, and the
   technical approach, in a file.

A scope the developer did not understand is not a result: they can neither
approve it nor answer its questions.

Read-only: do not edit product code, tests, configuration, tickets, or
external systems, implement, write an implementation plan, or invoke an
implementation workflow. Write a scope document only if asked after scoping;
`$post-scope` posts the scope to its ticket.
Invocation authorizes read-only delegation to `repo-practice-review`,
`best-practice-review`, `test-review`, the `code-simplicity-review` cost check, and
`first-read-check`. Never delegate to a writer.

## Embedded discovery

When the user explicitly combines this skill with `$develop-task` for one task,
read [`../develop-task/references/composed-workflows.md`](../develop-task/references/composed-workflows.md).
Main runs read-only discovery inside that run, without a second orchestrator,
inheriting its backend, routing matrix, model ceiling, requirement sources, and
usage accounting before any specialist dispatch, not the standalone model
defaults below. Hand the scope to the coordinator for persistence and
implementation only under the explicit combined request. Autopilot is the default
here too, and `interactive` brings the interview back: the developer who starts both
wants a ready PR without stops. A Spike does
not authorize implementation. Do not mark the outer task done when discovery
finishes.

## Modes

Use `autopilot` unless the user asks to be asked: `$brainstorm-task interactive`
or a phrase such as "с вопросами", "спрашивай меня", or "давай обсудим"; then use
`brainstorm`. `auto` and `autopilot` after the command change nothing: the developer
made autopilot the default on 2026-12-06. Autopilot does the same work internally, with no
questions or approvals. Alone, the scope it returns still waits for the developer's
word before develop-task builds it; combined with develop-task, as Embedded discovery
says, the run goes on to implementation without waiting.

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

## Explaining

Every text the developer reads here, an interview message, a checkpoint, or the
report, is an explanation, not a list of conclusions. By the time you write it
you have spent a long time in the code and the ticket, and words such as "the
pass" or "#7721" mean something to you. The developer has seen none of it: they
know the product, do not remember the ticket, and read once, between other
tasks.

- Carry one example with real values through the whole text: how it is today,
  what goes wrong with it, and how it will be. Not "the stored format changes",
  but `base64(ciphertext + tag)` today and
  `base64(mark + vector + ciphertext + tag)` after.
- Say how a thing works, not only that it will. For each new thing the task
  adds, such as a value, a field, a mark, a job, or a setting, say who makes it
  and when, where it is kept, and who reads it and how. "Every value gets its
  own random vector" left the developer asking where the vector comes from and
  how decryption finds it. "On every write the backend generates 12 random
  bytes and puts them at the start of the stored value; to decrypt, it takes
  them from there" answers both.
- Before a sentence leans on something built elsewhere, such as another ticket,
  a pull request, a job that already runs, or a variable, say what it is and
  what it does today. A number or a name alone says nothing. "The pass from
  #7721 must also run without `_OLD`" was three unknowns in one line: first
  say what that pass is and when it runs today, and what `_OLD` holds.
- Bring one new thing per sentence.
- Give a conclusion with its reason, and the reason as a concrete case: what
  would happen, where, and to whom. "A done mark would go stale after a restore
  from a backup" told the developer nothing. Say what the mark is, what a
  restore does to it, and what breaks then; if you cannot, cut the line.
- Length follows from what has to be explained. Never shorten a line until it
  stops explaining, and never keep a line that helps neither to understand the
  task nor to decide. Cut the second kind first.
- Write nothing about the text itself or about how you worked: no "the facts
  are only from the ticket", "I added nothing", or "both checks agree". Say
  what was found, not which step or reviewer of this skill found it.
- Use the developer's vocabulary and established names; coin no terms,
  abbreviations, or labels. Describe what an identifier does before naming it.
- Explain in prose, not formulas, arrow chains, pseudocode, or shorthand. The
  layout of a value, a table, or a diagram may follow a plain explanation,
  never replace it.
- Show a change as a short "today / after" example with real values, not as
  internal IDs or requirement codes.
- Name files where they help the developer see the problem: the file to change
  and the chain of files that leads to it, each by its path from the repository
  root, with a few words on what it does. Put them together in one place after
  the explanation, not scattered through its sentences.
- Answer the developer's own question in the first sentence, then explain.
- Add no headings or numbering of your own, such as "Part 1", and do not list
  settled decisions again outside a checkpoint.
- If the developer asks for context or does not understand, do not advance or
  open another fork: explain that thing by these rules, then restate the same
  question more simply.

## Shared rules

- Accept unstructured notes and voice transcripts; separate confirmed intent
  from tentative ideas, contradictions, and transcription noise.
- Exhaust read-only discovery first; never ask what the repository can answer
  (where code lives, who owns behavior, how logic works). Ask only about
  intent or a choice: behavior, user outcome, boundary, constraint, priority,
  risk tolerance, or completion evidence.
- In the interview, give the context a decision needs and nothing else: one
  mechanism, concept, or decision per message. Raise a speculative technical
  subproblem only when it can change the boundary, user-visible behavior, or
  approach.
- Do not ask again about something the user decided earlier in this
  conversation.
- Surface only facts that affect the decision, never raw notes or reports.
- When the user corrects a premise, discard unapproved conclusions that depend
  on it and resume from the earliest affected stage.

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

## The goal before the solution

In one week seven of ten scopes gave their Goal as a mechanism, and in four tickets
the better approach came from the developer after the work was done. So before any
research into how, in every mode, write down three things:

1. **The goal as an outcome, with no mechanism:** what becomes impossible or possible,
   and for whom. The sentence names no table, endpoint, header, check, or list. «A
   table action runs only for the datasource and table that a step uses» is a
   mechanism; «a visitor of an app cannot read or change data that the app does not
   show them» is the goal it served.
2. **The class of the problem:** the cause this ticket is one case of, and where else
   in the product the same cause shows.
3. **Sibling tickets:** search the tracker and the ticket records for open and recent
   tickets with the same cause or in the same code, and list each with what it
   covers. Eleven tickets of one incident shared one cause and nobody mapped them, and
   a part of one scope was already another ticket's.

The goal goes into Goal. The class and the siblings go into the report's Why this way,
and a part that a sibling covers goes into Out of scope with that ticket named.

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

In autopilot these checks do not run on their own: their focused questions go
into the first batch of Answering agents, whose pool holds the same roles. A run
showed that a practice check run before the batch only repeats what the pool
then says.

For standalone discovery every check is a read-only job of its own, with no
recursive delegation and no run manifest: a manifest belongs to a
`$develop-task` run. Use `claude-sonnet-5-5` at `high` by default, and `claude-opus-5-5`
at `high` for a novel, cross-layer, high-risk, or difficult-to-validate
question. With the runner backend, which is the default, the whole command is:

```bash
${CODEX_HOME:-$HOME/.codex}/tools/agent-runner/bin/agent-run-manifest dispatch \
  --no-manifest --workspace /absolute/repository \
  --role repo-practice-review --profile standard \
  --model claude-sonnet-5-5 --effort high --reason "brainstorm discovery" \
  --prompt-file /absolute/packet.md
```

- `--profile` is required. Here it sets only the job's budgets, and `standard`
  fits.
- `--model`, `--effort`, and `--reason` go together. Without them the job takes
  the model of a `$develop-task` gate for that profile, which is stronger than
  discovery needs.
- Name the model by its Claude ID. When a job runs on Codex, `dispatch` starts the GPT
  peer of that model by itself.
- The same command starts `best-practice-review`, `test-review`, and the
  `code-simplicity-review` cost check. `first-read-check` has a model of its
  own: `--role first-read-check --profile fast`, with no `--model`.
- A job reads only its workspace. Add `--read-dir <folder>` for every file the
  packet names that lies outside it. When the scope or a baseline is in
  `.agent-reports/` of the repository's main folder, as The scope file says for a
  chat in a worktree, every job whose packet names it gets `--read-dir` with that
  folder: in one run four jobs could not read the scope without it.

[`../develop-task/references/agent-runner.md`](../develop-task/references/agent-runner.md)
says how to wait for a job and read its result. With the `subagents` backend,
start the same roles as subagents on the same models.

If a required role is unavailable, stop and name it; never imitate it. A
missing optional one does not block.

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

Look for at least two approaches that act at different places: where a value comes
from, such as the server instead of the browser; where it is checked; whether the
path is needed at all. Compare them on the goal first: which one closes the whole
class of the problem, and which only the reported case. Size and familiarity come
after that.

The closest existing analog in the repository, how the same problem is already solved
for a neighboring feature (for example the SQL version of an HTTP change), is always
one of the candidates: describe it in one or two plain sentences. It wins when the
candidates close the goal equally, not because it is familiar. One task took the
analog's shape, a list of allowed tables, through 48 jobs and six reviews before the
developer proposed to take the values from the server, which replaced it.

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

Keep, for the report, each way you dropped that the developer would ask about,
with what would go wrong with it: the way the ticket or the developer
suggested, the simplest obvious way, and the way a neighboring feature does it.
They are never offered as choices, but the report's Why this way names them.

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
messages. Other agents answer the interview in the developer's place, as
Answering agents says; re-run research when an answer changes the boundary.

Nobody saw the research here, so the report carries all of the explanation:
the developer meets the task, the approach, and the ways you dropped for the
first time in it.

Between equally plausible interpretations, choose the smaller independently
useful scope. That is about how much the task takes on, not about the approach: among
approaches, take the one that closes the goal's class of problem, as Compare approaches
says. Best-practice guidance never invents product requirements. Mark
every answer the user or repository does not support as an assumption.

Return the result as Report says. The recommendation is a working conclusion,
not user approval: say so in the Verdict.

### Answering agents

A question its own author answers gets the answer the author already had in
mind. So in autopilot the questions that Interview and Compare approaches would
put to the developer go to agents that did not write them.

1. Settle a question yourself only when the developer's words or a fact of the
   code settle it: what they wrote, what the code does today. Every other one
   goes out: a choice between options, a product rule, a default, what is in or
   out of the task, who gets it, and how it reaches users, such as the base
   branch or the order of a rollout.
2. At each point where brainstorm mode would ask, after the research and after
   the comparison of approaches, collect the open questions into one batch.
   Write each from the interview template, numbered, with the evidence you
   have, and mark it `technical` or `product`. A question about how to build it
   is technical; a question about what users, callers, or the team get is
   product. When a question rests on a service outside the repository, such as
   what a provider's API accepts or limits, read that service's documentation
   yourself before the batch goes out and put the facts in the packet, each
   with its page: the answering jobs have no network. Ask them to mark as
   unverified any answer about such a service that the packet does not cover.
   In one run four jobs answered about Cloudflare Turnstile from memory, and the
   checked facts came only later.
3. Technical questions go to the pool, each a read-only job with the same
   batch and packet. For Spike and Architectural work the pool is
   `repo-practice-review`, `best-practice-review`, `code-simplicity-review`, and
   `test-review`. For Bounded work it is `repo-practice-review` and
   `test-review`, plus `best-practice-review` when the repository has no clear
   pattern for the place the change touches, so that someone can judge the
   pattern itself; a run found three of four roles answering the same Bounded
   batch alike. Ask each to answer from its own
   side, to say `no view` for a question outside it, and to name any question
   the batch misses.
4. Product questions go to two read-only `developer-stand-in` jobs on different
   models, with the same batch and packet, neither shown the other's answers. Their packet
   holds what the developer would have: the ticket with its comments, the
   parent and neighbouring tickets, the developer's words in this chat, and
   their past decisions on similar tasks from the ticket records, past scopes,
   and notes that this chat can read. It has no tracker of its own, so put the
   text in the packet. Add the facts of the code each question rests on, such
   as what a datasource supports today, and ask the stand-ins to check every
   premise of a question against the code before they answer: a run's packet
   lacked them, and only one stand-in found them by itself.
5. For Bounded and Architectural work, add a challenger to the first batch: one
   `approach-planner` job in `Mode: fresh`, on the model of a hard decision. Its
   packet holds the goal, the class of the problem, the sibling tickets, and the hard
   constraints, and neither your approach nor your questions. Ask how it would reach
   the goal. When its approach acts at another place than yours, compare the two on the
   goal in Why this way, and put the choice into Needs from you when it could change
   the decision. The pool answers how to build what you chose; only this job asks
   whether to build that.
6. Weigh the answers against the evidence. A question is settled when the
   answers agree and rest on sources. Otherwise take your recommendation and
   put the question in Needs from you as "I took X; otherwise Y", with what each
   agent said. A stand-in answer marked as one the developer must see goes
   there too, however clear it is. Nothing waits for the developer: build the
   rest of the scope on the taken answer.
7. Redo the research a settled answer changes, and ask its new questions the
   same way. A question the agents name as missed goes into the next batch, to the
   agents it belongs to and not to those who raised it: a technical one to the pool, a
   product one to the stand-ins, with the first batch's settled answers in the packet as
   facts. In one run the agents of one kind raised two questions for the other kind,
   about the branch an anonymous visitor gets and the values of `user.role` for one,
   and the other kind never saw them.

Models, by question, with `--model`, `--effort`, and `--reason`:

| Question | Model |
| --- | --- |
| a fact the pool must look up | `claude-haiku-5-5` medium, through `--lookup medium` |
| a decision | `claude-sonnet-5-5` high |
| a decision that is novel, cross-layer, high-risk, or hard to validate | `claude-opus-5-5` high |
| every product question | two `developer-stand-in` jobs: one on its route, with no `--model` (Opus in Claude Code), one with `--model claude-sonnet-5-5 --effort high` (Sonnet) |

Every answering job runs on this agent's own vendor, so name no `--vendor`. Only when the user
writes `$cross-agent` (`/cross-agent` in Claude Code) do the pool and one stand-in, on
its route, run on the other agent, with `--vendor`; the other stand-in stays here on its
route. The developer asked for two stand-ins always on 2026-12-06: one model answering
for them alone settles a product question nobody checked. When the two stand-ins
answer a question differently, it always goes to Needs from you.

In the report, every decision in What has to be done and Needs from you says
who made it: the developer's words, the code, the pool, or the stand-in, and
How the brainstorm ran lists the answering jobs with model and effort.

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

## First-read check

You cannot read your own report as the developer will: you know what each line
stands for. So before the report goes to the developer, in both modes, have it
read by someone who knows nothing of the research.

Dispatch `first-read-check` with a packet that holds only the task in one line,
which is the ticket's title or the request, and the draft of the report exactly
as the developer will get it. Give it nothing else: no research, no scope file,
no word on what a term means. It runs on the model `dispatch` routes it to,
whatever the size of the task. It answers the developer's questions from the
text alone and returns the questions it could not answer, the names with no
explanation, the lines that say nothing, and what a reader would still ask.

Then fix the draft by Explaining:

- complete each answer it marked `partly` or `not answered`;
- explain, where it is first used, each name it lists, or cut the name;
- rewrite or cut each line it quotes;
- answer in the text each question it expects, when the answer helps to
  understand the task or to decide.

Fix by explaining the thing where it is used, never by adding a glossary or a
note. The check is there to remove the places where a reader stops, not to
grow the report: most fixes are a few words where a thing is first used. It
reads as a newcomer and may ask for more than the developer needs, so what a
finding is worth is your call. Add a sentence or more only where the reader
could not follow the mechanism or could not decide; leave out an answer that
changes nothing, such as the exact value of a constant or a case that cannot
happen in practice. What you cannot answer from the research goes to Not
checked. Run it once; run it again only when the report was rewritten in
large part. Its findings do not go into the report.

When the role cannot run, say so under How the brainstorm ran and send the
report without the check.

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
