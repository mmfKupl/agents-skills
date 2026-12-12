# Model ceiling

Read this when the invocation or the user sets a ceiling, in `M`, `E`, or plain words.

The order is `T1` (`claude-haiku-5-5` / Haiku) < `T2` (`claude-sonnet-5-5` / Sonnet) < `T3`
(`claude-opus-5-5` / Opus) < `T4` (`claude-fable-5-2` / Fable). A job on Antigravity (`gemini`)
runs the Antigravity peer (`gemini-4-hydrogen` for `T1`–`T2`, `gemini-4-neon` for `T3`,
`gemini-4-neon` at `xhigh` for `T4`; `gemini-4-carbon` runs only when explicitly named). A job
on Codex runs the GPT peer of its model: `gpt-6-luna`, `gpt-6.1-terra`, `gpt-6.2-sol`,
`gpt-6.2-astra`. The earlier GPT generations sit between them, `gpt-6-sol` and `gpt-6.1-sol`
below Opus's peer and `gpt-6-astra` below Fable's; a full earlier ID such as `gpt-6.1-sol`
requests that generation.

- `adaptive` is the default: no ceiling.
- `explicit_ceiling` (`E`) uses the model or tier the user named: `E Opus`, `E: Haiku`,
  `E Hydrogen`, `E T2`, or "не выше модели Opus". Short names are `T1`–`T4`, Haiku, Sonnet,
  Opus, and Fable; the Antigravity names Hydrogen, Carbon, and Neon and the GPT names Luna,
  Terra, Sol, and Astra also work and map to their tier (`Hydrogen` permits up to `T2`).
- `main_ceiling` (`M`) uses the model of the main chat at the invocation turn: `M`, or "не
  используй модели сильнее модели этого чата".

Interpret an unambiguous cost-saving instruction such as "не используй сильные модели" in
context as a concrete `explicit_ceiling`; do not hard-code that phrase to Opus or ask the user
to translate it. `init` resolves explicit `M`/`E` itself; pass only your reading of plain
words through its `--mode` and `--maximum-model`. Report the mode and maximum model before
the first job.

In runner mode the helpers enforce it: `dispatch` and `new-job` check the policy against its
pinned source and cap every job, keeping its vendor and its effort. In subagent mode nothing
does: pass `--ceiling` to `route` before every Agent or `spawn_agent` call (in Antigravity, see `references/antigravity.md`) and to `dispatch
--no-manifest` for every job off the home vendor, and state the requested and capped model in the
packet when they differ. Do not change the source or policy to
get past an error, and never fall back to `adaptive` when a constrained invocation cannot be
resolved: recover the missing record.

The ceiling is the user's constraint, not a reason to upgrade. Never ask the user to raise,
remove, or bypass it, and do not return `upgrade required` only because the normal route is
above it. If the bounded workflow cannot succeed within it, report that outcome without
proposing a policy change.
