---
name: cross-agent
description: "Let this chat call the other agent, Antigravity from Claude Code (Codex when the request names it) or Claude from the others: alone, for a second opinion or an independent review; with a skill that has a model matrix, such as develop-task or review-task, its reviews run on the other agent while the code is written here. Use only when the user writes `$cross-agent` or `/cross-agent`, or names it in a request, such as \"с cross-agent\"."
---

# Cross Agent

A reviewer from another family of models does not share the blind spots of the one
that wrote the code. The developer works with one agent and wants the other at hand
without naming it every time.

The other agent for a chat in Claude Code is the `gemini` vendor: Google's Antigravity,
the `agy` command line, with the Gemini 4 models (the vendor was called `antigravity` before). Codex is the other agent only when the request names it,
such as "cross-agent с кодексом". For a chat in Antigravity or in Codex the other agent
is Claude. Models pair at the same effort:

| Tier | Claude | Antigravity (`gemini`) | Codex | Typical role |
|---|---|---|---|---|
| `T1` | Haiku 5.5 (`claude-haiku-5-5`) | Gemini 4 Hydrogen (`gemini-4-hydrogen`) | Luna (`gpt-6-luna`) | Cheap lookups (`--lookup`), trigger sorting (`project-check`) |
| `T2` | Sonnet 5.5 (`claude-sonnet-5-5`) | Gemini 4 Hydrogen (`gemini-4-hydrogen`) | Terra (`gpt-6.1-terra`) | Fast/Standard writer, visual/prose slices, `Reduction Pass`, `first-read-check` |
| `T3` | Opus 5.5 (`claude-opus-5-5`) | Gemini 4 Neon (`gemini-4-neon`) | Sol (`gpt-6.2-sol`) | Gates (`preflight`, `postflight`), Deep/Critical writer, `review-task`, `developer-stand-in` |
| `T4` | Fable 5.2 (`claude-fable-5-2`, fallback Opus `xhigh`) | Gemini 4 Neon (`gemini-4-neon` at `xhigh`) | Astra (`gpt-6.2-astra`) | Critical (`xhigh`→Fable `high`) & Exceptional gates/reviews |

*(In user-facing updates and reports, write each model as `<tier> <effort> (<exact model id>)` for the vendor that ran, for example `T3 high (claude-opus-5-5)`, `T3 high (gemini-4-neon)`, or `T3 high (gpt-6.2-sol)`.)*

The pairs follow modelmenu.dev (November 2026): Hydrogen is close to Sonnet on code and agent benchmarks and is
the cheapest Gemini model. Carbon burns the Gemini limit several times faster, so it is no default peer, but `--model gemini-4-carbon` still runs it (it has no `xhigh`: a
job at `xhigh` runs it at `high`). The runner holds the pairs;
[`../develop-task/references/claude-code.md`](../develop-task/references/claude-code.md)
has the model IDs.

The command permits read-only jobs on the other agent for this request. It permits no
writer there: the code is written by this chat or its own workers.

## With a skill that has a model matrix

When the request also names a workflow skill, that skill keeps its gates and its
matrix, and its reviews run on the other agent. The writer and the preflight stay
here.

| Skill | What runs on the other agent |
|---|---|
| `develop-task`, and `brainstorm-task` through it | every `postflight-review`, `diagnosis-review`, and Reduction Pass job, and the specialists they ask for: `--vendor cross`, as "с кросс-ревью" says in its Vendor section; the fresh plan of Two Plans, named with `--vendor`; the second reviewer of the first Final Review is the other vendor with or without this skill |
| `brainstorm-task` alone, in autopilot | the answering pool and one `developer-stand-in`, with `--vendor`; the other `developer-stand-in` stays here, as its Answering agents says |
| `review-task` | the two specialists of its step 6, `$diff-review`'s fresh pass, and the finding verifiers |
| `develop-draft` | the final `draft-review` |
| `trim-diff` | the `code-simplicity-review` job |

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
  --no-manifest --workspace /absolute/repository --vendor <gemini|codex|claude> --respect-reserve
```

- Inside a `develop-task` run, pass `--vendor cross` and its run manifest instead, as
  that skill says (`--vendor cross` enforces the 15% usage reserve automatically).
- Anywhere else, name the other agent with `--vendor gemini`, `--vendor codex`, or
  `--vendor claude` together with `--respect-reserve` (so if that vendor has less than
  15% of its usage limit left, `dispatch` automatically stays on the home vendor instead
  of draining its last quota).
  `cross` moves only postflight and diagnosis jobs, and a `review-task` specialist is
  neither.
- A skill whose matrix fixes the model, such as `develop-draft`, passes it with
  `--model <model> --effort <effort> --reason "<skill> matrix"`.
- `review-task`'s fresh diff pass has its own role (`diff-review`), so dispatch it via
  `agent-run-manifest dispatch --no-manifest --role diff-review ...`, not via `chat`.
- A full skill run on the other agent (such as a paired `review-task`) or an open question
  that fits no role goes to `agent-run-manifest chat --workspace /absolute/folder --model
  <model> --effort <effort> --access no_writes --respect-reserve --prompt-file
  /absolute/prompt.md` (add `--worktree <name> --ephemeral-worktree` when running in
  parallel with another chat on the same repository). When `--vendor cross` or
  `--respect-reserve` reports `status: skipped_reserve` because the other vendor has less
  than the machine's reserve (15% by default) of its usage limit left, do not force a run
  there: proceed with the home vendor alone and note why in the report.

Before the first job, check that the other agent answers a real request, from any
folder:

- Antigravity: `agy -p='Reply with the word ok.' --model gemini-4-hydrogen-low
  --output-format json --print-timeout 60s < /dev/null`, which answers with
  `"status":"SUCCESS"`
- Codex: `codex exec --skip-git-repo-check --ephemeral -s read-only -m gpt-6-luna -c
  model_reasoning_effort=low "Reply with the word ok." < /dev/null`
- Claude: `claude -p --model claude-haiku-5-5 "Reply with the word ok." < /dev/null`

`--version` and `codex login status` are not enough: a run saw `codex login status`
say "Logged in" while every job failed with "refresh token was already used". When the
check fails on the token or the login, stop and ask the developer to sign in again
(`agy` in a terminal, which prints the address to open, `codex login`, or `/login` in
Claude); never move a job back here silently. A usage limit is the one exception: run
that job here, as `develop-task`'s Vendor section says, and say so.

## Starting it

In Codex, name both skills: `$develop-task $cross-agent UIB-123`; in Antigravity,
`/develop-task /cross-agent UIB-123`. In the Claude app a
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
