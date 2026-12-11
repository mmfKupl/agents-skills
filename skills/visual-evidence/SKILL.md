---
name: visual-evidence
description: "Show how a change looks and behaves: walk its main scenarios by hand on a running build with Playwright assertions, record video and screenshots, keep the matching API or agent output, and post them where the developer will see them. Use when the user asks to see a change, and from develop-task, develop-please, brainstorm-task, and review-task when a change has visible or runtime behavior."
---

# Visual Evidence

At entry in a standalone interactive chat, run `${CODEX_HOME:-$HOME/.codex}/tools/agent-runner/bin/agent-projects model-check visual-evidence`; if `fit != ok`, show its one-line `message` once in your reply without stopping work.

The developer should see the result without building it locally. Evidence shows the
change working, scenario by scenario, as a user or a caller of the API would see it.
Recording a scenario does not check it: verify expected DOM states, transitions,
loaders, API payloads, and clean console/network output with real Playwright assertions
inside the walkthrough script, and inspect the final screenshots yourself before posting.

## What to capture

Choose by what the change touches; a change can need several:

- **UI:** a video of each main scenario walked by hand, and screenshots of its key
  states. Add a `before` screenshot from the base build when the change alters
  something that existed. Take `before` and `after` with the same account, data,
  viewport, and UI state, so that the change is the only difference between them.
- **API, MCP, or jobs:** a short readable log of request and response for each
  scenario. Add a screenshot when the result also shows in the UI.
- **Agent or chat behavior:** the agent conversation and a screenshot of what it
  produced.
- **Nothing visible:** one line saying why, instead of evidence.

The scenarios come from the requirements: the main path first, then the cases the
change exists for. Include the states a user can reach on the changed screen, such as
hover, keyboard focus, disabled, loading, empty, and error, and the narrow width when the
layout can be narrow. Keep the API responses behind each screenshot: a
screenshot alone cannot tell a rounding rule from a stale value. When what you see
differs from what you expected and the requirements do not settle it, report it as a
question, not as a bug.

## Write down what to expect first

Before the walkthrough, list what the developer should see at each key state of each
scenario: which elements are there, their text and state, and what must stay as it was.
Take the list from the requirements, the design, and the same screen on the base build,
not from the new code: a list written from the code can only confirm what was built.

## How to capture

Main does this, since runner jobs have no network. Run against the closest build that
contains the change: the PR preview once it exists, otherwise a local stand or the
repository's Storybook.

- Walk the scenarios with a scratch Playwright spec that reuses the repository's e2e
  fixtures and page objects for sign-up, sign-in, and navigation. Put it in a disposable
  worktree at the change's commit, never in the task's worktree, and never commit it.
  Only when the change is not committed yet, keep the spec in a git-ignored folder of
  the task's worktree, and remove it when done.
- Install that worktree's own dependencies and the Playwright browser it pins; another
  checkout's `node_modules` can be weeks older.
- Turn on video, a short `slowMo`, and the e2e viewport, and log the API responses the
  scenario depends on. Wait for a visible state, not a fixed time, before each screenshot,
  and then for the end of its transition: a checkbox caught in the middle of its
  animation shows neither state, and the inspector cannot confirm it.
- A scratch spec breaks on small details, such as a menu that Escape does not close.
  Fix it and rerun; a failed capture is not evidence.
- Take a cropped or zoomed screenshot after the video has stopped, or cut it from the
  full screenshot: one taken during the recording leaves a grey frame in the video.

Remove the worktree and temporary files when done, after the inspection.

## Verify what you captured

Static frame inspection by a separate LLM misses dynamic loading states, layout jank,
and timing bugs. Instead, verify the walkthrough deterministically and visually:

- **Assertions inside the scratch Playwright spec:** assert every key visible state from
  your expected list (text, enabled/disabled, loading/empty/error states, expected API
  status and payload values, and zero unexpected `console.error` / `pageerror` / 5xx
  responses).
- **Self-check the screenshots:** open the captured `before` and `after` screenshots
  yourself (when your tool supports reading images) to confirm readability, layout
  alignment, and visual parity with nearby controls before posting.
- **Defect handling:** any failed assertion or visible regression goes back through the
  calling workflow's fix path (in `develop-task`), becomes a finding (in `review-task`),
  or is reported directly to the developer with the video and screenshots.
- **No separate `visual-review` LLM call:** post the recorded video, before/after
  screenshots, and Playwright assertion summary directly so the developer can judge
  real motion and UX in seconds.

## Storybook

When the build serves Storybook and the change adds or touches stories, or components
that have them, post a Storybook comment of its own: a direct link to each affected story,
with what to look at or click, for example "open the popover, check the `this chat`
badge". Take the story IDs from Storybook's `index.json`. Post it before the final report,
never inside the report or one of its collapsible blocks, and link it from the report.

## Where to post

Post only after the inspection, and add one line with it: what was inspected, and what it
found and how that was resolved, or that it found nothing.

- Upload files to the tracker, for Linear with `prepare_file_upload` and a PUT of the
  raw bytes, and post them in a ticket comment: the video and screenshots first with one
  line per scenario, API logs and details in a collapsible block.
- Trackers such as Linear show an uploaded video only as a plain link, which is easy to
  miss. Put each video on its own line that says it is a video, what it shows, and how
  long it is, for example `▶ Video (40 s): sign in, open the app, the 500 page appears`,
  next to the screenshot of its final state. Never hide a video link inside a sentence or
  a collapsible block.
- Link the same comment from the PR when the outer workflow owns a PR.
- In a chat app that can show files, also send the files to the developer. A chat
  reached through Remote Control cannot send a file: there, keep the files where the
  report names them, say so in one line, and when the developer asks to see them,
  publish the report with its videos and screenshots as one private page, as
  [`../project-master/references/hosts.md`](../project-master/references/hosts.md)
  says under "Show a file on the phone".
- Ask before posting on a ticket or PR that another person owns, unless the active
  workflow already authorizes its comments.

Never paste local paths as evidence.

## Mockups before code

For brainstorm-task and `$develop-task draft`, when the idea is visual, try it before code
exists: change a story or a page in a disposable worktree, run Storybook or a local
stand, and capture one or two variants. Show them with the proposal, say they are
mockups, and commit nothing from that worktree. A mockup needs no inspector: look at it
yourself before showing it.

## Suggestions

Friction in getting the evidence, such as a stand that would not start, a sign-in step
that a reference got wrong, or a tool that could not record, goes into the
`Suggestions` of the workflow that called this skill. When the developer asked for the
evidence directly, end the answer with a line `Suggestions:`, as
[`../develop-task/references/suggestions.md`](../develop-task/references/suggestions.md)
says.

## Repository specifics

In the UI Bakery monorepo, read [`references/ui-bakery.md`](references/ui-bakery.md): its
stands, sign-in, Storybook, and preview MCP rules, which replace `$develop-please`'s
Screenshot Evidence. In another repository, its own workflow skill says which stands exist
and how to sign in.
