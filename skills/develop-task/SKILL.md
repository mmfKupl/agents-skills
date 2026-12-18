---
name: develop-task
description: Implement one repository change end to end through the develop-task scheme - a plan or a fresh Scope, a contract, one worker session, the contract's checks, a review before the push, the pull request and its checks, and a report. Use whenever the user writes `$develop-task` / `/develop-task`, or asks to implement, fix, apply a chosen mockup variant, add tests/E2E, or push code changes on a ticket branch or PR (even without repeating the slash command). Not for read-only analysis or pure questions.
---

# Develop Task

One coherent change per run. `agent-dev` runs the scheme in
`skills/develop-task/scheme.yaml`; Python does every step it can, and this chat does
the steps only a chat can: the contract, the decision on the checks, the visual
evidence and the report. If the request is analysis only, do not start a run: answer
and ask whether to implement.

In Claude Code read [`references/claude-code.md`](references/claude-code.md) first; in
Antigravity read [`references/antigravity.md`](references/antigravity.md). When this
skill's `references/` holds a file named after the repository, read it before the
contract: it lists that repository's exceptions.

## How to run

```bash
agent-dev start <ticket | nothing> --workspace <repo> \
  [--size small|standard|hard|draft] [--vendor claude|gemini] [--tier-ceiling T2|T3|T4] \
  [--request-file <the request word for word>] [--notes-file <notes>]
agent-dev next <run folder>      # after writing what a chat step asked for
agent-dev status <run folder>    # each step, its state, tier and usage
agent-dev stop <run folder>      # stop a run and release its ticket and stands
agent-dev promote <run folder> [--size standard]   # a finished draft becomes a full run
```

The target is a ticket (or omitted for the current branch), never a pull request. A bare
number the developer writes is a ticket number, never a pull request: add the repository's
ticket prefix from the repository's own skill or this skill's reference for it, and ask
only when no prefix is known.

`start` and `next` run until a chat step, print its packet and exit 0; write the
artifacts it names, then run `agent-dev next`. Exit 3 means the run needs the developer:
its question is under `Needs from you` in the run's `report.md`; after the developer
answers, run `agent-dev next <run folder> --answer "<their answer>"` (or
`--answer-file <file>`), and every later step and agent reads it. Exit 1 means it failed;
`status` shows where.
If `start` prints a `chat model:` line, show it to the developer once in your reply and go on.

Never bypass the runner by hand-editing repository product code or running `git merge`,
`git commit`, or `git push` directly in this chat (not on a stop, not on a merge
conflict, and not at closeout): continue a stopped run with `agent-dev next --answer`
(editing `contract.yaml` only when the stop message itself asks for an `owned_paths` or
`verify` update), handle a conflict after sync with another `decision: sync`, and move a
draft forward with `agent-dev promote`. (`gh pr comment` remains allowed during `checks`
for repository slash commands.)

Sizes, from the request and the code it touches:

- `small`: one place, an obvious change, no plan.
- `standard`: the default; a plan by a reader on the other vendor unless a fresh Scope
  from brainstorm-task exists.
- `hard`: security, data, money, public contracts or several modules; a stronger plan,
  a stronger worker and two reviews, one on each vendor.
- `draft` (`$develop-task draft`, "быстрый прототип"): a quick PoC for the developer to
  look at — no review, no verifiers, no fix round, no checks wait, and no new tests;
  only the contract's existing build, lint, and typecheck checks run, and the pull
  request is a draft. `promote` turns it into a full run that reviews, fixes, and runs
  checks before marking the pull request ready.

## What the chat does

- **contract**: read the repository's rules first, then write `contract.yaml` and the
  pull request text; the packet says what goes in it. Our skill owns implement, verify,
  review and fix; everything that touches the remote and the tracker is done the way
  the repository's own rules say.
- **checks** (only when the contract has a `wait` command): read the command's output
  and answer `wait`, `fix`, `sync`, `done` or `stop`.
- **evidence** (only when the change is user-visible — from the contract, a nested
  review, or UI files in the diff): follow
  [`../visual-evidence/SKILL.md`](../visual-evidence/SKILL.md) on the preview or a local
  stand and write `evidence.md`.
- **closeout**: write `report.md` in the format below and do what the repository's rules
  require after the pull request is ready. The run copies the report to
  `.agent-reports/<date>-<ticket or two-word name>-develop.md`. Then give the short chat
  report.

At any chat step, when the run cannot go on without the developer, write the question to
the file the packet names instead. Ask only about a costly requirement, a conflict
between requirements or a real blocker; take the recommended option for the rest and say
so under `Needs from you`. Never ask for leave to do side actions: do the ones the
repository's rules require, such as the issues they say to file, and put the rest under
`Follow-ups` with ready-to-post text.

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
<numbered questions with options and recommendation; any minor requirement amendment made without asking; or none>

### Follow-ups
<out-of-scope items with ready-to-post text, one line each; or none>

### Final review
- **Verdict:** <verdict of the last review, or why skipped>
- **Fixed after the first review:** <one line per fix, or none>
- **Not fixed:** <items under Needs from you, disproved claims with proof, findings of the review of the fix; or none>

### Not checked
<0-4 lines, highest risk first: what may be broken, why it was not checked, and what would confirm it; or none. Nothing that passed goes here>

### Accepted risks
<unfixed edge cases with likelihood and rationale; or none>

### State
<completed | blocked | needs_user_input | stopped_by_user; clickable ticket link (`- **Ticket:** [<ID>](<url>)`) when tracked; PR URL and state; branch and git state; the lines the repository's rules require>

### Details
- **Checks:** <one line: the contract's checks and tests that were run, each with its result; CI is only in State>

<the run's size, vendor and the `agent-dev status` table; the plan or Scope it followed; contract changes; the review runs and their folders>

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
<verdict in one line; fixed items in short lines; how many stay and where in the file>

### State
<clickable ticket link when tracked; PR link and state, branch, checks; the lines the repository's rules require>

**Full report:** <clickable link to `.agent-reports/...-develop.md`>

### Suggestions
<workflow/tooling friction from this run, or none>
```
