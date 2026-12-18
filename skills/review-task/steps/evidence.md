# Record the change

A user can see this change. Record its main scenarios on a running build, so that the
developer sees it work and a watcher can compare the recording with the request. Follow
the visual-evidence skill for what to capture, how to capture it and how to verify it:
expected states written from the request first, Playwright assertions inside the
walkthrough, a video and screenshots of each key state.

Use a running build in this order — never skip just because a preview is building or
memory is busy:

1. Use the PR preview if live; if building or missing, run
   `agent-review wait-preview <run folder>` (with the repository reference's flags) so
   Python waits for or triggers it once.
2. Only if the preview fails, is unavailable, or lacks required local env flags, take a
   minimal stand from `checkout/` via
   `agent-projects stand take <services> --wait 30 --cwd <run folder>/checkout`, so Python
   queues for memory and the run releases it after `evidence.yaml`.
3. Remove scratch Playwright specs from `checkout/`. Save media under `evidence/` in the
   run folder (never in `checkout/`).

Except for one preview-start comment allowed by the repository reference, stay read-only.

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

Paths are relative to the run folder, never absolute or with `..`. A `done` scenario has
at least one video or screenshot. Write `status: skipped` only when unreachable after
trying preview and stand, explaining why in `reason`; skipping blocks a `ready` verdict.
