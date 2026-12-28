# Write the contract

The contract is how the run works: the branch, what the worker may touch, the commands
that prove the change, and how it reaches the remote. What to build is in the ticket and
the Scope: the worker and the reviewers read them whole, so the contract never retells
them. A retold requirement is a second text that can differ from the first, and the
worker follows the one it is given.

Our skill owns implement, verify, review and fix; everything that touches the remote and
the tracker is done the way the repository's own rules say. Before writing the contract,
read those rules: a repository skill for development such as `develop-please`,
`AGENTS.md`, `CLAUDE.md`, `CONTRIBUTING.md`, the commit lint configuration, and the file
under this skill's `references/` for the repository when there is one: it is named after the
repository, or its first lines name the repository or the prefix of its tickets. Put what
they require for the branch, the commit, the pull request and the wait for its checks
into the contract. Read the ticket and its comments in the tracker with your own tools.
When you read it, save its description and all its comments, word for word, to
`ticket-text.md` in the run folder: the worker has no tracker and reads the ticket there,
so the run refuses the contract of a ticket without this file. Save its screenshots,
videos, design images and the images behind its design links into `media/` in the run
folder, the way the repository's rules say to fetch them: their links may expire, and the
worker sees only these copies.

When the run has a ticket, bring the ticket, before you continue the run, to the state the
repository's rules give for the start of work, and write under `tracker` what you set, or
why those rules ask for nothing. The run refuses the contract of a ticket without it.

Write `contract.yaml` in the run folder:

```yaml
criteria:            # only for a run with no Scope, such as a draft: the definition of done, one checkable line each
  - ...
owned_paths:         # what the worker may change, relative to the repository
  - ...
verify:              # commands that prove the change; argv lists, no shell
  - {name: unit, cwd: ., argv: [npm, test, --, path/to/file.spec.ts]}
commit_message: "<the repository's format>"
branch: <the branch the work goes to>
base: origin/<the branch the pull request targets>
pr:
  title: "<the repository's format>"
  body_file: pr-body.md   # relative to the run folder; write it too, empty when the repository's rules want no body
  draft: false
wait: [<the repository's own wait command, as argv>]   # optional; "{pr}", "{branch}", and "{head}" are substituted at checks
setup: [<the repository's install command, as argv>]   # optional: runs once in a new worktree, from its root
visible_change: true      # whether a user can see the change
media:                    # optional: the ticket's media saved in the run folder
  - media/<file>
tracker: "<what you set in the tracker at the start of work, or why the repository's rules ask for nothing>"   # a run with a ticket needs it
```

A good contract:

- leaves `criteria` out when the run has a Scope: the Scope is the definition of done. A
  draft, which has none, takes its criteria from the request, not invented; a choice the
  request leaves open is taken and said in the criteria;
- runs, in `verify`, the existing specs of the files the change touches, the new tests,
  and the repository's own lint and type checks for those files, each as an argv list
  with `cwd` inside the repository. A command that needs a shell is wrapped in a script
  the repository already has, or left out and named in the report as not run. A draft
  run lists only existing build, lint, and typecheck checks; no new tests;
- has in `verify` each test of the change that needs Docker, such as one that starts a
  database in a container: these commands run on this machine, which has it, and the
  reviewers, who have not, read their output;
- lists in `verify` only commands that already pass on the base, apart from the new
  tests. The worktree is still untouched at this step: when you are not sure an
  existing command is green, run it now. One that is red on the base stays out of
  `verify`; name it with its error in a comment under `verify`, so that the report says
  it is broken on the base;
- includes in `verify`, when the change touches a hot path (one that runs often, for
  many users or on large data), a test or probe that counts the calls or queries one
  action makes and fails when the count grows;
- keeps `owned_paths` to the modules the Scope names, or for a draft to the files and
  folders the request needs;
- keeps an existing branch and pull request when the request names one;
- sets `wait` only when the repository has its own command to wait for the pull
  request's checks; without it the run polls `gh pr checks`;
- sets `setup` when a new worktree cannot run `verify` or the commit hooks before the
  repository's dependencies are installed;
- sets `visible_change` true only when a user could see the difference in a UI or a
  response.

The run refuses a contract it could not run safely and says why.
