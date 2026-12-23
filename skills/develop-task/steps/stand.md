# Find where the pushed change runs

The pull request's checks are running. Meanwhile each fixed finding is checked again, the
fix is reviewed, and you walk the scenarios. One place serves all of that, and the jobs
cannot make it: they have no Docker. The pushed head is `pushed` under `develop` in
`run.yaml`, the pull request is `pr`, the worktree is `work`. How to reach a place is in
the repository's own rules, and in the file named after the repository under review-task's
and this skill's `references/`.

Nothing to run at all, such as a change of documents or of tests alone: write
`not_needed` with that reason.

The pull request's preview is the default. It must serve the pushed head:

- While it is being built, wait:
  `agent-review wait-preview --pr <number> --head <pushed head> --cwd <worktree>`, with the
  flags the repository's rules give. When it answers `timeout` and the build still goes, run
  it again, as long as those rules allow.
- When it is not active, failed, or serves another head or another pull request, bring it up
  again the way the repository's rules say, and wait for that build. With `--serves-another`
  the command does not take the ready address for an answer.
- Look at what the address serves: open it and find something only this change has. A
  preview that calls itself ready may belong to another change by now.

A local stand of the worktree is right when the preview cannot do what the check needs: it
could not be brought up, or a scenario needs a condition only a local stand gives. Such
are a server setting or an env variable, a server dependency that is mocked or fails, data
that cannot be prepared on the preview, or another mode of the product. Decide it scenario
by scenario: the place in `stand.yaml` serves the jobs and most scenarios, and one scenario
may still run on a stand of its own. Take a stand the way the repository's rules say,
`agent-projects stand take <services> --wait 30 --cwd <worktree>`, with the fewest
services. After a fix the worktree holds new code: make sure the stand serves it, and build
again what a running stand does not take over by itself. Leave the worktree's tracked files
as they are.

Without a place write `none` with what you tried and what stopped it. It is no question
to the developer: the checks go on without one.

```yaml
status: ready            # or none, or not_needed
kind: preview            # or local
url: https://...         # what a user opens; an address on this machine with its port
also: []                 # every other address of the place the product uses, as told below
head: <the full commit the address serves>
sign_in: <how a job signs in: where to register, or the test account of this stand>
notes: <what a job has to know, such as a flag that is on, or where sent mail is read>
why: ""                  # with local: what the preview cannot do here, or what stopped it from coming up
reason: ""               # without a place: why none is needed, or what was tried and what stopped it
```

`also` holds every other address of the place that the product itself uses: a second host
that serves a part of it, such as published pages or a component catalogue, an API on
another port. Of this place the jobs' sandboxes open only `url` and `also`, so what runs at an
address left out here is not checked. The repository's rules and the reference file say
which there are; look also at where the product's own links and the page's settings lead.

`sign_in` never holds a password or a token of a real user or service: the jobs' packets
are kept. The run checks that the address answers and refuses one that serves another head.
