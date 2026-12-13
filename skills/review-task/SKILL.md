---
name: review-task
description: "Deep read-only audit of an implemented task, diff, branch, PR, or ticket: find credible risks, inspect tests, and run focused checks. Use only when the user writes `$review-task` (or `/review-task` in Claude Code and Antigravity) or asks for a deep review of an implementation. Not for implementing fixes."
---

# Review Task

## Claude Code runtime

If you are running in Claude Code rather than Codex, read
[`../develop-task/references/claude-code.md`](../develop-task/references/claude-code.md) before
anything else, including the entry task title. It maps Codex tools, model
names, task titles, and delegation to Claude Code; every gate and rule in this
skill still applies.

In Antigravity (`ANTIGRAVITY_AGENT=1`), read [`../develop-task/references/antigravity.md`](../develop-task/references/antigravity.md) first; it points back to
`claude-code.md` for what stays the same.

## Task title

At entry, read [`../chat-title/SKILL.md`](../chat-title/SKILL.md) and follow it with
the type `review`. `D` means the requested audit and report are complete, not that the implementation
has no findings or is merged.

## Ticket record & model check

When the audited task has a ticket and you are running in **Inner / Direct Mode** (not delegating to `agent-review`), read
[`../project-master/references/ticket-record.md`](../project-master/references/ticket-record.md)
and record it with the workflow `review`. The record is a file outside the repository,
so read-only work allows it. When delegating to `agent-review` below, skip manual `ticket take` and `model-check`: `agent-review` handles both automatically (surface its one-line host-model warning once when printed).

In manual/subagent interactive chat (neither `AGENT_WORKFLOW_INNER=1` nor `AGENT_RUNNER_HEADLESS_CHAT=1`, and not delegating to `agent-review`), run `${CODEX_HOME:-$HOME/.codex}/tools/agent-runner/bin/agent-projects model-check review-task` once at entry; if `fit != ok`, show its one-line `message` once in your first reply without stopping work.

## Blueprint CLI Mode (`agent-review`)

When running in an interactive host chat (neither `AGENT_WORKFLOW_INNER=1` nor
`AGENT_RUNNER_HEADLESS_CHAT=1` is set, the runner is installed, and the user did not ask
for manual/subagent execution), delegate the full review orchestration to the
vendor-agnostic `agent-review` CLI:

```bash
${CODEX_HOME:-$HOME/.codex}/tools/agent-runner/bin/agent-review <target> \
  --workspace /absolute/repo --depth <standard|deep|audit> [--cross] [--vendor <auto|home|gemini|claude|codex>] [--no-sanity-check]
```

It prefetches Linear/PR/CI/validation-receipt context with zero LLM tokens (wrapped in
nonce fences), checks out PR heads into unique ephemeral worktrees (or reviews dirty local
diffs read-only in place), routes primary and optional `--cross` reviewers across
available vendors with 15% usage-reserve protection, and — whenever a standalone PR/diff
trips bloat thresholds (`> 400` total lines, `> 12` files, or `test_changed >= 150` and
`> 2× prod_changed`) — automatically runs ONE parallel blind `approach-planner (Mode: fresh)`
on a stripped goal-only bundle (`blind-goal-bundle.md`, zero PR diff / zero Scope) and
appends `### Architecture & Scope Sanity (Blind Goal-First Baseline)` to the saved report.
It saves the report under `.agent-reports/` and prints `=== for the chat, not for the developer ===`
pointers (including any host-model warning). Read the saved report file and present it
directly to the developer in their language (explicitly highlighting `Architecture & Scope Sanity`
when present); stay available in chat for follow-up questions.

**Ticket-Mismatch Sanity Check:** if a single user message combines `/review-task <X>` and
`/brainstorm-task <Y>` with two **different** ticket IDs (`X != Y`) and gives no explicit
reason why they differ, pause and ask one brief confirmation line before launching
`/brainstorm-task <Y>` so an accidental copy-paste never burns a duplicate brainstorm run.

**Inner / Direct Mode:** when `AGENT_WORKFLOW_INNER=1` or `AGENT_RUNNER_HEADLESS_CHAT=1`
is set (or in manual/subagent mode), do **not** call `agent-review` again — read any
provided `review-bundle.md` first instead of re-fetching Linear/GitHub, and execute the
Core Contract and Workflow below directly.

## Core Contract

Audit one implemented task for credible correctness, requirement, testing,
runtime, simplicity, and repository-practice issues. In standalone mode you own
orchestration, evidence collection, validation selection, and the final risk
report.

Stay read-only: do not fix product code, keep test changes, commit, push, edit
PRs, update Linear, or manage lifecycle state; report issues for the user to
delegate.

`$review-task` authorizes delegation to `code-simplicity-review`, `test-review`,
`diagnosis-review`, and `finding-verifier`; do not wait for a
separate request for subagents. All of them are read-only, except that a finding
verifier writes temporary tests and probes in a disposable copy of the change.

Avoid persistent repository edits; probe with temporary files outside the
repository, one-off snippets, Browser/Playwright, or a harness in dry-run form.
Ask before any expensive, destructive, or externally mutating action, except a
narrow repository-approved trigger a stated validation bar needs, and except a run of
the change's own tests, which Tests of the change asks for.

## Review Depth

Choose from the user's wording:
- `standard` (default): the workflow below with focused existing checks. A change a user can see in the UI gets visual evidence at every depth, this one included (Runtime And Preview Verification).
- `deep`: on request for a very detailed review or runtime/preview checks, or for risky changes; add runtime smoke checks and temporary probes when useful.
- `audit`: only on explicit request; be maximally thorough, but ask before long-running suites, environment setup, or broad CI-equivalent work.

## Specialist Model Routing

These defaults apply only to standalone review. Give every specialist an
explicit callable model ID and effort, and `fork_turns: "none"` or a positive
bounded history with a self-contained packet.

Every agent this review starts (`code-simplicity-review`, `test-review`,
`finding-verifier`, and optional `diagnosis-review`) runs
through the runner by default, as a one-shot job with `--no-manifest`, as
[`../develop-task/references/agent-runner.md`](../develop-task/references/agent-runner.md)
says. The runner keeps each job's context within its budget and leaves a log. Start
them as subagents of this chat only when the user asks for it ("используй
сабагентов", "без раннера"), or when the runner is not installed; say which in the
report.

The models below are named by their Claude IDs. On Antigravity or Codex every agent
takes the peer of its model there at the same effort, from the Model map of
[`../develop-task/references/claude-code.md`](../develop-task/references/claude-code.md):
Haiku is Hydrogen or Luna, Sonnet is Hydrogen or Terra, Opus and Fable are Neon, or Sol
and Astra. The runner maps it by itself; a subagent is given the peer explicitly.

- `standard`: `claude-sonnet-5-5` high (`T2 high`); `deep`: `claude-opus-5-5` high (`T3 high`); `audit`:
  `claude-opus-5-5` xhigh (`T3 xhigh`; runs on `claude-fable-5-2` high on Claude when ceiling allows) by default.
- Use `T4` (`claude-fable-5-2` high / `gemini-4-neon` xhigh / `gpt-6.2-astra` high) only when several critical risks combine, failure is
  especially costly or hard to validate, or a lower `T3` tier made a conceptual
  mistake.
- Runtime, preview, and visual probes (rendered UI, screenshots, Playwright)
  use `claude-sonnet-5-5` high at any depth; the depth's model judges defects.
- Finding verifiers (the `finding-verifier` role) judge defects, so they use the
  depth's model and effort.
- The two specialists of step 6, `code-simplicity-review` and `test-review`, use
  `claude-sonnet-5-5` high at every depth: they propose, and this review decides
  what of it is real, so their model is not the one that judges.

When the request names the `cross-agent` skill, the two specialists of step 6 and the
finding verifiers run on the other agent with these models
mapped to its peers, as [`../cross-agent/SKILL.md`](../cross-agent/SKILL.md) says.
Everything else stays here.

Raise the route when repository evidence is riskier than the depth word. If a
route is unavailable, use an equivalent-or-stronger one or check manually and
report the delegation gap; never silently downgrade.

## Workflow

1. Identify the target: local diff, branch, commits, PR, ticket, or patch. Default to the current diff; ask only when several targets are equally plausible. When the PR stands on another PR, its base is that PR's branch: fetch it, review against its current head, and say in the report when the branch is behind it. When the PR is in another repository than the one this chat works in, clone it into a temporary folder and run git there as `git -C <folder> ...`, with no `cd`: a chat may be kept to its own folder, and `cd` into another one is then refused. If `git -C` is refused too, put the commands into a script file and run that.
2. Read repository instructions such as `AGENTS.md` and `git status --short --untracked-files=all`.
3. Reconstruct intent from the request, ticket, PR, commits, OpenSpec, and acceptance criteria. Report missing business requirements as uncertainty; do not invent them. To read PR inline comments, review threads (`isResolved`), or check-run failure annotations in a `no_writes` chat where `gh api` is blocked, use `agent-projects gh-read pr-comments <pr>`, `agent-projects gh-read review-threads <pr>`, and `agent-projects gh-read check-runs <pr_or_sha>`. When the same change was reviewed before (the ticket's record lists the report; otherwise look in the ticket and the PR), read that review and take each of its findings as a candidate: say for each whether it is fixed, still there, or no longer applies. Never read a partner review report from the same active paired run. A finding that a comment of post-findings lists as not posted, with the developer's reason, stays settled: name it as deferred, and do not ask about it again unless the change made it worse. The same holds for each line of a `Decisions` list in the request: the developer decided it or accepted it as a risk, so name it as decided and raise it again only when the code contradicts the decision itself.
4. Map changed files, subsystems, contracts, state flow, persistence, runtime paths, and likely failure modes. For every changed function or check that other code calls, an access or permission check above all, list its callers and read each one: two P1 regressions of one change were in callers that the diff did not show. When the request gives the patch of a fix round, do this for what that patch changed first.
5. Collect existing validation evidence first, including any clean-HEAD receipt from `agent-projects validation show` on the reviewed commit. Run only missing focused validation that can change confidence, preferring narrow checks or temporary probes over broad suites. The tests the change adds or changes are always part of it: when you see no run of one on this commit, you run it, as Tests of the change says.
6. Run the Simpler code and tests specialists in parallel with the rest of the review according to the mode flags in the prompt:
   - **Normal standalone, `Paired review: primary` (without `For: develop-task`), or `For: develop-task` with `Reduction Pass ran: no` (or omitted):** start both `code-simplicity-review` and `test-review`.
   - **`For: develop-task` with `Reduction Pass ran: yes` (on `primary` or single Final Review):** skip `code-simplicity-review` (since `develop-task`'s Reduction Pass already ran simplicity cuts) and start only `test-review`; write `Code: none (checked in develop-task Reduction Pass)` under `Simpler code and tests` unless an obvious cut stood out while reading.
   - **`Paired review: secondary`:** skip both Step 6 specialists (`code-simplicity-review` and `test-review`) so paired reviews do not pay twice for the same advisory checklist; focus strictly on `P0`–`P2` defect discovery and verification, and write `Code: covered by primary paired review` / `Tests: covered by primary paired review` under `Simpler code and tests`.
7. Audit the diff directly yourself against the Review Checklist, repository conventions, and callers (on a large change `> 20` files or `> 500` lines, partition by module/layer and read targeted hunks systematically instead of skimming). Delegate `diagnosis-review` only when a failing runtime/test root cause is genuinely unclear. Attach diffs to specialists via `--include-diff` instead of rewriting patches by hand.
8. Correlate all evidence yourself; specialist output is evidence, not the verdict. The result is a list of candidate findings. A problem that two specialists report is one candidate.
9. Verify the candidates (Finding verification) before any of them reaches the report.

## Coverage and baseline verification

Check coverage of the requested behavior across relevant layers, not only the
tests and files the implementation chose; trace new supported variants into
story and fixture matrices, permission tests, and runtime flows. A green suite
or approved scope does not prove an omitted scenario. Report a missing artifact
only when the requested behavior or demonstrated repository practice requires
it.

Compare each credible finding with the base revision when available. Tie scope
to a requirement or preserved contract, not severity or file proximity. A
pre-existing issue that stops a requirement from holding is not automatically
out of scope; other out-of-scope risks are follow-up work, not defects or a
reason to broaden the patch. If origin or required behavior is unclear, report
the uncertainty instead of guessing or proposing new product behavior.

## Passed Check Reuse

Cite a passed test, CI job, or command instead of rerunning it when it ran on
the same commit, head, or diff after the relevant changes; its exact name and
result are known; its scope covers the touched code or risk; and no relevant
dependency, environment, configuration, or generated artifact changed since.

Rerun or supplement when it is stale, failed, flaky, skipped, cancelled, or of
unknown scope; ran on the base, an older commit, or before relevant changes;
does not cover the risk under review or a new review hypothesis; or the user
asks.

## Tests of the change

Every test the change adds or changes, an e2e test included, needs a passed run on the
head of the change that you can read: a CI job on that commit whose log names the test,
a clean-HEAD receipt from `agent-projects validation show --sha <head_sha>` naming the
command and commit, a recorded run with its command, commit, and result, or your own run. These are not
such a run:

- a green CI job that does not run the test, such as e2e that waits for a preview
  which failed or is off;
- a sentence in the PR or the ticket that it passed, with no command, commit, and
  result to read, such as "passed locally with the fix".

When you find no such run, run the test yourself, at every depth and without asking,
also when it takes a local stand and many minutes. One review wrote that a new e2e test
"ran neither in CI nor in this review" and gave the command for it. Nothing stopped
that run, and the developer was left to make it by hand to learn whether the test
passes at all.

- Run those tests alone, by file or by name, on the head of the change, not the suite
  they belong to.
- Start the run as soon as you know the tests, in the background where the runtime
  allows it: an environment takes minutes to come up, and the rest of the review goes
  on meanwhile. Runtime And Preview Verification says how to take a stand in UI Bakery.
- A test that fails is a candidate finding. First tell a failure of the code or of the
  test from a failure of the environment: read the error, and run the test once more
  when the environment is the likely cause.
- When the run is not possible, say under Not checked what you tried, the command and
  the error that stopped it, and what would make it possible. "Was not run", with no
  attempt behind it, is not an answer.

## Stated Validation Bars

A concrete bar in the requirements or target, such as `10/10 focused reruns`,
is part of the contract. Meet it when technically available.

- Count existing passes only when they match the commit, test target, environment, and command intent; run missing repetitions when safe.
- Stop and report a confirmed finding on any failed repetition.
- For a repository-approved external trigger, such as a PR comment starting focused e2e, do only that; do not edit PR metadata or lifecycle state.
- If credentials, environment, runner access, time, or safety block the bar, report a validation gap naming the blocker, not "weaker evidence".
- One green run never replaces a repeated-run bar unless the requirement owner relaxed it.

## Runtime And Preview Verification

With a preview URL, deployed build, or running local environment, safely test
high-risk UI/runtime behavior. UI: Browser/Playwright smoke checks of concrete
flows (visible state, network/runtime errors, navigation, loading/empty/error
states, responsive behavior when relevant); temporary probes only when they add
evidence beyond manual inspection or existing e2e. In UI Bakery, start a local stand
only as the Dev Stands section of
[`../develop-task/references/ui-bakery.md`](../develop-task/references/ui-bakery.md)
says, and remove it when the check is over. Backend: focused API,
service, migration, or integration checks via repository commands. Mutate
production-like data only where explicitly safe for testing.

Reach each new or changed control two ways: on a fresh load of its page, and after
moving to it from other screens of the application with no reload. A page reached by
navigation keeps what earlier screens loaded, such as styles and state, and can
behave differently: a search that filtered on a fresh load did nothing after another
screen had been opened first.

A change a user can see in the UI is checked this way and captured at every depth,
`standard` included: with no preview, on a local stand, and also when the author has
already attached screenshots or video to the ticket or the PR. The author's media show
what the author meant to show; they are not this review's check.

Capture visual evidence locally as
[`../visual-evidence/SKILL.md`](../visual-evidence/SKILL.md) describes when running
alone or as `Paired review: primary` (without `For: develop-task`, where `develop-task`
runs Visual Evidence itself). Under `Paired review: secondary`, skip routine visual-evidence
gallery capture (to avoid duplicate media walkthroughs), **but still use the live stand**
whenever you need to verify a runtime/UI/API hypothesis or test: `agent-projects stand take`
automatically attaches both paired reviewers on the same clean `HEAD` commit to **one
shared Docker stand** (when `stand take` returns `"shared": true` and `"stand_worktree"`,
invoke `<stand_worktree>/.agents/skills/run-bakery-dev-in-docker/scripts/bakery-dev-docker.sh`
— fallback `.codex/skills/run-bakery-dev-in-docker/scripts/bakery-dev-docker.sh` —
for `e2e` or `exec` so Compose targets that shared project, use unique test user/entity
emails per check so parallel requests do not collide, and run `agent-projects stand done`
when finished — containers stop only after the last holder releases). This review stays
strictly read-only: keep captured media local and report paths in the review report —
**never** upload media to Linear, edit issue descriptions, or post PR/Linear comments.
What the inspection finds wrong is a finding.

## Review Checklist

Look for happy-path-only behavior; missing null, empty, permission,
concurrency, retry, pagination, timezone, migration, rollback, or compatibility
handling; stale state, lifecycle, cache, event, subscription, or async races;
data loss, persistence drift, schema mismatch, or unsafe migrations; UI
workflow gaps, broken loading/error/empty states, inaccessible controls, or
layout regressions; and security, authorization, tenant isolation, secret exposure,
or unsafe external calls.

Also check, yourself when no specialist covers it: mismatch with stated requirements or
acceptance criteria, and deviation from repository practice without a justified reason.

Tests that overfit the implementation, miss the actual regression, duplicate coverage,
or are brittle, and unnecessary abstractions, scope expansion, dead code, or custom
logic where repository helpers or libraries exist, belong to the two specialists of
Workflow step 6.

## Simpler code and tests

A change can be correct and still larger than it needs to be, or covered by tests that
prove little. The developer wants to see that in every review, apart from the
findings, so the report always has the section Simpler code and tests.

Give the specialists of Step 6 a compact packet: the reconstructed requirements as a
numbered list, the diff (`--include-diff <base>..<head>` or `<base>`), and collected
validation evidence. Remind them that they run in a `read_only` sandbox: **do not attempt
to edit or mutate repository files for trial test runs** (which the sandbox refuses);
evaluate simplicity and test truthfulness statically from the diff, callers, and existing
test outputs, and leave runtime mutation probes to `finding-verifier`.

What goes into the section, each item with file and line and the exact action:

- **Code:** code the change added that can be deleted, merged, inlined, or replaced
  with a named existing helper while the requested behavior stays, with about how
  many lines go. A smaller way that would change a requirement belongs here too, with
  the requirement it would change.
- **Tests:** a test the change added that duplicates another, tests a helper instead
  of the behavior, would still pass if the changed code did nothing, or is brittle;
  and a requested behavior that no test proves. Say what to delete, rewrite, or add.

Rules:

- Only what this change added or changed. Older code is not a subject.
- An item must make the change smaller or its tests more truthful. A naming, style,
  or layout preference stays out of the report, as before.
- Check each item against the code before it goes in: that the helper exists and does
  the same, that the other test still proves the behavior, that nothing else calls
  what is cut. Drop what you cannot confirm. No finding verifier is needed.
- Put the largest gain first, and merge items that are one change.
- The section never changes the verdict. A claim that something behaves wrongly is a
  candidate finding and goes through Finding verification, whoever raised it.

## Evidence Standards

Be strict, not noisy: a finding needs a plausible failure path and concrete
evidence from code, requirements, tests, runtime, or a reproducible check.
Separate confirmed findings, credible risks needing owner judgment, validation
gaps, and open requirements questions. Do not bury important issues in a long
summary or present style opinions as blocking defects.

Not a finding:

- a problem that was there before the change, unless the change makes it
  reachable or worse, or it stops a stated requirement from holding;
- code that looks wrong but is correct once its callers and data are read;
- what a linter, typecheck, or existing test catches, unless that check did not run;
- a style, naming, or structure preference with no failure behind it;
- a failure that needs an input or state nothing can produce;
- a missing test or guard for behavior nobody asked for.

A way to make the change smaller, and a remark on what its tests prove, are not
findings either. They go to Simpler code and tests.

Explain each finding plainly: one finding per item, what happens today and what
goes wrong, with a concrete example, in the user's vocabulary rather than internal
IDs. When suggesting a simpler direction, start from how the repository already
solves the same problem elsewhere and say why it fits or does not. When the user
does not understand, explain the same finding again more simply before moving on.

## Finding verification

No candidate finding reaches the report until a fresh agent has tried to disprove it.
A reviewer asked to find problems always finds some; this step removes the ones that are not real.

Give each candidate a severity (see Output), then start fresh verifiers with no
conversation history, in parallel when the tool layer allows. A verifier is the
`finding-verifier` role, started the way this review starts its other roles:
through the runner where the review uses the runner, otherwise as a subagent.

- `P0`, `P1`, and `P2` candidates are grouped by the area of the code they touch,
  into at most two verifiers per review; when there are more areas, join the
  nearest ones. A verifier answers each of its candidates on its own, so grouping
  costs no candidate its check, and each verifier still has its own copy;
- `P3` candidates get none: keep one only when you can point to the exact line
  and the wrong result yourself, and drop the rest.

A candidate is every claim that the change makes something behave wrongly,
whether a specialist raised it or you did, including one you now believe is
wrong. Rate it by what it would break if it were true. However small the diff, a
`P0`, `P1`, or `P2` candidate is closed in one of two ways only:

- a verifier answers it;
- you run a check, such as a test, a probe, or a command, and its output shows
  that the claim is wrong. Give the command and the output under Dropped claims.

Reading the code yourself does not close a candidate: a claim you would drop
after reading goes to a verifier. The same holds for the list under Evidence
Standards: whether a claim of wrong behavior is older than the change, correct
after all, or unreachable is for a verifier or a run to show.

Give a verifier only this, for each of its candidates:

- the claim in one or two sentences: the input or state, and what goes wrong;
- the requirement or contract it would break, with its source;
- the diff, the base revision, and the paths involved.

Do not give it the severity, the reasoning behind a claim, candidates that belong
to another verifier, or your opinion: a verifier that sees a verdict tends to
repeat it.

A verifier never writes in the repository checkout. In runner mode, dispatch each
verifier directly with `--role finding-verifier --profile <p> --no-manifest --workspace /absolute/worktree --ephemeral-copy`
(omit `--for`; `--for` applies only to `code-simplicity-review`/`test-review`, while
`finding-verifier` already takes the review tier and `--vendor cross` automatically):
`dispatch` automatically creates an isolated detached git worktree copy (with any local
changes overlaid, `node_modules` linked, and `front/dist` created as a real writable
directory excluding `test-out`/`out-tsc` so Karma runs inside the copy), runs `finding-verifier` there, preserves any
`probes/` scripts under `probes_dir` in the result YAML, and deletes the disposable copy
on exit. Parallel verifiers each get their own `--ephemeral-copy` automatically (do not
waste turns running `git archive` by hand unless `--ephemeral-copy` is unavailable). A
verifier that cannot run a network/Docker check in its sandbox returns `could not check`
with the exact command, and main runs it.

Ask the verifier to try to prove each claim wrong and to return one result per
claim, with evidence:

- `confirmed`: it reproduced the problem or traced the exact failing path. It
  names the command, test, probe, or request with its output, or the path with
  file and line. It also says how the base revision behaves, from the same check
  on the base or from the base code: the problem is new, older and made reachable
  or worse by the change, or older and unchanged.
- `did not hold up`: the claim is wrong, and why.
- `needs a decision`: the code does what the claim says, and whether that is
  wrong depends on intent the requirements do not settle.
- `could not check`: what blocked the check and what would settle it.

Ask the verifier to run a check before it relies on reading: a focused test, a
temporary probe, or a request against the preview. A claim about what happens
while the code runs, such as timing, the order of events, the state after an
action, or what the user sees, calls for a run. Reading alone settles only what
the code shows directly, such as a missing branch or a wrong condition. A result
that rests on reading alone says why no check was run, and the report repeats
that reason.

Then place each candidate in the report:

- `confirmed`, and new or made reachable or worse by the change: Findings;
- `confirmed`, older and unchanged: Details, as an older problem. It is a
  follow-up and never a reason to change this PR. The exception is an older
  problem that stops a stated requirement from holding: that is a finding;
- `needs a decision`: Needs from you;
- `did not hold up`: Details, as a dropped claim with the reason;
- `could not check`: Checked and not checked, under Not checked.

Behavior that the author already put to the developer as an open question, in
the ticket, the PR, or a report, is the developer's decision even when a verifier
confirms it: put it under Needs from you, not under Findings. Details lists only
what was checked: leave out an older problem you only suspect.

Before the report, search the tracker and the ticket records for an open or recent
ticket that already covers each confirmed finding and each older problem, by its cause
and by its code, as brainstorm-task does for sibling tickets. A reviewer job has no
tracker, so the main chat does this. Name the ticket in the item: an older problem
that has one is "already filed as <ticket>", and one that has none says so with what
you searched for. Never write that no ticket exists without that search: one run wrote
it about an injection that two tickets covered, and three queries found them.

Do not overrule a verifier with your own opinion; when you disagree, give it new
evidence once, and its second answer stands. A defect directly reproduced by a failed
Playwright assertion during Visual Evidence needs no separate verifier. A repeat review after a round of fixes, however small the round,
is a full review: its candidates go to verifiers the same way, because nothing is
fixed after it and what it reports goes to the developer. If verifier agents are unavailable, verify each candidate
yourself the same way, starting from the claim alone, and say so under Details.

## Output

Write the report from this template. Keep every heading and field in this order and
write `none` where a section has nothing. When the request says `For: develop-task`,
omit the three explanatory PR sections (`What this PR does`, `Why it is needed`, and
`How it works`) and start directly with `### Verdict`: the run that reads the report
wrote the change, and every line of it is read in full there. Keep the
headings and field names in English exactly as written, whatever language the
text under them is in. Before sending, check that no heading or field is missing.

```markdown
### What this PR does
<what a user or a caller sees: how it was and how it is now, with one real example>

### Why it is needed
<the problem or request behind it, and who ran into it>

### How it works
<the path in order: what starts it, what the code now does at each step, and where the result ends up>

**Not obvious:** <what a reader would not guess: a constraint, an order, a special case, a trade-off; or none>

### Verdict
<ready | ready after fixes | not ready | cannot tell>: <the reason and the remaining risk, in one or two sentences>

### Needs from you
<nothing, or each decision as a numbered question: what the code does, the options, and a recommendation that a plain "yes" accepts; for a choice of how to fix a finding, only the finding's title, the options in a few words each, and the recommendation>

### Findings
#### <P0 | P1 | P2 | P3> — <what goes wrong, in plain words>
- **What happens** — <the steps or input, what the user or caller gets, and what they should get>
- **Why it matters** — <who is affected and how badly>
- **Where and since when** — <file and line; new in this PR, older and made reachable or worse by it, or older and stops a named requirement from holding>
- **How it was confirmed** — <the check that was run and its result; or the code path that was traced, and why no check was run>
- **Fix direction** — <one or two sentences, not a full plan unless asked; when the fix is the developer's choice, each option with what it costs and what it leaves, and which one you recommend>

### Simpler code and tests
- **Code:** <each place the change can be smaller or simpler: file and line, what to delete, merge, inline, or replace with which existing helper, and about how many lines go; or none>
- **Tests:** <each added test that is duplicate, brittle, tied to the implementation, or would pass if the changed code did nothing, and each requested behavior no test proves: file and line, and what to do; or none>

### Checked and not checked
- **Run in this review:** <checks and their results>
- **Reused:** <passed checks cited, with commit and result>
- **Not checked:** <what, why, and what would check it>

### Details
- **Dropped claims:** <each rejected claim and what rejected it: a verifier and its reason, or your own check with the command and its output; one item each>
- **Older problems:** <each confirmed problem that was there before this PR and where, one line each; follow-ups only>
- **How the review ran:** <this chat and each agent used, formatted as `<tier> <effort> (<exact model id>)` for the vendor that ran, or the manual fallback>

### Suggestions
<each thing this review showed could be better in this skill, the repository's instructions, or its checks: what happened, what to change, and where; or none>
```

*(When `agent-review` appended `### Architecture & Scope Sanity (Blind Goal-First Baseline)` for a large or test-heavy PR, keep and highlight that comparison right after `### Simpler code and tests` so the developer immediately sees how the PR's total footprint, repo analog, and test layer compare to a clean-room baseline.)*

Suggestions are only for friction this review showed in the workflow and the tooling: a
command or context that was hard to find, an instruction that was wrong or stale, a
mistake a check could have caught, or a correction the user says they have given
before. Remarks about the reviewed change stay in Findings and in Simpler code and
tests. Prefer a lint rule, type, test, or CI check; propose a written rule only when no
tool could catch it. Trace each to a specific moment of this review and change nothing
yourself.
[`../develop-task/references/suggestions.md`](../develop-task/references/suggestions.md)
has the full rules.

Needs from you and Findings never tell the same thing twice. When the developer has
to choose how to fix a finding, the finding keeps what happens, the evidence, and each
option with its cost under Fix direction; the question names the finding by its title
and gives only the options in a few words and the recommendation. For example: "How to
fix P1 «At 64 actions at once the datasource process runs out of memory»: (a) go back to
8 actions and 32 in the queue; (b) keep 64 and admit actions by the size of their data.
I recommend (a); the finding says why." A decision that is no finding, such as an open
requirement, is told in full under Needs from you. Never ask whether to post the review:
the developer asks for that when they want it.

Severity is `P0` critical, `P1` blocks the merge, `P2` should be fixed, or `P3`
minor; order findings by it. The verdict follows from them: `not ready` with any
`P0` or `P1`, `ready after fixes` with `P2` findings and nothing higher, `ready`
with no findings or only `P3`, and `cannot tell` when a missing requirement or an
unchecked risk decides the answer. With no findings, write `none` under Findings
and still fill in the other sections. Simpler code and tests does not enter the
verdict.

The first three sections are what the developer reads to remember the task, so
write them for someone who knows the product but has not seen this code and does
not remember the ticket:

- Start from what a user or caller could not do, or saw, before the change, then
  what they see now. Give one example with real values: a screen, a request, a
  setting.
- In How it works, walk the path once, in order. Name at most the three or four
  places in the code that matter, and say what each does before giving its name.
- Under Not obvious, put what would surprise a careful reader. If nothing would,
  write `none` rather than restating the summary.
- Use the words of the ticket and the UI. Explain any other term in the same
  sentence, with no internal IDs, file lists, or review jargon.
- Cut a sentence that would fit a report about another PR.

Base these sections on the diff, ticket, and PR; label anything undocumented as an
inference, and do not invent product intent.
