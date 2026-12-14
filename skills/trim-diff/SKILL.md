---
name: trim-diff
description: Shrink an existing diff without changing behavior by removing code and tests nothing justifies. Use for `$trim-diff`, `/trim-diff` in Claude Code and Antigravity, or when asked to remove junk, overengineering, or extra tests from current changes, a branch, or a PR.
---

# Trim Diff

Make a diff smaller while it keeps doing what it does. Every extra line is read, tested
and kept by someone after the merge, so a cut that keeps the behaviour is worth taking;
a cut that changes it is not a trim. This skill only removes code. It does not look for
defects: that is `review-task`.

In Claude Code read [`../develop-task/references/claude-code.md`](../develop-task/references/claude-code.md)
first; in Antigravity (`ANTIGRAVITY_AGENT=1`) read
[`../develop-task/references/antigravity.md`](../develop-task/references/antigravity.md).
Jobs run through the runner, `R=${CODEX_HOME:-$HOME/.codex}/tools/agent-runner/bin/agent-run-manifest`,
as [`../develop-task/references/agent-runner.md`](../develop-task/references/agent-runner.md) says.

## Flow

1. **The diff and the requirement.** By default the uncommitted changes plus the commits
   of the current branch since it left its base; the branch or PR the developer names
   instead. The requirement is the request, the ticket, the PR description or the
   commit messages; when there is none, the stated purpose of the change, and the report
   says so. Leave unrelated dirty files as they are.
2. **One review.** A `reader` job gets the requirement, the diff and
   [`../review-task/criteria/simplicity.md`](../review-task/criteria/simplicity.md), and
   nothing about why the code was written this way. It returns cut claims: each names the
   exact cut (file, lines, what replaces them) and why the behaviour stays the same.
   ```bash
   $R dispatch --no-manifest --workspace /absolute/repo --role reader --profile standard \
     --model t2 --effort high --reason trim-diff --include-diff <base> --prompt-file /absolute/review.md
   ```
3. **Every cut to the verifier.** One `finding-verifier` job per cut, in a disposable
   copy: it applies the cut and runs the tests that cover the code. A cut holds when the
   tests pass and the requested behaviour stays; nothing is cut without this.
   ```bash
   $R dispatch --no-manifest --workspace /absolute/repo --role finding-verifier --profile standard \
     --model t2 --effort high --reason trim-diff --ephemeral-copy --include-diff <base> \
     --prompt-file /absolute/cut-N.md
   ```
4. **Apply.** One `implementation-worker` job applies the confirmed cuts exactly, in the
   developer's worktree, and adds nothing. A cut that changes what the requirement asks
   is never applied; it goes to the developer.
5. **Verify.** Run the checks that cover the changed files: the affected tests, lint and
   type check. A cut that breaks one is reverted, not fixed forward.

With `cross-agent`, the review and verifier jobs take `--vendor cross --respect-reserve`
as [`../cross-agent/SKILL.md`](../cross-agent/SKILL.md) says.

Nothing is committed, pushed or posted unless the developer asks. A commit and push to
an existing PR goes through `develop-task`.

## Output

Report:

- what was reviewed: base, diff, and the requirement used;
- cuts applied, with production and test lines removed;
- cuts the verifier did not confirm, with its reason;
- requirement-changing cuts left for the developer, if any;
- checks rerun and their results;
- Suggestions: what this run showed could be better in this skill, the repository's
  instructions, or its checks, as
  [`../develop-task/references/suggestions.md`](../develop-task/references/suggestions.md)
  says, or `none`.
