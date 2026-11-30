---
name: cross-review
description: "Review a ticket, a pull request, or a diff twice at once, by Claude and by Codex, each on its strongest model, as two independent reviews whose verdicts stand side by side. Use only when the user writes `$cross-review` or `/cross-review`, or asks for a double review, such as «двойное ревью», «2 ревью», or «ревью от кодекса и от клода»."
---

# Cross Review

Two families of models miss different things, so the developer often wants both to
review a change. Two reviews help only when neither saw the other: both start at once,
and neither prompt names the other review. Their verdicts stand side by side, the worse
first, and nothing merges them.

The pair is Claude `claude-fable-5-2` and Codex `gpt-6.2-astra`, both at `xhigh`: the
strongest model of each, as the developer asked on 28.11.2026. When the developer names
a model, it runs with its peer on the other agent at the same effort; peers pair as in
[`../develop-task/references/claude-code.md`](../develop-task/references/claude-code.md).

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
call. Pass `--model` and `--effort` only when the developer named them. The answer has
two events and two lines under `say`, one for each review: show both, and start the
background command for each, as `$project-master` says under "Showing work that is
going".

Nothing else is yours to do. The board and the news show the pair in one line, such as
`UIB-123 — review Codex: 1 P2, fix first · review Claude: nothing found`, and the phone
hears of it once, when both reviews are in.

## In any other chat

Start two chats at once, in the background, one on each agent, through `agent-runner`
([`../develop-task/references/agent-runner.md`](../develop-task/references/agent-runner.md)):

```bash
agent-run-manifest chat --workspace /absolute/repository --model claude-fable-5-2 --effort xhigh \
  --prompt-file /absolute/claude-prompt.md
agent-run-manifest chat --workspace /absolute/repository --model gpt-6.2-astra --effort xhigh \
  --prompt-file /absolute/codex-prompt.md
```

Each prompt is the review command and its target alone, `/review-task <target>` for
Claude and `$review-task <target>` for Codex, with the developer's own words below it.
Do not review here meanwhile, and do not pass one review's findings to the other.

Before you start, check that both command lines answer (`claude --version` and
`codex --version`). When one is missing or not logged in, stop and ask; never run that
review here instead.

## Output

In the developer's language:

1. Each review's verdict, the worse first, with the path of its report; in a project
   chat, the two lines under `say` instead. Do not compare the reviews or merge their
   findings: the developer reads both reports when they want more.
2. A review that could not start and why; or none.
3. `Suggestions:` what this run showed could be better in this skill, the
   repository's instructions, or its checks, as
   [`../develop-task/references/suggestions.md`](../develop-task/references/suggestions.md)
   says, or `none`.
