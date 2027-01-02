---
name: review-task
description: "Deep read-only audit of an implemented task, ticket, branch, or diff: find credible risks, inspect tests, and run focused checks. Use only when the user writes `$review-task` (or `/review-task` in Claude Code and Antigravity) or asks for a deep review of an implementation. Not for implementing fixes."
---

# Review Task

A review finds what in a change would break, what it leaves unproven, and how it
could be smaller, and says so in a report the developer can act on without
rereading the code. Every claim of wrong behaviour in the report has been checked
by an agent that tried to disprove it.

## Runtime

In Claude Code read
[`../develop-task/references/claude-code.md`](../develop-task/references/claude-code.md)
first; in Antigravity (`ANTIGRAVITY_AGENT=1`) read
[`../develop-task/references/antigravity.md`](../develop-task/references/antigravity.md).
At entry follow [`../chat-title/SKILL.md`](../chat-title/SKILL.md) with the type
`review`. `D` means the report is written, not that the change has no findings.
When this skill's `references/` holds a file named after the repository, read it before
`start`: it lists that repository's exceptions.

- **Main-chat model check (interactive chat only — skip if `AGENT_WORKFLOW_INNER=1` or `AGENT_RUNNER_HEADLESS_CHAT=1`):** run `${CODEX_HOME:-$HOME/.codex}/tools/agent-runner/bin/agent-projects model-check review-task` once at entry, before `start`; if `fit != ok`, show its one-line `message` and stop before anything else: ask the developer whether to go on with this model or to wait while they switch it, and do nothing more until they answer. An answer they gave earlier in this chat stands, and after a switch the check runs again. The first packet of the run repeats the line; do not ask twice.

## How a review runs

The review is a scheme, [`scheme.yaml`](scheme.yaml), that the runner walks step by
step. Python does what needs no model (context, a checkout of the change, its tests),
this chat first makes a place where the change runs, for every job after it (the stand step),
a reviewer works in a disposable copy of the change, where it runs tests and probes and
reads the ticket and the pull request itself, and this chat writes the report at the last step.
When the reviewer says a user can see the change, this chat records it there
(the evidence step), a job watches the recording, and its claims are verified with the
rest. Start it from this chat:

```bash
${CODEX_HOME:-$HOME/.codex}/tools/agent-runner/bin/agent-review start <ticket|ref> \
  --workspace /absolute/repo [--size small|standard|hard] [--vendor claude|gemini|codex] \
  [--request-file F] [--ticket-file F] [--notes-file F] [--decisions-file F] [--checks-file F] [--cross] \
  [--pr <PR URL>]
```

- Launch at once: do not read the runner's sources or the scheme's step files before
  `start`, and leave `--vendor` out unless the user names a vendor; without `--vendor`, a
  single review starts on another vendor than this chat and moves to another one itself
  when a limit needs it, and verifiers run on another vendor than the reviewer when
  available (preferring a third vendor for local diffs).
- Size: leave `--size` out unless the user names one. The run then chooses it itself, after
  it has the diff: a cheap job reads the request and the diff and judges by what a mistake
  in this change would cost, never by how many lines it has. `small` is a review without
  the independent approach, for a narrow change whose mistake would be seen at once;
  `standard` adds the independent approach: beside the review, one job solves the request
  from the ticket alone, without the diff, the pull request description, or the notes, and
  then a second job turns each material difference the review missed into a claim; `hard`
  is for a change whose mistake would be costly or hard to see or undo. The report says
  which size the run chose and why. `--tier-ceiling T4` only when the user asks for the
  strongest model.
- Without a target the current local diff is reviewed against the base branch.
- The target is a ticket (or a git ref), never a pull request. A bare number the
  developer writes is a ticket number, never a pull request: add the repository's ticket
  prefix from the repository's own skill or this skill's reference for it before calling
  `start`, and ask only when no prefix is known.
- With a ticket as the target the run reviews the ticket's open pull request: it looks
  for the ticket id in the branch names, then in the titles. A run that a project's trigger
  starts gets with `--pr` the one the ticket names, an attachment or else a link in its
  description (closed ones linked there do not count), and the clone of its repository. The repository says where
  its tickets' pull requests are (its own skill or this skill's reference for it). When
  the run cannot find the pull request, or finds several, pass its full URL with
  `--pr <URL>`; the ticket stays the run's target. When the pull request lives in
  another repository than the workspace, find a local clone of that repository and pass
  it as `--workspace`; when there is none, clone it, and ask the developer only when the
  clone fails.
- For ticket reviews, separate the inputs clearly:
  - `--request-file`: requirements only (problem, goal, acceptance requirements, and
    requirement comments). It goes to `review`, `verify`, and the blind `approach`;
    leave out `## Solution`, implementation summaries, companion PR links, author
    explanations, and earlier `### Findings`.
  - `--ticket-file`: the raw saved ticket text and comments (kept in a file on disk for
    jobs without tracker access rather than inlined into the prompt; never sent to
    `approach`).
  - `--notes-file`: author explanations, links to other pull requests of the ticket,
    implementation comments, and earlier review history framed as history to check
    (`review` and `verify` only; never sent to `approach`).
  - `--decisions-file`: settled owner decisions or accepted risks only (never sent to
    `approach`; judging jobs do not read the local ticket record).
- A ticket can have several pull requests, in its attachments and in links in its
  description, often in different repositories. They are one task: review all of them
  without asking which. Start one run per pull request, each with `--pr <URL>`, a
  `--request-file` naming the ticket requirements, and a `--notes-file` naming the
  other pull requests, so that each review checks its part against the rest. Then give
  one answer covering all of them.
- `--decisions-file` holds only what the owner of the task already decided or accepted
  as a risk, not the author's own explanations, which go in `--notes-file`;
  the review names those as decided and does not reopen them. A finding that an
  earlier post-findings comment lists as not posted, with the reason, is such a line.
- `--cross` runs two full reviews, one per vendor, and a chat that compares them; it
  is what the cross-review skill starts.

The command prints the run folder and, when it reaches the evidence or the report step, the packet
for this chat: the step text, the files to read, and the command that continues the
run (`agent-review next <run folder>`). Write the artifact, run that command, and
repeat while it prints a packet. `agent-review status <run folder>` shows the steps.
When the run stops (exit 3), its question is in `report.md` under `Needs from you`.
Decide by yourself only when one option meets every written requirement of the ticket and
the Scope and its cost is small — or when this chat repaired an environment failure without
changing the task (for example, a missing file of the tooling) — pass it with
`agent-review next <run folder> --chat-decision "<decision>"` (or `--chat-decision-file <file>`),
tell the developer in your next message, and list every such decision under `### Needs from you`
starting with `Decided without you:` in both `report.md` and the chat reply. A chat decision
never changes a verdict or dismisses a finding (only a verifier gives verdicts); put open
product choices in `report.md` under `Needs from you`. Ask the developer and continue with
`agent-review next <run folder> --answer "<their answer>"` (or `--answer-file <file>`) when
requirements contradict each other, when the choice is costly, or when it changes what the
ticket asks for. Never use `--answer` for this chat's own decision, and never put a design
question to the developer while the run is still working on the step that will answer it. A
run started before this change continues on its older version, which does not know
`--chat-decision`; there the chat asks the developer as before.

When a usage limit leaves the chosen vendor below its 15% reserve, the run moves to
another vendor with enough left, else to the chat's own vendor in a clean session, or, for
the second review of a pair, to a lower model of the first one's vendor. Verifiers also
run on another vendor than the one that raised the claims when available. The report says so in Details; never hide it.

## What this chat does at the report step

The jobs are done: a reviewer listed claims, an independent approach was compared
with the change, and a verifier tried to disprove every claim. The run hands this
chat the verified blocks (`findings-blocks.md`) and the run's files. This chat:

- places every verified block with its claim id: each card under `### Findings`, each
  confirmed cut and test claim under `### Simpler code and tests`, each `needs_a_decision` line under
  `### Needs from you`, each older problem and dropped claim under `### Details`, each
  `could_not_check` line under `### Not checked`. The main chat never drops, merges away, or
  softens a reviewer's finding itself, and the verdict is never milder than the blocks
  give; the run refuses a report that does;
- runs what the jobs could not: the change's own tests when no run of them on this
  head is readable, a look at the rendered UI, a check that needs a stand, a preview,
  credentials, or a network. A defect that a failed Playwright assertion reproduces
  here is a finding; any other new claim of wrong behaviour goes to Needs from you as
  unverified;
- writes the three sections a reader uses to remember the task (unless the report is
  for develop-task), and Simpler code and tests from the confirmed cuts;
- searches the tracker, when this chat has its tools, for a ticket that already covers
  each confirmed finding and each older problem, and names it in the item. Never write
  that no ticket exists without that search.

Stay read-only: no product code fixes, no commits, pushes, PR edits, or tracker
updates (except the preview-start comments allowed by the repository reference at the
stand and evidence steps). Ask before anything expensive, destructive, or externally mutating,
except a run of the change's own tests.

## What this chat does at the stand step

Follow `steps/stand.md`. The pull request's preview is the default: wait while it is being
built, and bring it up again when it is not active or serves another change. Take a local
stand of `checkout/` when the preview did not come up, or cannot give the condition the
change needs, such as a server setting or a failing dependency. This is never a question to the developer: without a place write `none` with the
reason. Name there the tests of the change that need Docker, so that the run runs them.
The run gives a stand back at its end.

## What this chat does at the evidence step

When the reviewer marks the change as one a user can see, or names a scenario to run in its
warnings (`Scenario:`), the run stops at `evidence` before the verifiers. Follow `steps/evidence.md`,
[`../visual-evidence/SKILL.md`](../visual-evidence/SKILL.md), and the repository
reference: list the successful and failing cases of every changed surface before recording, use or wait for/trigger the PR preview in Python via `agent-review wait-preview`,
and use a local stand from `checkout/`, the one of the stand step when there is one, for a
scenario the preview cannot show; `evidence.yaml` and the report say which ran where and why. Walk scenarios with Playwright assertions (also when the author
attached media), reaching each new control on a fresh load and after in-app navigation,
save media under `evidence/`, write `evidence.yaml`, and leave the place running for the verifiers. Skipping is
allowed only when unreachable and blocks `ready`. Media stay local: no uploads, ticket
edits, or other comments. Left out for develop-task, the second run of a pair, and reused
reviews.

Then a cheap job looks at the recording's frames and screenshots against the request and
the expected states, not at timing or animation, and returns what differs as claims
with the moment they show at; the verifiers check them on those frames, and one that repeats
a claim of the review is checked with that claim, under one verdict. The job also
reports what the recording lacks; for a confirmed gap the run asks this chat once to
record again (`missing-from-recording.md`), and what is still missing goes under
`Not checked`, without `ready`. At the report
step, this chat may re-check such a claim live on the run's place; a failing
Playwright assertion is noted on the claim's line, and no re-check moves a claim out of
the section its verdict gives it.

## Tests of the change

A test the change adds or changes needs a passed run on the head that you can read:
a check of the pull request that runs its suite and passed on that head (the repository's reference says which check runs what), a recorded run with command, commit, and result, or your
own run. A green job that does not run it, or a sentence that it passed, is not such a
run. `tests.md` in the run folder gives one line per command the run was given, with
the path of its full output, the first failure whole, and the pull request's checks in
CI with the head they ran on. In a review nested in `develop-task`, when a clean-checkout
passed result for the same commit, command list, and environment is reused from a sibling
review, `tests.md` says so and names where it came from, with the full
output copied into `tests-output/`; standalone reviews and both runs of a `--cross` pair
always run their commands fresh. A nested review runs its commands beside its reviewer, who
does not wait for them; a command that does not pass is a claim of the run, checked like the
reviewer's. A suite that passed in CI on the reviewed head is not run
again: name it on the Checks line in Details with the job and its result. When you find no run,
run the test alone, by file or name, in the background while you write; a failure of the code or the test is a candidate, a failure of the environment
is retried once. When a run is impossible, say under Not checked what you tried, the
error, and what would make it possible. A validation bar in the requirements, such as
`10/10 focused reruns`, is part of the contract: meet it, or report what blocked it.

## Output

Write the report from this template. Keep every heading and field in this order and
write `none` where a section has nothing. The findings come first and the verdict
last, so that the developer reads what to do before the conclusion. When the request
says `For: develop-task`, omit the three explanatory PR sections (`What this PR does`,
`Why it is needed`, and `How it works`) and their rule, and start directly with
`### Findings`: the run that reads the report wrote the change, and every line of it
is read in full there. Keep the headings and field names in English exactly as written,
whatever language the text under them is in. Before sending, check that no heading or
field is missing.

```markdown
### What this PR does
<what a user or a caller sees: how it was and how it is now, with one real example>

### Why it is needed
<the problem or request behind it, and who ran into it>

### How it works
<the path in order: what starts it, what the code now does at each step, and where the result ends up>

**Not obvious:** <what a reader would not guess: a constraint, an order, a special case, a trade-off; or none>

---

### Findings
#### <P0 | P1 | P2 | P3> [<claim id, such as F1>] — <what goes wrong, in plain words>
- **Also found by** — <only on a card that stands for several claims: the other claims' ids and who found them>
- **What happens** — <the steps or input, what the user or caller gets, and what they should get>
- **Why it matters** — <who is affected and how badly>
- **Where and since when** — <file and line; new in this PR, older and made reachable or worse by it, or older and stops a named requirement from holding; for a claim the watch job found, seen in the recording at `<video> @ mm:ss`>
- **How it was confirmed** — <the check that was run and its result; or the code path that was traced, and why no check was run>
- **Fix direction** — <one or two sentences, not a full plan unless asked; when the fix is the developer's choice, each option with what it costs and what it leaves, and which one you recommend>

### Simpler code and tests
- **Code:** <each place the change can be smaller or simpler, with its claim id: file and line, what to delete, merge, inline, or replace with which existing helper, and about how many lines go; or none>
- **Tests:** <each added test that is duplicate, brittle, tied to the implementation, or would pass if the changed code did nothing, and each requested behavior no test proves, with its claim id: file and line, and what to do; or none>

### Visual evidence
<each video of the change in the running build with the scenario it shows, each screenshot, each as a clickable link to the file as the global rules say, and each finding seen in the recording with its `<video> @ mm:ss`; or `none: <why>`, such as "none: no UI change" or the reason the recording was skipped>

### Needs from you
<nothing, or each decision no finding card carries, as a numbered question: what the code does, the options, and a recommendation that a plain "yes" accepts; a choice of how to fix a finding names its card by id, such as [F1], and gives only the options in a few words each and the recommendation>

---

### Not checked
<0-4 lines, highest risk first: what may be broken, why it was not checked, and what would confirm it; each `could_not_check` claim by its id; or none. Nothing that passed goes here>

### Details
- **Checks:** <one line: what was run in this review and what passed in CI on this head, with the job, each with its result>
- **Dropped claims:** <each rejected claim by its id and what rejected it: a verifier and its reason, or your own check with the command and its output; one item each>
- **Older problems:** <each confirmed problem that was there before this PR, by its id and where, one line each; follow-ups only>
- **How the review ran:** <this chat and each agent used, formatted as `<tier> <effort> (<exact model id>)` for the vendor that ran, or the manual fallback; a job that stopped at its limit; how often the reviewer's history was compacted, also when 0, or that it is not known; warnings of the environment and the tools, including the run's `The harness:` lines>

### Suggestions
<each thing this review showed could be better in this skill, the repository's instructions, or its checks: what happened, what to change, and where; or none>

---

### Verdict
<ready | ready after fixes | not ready | cannot tell>: <the reason and the remaining risk, in one sentence>

**Ticket:** <[ID](ticket url), or none> · **PR:** <[#number](PR url), or the branch> · **Head:** <[short commit](commit url on the PR's host), or the short commit when there is no remote> · **Findings:** <count by priority, such as 1 P1, 2 P2; or none> · **Needs from you:** <number of questions>
```

The ticket, the PR and the head in the verdict line are links, in the report and in the chat.

When a review job stopped at its context limit and left items in `not_read`, returned
status `checkpoint`, or returned no valid answer with `not_read`, the run puts a
`> Partial review: ...` line above the report (listing only `not_read` when the field is
present; without the field, listing the job's warnings, or saying the job did not list
what it skipped), forbids verdict `ready` (use `cannot tell`, `ready after fixes`, or
`not ready`), and refuses a Verdict that does not say `partial review: not read <what>`.
When a stopped job finished with status `completed` and an empty `not_read`, the review is
whole: no partial mark, ordinary verdict rules, warnings stay warnings, and Details notes
that it was asked to finish or cut off at its context limit.

A reviewer whose context fills up goes on after its CLI compacts its history, and that
alone changes nothing above. Only after two compactions, when the context has filled again,
is it asked to finish or stopped, which is the context limit of the paragraph before this
one.

The reply in the chat has the same sections in the same order, except that `Details`
and `Suggestions` give way to one line with the path of `report.md`.

Every verified claim keeps its id (`F1`, `F2`, …) wherever it is placed, and a card
keeps the priority the verifier left it. Titles and text may be rewritten in the
developer's language; the run finds each claim by its id, its priority, and its
section, and refuses a report that drops one.

Suggestions are only for friction this review showed in the workflow and the tooling: a
command or context that was hard to find, an instruction that was wrong or stale, a
mistake a check could have caught, or a correction the user says they have given
before. A `The harness:` line goes in Details, not here. Remarks about the reviewed change stay in Findings and in Simpler code and
tests. Prefer a lint rule, type, test, or CI check; propose a written rule only when no
tool could catch it. Trace each to a specific moment of this review and change nothing
yourself.
[`../develop-task/references/suggestions.md`](../develop-task/references/suggestions.md)
has the full rules.

Needs from you and Findings never tell the same thing twice. When the developer has
to choose how to fix a finding, the finding keeps what happens, the evidence, and each
option with its cost under Fix direction; the question names the card by its id and
gives only the options in a few words and the recommendation. For example: "How to
fix [F1]: (a) go back to 8 actions and 32 in the queue; (b) keep 64 and admit actions
by the size of their data. I recommend (a); the card says why." A decision that is no finding, such as an open
requirement, is told in full under Needs from you. Never ask whether to post the review:
the developer asks for that when they want it.

Severity is `P0` critical, `P1` blocks the merge, `P2` should be fixed, or `P3`
minor; order findings by it. The verdict follows from them: `not ready` with any
`P0` or `P1`, `ready after fixes` with `P2` findings and nothing higher, `ready`
with no findings or only `P3` (never on a partial review), and `cannot tell` when a missing requirement, a partial review, or an
unchecked risk decides the answer. With no findings, write `none` under Findings
and still fill in the other sections. Simpler code and tests does not enter the
verdict, except a test claim at `P2` or higher: it keeps that priority only when the
verifier made the breaking change it names and every test still passed. A deviation
the author named in the pull request or the ticket goes to Needs from you as a question
for the owner, not to Findings.

The first three sections are what the developer reads to remember the task, so
write them for someone who knows the product but has not seen this code and does
not remember the ticket:

- Start from what a user or caller could not do, or saw, before the change, then
  what they see now. Give one example with real values: a screen, a request, a
  setting.
- In How it works, walk the path once, in order. Name at most the three or four
  places in the code that matter, and say what each does before giving its name.
- Under Not obvious, put what would surprise a careful reader. If nothing would,
  write `none` rather than restating the summary.
- Use the words of the ticket and the UI. Explain any other term in the same
  sentence, with no internal IDs, file lists, or review jargon.
- Cut a sentence that would fit a report about another PR.

Base these sections on the diff, ticket, and PR; label anything undocumented as an
inference, and do not invent product intent.
