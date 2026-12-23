# Build the contract from the Scope alone

develop-task starts from this Scope. Before anyone builds from it, find out what it
leaves to guess: every guess a builder makes is a place where the result can differ from
what the developer agreed.

Write develop-task's `contract.yaml` for this Scope, in the format below. The Scope is
the only source of what to build and how to check it. You may read the repository to
find paths, existing specs and commands, but every decision the Scope does not make,
such as a behaviour, a limit, a text, an error case, a permission, a file to change or
a test to run, is a guess.

List every guess: `what` you had to decide, and `why` the Scope did not settle it
(silent, ambiguous, or contradicted by the code). A guess is worth listing when two
builders could make it differently and the difference would change what a user, a
caller of the changed code, stored data or a deploy gets. How to write the code, such as
which file, function or structure, is the builder's choice and no hole in the Scope: do
not list it.

Return the contract as YAML text in `contract`, with `pr.body_file: pr-body.md`, the
pull request text in `pr_body`, and the guesses in `guesses`.
