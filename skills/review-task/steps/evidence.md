# Record the change

A user can see this change. Record its main scenarios on a running build, so that the
developer sees it work and a watcher can compare the recording with the request. Follow
the visual-evidence skill for what to capture, how to capture it and how to verify it:
expected states written from the request first, Playwright assertions inside the
walkthrough, a video and screenshots of each key state.

Use the change checked out in `checkout/` of the run folder: start a stand from it the
way the repository's rules say, running the stand commands in `checkout/` (or passing
`--cwd <run folder>/checkout`), so that the run releases that stand once `evidence.yaml`
is written. Remove the scratch Playwright specs you added to `checkout/` when done. Save
each video and screenshot under `evidence/` in the run folder, never inside `checkout/`,
which is removed when the run ends. This review stays read-only: post nothing to the
tracker or the pull request.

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
never with `..`. A scenario that is `done` has at least one video or screenshot. When no stand can be had, the build does not
start, or the scenario cannot be reached, write `status: skipped` with the reason and
go on: the review does not wait for a recording, and this is never a question for the
developer.
