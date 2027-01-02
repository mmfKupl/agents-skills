---
name: develop-task
description: Implement one repository change end to end through the develop-task scheme - a Scope, a contract, one worker session, the contract's checks, independent reviews before the push, the pull request and its checks, and a report. Use whenever the user writes `$develop-task` / `/develop-task`, or asks to implement, fix, apply a chosen mockup variant, add tests/E2E, or push code changes on a ticket branch or PR (even without repeating the slash command). Not for read-only analysis or pure questions.
---

# Develop Task

One coherent change per run. `agent-dev` runs the scheme in
`skills/develop-task/scheme.yaml`; Python does every step it can, and this chat does
the steps only a chat can: the Scope when there is none, the contract, the walk of the scenarios on the pushed
change, the decision on the checks and the report. If the request is analysis only, do not start a run: answer
and ask whether to implement.

In Claude Code read [`references/claude-code.md`](references/claude-code.md) first; in
Antigravity read [`references/antigravity.md`](references/antigravity.md). When this
skill's `references/` holds a file named after the repository, or one whose first lines
name the repository or the prefix of its tickets, read it before the contract: it lists
that repository's exceptions.

## How to run

- **Main-chat model check (interactive chat only — skip if `AGENT_WORKFLOW_INNER=1` or `AGENT_RUNNER_HEADLESS_CHAT=1`):** run `${CODEX_HOME:-$HOME/.codex}/tools/agent-runner/bin/agent-projects model-check develop-task` once at entry, before `start`; if `fit != ok`, show its one-line `message` and stop before anything else: ask the developer whether to go on with this model or to wait while they switch it, and do nothing more until they answer. An answer they gave earlier in this chat stands, and after a switch the check runs again. Without a Scope this chat writes it first, so before `start` a T3 chat fits; the first packet of the run knows whether there is one and may bring a line of its own. Ask about a line only once.

```bash
agent-dev start <ticket | nothing> --workspace <repo> \
  [--size small|standard|hard|draft] [--vendor claude|gemini|codex] [--tier-ceiling T2|T3|T4] \
  [--request-file <the request word for word>] [--notes-file <notes>]
agent-dev next <run folder>      # after writing what a chat step asked for
agent-dev next <run folder> --answer "<text>" | --answer-file <file>                 # developer's reply
agent-dev next <run folder> --chat-decision "<text>" | --chat-decision-file <file>   # chat's own decision
agent-dev status <run folder>    # each step, its state, tier and usage
agent-dev stop <run folder>      # stop a run and release its ticket and stands
agent-dev promote <run folder> [--size standard]   # a finished draft becomes a full run
```

The target is a ticket (or omitted for the current branch), never a pull request. A bare
number the developer writes is a ticket number, never a pull request: add the repository's
ticket prefix from the repository's own skill or this skill's reference for it, and ask
only when no prefix is known.

`start` and `next` run until a chat step, print its packet and exit 0; write the
artifacts it names, then run `agent-dev next`. Exit 3 means the run stopped with a
question under `Needs from you` in the run's `report.md`; for a run with a ticket the
output says what the ticket has to show then. Continue with
`--answer` / `--answer-file` only for what the developer themselves replied, or with
`--chat-decision` / `--chat-decision-file` when this chat may decide by itself under the
rule below; every later step and agent reads them under separate headings. Exit 1 means
it failed; `status` shows where.

When the final check stopped with something open, the answer also says what follows. Under the
developer's words add, as you read them, one line each. Write each alone, from the start of its line, without the list
mark and the backticks shown here. A line the run would not follow is refused:

- `next: record`: record the scenarios again and check again, when the developer asks to record. Only for a change that
  was walked, and not with `next: leave <id>`.
- No `next:` line, also when the developer says that the cause is gone: check again; the scenarios are walked again
  only when the walk was skipped, lacks a case or showed something.
- `next: skip walk`: go on without the walk; nothing is pushed. Only for an open walk, and not with `next: record`.
- `next: fix`: the run makes one more fix and pushes it, with no walk before it. Only when a finding or a red check
  stays open after the other lines.
- `next: leave <id>`: close that finding for the rest of the run, as the question names it.

Never bypass the runner by hand-editing product code or running `git merge`/`commit`/`push`
in chat: continue a stopped run with `agent-dev next --answer` or `--chat-decision`
(edit `contract.yaml` only when the stop asks; never edit `scope.md` without the
developer's approval), handle a conflict after sync with another
`decision: sync`, and move a draft forward with `agent-dev promote`.

Sizes, from the request and the code it touches:

- `small`: one place, an obvious change; a missing Scope is made in brainstorm-task's
  short form.
- `standard`: the default.
- `hard`: security, data, money, public contracts or several modules; a stronger worker
  and a third review, on the chat's own vendor.
- `draft` (`$develop-task draft`, "быстрый прототип"): a quick PoC — no Scope, review, verifiers,
  fix round, checks wait, or new tests; only the contract's build/lint/typecheck checks
  run and the PR stays draft. `promote` runs review, fixes, and checks before marking ready.

Every size but `draft` works from a Scope and gets two full reviews, each on another
vendor than the chat's. When a vendor is short of its limit the run moves its review
and marks that in the report; when no review can run, nothing is pushed.

## What the chat does

- **scope** (only when the run found no Scope of the ticket on this machine): save the one
  the ticket holds, or run brainstorm-task in autopilot in this chat, and go on by
  yourself; the packet says how.
- **contract**: read the repository's rules first, bring the ticket to the state they give
  for the start of work, then write `contract.yaml` and the pull request text; the packet
  says what goes in it. Our skill owns implement, verify,
  review and fix; everything that touches the remote and the tracker is done the way
  the repository's own rules say.
- **final-check**, after the push and while the pull request's checks run. The run asks for
  one thing at a time, in this order:
  - the place where the pushed head runs, `stand.yaml`: the pull request's preview by default,
    a local stand when the preview cannot do what a scenario needs or did not come up;
  - the walk of the scenarios on it, `evidence.yaml`, when the change is visible to a user or a
    review named a `Scenario:` it could not reach; follow
    [`../visual-evidence/SKILL.md`](../visual-evidence/SKILL.md);
  - with a `wait` command in the contract, what its output means: `wait`, `fix`, `sync`,
    `done` or `stop`.

  What the walk, the checks of the fix and the pull request's checks find goes into one fix,
  a push and the same final check again; a cut that a review of a fix confirms goes into it like
  any other. When the check of a fix leaves a finding to fix and a push is left, the fix starts at once: that head is not
  walked, its checks are not waited for, and what is red by then goes into the same fix. A head the run did not push, such
  as a commit made by hand, gets a round of its own before anything is handed over. After three pushes of code whatever is
  still open is a question to the developer,
  except when only cuts are open: they go to the report with the reason. The ticket is handed
  over only after such a final check.
- **closeout**: write `report.md` in the format below and do what the repository's rules
  require after the pull request is ready. The run copies the report to
  `.agent-reports/<date>-<ticket or two-word name>-develop.md`. Then give the short chat
  report.

## When to decide without asking, and when to stop

- **Decide by yourself** when one option meets every written requirement of the ticket and
  the Scope and its cost is small — and also when this chat repaired an environment failure
  without changing the task (for example, a missing file of the tooling). On an exit 3 stop,
  pass the decision with `--chat-decision` (or `--chat-decision-file`), tell the developer
  in your next message, and list every such decision under `### Needs from you` starting
  with `Decided without you:` in both `report.md` and the chat reply. After repairing an
  environment failure with nothing else decided (for example during a fix stop while a
  confirmed `P0`–`P2` finding is open, where `--chat-decision` is refused), run plain
  `agent-dev next <run folder>` and tell the developer in your next message.
- **Ask the developer** (stop, put the question in visible text, and continue with
  `--answer` / `--answer-file` after they reply) when requirements contradict each other,
  when the choice is costly, when it changes what the ticket asks for, or when a confirmed
  `P0`–`P2` finding would be left unfixed (or a push/fix limit is reached). A run started
  before this change continues on its older version, which does not know `--chat-decision`;
  there the chat asks the developer as before.
- **Never use `--answer` for this chat's own decision.** `--answer` is strictly for what
  the developer replied. Never use `--chat-decision` to dismiss a confirmed `P0`–`P2`
  finding or to rewrite `scope.md`.
- **Never put a design question to the developer while the run is still working on the
  step that will answer it.** While `start` or `next` is running in the background, answer
  check-ins with plain status and elapsed time only; do not read partial `findings.yaml`
  or in-progress job outputs to ask early.

At any chat step, when the run cannot go on without the developer, write the question to
the file the packet names instead. Whenever the run waits for the developer, after an exit 3
or after a question this chat wrote itself, the ticket shows it, the way the repository's
rules say, and shows work again before the run continues.

Never ask for leave to do side actions: do the ones the repository's rules require, such as
the issues they say to file, and put the rest under `Follow-ups` with ready-to-post text.

Keep the chat title per [`../chat-title/SKILL.md`](../chat-title/SKILL.md) with type
`develop`.

## Report Format

**Full report (file):**

```markdown
### What changed
<how it was and how it is now, as the user or caller sees it, with one real example; for a bug, the cause in 1–2 sentences>

### How to see it
<links to posted video, screenshots, and Storybook stories, or why none>

### Needs from you
<numbered questions with options and recommendation; each chat decision prefixed with `Decided without you:`; or none>

### Follow-ups
<out-of-scope items with ready-to-post text, one line each; or none>

### Final review
- **Verdict:** <the run's line from `final-review.md` and nothing else, such as `open: 5 P2 (2 defects, 3 tests), 1 P3 (1 cut)`; for a run without a review, why it had none>
- **Fixed after the first review:** <one line per fix, or none>
- **Not fixed:** <one entry per row of `not-fixed.yaml`: its full id such as `review-2/F3`, severity, title as the review wrote it, place and why; then items under Needs from you and disproved claims with proof; or none>

### Not checked
<0-4 lines, highest risk first: what may be broken, why it was not checked, and what would confirm it; or none. Nothing that passed goes here>

### Accepted risks
<unfixed edge cases with likelihood and rationale; or none>

### State
<completed | blocked | needs_user_input | stopped_by_user; clickable ticket link (`- **Ticket:** [<ID>](<url>)`) and `- **Tracker:** <what the ticket shows after the closeout>` when tracked; PR URL and state; branch and git state; the lines the repository's rules require>

### Details
- **Checks:** <one line: the contract's checks and tests that were run, each with its result; CI is only in State>

<the run's size, vendor and the `agent-dev status` table; the Scope it followed; contract changes; the review runs and their folders>

### Suggestions
<workflow/tooling friction from this run per `references/suggestions.md`, or none>
```

**Short chat report (about one screen, in the developer's language):**

```markdown
### What changed
<2–3 sentences with one real example>

### Needs from you
<merged numbered list with options and recommendation, or none>

### Follow-ups
<one line each, or none; full texts in report file>

### Final review
<the same verdict line as the full report first; fixed items in short lines; each item not fixed with its full id, severity and title>

### State
<clickable ticket link and the `- **Tracker:**` line when tracked; PR link and state, branch, checks; the lines the repository's rules require>

**Full report:** <clickable link to `.agent-reports/...-develop.md`>

### Suggestions
<workflow/tooling friction from this run, or none>
```
