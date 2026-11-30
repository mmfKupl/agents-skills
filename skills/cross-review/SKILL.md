---
name: cross-review
description: "Review a ticket, a pull request, or a diff twice at once, by Claude and by Codex, as two independent reviews, and then give this chat's analysis of the two. Use only when the user writes `$cross-review` or `/cross-review`, or asks for a double review, such as «двойное ревью», «2 ревью», or «ревью от кодекса и от клода»."
---

# Cross Review

Two families of models miss different things, so the developer often wants both to
review a change. Two reviews help only when neither saw the other: both start at once,
and neither prompt names the other review. Each files its own report. When both are in,
this chat, the one where the developer asked, reads both and gives its own view.

The pair is the model a review usually gets and its peer on the other agent, at the
same effort: `claude-opus-5-5` and `gpt-6.2-sol` at `high`, unless a trigger on this
machine gives `$review-task` another. A model the developer names runs with its peer;
peers pair as in
[`../develop-task/references/claude-code.md`](../develop-task/references/claude-code.md).
Never pick a stronger model yourself: the developer asks for one when they want it.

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

The news shows the pair as a line for each review, the worse verdict first, each with
the model that ran it and its own questions. The phone hears of it once, when both are
in. Then the part for the chat asks for the analysis below.

## In any other chat

Start the two reviews with two commands at once, in the background: runner chats, the
same kind of run that a project's watching script starts, not subagents of this chat.
Through `agent-runner`
([`../develop-task/references/agent-runner.md`](../develop-task/references/agent-runner.md)):

```bash
agent-run-manifest chat --workspace /absolute/repository --model claude-opus-5-5 --effort high \
  --access no_writes --prompt-file /absolute/claude-prompt.md
agent-run-manifest chat --workspace /absolute/repository --model gpt-6.2-sol --effort high \
  --access no_writes --prompt-file /absolute/codex-prompt.md
```

`--access no_writes` is the level a project gives its reviews. Nobody is there to
approve a command, so without a level every command that the settings do not already
allow is refused; with it the review may run anything on the machine but write nothing
to GitHub or Linear.

Each prompt is the review command and its target alone, `/review-task <target>` for
Claude and `$review-task <target>` for Codex, with the developer's own words below it.
Do not review here meanwhile, and do not pass one review's findings to the other. Each
answer gives the chat's last message, its report.

Before you start, check that both command lines answer (`claude --version` and
`codex --version`). When one is missing or not logged in, stop and ask; never run that
review here instead.

## Analysis

Once both reports are in, read both, and check against the code each point where they
part: a finding that only one raised, a finding that one disproved, or verdicts that
differ. Run a check yourself when a few minutes settle it; otherwise say what would.
Then write, in the developer's language and at most about fifteen lines:

1. **Where they agree:** in one or two lines.
2. **Where they part:** each point, who is right and why, with the file and line or the
   check you ran. When neither is right, say so.
3. **What I would do:** your verdict on the change and the next step, such as "fix the
   P2 from the Codex review, then merge".

Do not retell the reports, and do not repeat their questions: the developer opens a
report for them.

## Output

In the developer's language:

1. Each review's verdict, the worse first, with the model that ran it and the path of
   its report; in a project chat, the news as it is.
2. The analysis above.
3. A review that could not start and why; or none.
4. `Suggestions:` what this run showed could be better in this skill, the
   repository's instructions, or its checks, as
   [`../develop-task/references/suggestions.md`](../develop-task/references/suggestions.md)
   says, or `none`.
