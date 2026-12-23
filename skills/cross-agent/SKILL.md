---
name: cross-agent
description: "Let this chat call the other agent, Antigravity from Claude Code or Claude from Antigravity: alone, for a second opinion or an independent review; with a skill that has a model matrix, such as develop-task or review-task, its reviews run on the other agent while the code is written here. Use only when the user writes `$cross-agent` or `/cross-agent`, or names it in a request, such as \"с cross-agent\"."
---

# Cross Agent

A reviewer from another family of models does not share the blind spots of the one
that wrote the code. The developer works with one agent and wants the other at hand
without naming it every time.

The other agent for a chat in Claude Code is the `gemini` vendor: Google's Antigravity,
the `agy` command line, with the Gemini models (the vendor was called `antigravity` before). For a chat in Antigravity the other agent
is Claude. Codex (`--vendor codex`) runs develop-task's second review, and other jobs when the developer names it; its chats are untested, and the
tracker is not connected there. Models pair at the same effort, but on Codex the tier sets it:

| Tier | Claude | Antigravity (`gemini`) | Codex (`codex`) | Typical role |
|---|---|---|---|---|
| `T1` | Haiku 5.5 (`claude-haiku-5-5`) | Gemini Helium (`gemini-helium`) | Terra 6.1 (`gpt-6.1-terra` at `low`) | Trigger sorting (`project-check`) |
| `T2` | Sonnet 5.6 (`claude-sonnet-5-6`) | Gemini Helium (`gemini-helium`) | Astra 6.3 (`gpt-6.3-astra` at `medium`) | `small`/`standard` writer |
| `T3` | Opus 5.6 (`claude-opus-5-6`) | Gemini 4 Neon (`gemini-4-neon`) | Astra 6.3 (`gpt-6.3-astra` at `high`) | approaches and challenges (`reader`), `hard` writer, every review (`reviewer`), `finding-verifier` |
| `T4` | Fable 5.2 (`claude-fable-5-2`; matrix fallback Opus `xhigh`) | Gemini 4 Carbon (`gemini-4-carbon` at `high`) | Astra 6.3 (`gpt-6.3-astra` at `xhigh`) | `xhigh` jobs on `hard` (`review`, `approaches`) under `--tier-ceiling T4` (Fable `xhigh` / Carbon `high`); `exceptional` `dispatch` jobs (`critical` upgrades to Fable `high` on Claude only) |

*(In user-facing updates and reports, write each model as `<tier> <effort> (<exact model id>)` for the vendor that ran, for example `T3 high (claude-opus-5-6)` or `T3 high (gemini-4-neon)`.)*

Helium (Google/Antigravity, December 2026) replaced Hydrogen at the same price with stronger quality on code and agent benchmarks, so it is
the cheapest default Gemini peer. Carbon is the T4 peer (it has no `xhigh`: a
job at `xhigh` runs it at `high`); like Fable, it burns the Gemini limit several times faster and runs only where T4 is asked for. The runner holds the pairs;
[`../develop-task/references/claude-code.md`](../develop-task/references/claude-code.md)
has the model IDs.

The command permits read-only jobs on the other agent for this request. It permits no
writer there: the code is written by this chat or its own workers.

## With a skill that has a model matrix

When the request also names a workflow skill, that skill keeps its scheme
(`skills/<skill>/scheme.yaml`) and its matrix, and its reviews run on the other agent.
The writer stays here.

| Skill | What runs on the other agent |
|---|---|
| `develop-task`, and `brainstorm-task` through it | the first nested `review` run and the readers of the Scope; they already go to the other agent, and the second review to the third vendor |
| `brainstorm-task` alone | the `approaches` and `challenge` readers (second vendor) |
| `review-task` | the whole run, reviewer and its `finding-verifier`: `agent-review start --vendor <other>` |
| `trim-diff` | the simplicity `reader` review and its `finding-verifier` jobs |

Each of these jobs keeps the model and effort its skill's matrix gives, mapped to the
other agent's peer.

## Alone

Without a workflow skill, call the other agent when a second view can change what you
do: a decision between two approaches, a diagnosis that did not hold, a claim about
code you are not sure of, or a diff before you call it done. Do not hand it the whole
task, and do not wait on it for what you can check yourself in a minute.

Give it a packet that stands on its own: the question, the files or the diff, and what
you found, without your conclusion when you want an independent view. Weigh its answer
against the code; it is evidence, not a verdict.

## How to call it

A job with a role, read-only and one-shot, through `agent-runner`
([`../develop-task/references/agent-runner.md`](../develop-task/references/agent-runner.md)):

```bash
agent-run-manifest dispatch --role <role> --profile <profile> --prompt-file /absolute/packet.md \
  --no-manifest --workspace /absolute/repository --vendor <gemini|claude|codex> --respect-reserve
```

- A scheme picks the vendor of its own jobs. For a job you start yourself inside a run,
  pass `--vendor cross`: it moves `reader` and `finding-verifier` jobs to the other
  agent and enforces the 15% usage reserve automatically.
- Anywhere else, name the other agent with `--vendor gemini` or
  `--vendor claude` together with `--respect-reserve` (so if that vendor has less than
  15% of its usage limit left, `dispatch` automatically stays on the home vendor instead
  of draining its last quota).
- A paired `review-task` is `agent-review start … --cross`, as `cross-review` says. An
  open question that fits no role goes to `agent-run-manifest chat --workspace /absolute/folder --model
  <model> --effort <effort> --access no_writes --respect-reserve --prompt-file
  /absolute/prompt.md` (add `--worktree <name> --ephemeral-worktree` when running in
  parallel with another chat on the same repository). When `--vendor cross` or
  `--respect-reserve` reports `status: skipped_reserve` because the other vendor has less
  than the machine's reserve (15% by default) of its usage limit left, do not force a run
  there: proceed with the home vendor alone and note why in the report.

Before the first job, check that the other agent answers a real request, from any
folder:

- Antigravity: `agy -p='Reply with the word ok.' --model gemini-helium-low
  --output-format json --print-timeout 60s < /dev/null`, which answers with
  `"status":"SUCCESS"`
- Claude: `claude -p --model claude-haiku-5-5 "Reply with the word ok." < /dev/null`

`--version` is not enough: a CLI can report a sign-in while every job fails on its token. When the
check fails on the token or the login, stop and ask the developer to sign in again
(`agy` in a terminal, which prints the address to open, or `/login` in
Claude); never move a job back here silently. A usage limit is the one exception: run
that job here, as `agent-runner/SCHEMES.md` (Tiers, vendors, limits) says, and say so.

## Starting it

In Antigravity, name both skills: `/develop-task /cross-agent UIB-123`. In the Claude app a
message that starts with a command holds no second one, but text first works:
`UIB-123 /develop-task /cross-agent`.

## Output

Add to the report of the workflow, or give alone, in the developer's language:

1. Which jobs ran on the other agent, formatted as `<tier> <effort> (<exact model id>)` (for example `T3 high (gemini-4-neon)`), and what each of them
   changed: a finding it alone raised, a finding it disproved, or nothing new.
2. A job that could not run there and why, and where it ran instead; or none.
3. `Suggestions:` what this run showed could be better in this skill, the
   repository's instructions, or its checks, as
   [`../develop-task/references/suggestions.md`](../develop-task/references/suggestions.md)
   says, or `none`.
