---
name: cross-review
description: "Review a ticket, a pull request, or a diff twice at once, by Claude and by Antigravity (or Codex when the request names it), as two independent reviews, and then analyse the two. Use only when the user writes `$cross-review` or `/cross-review`, or asks for a double review, such as «двойное ревью», «2 ревью», or «ревью от кодекса и от клода»."
---

# Cross Review

In a project chat or manual fallback (neither `AGENT_WORKFLOW_INNER=1` nor `AGENT_RUNNER_HEADLESS_CHAT=1`, and not delegating to `agent-review --cross` which runs `model-check` itself), run `${CODEX_HOME:-$HOME/.codex}/tools/agent-runner/bin/agent-projects model-check cross-review`; if `fit != ok`, show its one-line `message` once in your reply without stopping work.

Two families of models miss different things, so the developer often wants both to
review a change. Two reviews help only when neither saw the other: both start at once,
and neither prompt names the other review. Each files its own report. When both are in,
an analysis reads both and gives its own view: in a project, a run of its own, so that
the project chat stays short; anywhere else, the chat where the developer asked.

The pair is the model a review usually gets and its peer on the other agent, at the
same effort: `claude-opus-5-5` and `gemini-4-neon` at `high`, unless a trigger on this
machine gives `$review-task` another. A model the developer names runs with its peer;
peers pair as in
[`../develop-task/references/claude-code.md`](../develop-task/references/claude-code.md).
Never pick a stronger model yourself: the developer asks for one when they want it.

The other agent is Antigravity, Google's `agy` command line (`gemini`). When the developer
asks for Codex, such as «ревью от кодекса и от клода», pass `--vendors claude,codex` to
`agent-review --cross` (outside a project) or set the project's `cross_review_vendor` /
`vendor_order` (inside a project) so both reviews stay linked in one pair and trigger the
automatic analysis.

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
machine's `vendor_order`: Sonnet / Hydrogen / Terra). The
news shows the ticket and its title, then a line for each review, the worse verdict
first, each with the model that ran it and its own questions, then a line for the
analysis. The phone hears of it once, when the analysis is in.

## In any other chat

When `agent-review` is installed (the default), delegate the paired review + automatic
cross-analysis in one vendor-agnostic command:

```bash
${CODEX_HOME:-$HOME/.codex}/tools/agent-runner/bin/agent-review <target> \
  --workspace /absolute/repository --depth <standard|deep|audit> --cross \
  [--vendors claude,gemini|claude,codex]
```

`agent-review --cross` prefetches the Linear/PR context once, runs both independent reviews
in parallel inside separate ephemeral worktrees at the exact target commit (with `Paired
review: primary|secondary`, 15% usage-reserve protection, and automatic parallel blind
`Architecture & Scope Sanity` on bloated PRs), runs the cross-analysis in its own ephemeral
worktree when both finish, rewrites ephemeral paths before saving, and writes one combined
report under `.agent-reports/`. Read that saved report and present it in the developer's
language.

Only in manual fallback (without `agent-review`), start the two reviews in parallel via
`agent-run-manifest chat` ([`../develop-task/references/agent-runner.md`](../develop-task/references/agent-runner.md)),
passing `--vendor home` on the first and `--vendor cross` on the second (never omit
`--vendor home` when naming a Claude model from a non-Claude host), with separate
`--worktree <name> --ephemeral-worktree [--ref <commit>]` and `Paired review: primary|secondary`:

```bash
agent-run-manifest chat --workspace /absolute/repository --model t3 --effort high \
  --vendor home --access no_writes --worktree <target>-cross-1 --ephemeral-worktree \
  --prompt-file /absolute/primary-prompt.md
agent-run-manifest chat --workspace /absolute/repository --model t3 --effort high \
  --vendor cross --access no_writes --worktree <target>-cross-2 --ephemeral-worktree \
  --prompt-file /absolute/secondary-prompt.md
```

- Always give each review its own `--worktree <name> --ephemeral-worktree` so two parallel
  chats never collide in the same checkout or trigger Claude Code's `--worktree` Bash
  git-substring refusals, and so both temporary worktrees are cleaned up automatically.
- Include `Paired review: primary` in the first prompt and `Paired review: secondary` in
  the second prompt so the pair shares any running clean-HEAD Docker stand and avoids
  duplicating `Simpler code and tests`.
- `--vendor cross` automatically enforces the machine's usage reserve (`15%` by default,
  matching `project-master` triggers): if the other vendor has less than `15%` of its
  usage limit left, `chat` returns exit `0` with `status: skipped_reserve` without
  starting a turn. When that happens, skip the comparison step, return the primary
  review's report alone, and state why the second review did not run.

`--access no_writes` is the level a project gives its reviews. Nobody is there to
approve a command, so without a level every command that the settings do not already
allow is refused; with it the review may run anything on the machine but write nothing
to GitHub or Linear.

Each prompt is the review command and its target alone, `/review-task <target>` for
Claude and Antigravity and `$review-task <target>` for Codex, with the developer's own words below it.
Do not review here meanwhile, and do not pass one review's findings to the other. Each
answer gives the chat's last message, its report.

Before starting a manual fallback, check that both command lines answer a real request, as
[`../cross-agent/SKILL.md`](../cross-agent/SKILL.md) says under "How to call it". When one is missing or not logged in, stop and ask; never run that
review here instead.

## Analysis

When invoked with `analyze` (automatically by `agent-review --cross` or by a project's
watching script once both reviews are in), the prompt is `$cross-review analyze <ticket>`
(or `/cross-review analyze <ticket>`) with the paths of the two reports. That run works
inside its own isolated ephemeral worktree already checked out at the reviewed PR/commit
(never run `git checkout` inside a shared repository checkout!), writes the analysis with
the headings below, and — when running under `$project-scope` — files it with the kind
`analysis`. Outside `agent-review` and outside a project, this chat writes the analysis
once both manual reviews return.

The two reports may also come from two models of one agent, when a trigger gave its
review a `second` model: the analysis is the same, and each review is named by its
model.

Read both reports, and check against the code each point where they
part: a finding that only one raised, a finding that one disproved, or verdicts that
differ. Run a check yourself when a few minutes settle it; otherwise say what would.
Then write, in the developer's language and at most about fifteen lines, under these
headings, kept in English:

```markdown
### Verdict
<ready | ready after fixes | not ready | cannot tell>: <what you would do with the change, such as "fix the P2 from the Antigravity review, then merge">

### Where they agree
<one or two lines>

### Where they part
<each point: who is right and why, with the file and line or the check you ran; when neither is right, say so>

### Needs from you
<nothing, or a decision neither review asks and the developer must make, as a numbered question with a recommendation>

### Suggestions
<what this run showed could be better in this skill or the reviews; or none>
```

Do not retell the reports, and do not repeat their questions: the developer opens a
report for them.

## Output

In the developer's language:

1. Each review's verdict, the worse first, with the model (`<tier> <effort> (<exact model id>)`) that ran it and the path of
   its report; in a project chat, the news as it is.
2. The analysis sections above (`Verdict`, `Where they agree`, `Where they part`, `Needs from you`).
3. A review that could not start and why; or none.
4. One single `### Suggestions` section at the very end (never duplicated inside both `Analysis` and `Output`): what this run showed could be better in this skill, the
   repository's instructions, or its checks, as
   [`../develop-task/references/suggestions.md`](../develop-task/references/suggestions.md)
   says, or `none`.
