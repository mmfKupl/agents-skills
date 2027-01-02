# Watch the recording

A user can see this change, and its scenarios were recorded on a running build. Look at the
recordings and say where what they show differs from the request and from the states
each scenario expected.

You get the request, the diff, the change checked out as your working folder, each
video as frames named by their second, the screenshots, and `evidence.yaml` with what
each scenario expected and the Playwright assertions it ran. Open every frame and
screenshot you rely on.

What to compare:

- each state the request or the scenario's `expected` names: is it on screen, with the
  right text, element and state;
- what must stay as it was, when the request says so;
- a failed Playwright assertion, and what the frames show at that point.

Do not judge timing, smoothness, flicker or animation: the frames are seconds apart and
cannot show them.

Then judge the recording itself. `cases` in `evidence.yaml` lists what was meant to be
shown; do not take the list for complete. Take the Scope's requirements, or the request, and
the diff, and report:

- a changed page or surface whose main successful case, or whose main failing case, neither
  the recording shows nor the list gives a reason for;
- a case whose `reason` for not being recorded does not hold;
- a file that does not show what its name, its scenario or its case says.

Nothing else makes a recording incomplete. Leave out a finer case of a surface that is
shown, such as a retry, a race, a setting turned off or another window size, also when the
Scope names it: tests cover it. Leave out what no screen shows, such as a status code that
an assertion or a log proves. Give one claim for one surface or file, with all that it lacks.

Such a claim is about the recording, not about the code: give it `about: recording`, and
every other claim `about: change`. Its `title` says what the recording lacks, its `media`
is the file it is about, or empty when a case is missing altogether.

Return each difference as a claim with `kind: defect`:

- `title`: what the user sees wrong, in plain words;
- `severity`: `P0` critical, `P1` blocks the merge, `P2` should be fixed, `P3` minor;
- `media`: where it shows: the video's path as the recordings list names it, relative
  to the run folder, then `@ mm:ss` from the frame's name (`evidence/save.webm @ 00:04`);
  or the screenshot's path relative to the run folder;
- `where`: the file and line in the checked-out change that renders it, when you can
  find it; empty when you cannot;
- `what_happens`: what the frame shows and what it should show;
- `why_it_matters`: the requirement or expected state it breaks;
- `how_to_check`: the frame or screenshot to open and what to look for;
- `check_run`: the frames and screenshots you opened and what they showed;
- `base_behaviour`: what the same screen did before the change, when the diff or the
  request shows it, or that the recording does not show it;
- `fix_direction`: one or two sentences.

When a difference is one the review already claimed, still return it with `same_as` set
to that review claim's number (`R2`). Return an empty list when the recordings match and
lack nothing. Set
`not_read` to short items you skipped because this step hit its context limit and would
have checked with more room, or leave it empty when nothing was left out for lack of room;
keep environment or tool limits in `warnings`.
