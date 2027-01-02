# Walk the scenarios on the pushed change

See the pushed change work before it is handed over: walk its scenarios on the running
change, with assertions on what must be true, and record them. Follow the visual-evidence
skill. What this walk finds goes into the next fix together with what the other checks
find, so report it and change no code.

Which scenarios:

- the main scenarios of the Scope's requirements, or of the ticket;
- every scenario a review asked for: a line with `Scenario:` in `review-warnings.md`;
- after a fix, all of the earlier walk again, with its cases, under the same names. Its
  `evidence.yaml` is in the list below;
- everything `missing-from-recording.md` names, when it is there: a job that watched the
  last recording found it missing. Record all the rest again with it.

Before you record anything, write `cases`: for every page or surface the change touches,
its main successful and its main failing cases. A change of sign-in, password reset and a
join request has three surfaces, and a video of the sign-in alone leaves two of them out.
Each case names the file that shows it, or says why it cannot be recorded; a surface with no
failing or no successful case gets that case too, with the reason there is none. A job that
watches the recording does not take the list for complete.

Where each one runs: the place `stand.yaml` names serves the pushed head, and the pull
request's preview is the default. Run a scenario on a local stand when the preview cannot
do what it needs, as the text of `steps/stand.md` says, and write why. When `stand.yaml`
says there is no place, look first whether the preview has come up since.

A failed assertion is a defect of this change and starts a fix. The assertions of a walk are
what the walk itself ran; a red check of the pull request is not one of them. When the change did not
cause it, put the proof in `not_this_change`: the same step failing without the change, or
the developer's answer that it is fine.

Save the media in `evidence/` beside `evidence.yaml`: a job compares them with the request.
Keep the scripts of the walk and the results they print in `walk/` there too, not in the
machine's temporary folder: when your context fills up, another chat finishes this step from
what lies there.
Publish nothing yet: the last walk's media go to the ticket at the report, when the final
check is clean. Leave the places running; the run gives its stand back.

Write `evidence.yaml`:

```yaml
status: done                 # or not_needed, or skipped
reason: ""                   # not_needed: why there is nothing to walk; skipped: what stopped the walk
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
    not_this_change: ""      # with a failed assertion that this change did not cause: the proof
```

Paths are relative to the folder of `evidence.yaml`, never absolute or with `..`. A `done`
scenario has at least one video or screenshot. `not_needed` also fits when the developer
answered that the walk is not wanted; name the answer. `skipped` means that the walk was
needed and nothing could be reached, neither the preview nor a stand: the run then asks the
developer, and hands nothing over.
