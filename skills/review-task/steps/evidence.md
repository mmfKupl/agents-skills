# Record the change

A user can see this change, or its review named a scenario to run: `visible_change` and
`warnings` in `run.yaml` say which. Record the main scenarios of a visible change, and every
named one, on a running build, so that the developer sees it work and a watcher can compare
the recording with the request. A scenario without a page gets a screenshot of its output. Follow
the visual-evidence skill for what to capture, how to capture it and how to verify it:
expected states written from the request first, Playwright assertions inside the
walkthrough, a video and screenshots of each key state.

Before you record anything, write `cases`: for every page or surface the change touches,
its main successful and its main failing cases. A change of sign-in, password reset and a
join request has three surfaces, and a video of the sign-in alone leaves two of them out.
Each case names the file that shows it, or says why it cannot be recorded; a surface with no
failing or no successful case gets that case too, with the reason there is none. A job that
watches the recording does not take the list for complete.

When `missing-from-recording.md` is among the files, record what it names too. Keep every scenario
and case of the earlier walk, under the same names; a case that cannot be recorded gets its reason.

The repository's preview of the pull request is the default place. When
`stand.yaml` names it, use that address: it serves this change already, and the verifiers use
it after you. When `stand.yaml` names a local stand or no place, look first whether the
preview has come up since, and when it is not active, bring it up as the text of the `stand`
step, `steps/stand.md`, says. A preview that is still building is a reason to wait, not to
record elsewhere or to skip.

Decide scenario by scenario. One that the preview cannot show runs on a local stand, the one
`stand.yaml` names or one of `checkout/`, and its `why` says what the preview could not do:
it did not come up, or the scenario needs a server setting, a mocked or failing dependency,
data that cannot be prepared there, or another mode of the product. Walk also the scenarios
that the review's warnings in `run.yaml` name with `Scenario:`. Leave the places running; the run gives
its stand back at its end.

Save media under `evidence/` in the run folder, never in `checkout/`, and remove scratch
Playwright specs from `checkout/`. Except for one preview-start comment allowed by the
repository reference, stay read-only. Keep the scripts of the walk and the results they print
in `walk/` in the run folder, not in the machine's temporary folder: when your context
fills up, another chat finishes this step from what lies there.

Write `evidence.yaml` in the run folder:

```yaml
status: done                 # or skipped, or not_needed when no user can see the change
reason: ""                   # with skipped and not_needed: why nothing was recorded
cases:                       # every case of the change, listed before anything is recorded
  - surface: <a page or surface the change touches>
    outcome: success         # or failure
    case: <what the user does there and what happens>
    file: evidence/<file>    # the video or screenshot of a scenario that shows it
    reason: ""               # with no file: why this case cannot be recorded
scenarios:
  - name: <the scenario, in the request's words>
    ran_on: preview          # or local
    why: ""                  # with local: what the preview could not do for this scenario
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
trying the preview and a stand, explaining why in `reason`; skipping blocks a `ready` verdict.
Write `not_needed` only when `visible_change` is false and the named scenario is already
answered without a walk, and say in `reason` by what.
