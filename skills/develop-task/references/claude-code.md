# Claude Code runtime adapter

Claude Code is the main agent these skills are written for: models are named by
their Claude IDs, and the matrices are in Claude names. Some mechanics in the skill
text still carry Codex's names for tools; this file maps them. Read it before anything
else, including the entry task title. It changes only the mechanics: tools, task
titles, and the delegation backend. Gates,
requirements fidelity, review independence, bounded loops, ownership, and
lifecycle rules stay exactly as the skill describes them.

## Invocation

- `$skill-name` in the skill text means `/skill-name` in Claude Code. Treat
  `/develop-task`, `/review-task`, `/brainstorm-task`, `/triage-review`, and `/ui-mockup`
  (with the same trailing arguments, such as `/develop-task E Opus`) as the
  explicit invocations the skills require.
- Mentions of a skill in quoted text, examples, or analysis-only questions
  still do not select it.

## Repository guidance

- Read `CLAUDE.md` files as well as `AGENTS.md` files. When both exist,
  follow both; `CLAUDE.md` wins on Claude-specific details.

## Delegation backend

- Every job goes through `agent-runner`: the scheme commands (`agent-dev`,
  `agent-review`, `agent-brainstorm`) or `agent-run-manifest`, as
  `references/agent-runner.md` says. There are no native subagents. The runner reads
  this session's transcript through `CLAUDE_CODE_SESSION_ID`.
- Home-vendor jobs, by default all of them, use the Claude model the
  skill names (`agent.model: claude-opus-5-6`) and start `claude -p`; jobs the user sent
  to Antigravity take the peer of that model and start `agy`. The Agent tool is not used for roles. Role contracts come
  from `${CODEX_HOME:-$HOME/.codex}/agents/<role>.toml`, and the runner lives
  under `${CODEX_HOME:-$HOME/.codex}/tools`, so the machine needs
  `scripts/install-skills.sh` as well as `scripts/install-claude.sh`.
- Start a runner call with Bash `run_in_background: true` and wait for its completion
  notification instead of polling, when it is a writer (`implementation-worker`), a
  `reviewer`, an approach or challenge `reader`, a review chat, or any job you expect to
  take more than two minutes. The developer can talk to the chat meanwhile. While a
  runner command is still working on a step, answer check-ins with plain status and
  elapsed time only: never read partial `findings.yaml` or in-progress job outputs to put
  a design question to the developer before the step finishes or exits 3. On exit 3, never
  use `--answer` for this chat's own decision — pass `--chat-decision` when the skill's
  rule allows deciding without asking, and ask the developer otherwise.
- Start the short roles in the foreground, with `timeout: 600000` and no redirect of
  the output: a `finding-verifier` on one finding and `project-check`. They take a minute or two, and the report
  comes back in the same call. A background job costs two more calls, the "waiting"
  one and the reading of its result file, and each carries the whole conversation: in
  one week that was 402 calls. A foreground command that outlives its timeout moves to
  the background by itself and is not lost. The runner needs network access
  and starts `claude` and `agy`; if the Bash sandbox blocks it, ask the user
  before rerunning it outside the sandbox.
- Runner jobs have no web tools and no network, except that a `reviewer` reads GitHub with
  `gh`; only a `reader` and a `reviewer` have an MCP tool: the tracker, read-only (writes are denied by name prefix for Claude, by the exact
  cached tool names for Antigravity, and a repository with its own agy MCP config
  turns the tracker off for both on Antigravity; Codex has no tracker). Put ticket text, PR comments, and other external evidence
  in the job prompt all the same. Checks that need other MCP servers, or that write
  to the tracker, stay with the chat.
- `agent-run-manifest usage` prints the usage table, with main's row read from this
  session's transcript.

## Model map

The skills name Claude models. A job that runs on Antigravity, under
`cross-agent` or a vendor the user named, takes the peer of its model there at the same
effort (`low`, `medium`, `high`, `xhigh`); `dispatch` maps it by itself.

| Tier | Name in the skill | Runner `agent.model` | Peer on Antigravity (`gemini`) | Peer on Codex (`codex`) |
| --- | --- | --- | --- | --- |
| `T1` | `claude-haiku-5-5`, Haiku | `claude-haiku-5-5` | `gemini-helium` | `gpt-6.1-terra` (`low`) |
| `T2` | `claude-sonnet-5-6`, Sonnet | `claude-sonnet-5-6` | `gemini-helium` | `gpt-6.3-astra` (`medium`) |
| `T3` | `claude-opus-5-6`, Opus | `claude-opus-5-6` | `gemini-4-neon` | `gpt-6.3-astra` (`high`) |
| `T4` | `claude-fable-5-2`, Fable | `claude-fable-5-2` | `gemini-4-carbon` (`high`) | `gpt-6.3-astra` (`xhigh`) |

`T1`–`T4` and the Antigravity names Helium, Hydrogen, Neon,
and Carbon work wherever a model is named in `--model` or `--ceiling`. In user-facing updates and
reports, name every model as `<tier> <effort> (<exact model id>)` for the vendor that ran — for
example `T3 high (claude-opus-5-6)` or `T3 high (gemini-4-neon)`. On Codex the tier sets the effort,
whatever effort the skill names; Codex runs jobs, its chats are untested, and the tracker is not connected there.
A `Helium` ceiling (`M` in a Helium chat, or `E Helium`; `Hydrogen` still works the same way) permits up to `T2` (`Sonnet` / `Helium`), while `Carbon` is `T4` (same rank as `Fable`). The Antigravity command line takes the effort inside the model's name, such as
`gemini-4-neon-high`; the runner builds it. Carbon has no `xhigh` and runs it at `high`.

One exception: an Opus xhigh route runs on Claude as `fable` high when the ceiling
allows it, and a Fable job that a refusal or Fable's own usage limit stops reruns on
`opus` xhigh.

Model ceilings use one ladder for both vendors: `haiku` < `sonnet` < `opus` < `fable`.
For `M`, the ceiling is the model this chat runs on. A capped job keeps its vendor:
under `E Sonnet`, an Antigravity review runs on `gemini-helium`. You pass the
ceiling to the runner; it does not read the chat for it.

When reporting the resolved policy or any job, format each model as `<tier> <effort> (<exact model id>)` for the vendor that ran (for example `T3 high (claude-opus-5-6)` or `T3 high (gemini-4-neon)`).

In an interactive chat invoking a core workflow skill (`develop-task`, `review-task`, `brainstorm-task`, `project-master`, `cross-review`), `${CODEX_HOME:-$HOME/.codex}/tools/agent-runner/bin/agent-projects model-check <skill>` reads the active transcript of Antigravity or Claude Code and returns a one-line recommendation (`fit != ok`) when the chat's model is overkill or too weak. Show the note and stop: ask the developer whether to go on with this model or to wait while they switch it, and do nothing more until they answer; an answer given earlier in the chat stands. Skip in headless/inner runs (`AGENT_WORKFLOW_INNER=1` / `AGENT_RUNNER_HEADLESS_CHAT=1`) or when an explicit `M` ceiling is active.

## Task titles

The `chat-title` skill lists the Claude rename tools and applies here unchanged.

## Other tools

- `update_plan` means the task-list tool your Claude runtime provides.
- `request_user_input` means asking the user (AskUserQuestion when
  available, otherwise a direct question that ends the turn).
- `apply_patch` means the Edit and Write tools.
- Linear, GitHub, and other services: use the MCP servers or CLIs configured
  in this Claude installation (`gh`, the `linear` MCP server). If one is not
  connected, report the gap rather than switching to a different system.

## A session in a worktree of its own

Claude Code started with `--worktree`, which is how a project starts every run,
keeps git inside that worktree. It refuses a Bash command that names git in a
form it cannot check, with "names git in a form too complex to verify that it stays
inside the worktree". Checked on 2026-11-24 with Claude Code 2.1.331: one run lost
thirteen commands this way.

- Refused: git together with `cd`, a shell variable (also `$?`), a loop, or a
  here-document in the same command. The word "git" inside text that the command
  writes counts too, so a here-document that writes a packet is refused.
- Refused as well: a command with no git in it that names a path holding those
  letters, such as `.github/workflows/...`, next to `cd` or a variable. Write such a
  command into a script file with the Write tool and run the script.
- Two that runs lost: `agent-projects` called through a variable, as in
  `"${CODEX_HOME:-$HOME/.codex}/tools/agent-runner/bin/agent-projects" stand take ...`,
  and Maven with a list of tests that holds `GitHttpServiceTest`, as in
  `mvn -Dtest=GitHttpServiceTest,FooTest test`. Put each into a script file and run it.
- Runs: plain git commands, one or several in a row, from the worktree.

Chats still lost 54 commands to this rule in one week after it was written down, so
check every Bash command for the word git before sending it. Run git as commands of its
own, with no `cd` and no variables in the same call,
and write a packet, a prompt, or any other file with the Write tool, never with a
here-document in Bash. Do not retry a refused command as it is: split it.

A second git worktree may not be possible from such a session. Where a skill asks
for a disposable worktree, export the commit instead: `git archive --output=<file>
HEAD <paths>`, unpacked into a temporary folder.

## Claude project threads

When `mcp__hearthbot__*` tools are available, the skill runs in a Claude
project thread. The user reads only messages posted to the thread, often from
a phone and hours later. Apply these rules on top of the mappings above.

- Questions, checkpoints, and approvals: post them with
  `mcp__hearthbot__post_message` and end the turn. The user's reply arrives as
  the next turn; resume from the same gate. Do not use AskUserQuestion: the
  user does not see it.
- Progress: `update_plan` and the task list mean
  `mcp__hearthbot__update_progress_checklist`.
- Results and handoffs: send them with `mcp__hearthbot__post_message`. Text
  outside a hearthbot call reaches nobody.
- Worktree: work in the current checkout. Do not create, switch, or remove git
  worktrees.
- Branch: the thread may start on an assigned `claude/project-thread-*`
  branch. Ignore it and create the task branch from `origin/dev` (or the
  repository default branch) with the skill's naming. Use the `claude/` prefix
  where a skill defaults to `codex/`, and include the Linear issue ID. Use the
  assigned branch only when the user asks for it.
- Dependencies: a fresh thread checkout usually has no `node_modules`. Before
  the first commit, run the repository's setup (for UI Bakery, `npm ci` at the
  repository root) so the Git hooks run. Never bypass hooks instead.
- Long waits (CI, previews, e2e): do not sleep or poll inside a turn. Start
  the wait as a background command (Bash `run_in_background`, using the outer workflow's
  read-only wait helper such as `pr-facts.cjs --wait` when present, else `gh pr checks <number> --watch`),
  update the checklist with what is pending, and end the turn. The command's exit wakes you
  to continue the same wait loop, and user messages can be handled in between. Timeboxes
  still count wall-clock time.
