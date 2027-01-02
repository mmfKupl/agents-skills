---
name: cross-review
description: "Review a ticket, a branch, or a diff twice at once, by Claude and by Antigravity, as two independent reviews, and then analyse the two. Use only when the user writes `$cross-review` or `/cross-review`, or asks for a double review, such as «двойное ревью», «2 ревью», or «ревью от кодекса и от клода»."
---

# Cross Review

In a project chat or manual fallback, run `${CODEX_HOME:-$HOME/.codex}/tools/agent-runner/bin/agent-projects model-check cross-review`; if `fit != ok`, show its one-line `message` and stop: ask the developer whether to go on with this model or to wait while they switch it, and do nothing more until they answer.

Two families of models miss different things, so the developer often wants both to
review a change. Two reviews help only when neither saw the other: both start at once,
and neither prompt names the other review. Each files its own report. When both are in,
an analysis reads both and gives its own view: in a project, a run of its own, so that
the project chat stays short; anywhere else, the chat where the developer asked.

The pair is the model a review usually gets and its peer on the other agent, at the
same effort: `claude-opus-5-6` and `gemini-4-neon` at `high`, unless a trigger on this
machine gives `$review-task` another. A model the developer names runs with its peer;
peers pair as in
[`../develop-task/references/claude-code.md`](../develop-task/references/claude-code.md).
Never pick a stronger model yourself: the developer asks for one when they want it.

The other agent is Antigravity, Google's `agy` command line (`gemini`). A pair with
Codex is untested, and the tracker is not connected there: when the developer asks for it,
such as «ревью от кодекса и от клода», say so and run the pair on Claude and Antigravity.

The target is a ticket (or a git ref), never a pull request. A bare number the developer
writes is a ticket number, never a pull request: add the repository's ticket prefix from
the repository's own skill or this skill's or `review-task`'s reference for it, and ask
only when no prefix is known.

## In a project chat

When this chat is a project's chat, the one that `$project-master` runs, the two
reviews are one step of the project: queue them as a pair.

```bash
agent-projects watch add <project> <ticket> --pair --title "<the ticket's title>" \
  --url "<the ticket's address>" <<'EOF'
$review-task <ticket>
EOF
```

Put the developer's own words about the review, unchanged, on the lines below the skill
call. Pass `--model` and `--effort` only when the developer named them. The answer
has two events and two lines under `say`, one for each review: show both, and start
the background command for each, as `$project-master` says under "Showing work that is
going".

Nothing else is yours to do, and do not read the reports. When both reviews are in, the
watching script starts the analysis as a run of its own, at `T2 medium` (routed via the
machine's `vendor_order`: Sonnet / Helium). The
news shows the ticket and its title, then a line for each review, the worse verdict
first, each with the model that ran it and its own questions, then a line for the
analysis. The phone hears of it once, when the analysis is in.

## In any other chat

A pair is two full review-task scheme runs, one per vendor, each with its own reviewer
and its own verifier, and then a run that compares the two reports. Start all of it with
one command:

```bash
${CODEX_HOME:-$HOME/.codex}/tools/agent-runner/bin/agent-review start <ticket|ref> \
  --workspace /absolute/repository --size <small|standard|hard> --cross [--no-analysis] \
  [--pr <PR URL>]
```

With a ticket as the target, find its pull request as review-task says: when the run
cannot find it, pass `--pr <URL>`; when it lives in another repository, pass a local
clone of that repository as `--workspace`. Both runs of the pair get the same `--pr`.
A ticket with several pull requests gets a pair per pull request, without asking which.

The two runs go in parallel (Claude first, then Antigravity) and neither sees the other.
To start the two runs yourself, give each `agent-review start` its own
`--pair-role primary` or `--pair-role secondary` and `--no-analysis`, and run the
analysis below once both are in.

When the second vendor is below its 15% usage reserve, the second run goes on the first
vendor on a different model that is not higher than the first run's (first on Opus,
second on Sonnet), and the run and the report say so; never silently. The command
prints the run folder and the path of the joined report; read it and present it in the
developer's language. It exits 0 only when both reviews finished; with one, the report says
which is missing, and it is no double review. `--no-analysis` skips the comparing run.

## Analysis

When invoked with `analyze` (by `agent-review --cross`, or by a project, once both reviews are in), the prompt is
`$cross-review analyze <ticket>` (or `/cross-review analyze <ticket>`) with the reports of the reviews. The runner
starts that run in a disposable copy of the repository the reviews read, at the commit they read, and the prompt
names both; a pair that reviewed uncommitted local changes has no copy, and the run reads the checkout as it is.
Never run `git checkout` inside a shared repository checkout. The copy is deleted when the run ends: name a file of
the repository by its path from the repository root, or link it on its host at that commit, never into the folder the
run works in. The run writes the answer by the template under
"Output" and, when running under `$project-scope`, files it with the kind `analysis`.

The two reports may also come from two models of one agent, when a trigger gave its
review a `second` model: the analysis is the same, and each review is named by its
model.

Read both reports. Each gives its verdict in its last section, `### Verdict`, and
names each finding by an id, such as `[F1]`; name a finding by its review and its id,
such as "Antigravity [F2]", and never retell a card. Check against the code each point
where they part: a finding that only one raised, a finding that one disproved, or verdicts that
differ. Run a check yourself when a few minutes settle it; otherwise say what would.
Do not retell the reports, and do not repeat their questions: the developer opens a
report for them.

## Output

One template, for the run that analyses and for a chat that presents the result of a
pair; in a project chat, show the news as it is instead. Write in the developer's
language, keep the headings in English, and keep the sections from `Verdict` to
`Needs from you` to about fifteen lines.

```markdown
### Reviews
<a line for each review that gave a report, the worse verdict first: its agent, its model as `<tier> <effort> (<exact model id>)`, its verdict, and the path of its report; copy the model and the path as the prompt or the run names them>

### Verdict
<ready | ready after fixes | not ready | cannot tell>: <what you would do with the change, such as "fix the P2 from the Antigravity review, then merge">

### Where they agree
<one or two lines>

### Where they part
<each point: who is right and why, with the file and line or the check you ran; when neither is right, say so>

### Needs from you
<nothing, or a decision neither review asks and the developer must make, as a numbered question with a recommendation>

### Not started
<each review that could not start, and why; or none>

### Suggestions
<what this run showed could be better in this skill, the repository's instructions, or its checks, as [`../develop-task/references/suggestions.md`](../develop-task/references/suggestions.md) says; or none>
```
