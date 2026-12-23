# Make a place where the change runs

The reviewer, the verifiers and the recording all need the change running somewhere. One
place serves them all, so make it now, before the review starts. The jobs cannot do it:
they have no Docker, and only one stand fits on the machine at a time.

First decide whether there is anything to run: a user interface, an API, or a job that
the change touches. A change of documents or of tests alone needs no place: write
`not_needed` with that reason.

How to reach a place is in the repository's own rules, and in
the file named after the repository under this skill's `references/`.

1. By default the repository's preview of the pull request, serving the head under review, which
   `launch.md` names. Waiting for it is right, and better than a stand of your own:
   - While it is being built, wait. `agent-review wait-preview <run folder>`, with the
     flags the repository's rules give, waits; when it answers `timeout` and the build
     still goes, run it again, as long as those rules allow.
   - When it is not active, failed, or serves another head or another pull request, bring it
     up again the way the repository's rules say, and wait for that build. The same command
     asks for one when there is none or the last one failed; with `--serves-another` it does
     not take the ready address for an answer.
   - A preview that calls itself ready may belong to another change by now, since addresses
     are used again. So look at what the address serves: open it and find something that only
     this change has, such as a new text in its scripts or a new field in a response.
2. A local stand of `checkout/` in the run folder when the preview cannot do what the check of
   this change needs: there is none for this head, it did not come up after you really tried,
   or the change shows only under a condition a local stand can give and the preview cannot.
   Such are a server setting or an env variable, a server dependency that is mocked or fails,
   data that cannot be prepared on the preview, or another mode of the product. Write which in
   `why`. Take the
   stand the way the repository's rules say:
   `agent-projects stand take <services> --wait 30 --cwd <run folder>/checkout`. Name the
   fewest services that show the change. Ask for the time of the whole review, about two
   hours; the run gives the stand back when it ends, so never run `stand done` here.
3. No place, when neither came up.

Leave the tracked files of `checkout/` as they are: the jobs copy them. Give a stand what
the change needs, such as a flag or a mail catcher, through its environment.

Nothing here is a question to the developer. Without a place, write `none`
with what you tried and what stopped it: the review goes on without a place, and the
report says so.

Then name the tests that no job can run: those the change adds or edits, or that cover
the changed code most closely, and that start a container or a database of their own. The
next step runs each command on this machine, which has Docker, and the reviewer reads its
output. Name them also when they passed in CI, one command for each test class or file, not
the whole suite. A command that needs a shell, or a reservation of memory by the
repository's rules, goes into a script in the run folder. A reservation taken for
`checkout/` becomes a part of its stand, so give it back with
`agent-projects stand drop <service>`, not with `stand done`.

Write `stand.yaml` in the run folder:

```yaml
status: ready            # or none, or not_needed
kind: preview            # or local
url: https://...         # what a user opens; an address on this machine with its port
also: []                 # every other address of the place the product uses, as told below
head: <the full commit the address serves>
sign_in: <how a job signs in: where to register, or the test account of this stand>
notes: <what a job has to know, such as a flag that is on, or where sent mail is read>
why: ""                  # with local and a pull request: what the preview cannot do, or what stopped it from coming up
reason: ""               # without a place: why none is needed, or what was tried and what stopped it
tests:                   # may be empty; also taken without a place
  - {name: <test>, cwd: <folder relative to checkout/>, argv: [<command>, <argument>]}
```

`also` holds every other address of the place that the product itself uses: a second host
that serves a part of it, such as published pages or a component catalogue, an API on
another port. Of this place the jobs' sandboxes open only `url` and `also`, so what runs at an
address left out here is not checked. The repository's rules and the reference file say
which there are; look also at where the product's own links and the page's settings lead.

`sign_in` never holds a password or a token of a real user or service: the jobs' packets
are kept. The run opens this address in the jobs' sandboxes, checks that it answers, and
refuses a place that serves another head.
