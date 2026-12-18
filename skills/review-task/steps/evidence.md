# Record the change

A user can see this change. Record its main scenarios on a running build, so that the
developer sees it work and a watcher can compare the recording with the request. Follow
the visual-evidence skill for what to capture, how to capture it and how to verify it:
expected states written from the request first, Playwright assertions inside the
walkthrough, a video and screenshots of each key state.

Use the running build for this change in this exact order — do **not** skip visual
evidence just because a preview is still building or host memory is busy:

1. If the pull request's preview is already up for the reviewed head, use it.
2. If a preview build is queued or running, wait for it in Python with
   `agent-review wait-preview <run folder> ...` (passing the options from the
   repository's reference, if any) and use the preview once it is ready.
3. When no preview build exists, start one the way the repository's reference says (if
   any) and wait for it in Python via `agent-review wait-preview <run folder> --trigger-comment ...`.
4. Only when the preview build fails, no preview mechanism exists for this repository,
   the review has no pull request, or the scenario requires local env flags the preview
   lacks, start a local stand from `checkout/` through the shared stand queue
   (`agent-projects stand take <minimal services> --wait 30 --cwd <run folder>/checkout`),
   so Python waits in line for memory and the run releases that stand once
   `evidence.yaml` is written.
5. Remove any scratch Playwright specs you added to `checkout/` when done. Save each
   video and screenshot under `evidence/` in the run folder, never inside `checkout/`,
   which is removed when the run ends.

Except for a single preview-start command comment explicitly allowed by the repository's
reference, this review stays read-only: post nothing else to the tracker or the pull
request.

Write `evidence.yaml` in the run folder:

```yaml
status: done                 # or skipped
reason: ""                   # with skipped: why nothing was recorded
scenarios:
  - name: <the scenario, in the request's words>
    expected:                # the states the request asks for, written before the walkthrough
      - <state>
    video: evidence/<file>   # or empty when the scenario has no video
    screenshots:
      - evidence/<file>
    assertions:              # the Playwright assertions the walkthrough ran
      - check: <what was asserted>
        result: passed       # or failed
```

Paths are relative to the run folder, such as `evidence/save.webm`, never absolute and
never with `..`. A scenario that is `done` has at least one video or screenshot.
Writing `status: skipped` is allowed **only** when the change is not reachable at all
after exhausting the preview wait/trigger and the stand queue; explain every attempt and
failure in `reason`. A skipped recording on a visible change is a blocker for `ready`
(the report's Verdict cannot be `ready`).
