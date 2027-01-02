---
name: visual-evidence
description: "Capture and verify how a change looks and behaves: walk main scenarios on a running build with Playwright assertions (DOM, API, boundingBox geometry), record smooth video and screenshots, collect API/agent logs and Storybook story URLs, and hand the verified media back to the calling workflow (or chat). Does not own tracker/PR posting when called from an outer workflow."
---

# Visual Evidence

> **Capture & verification only — caller owns posting:** this skill captures and verifies screenshots, smooth `.mp4` videos, Playwright assertions, API logs, and Storybook story links. It does **not** decide how or where to post to trackers/PRs when invoked from another workflow:
> - **Outer development workflow (e.g. `$develop-task` + `$develop-please` in UI Bakery):** follow the outer workflow's publishing rules exclusively (in UI Bakery, read [`references/ui-bakery.md`](references/ui-bakery.md) for capture/Storybook URLs and let `$develop-please` own all Linear & PR updates — media goes inside the Linear **issue description under `Solution`/`Problem`**, never as a separate comment or PR body edit).
> - **Read-only review (`$review-task`):** **strictly read-only** — never upload to Linear or edit tickets/PRs. Keep media locally (`files/<ticket>/` under `$project-scope`, or `.agent-reports/` / chat artifact) and reference it in the review report.
> - **Standalone `/visual-evidence`:** deliver screenshots and videos directly in chat; upload/post to a tracker only when the developer explicitly asks.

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

- **All affected UI surfaces (no partial capture):** before capturing, list every UI entry
  point / host component that renders or is affected by the change (for example, low-code
  dialogs, Custom Apps settings, org/account menus, or both builder and published app) and
  capture each distinct surface. Never present a single surface as complete visual evidence
  while leaving sibling surfaces uninspected.
- **Feature-flagged / env-gated UI must be captured ENABLED:** if the changed UI is gated
  by an env var or feature flag that defaults to empty/off on the PR preview, recording the
  preview with the feature turned off is **invalid evidence** (it shows only the old/disabled
  fallback). Capture on a local stand or preview with test keys/flags enabled, and record
  **enabled + interactive + failure/error states** — never happy-path-disabled only.

## Write down what to expect first

First list the cases: for every page or surface the change touches, its main successful and
its main failing cases. Each one ends with the file that shows it, or with the reason it
cannot be recorded; none is left out in silence.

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
  worktree at the change's commit (or a `git archive` export into `/tmp/` when worktree
  creation is disallowed, such as in Claude `--worktree` or Project Threads), never in
  the task's worktree, and never commit it. Only when the change is not committed yet,
  keep the spec in a git-ignored folder of the task's worktree, and remove it when done.
- Install that worktree's own dependencies and the Playwright browser it pins; another
  checkout's `node_modules` can be weeks older.
- Turn on video at `deviceScaleFactor: 1` and the e2e viewport, and log the API responses
  the scenario depends on. **Do not** set `launchOptions.slowMo` when stepping mouse moves
  or typing (it throttles every step into ~1–4 FPS stop-motion) — use explicit short holds
  between actions (`500–800 ms`) or reuse
  [`../ui-mockup/scripts/smooth-video.mjs`](../ui-mockup/scripts/smooth-video.mjs) (visible
  smooth cursor + ease-in-out glide + white-intro trim + constant-30fps H.264 `.mp4`).
  Wait for a visible state, not a fixed time, before each screenshot, and then for the end
  of its transition: a checkbox caught in the middle of its animation shows neither state.
- A scratch spec breaks on small details, such as a menu that Escape does not close.
  Fix it and rerun; a failed capture is not evidence.
- **Never** call `locator.screenshot()` (or any cropped/resized screenshot) while
  `recordVideo` is active: Chromium resizes the compositor and leaves solid grey `#808080`
  strobe frames in the video. Take element/Retina screenshots in a separate context without
  `recordVideo`, after the recording stops, or crop them from a full-viewport screenshot.

Remove the worktree and temporary files when done, after the inspection.

## Verify what you captured

Frames looked at later miss dynamic loading states, layout jank, and timing bugs, so
the walkthrough is verified deterministically and visually while it runs:

- **Assertions inside the scratch Playwright spec:** assert every key visible state from
  your expected list (text, enabled/disabled, loading/empty/error states, expected API
  status and payload values, and zero unexpected `console.error` / `pageerror` / 5xx
  responses). For any control that changes state in place (idle -> hover / active /
  recording / loading / disabled), also assert `boundingBox()` geometry stability
  (`width`, `height`, baseline `y` within `<= 2px` unless a resize is explicitly requested)
  so directive-driven regressions (e.g., an icon button losing `.icon-only` and stretching
  from square to wide rectangle) fail automatically.
- **Self-check the screenshots (parity, not just presence):** open the captured `before`
  and `after` screenshots yourself (`read_file`) and inspect them side-by-side against
  neighboring controls and any approved `/ui-mockup` / `before` state: verify shape and
  aspect ratio (square vs rectangle), width/height, padding, border-radius, background,
  contrast (dark vs light theme), and alignment. Treat any unintended geometry/style drift
  as a defect before posting.
- **Defect handling:** any failed assertion or visible regression goes back through the
  calling workflow's fix path (in `develop-task`), becomes a finding (in `review-task`),
  or is reported directly to the developer with the video and screenshots.
- **A watcher of the frames only compares states:** the Playwright assertions stay
  mandatory, and nothing replaces them. A workflow may add one job that looks at frames
  cut from the video and at the screenshots, as `review-task` does after its evidence
  step, but only to compare what they show with the requirements and the expected states;
  it never judges timing, smoothness, flicker, or animation, and what it claims is
  verified like any other finding. Post the recorded video, before/after screenshots,
  and the Playwright assertion summary directly so the developer can judge real motion
  and UX in seconds.

## Storybook & Delivery

- **Storybook links:** when the build serves Storybook and the change adds or touches
  stories (or components that have them), collect direct links to each affected story from
  Storybook's `index.json` with a short note on what to check (for example, "open the
  popover, check the `this chat` badge") and hand them to the calling workflow together
  with the captured media. Do **not** post a separate Storybook comment when an outer
  workflow owns tracker updates.
- **Formatting videos & screenshots for humans:** when delivering media (in chat or when
  an outer workflow / explicit user request embeds it in a tracker), put each video on its
  own `▶ Video (<duration>): <what it shows>` line next to the screenshot of its key state,
  never hidden inside a sentence or collapsible block, and add one line stating what was
  verified (Playwright assertions + visual parity check) and whether any defect was found.
- **Standalone delivery (only when invoked directly by the user):**
  - Show screenshots and videos in chat (inline artifact / `SendUserFile` / private Remote
    Control page per [`../project-master/references/hosts.md`](../project-master/references/hosts.md)).
  - Upload to Linear (`prepare_file_upload` + raw-bytes `PUT`) and post/embed ONLY if the
    developer explicitly asked to update the ticket (and never paste raw local paths into
    a tracker). Never post on another person's ticket or PR without asking.

## Mockups before code

For throwaway UI mockups before production code exists — standalone, during
`$brainstorm-task`, or for `$develop-task draft` — use
[`../ui-mockup/SKILL.md`](../ui-mockup/SKILL.md): it handles disposable detached
worktrees, narrowed Storybook fast start, shared-VM memory reservation, HMR variant
captures, and clean teardown without touching the working branch.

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
