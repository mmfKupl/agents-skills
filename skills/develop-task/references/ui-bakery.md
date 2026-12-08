# UI Bakery Repository Context

Load this reference only after repository evidence identifies the UI Bakery
monorepo. Verify every starting assumption against current code.

## Workflow Integration

When `$develop-please` wraps `$develop-task`, let `$develop-please` own:

- Linear issue lifecycle;
- branch source, base, and naming policy;
- PR target, title, body, and draft/ready state;
- GitHub checks;
- Hetzner preview and e2e behavior;
- review-thread handling;
- terminal Ready, No-op, or Blocked outcome;
- final reporting channel.

In UI Bakery, `$develop-task` always runs together with `$develop-please`, also when
the developer wrote only `$develop-task`: they do not want to name it every time. If
`$develop-please` is not loaded in this session, load it with its own skill call as
soon as this reference identifies the repository, before the first branch, edit,
commit, push, PR, or Linear action, and follow its Start Checklist from there. A
mention such as "pair with develop-please" in this skill's arguments does not load it.
Never improvise the Linear or PR lifecycle from memory: without the outer skill, nobody
owns those gates.

Run without `$develop-please` only when the developer says so in this request: "without
develop-please", "stay local", "no PR", "do not touch Linear", or the like. Then this
workflow's own standalone lifecycle applies, within what they allowed.

Keep `$develop-task` responsible for mandatory engineering gates, adaptive model
routing, implementation ownership, validation evidence, scope control, and
approval state. Do not independently commit, push, open or edit a PR, update
Linear, wait on CI or preview environments, or resolve review threads unless the
outer workflow delegates that exact action. The Linear issue keeps its title: the
`ticket-title` skill does not apply in this repository, and `$develop-please` changes
only its state prefix, such as `[Working]`. Write every Linear text, in English, as the
repository's `.codex/skills/linear-issue-writing/SKILL.md` says; read it before the
first one, with `git show origin/dev:<that path>` when the branch is older than the file.

`$develop-task`'s Visual Evidence step, through
[`../../visual-evidence/references/ui-bakery.md`](../../visual-evidence/references/ui-bakery.md),
replaces the Screenshot Evidence section of `$develop-please`'s `references/validation.md`
and its review check for missing screenshots. Its separate Storybook comment is part of
the Linear closeout, not an extra report that `$develop-please`'s comment rules would fold
into the final one. Do not close out as Ready while a defect from its inspection is open.

`$develop-please` forbids a pull request description. The developer wants one: when its
PR step creates the PR, give it this description, in English, with `--body-file`:

```markdown
Closes UIB-123

## What changes
<what a user or caller sees: how it was and how it is now, with one real example>

## Why
<the problem behind it>

## How to check
<the checks that ran, and the steps to see it on the preview>
```

Keep the block the runtime adds, such as the Claude Code attribution, at the end. When a
fix round changes what the PR does, update only these sections and keep every block that
automation or a person added. Statuses and reports stay in Linear, as `$develop-please`
says.

Keep the first line of a commit and the PR title within 100 characters. The
repository's `AGENTS.md` names 120, but commitlint, which checks every commit and the PR
title, rejects a first line longer than 100: that is `header-max-length` of
`@commitlint/config-conventional`.

`$develop-please` asks for a compact final chat response of five handoff lines with no
extra sections. The developer wants `$develop-task`'s Report Format there instead: the
full report in the file, the short one in the chat, and those five lines, unchanged, in
the State section of both.

One addition to `$develop-please`'s final Linear report format: a question or decision
for the developer never goes inside `+++ Details`. Put it in its own visible section,
`### Needs from you`, right after `### Solution`, as a numbered question with the
options and a recommendation. In this Linear report, omit the section when there is
nothing to ask.

The `$develop-please` 3 hour invocation timebox does not stop a `$develop-task` run.
The run stops on this skill's conditions instead: an exhausted Bounded Review Loop, a
blocker, or a decision only the developer can make. Keep `$develop-please`'s Linear and
PR closeout for whichever stop comes first.

`$develop-task`'s Final Review runs right after `$develop-please`'s commit and PR
step, while GitHub checks and the preview are still going, and right after
`$develop-please`'s Base Branch Sync: run that sync before each final review, not only
before the handoff, as Final Review says. Its fix round goes to the same
PR as new commits, and the second review, when Final Review calls for one, runs on the new head. Do not close out as Ready
before the Final Review has run to its end; the timebox does not cut it short.

Treat a `$develop-task` request in UI Bakery, combined by the developer or by the
rule above, as user intent to use `$develop-task` review delegation. It does not override higher-priority instructions, runtime
concurrency limits, safety constraints, or an outer workflow rule that cannot
delegate the requested role.

## Owner Map

Use this map only as a starting point:

- Custom Apps AI agent runtime: `front/projects/chat/app/agent`
- Custom App renderer/runtime: `front/projects/components/src/lib/custom-react-app`
- AI builder UI in Bakery: `front/projects/bakery/src/app/tools/builder/module-chat`
- User-facing bottom-tab assistant, unrelated to Custom Apps:
  `front/projects/bakery/src/app/tools/layout/bottom-tabs/chat-dialog`
- Bakery Angular shell and workspace/account UI: `front/projects/bakery`
- Workbench builder canvas and preview host: `front/projects/workbench`
- Oven renderer library: `front/projects/oven`
- Low-code component definitions and schemas: `front/projects/components`
- Datasource runtime and connectors: `front/projects/datasource`
- Automations frontend/server: `front/projects/automation`
- Chat backend service: `front/projects/chat`
- Docker sandbox service: `front/projects/docker-sandbox`
- Java backend: `back/projects/bakery` and `back/projects/bakery-cloud`

## Validation Hints

Karma unit tests in Docker: run them through the stand script's `exec`, which runs as
your user (`UI_BAKERY_DEV_UID`), and pass no `--browsers`: the default in
`front/karma/frontend-config.js` is `ChromeHeadlessLocal`, the only launcher with
`--no-sandbox`. Plain `ChromeHeadless` has no `--no-sandbox` and fails in the
container, and `ChromeHeadlessCI` is not defined there. A
`docker run` on the `uibakery-dev-toolchain` image without the script needs
`-u "$(id -u):$(id -g)"`, or it leaves `front/dist` owned by root. One review spent two
attempts on the launcher name and the `front/dist` rights.

The pre-commit hook runs `lint-staged`, which lints every staged `.ts` and `.html` file
whole with `cd front && npm run lint:ts -- <files>`, so old errors anywhere in a touched
file block the commit. Run exactly that command on the likely files before preflight, and
have the writer run it on every file it changed before returning.

Choose the narrowest check that proves the changed behavior:

- Angular project changes: run the affected `front` test target and focused
  lint/typecheck when available.
- Chat backend or Custom Apps agent changes: run focused Jest tests in
  `front/projects/chat`; use relevant evals for generated-app, tool, planning,
  datasource sync, screenshot, file-operation, or sandbox behavior changes. Also run
  `npx tsc -p tsconfig.json --noEmit` there before every push: the tests compile with
  `tsconfig.spec.json`, which turns off `strictNullChecks`, and the commit hook runs no
  type check, so only this command catches the strict errors that break `npm run build`.
  The writer runs it in its sandbox. It needs current dependencies in both `front` and
  `front/projects/chat`; a stale `node_modules` reports errors that are not in the code.
- Datasource changes: run focused tests in `front/projects/datasource`.
- Docker sandbox changes: run focused tests in
  `front/projects/docker-sandbox`.
- Java backend changes: run a narrow Maven test from `back/projects`, or a
  compile check when Testcontainers or Docker blocks integration tests. The `bakery`
  module sets `<failIfNoTests>true</failIfNoTests>`, which `-D` flags do not override,
  so a `-Dtest` that names only a `bakery-cloud` test fails in `bakery` with "No tests
  were executed!". Name one fast `bakery` test in the same `-Dtest` too.
- Vulnerability scan scripts in `.github/scripts`: from the repository root run
  `env -u NODE_PATH node --test .github/scripts/image-scan.test.js .github/scripts/install-scan-trivy.test.js`.
  The tests read files outside their folder: `front/tools/vuln-scan.sh`,
  `deployment/on-premise/latest-dev-build.yaml`, and
  `deployment/on-premise/local-dev/scan-onprem-local-vulns.sh`. A copy made for a check,
  such as a verifier's, needs them too, or two tests fail with `ENOENT`, which reads
  like a failure of the code:
  `git archive <commit> .github package.json front/tools/vuln-scan.sh deployment/on-premise`.
  Give the copy its packages as a `node_modules` link in its root, never through
  `NODE_PATH`: the test of a report "without installed packages" hands its whole
  environment to the child process, so with `NODE_PATH` set it passes even when the
  packages are loaded eagerly. A session in a worktree refuses a command with `cd` into
  a path that holds `.github`: put the commands into a script file and run that.
- A test run that ends with exit code 143 got SIGTERM: on the shared machine that is
  `earlyoom`, which kills the largest process when memory runs out, not a failing test.
  `sudo journalctl -u earlyoom --since -1h` shows it. Before a heavy run, such as Maven
  with Testcontainers or `ng test`, read the free memory in `agent-projects stand list`,
  run heavy runs of one chat one after another, never at once, and run a killed run
  again when memory is free.
- A Playwright e2e test: take a stand as Dev Stands says, with the services the test
  opens, and run the test alone with the stand script:
  `.codex/skills/run-bakery-dev-in-docker/scripts/bakery-dev-docker.sh e2e projects/e2e/tests/<spec> -g "<test name>"`.
  Write `git rev-parse HEAD` into the run's log first, so that the run shows which commit
  it checked.
  A PR's e2e runs against its Hetzner preview, so a PR whose preview failed or never
  started has no e2e run among its checks, however green the others are.
- Duplication-sensitive broad frontend changes: consider
  `cd front && npm run jscpd`.
- User-visible UI changes: consider a screenshot, browser smoke, or focused
  Playwright flow when runtime layout matters.

For NgRx changes, explicitly review effect races, stale state, rollback hazards,
and lifecycle behavior.

Do not run `npm run -s build bakery` unless the user explicitly asks or no
smaller useful validation exists.

## Dev Stands

Every chat on the UI Bakery machine shares its memory, and each Angular dev server of a
stand takes gigabytes: on 2026-11-27 two stands put 19 GB into swap and stalled three
chats. So start a local stand of `run-bakery-dev-in-docker` only through the shared
registry, never with its `up` directly, also in a chat that no project started. The
command is `${CODEX_HOME:-$HOME/.codex}/tools/agent-runner/bin/agent-projects`. Put this
section into the packet of every worker or verifier that may start a stand:

```bash
agent-projects stand take bakery workbench back datasource \
  --why "UIB-123: video of the brief editor" --ticket UIB-123 --minutes 30
```

- It waits until the machine has the memory for those services, says who holds the rest
  and until when, records who took the stand, why, and for how long, and starts it with
  a smaller heap for the Angular servers. The chats wait in one line, in the order
  they asked: only the first in line starts, so a later, smaller stand does not pass
  it. It gives up after eight minutes with the place in line and the list of stands:
  run it again within five minutes, in the background if the chat can, to keep the
  place, or say so in the report. `stand done` leaves the line.
  A stand alone on the machine may be larger than the memory ever free there: it starts
  once 60% of all the memory is free, and swap takes the rest. So it still waits while
  something else, such as a full Maven run, holds gigabytes. What each service takes is measured on the running stands and
  shown by `stand list` under `service_gb`.
- Run `stand take` again only when it ends with "still not enough after N minutes".
  Any other failure, such as "the stand's script failed to start", is not a wait: read
  the output, fix the cause, and only then take the stand again. Never put `stand take`
  into a loop that repeats on every failure, such as `until ... stand take ...; do sleep
  60; done`: on 2026-12-07 such a loop took a stand that could not start again every
  minute for seven hours, and every other chat waited behind it. A script that takes a
  stand in the background ends at the first failure and writes it where the chat reads
  it, and the chat looks at that script's result within its `--minutes`.
- A stand that needs more memory than the machine has starts one large service at a
  time, so a full stand with `automation` takes a few minutes longer to come up. When a
  start fails with a container that ended with 143 or 137, `earlyoom` stopped it for
  memory: the stand does not fit in what is free. Do not take it again as it is. Name
  fewer services, or wait until `stand list` shows the other heavy work gone, and tell
  the developer when the check cannot run on this machine at all. After two failed
  starts in a row `stand take` starts nothing more for half an hour and says why;
  `--again` starts it once the cause is fixed. On 2026-12-08 a chat's loop took a stand
  40 times in a night, 30 of them stopped by `earlyoom`, and reported it to the
  developer as waiting for other tickets' stands. In a report, say what the last
  attempt's output says, not what the first one said.
- Since uibakery/uibakery#7753 the backend of a stand does not start without
  `UI_BAKERY_LICENSE_KEY`, which `npm run secrets:init` writes into `.env.local`. The
  stand script shares the `.env.local` of the main checkout with every worktree. When a
  stand's backend fails on that key, say so under Needs from you with that command for
  the main checkout, instead of working around it per chat.
- When the whole set does not fit, run the checks in parts instead of waiting: start
  what the first check needs, such as `bakery back datasource` for the app, run it,
  then `agent-projects stand drop bakery` and `agent-projects stand take workbench` for
  the builder. The databases and the other services keep running between the parts, and
  adding a service to a running stand needs room for that service only.
- `automation` goes in a stand only when the check itself runs an automation, a
  workflow, or a server action. It takes more memory than `bakery` and `workbench`
  together, and with it the stand takes nearly all of the machine's 16 GB, so no other
  stand runs next to it. Never add it "to be safe" or because an earlier run had it.
  When a check needs it, start `automation back datasource` with only what that check
  opens in the browser, and say in the report why it was needed.
  When the memory is short even for that, start `automation back datasource` with no
  frontend at all and check the automation without a browser: call its endpoint or
  the API that runs the workflow with `curl`, or with a script, and read the answer
  and the logs. Only `bakery` is published to the host, so make the call from inside
  the stand's network, through the script's `exec`. Say in the report that the
  check ran without the frontend and what that leaves unchecked.
- Name the fewest services the check needs: `back datasource` for an API check,
  `bakery workbench back datasource` only for the builder in a browser, `chat` for chat.
  Run unit tests, lint, and builds through the script's `exec` with no `up`: they need
  no dev server. `exec` does not install packages, only `up` does (its
  `ensure_front_dependencies`), so in a fresh worktree run
  `bakery-dev-docker.sh exec bash -lc 'cd front && npm ci'` first: without it a review's first `npm run uibakery-docs:check` failed
  with `tsx: not found`. Off the stand, on the VM's host, the system `node`
  (`/usr/bin/node`, v24.14) is older than the Angular CLI accepts: put
  `~/.local/node-v24.22.1-linux-x64/bin` first in `PATH` for `ng test` and Karma. An e2e spec that checks the browser console needs `chat` as well: the
  app calls it, and its errors fail the spec.
- Specs that need `[Sample] Postgres`, such as the smart-table ones, do not run on a
  local stand: `chat` and UI Bakery Database share one Postgres there, and after the
  migrations of `chat` the sample datasource is not created. Run them in CI or on the
  preview, and say so under Checked and not checked.
- The stand and the host share `front/projects/datasource/node_modules`, and each
  breaks the other's: `npm ci` on the host makes the container fail (`oracledb` asks
  for `GLIBC_2.38`), and an install inside the stand makes Jest fail on the host. So
  remove that folder before `stand take` and install it on the host again after
  `stand done`. The script `.codex/skills/run-bakery-dev-in-docker/scripts/bakery-dev-docker.sh`
  is the team's: a check of its own for host-built modules goes there only through a
  PR the developer asks for.
- Take the stand when the check is about to run, not at the start of the work, and say
  how long it is needed. `agent-projects stand extend --minutes N` when it takes longer.
  While another chat waits in line, a stand's end moves only twice, by `stand extend` or
  by taking the running stand again; after that the command refuses or answers
  `not_extended`: finish within the time left, then `stand done` and `stand take` again
  from the end of the line. With nobody in line there is no limit.
- A stand more than five minutes past its end is stopped, with its databases kept, when
  another chat waits in line. So ask for the minutes the check really takes, and look at
  a background script that holds a stand before its end comes.
- Run `agent-projects stand done` right after the last check that needs the stand. It
  removes the containers and databases. `stand done --keep` only stops them, when a
  check failed and the next round needs the same data.
- `agent-projects stand list` shows every stand, who took it, why, and until when. The
  watching service stops a stand whose chat has ended and removes it a day later, or at
  once when its worktree is gone.

