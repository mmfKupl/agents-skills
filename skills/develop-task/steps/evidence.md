# Show the change

The change is visible to a user. Show how it looks and behaves, so the developer and
the reviewer can accept it without running it themselves.

Follow the visual-evidence skill: walk the main scenarios of the criteria on the pull
request's preview or a local stand, with assertions on what must be true, and record a
video and screenshots. Put them where the repository's rules say; when they say
nothing, link the files in the evidence.

A failed assertion that this change caused is a defect: write it to the question file
and stop, so the run does not hand off a broken change.

Write `evidence.md` in the run folder: each scenario with its result, the links to the
media, and what was not shown and why.
