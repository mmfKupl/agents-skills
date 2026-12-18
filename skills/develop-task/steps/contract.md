# Write the contract

The contract is the run's agreement with itself: what the worker builds, which commands
prove it, and how the change reaches the remote. Every later step reads it and nothing
else, so what is not in it does not happen.

Our skill owns implement, verify, review and fix; everything that touches the remote and
the tracker is done the way the repository's own rules say. Before writing the contract,
read those rules: a repository skill for development such as `develop-please`,
`AGENTS.md`, `CLAUDE.md`, `CONTRIBUTING.md`, the commit lint configuration, and a file
under this skill's `references/` named after the repository when there is one. Put what
they require for the branch, the commit, the pull request and the wait for its checks
into the contract. Read the ticket and its comments in the tracker with your own tools.
When you read it, save its screenshots, videos, design images and the images behind its
design links into `media/` in the run folder, the way the repository's rules say to fetch
them: their links may expire, and the worker sees only these copies.

Write `contract.yaml` in the run folder:

```yaml
criteria:            # the definition of done, one checkable line each
  - ...
owned_paths:         # what the worker may change, relative to the repository
  - ...
verify:              # commands that prove the criteria; argv lists, no shell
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
```

A good contract:

- has criteria taken from the request and the plan or Scope, not invented; a choice the
  request leaves open is taken and said in the criteria;
- runs, in `verify`, the existing specs of the files the change touches, the new tests,
  and the repository's own lint and type checks for those files, each as an argv list
  with `cwd` inside the repository. A command that needs a shell is wrapped in a script
  the repository already has, or left out and named in the report as not run. A draft
  run lists only existing build, lint, and typecheck checks; no new tests;
- lists in `verify` only commands that already pass on the base, apart from the new
  tests. The worktree is still untouched at this step: when you are not sure an
  existing command is green, run it now. One that is red on the base stays out of
  `verify`; name it with its error in a comment under `verify`, so that the report says
  it is broken on the base;
- includes in `verify`, when the change touches a hot path (one that runs often, for
  many users or on large data), a test or probe that counts the calls or queries one
  action makes and fails when the count grows;
- keeps `owned_paths` to the files and folders the plan names;
- keeps an existing branch and pull request when the request names one;
- sets `wait` only when the repository has its own command to wait for the pull
  request's checks; without it the run polls `gh pr checks`;
- sets `setup` when a new worktree cannot run `verify` or the commit hooks before the
  repository's dependencies are installed;
- sets `visible_change` true only when a user could see the difference in a UI or a
  response.

The run refuses a contract it could not run safely and says why.
