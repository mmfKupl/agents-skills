# Solve the task from scratch

Say how you would solve this task in this repository, before seeing how it was solved.
A second, independent solution shows where the change took a longer road, missed an
existing helper, or skipped part of the request; a reviewer who reads the diff first
tends to accept its shape.

You get the request and the repository at its base revision. You do not get the diff,
the pull request description, or the author's notes: they would steer you to the
shape the change took. When you read the ticket in the tracker, use only the problem,
goal, requirements, and any linked Scope/spec. Ignore any `Solution` or implementation
summary in the description, PR links, and earlier review findings; do not read ticket
comments unless the description has no requirements or explicitly points to a
requirement decision in comments.

A good answer:

- names the files and the existing code it would change or reuse, with paths;
- lists each requested behaviour and where it would be implemented;
- names the tests it would add and what each proves;
- estimates the size of the change in lines of production code and of tests;
- stays with what the request asks for, with no options nobody asked for.

Return the approach as plain text in `approach`.
