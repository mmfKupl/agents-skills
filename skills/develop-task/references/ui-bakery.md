# UI Bakery Repository Context

This file covers the UI Bakery monorepo (`uibakery`) whole, and every other repository of
the team whose tickets have the prefix `UIB`, such as `uibakery-deployment`, for the tracker
part only (`## A UIB ticket in another repository`). Load it only after repository evidence
identifies one of them. Verify every starting assumption against current code.

Tickets use the prefix `UIB`, so `6709` means `UIB-6709`.

## The repository's rules for develop-task

In UI Bakery the repository's own rules for the remote and the tracker are the
`$develop-please` skill, also when the developer wrote only `$develop-task`. Without it
only when the developer says so ("without develop-please", "stay local", "no PR", "do
not touch Linear"). Only the chat that runs develop-task reads it; workers, reviews and
the other skills read this file only for `## Dev Stands`, `## Validation Hints` or the
Linear language rule.

Read it from the task branch's `.agents/skills/develop-please`; when the branch does not
have that folder yet, from `git show origin/dev:.agents/skills/develop-please/<file>`.
Never read the older `.codex/skills/develop-please` copy.
Read its `SKILL.md` and `references/linear.md` whole before the contract and before you
take anything from below, and `references/e2e-preview.md`, `references/validation.md` and
`references/e2e-auto.md` when their conditions apply. Taking the `pr-facts.cjs` command
below is not reading the rules: the tracker states for the moments the run's packets name
(the start of work, the wait for an answer, the closeout) are in
`references/linear.md`.

The contract's `wait` is its `pr-facts.cjs` with `--pr "{pr}"` (the runner substitutes the
opened PR number when it starts the command, so it also works on a detached `HEAD` when the branch is
checked out in another worktree; `pr-facts.cjs` takes `--pr <number>`, not `--branch`):
`[node, .agents/skills/develop-please/scripts/pr-facts.cjs, --pr, "{pr}", --wait, "<minutes>"]`.
On a branch without that folder, save the script from where you read the skill into the run
folder (`git show origin/dev:.agents/skills/develop-please/scripts/pr-facts.cjs >
<run folder>/pr-facts.cjs`) and put its absolute path into `wait`; it uses the
`.github/scripts` helpers every branch has.

The contract's `setup` is `[npm, ci]`: it installs the dependencies and the Husky hooks
in the new worktree, which the commit needs. `pr-body.md` stays empty: `$develop-please`
opens the PR without a body, and the run never edits the body of an existing PR.

The exceptions to `$develop-please` when it runs under develop-task:

- **Work limit:** its 3-hour limit of one invocation does not stop a develop-task run.
- **Commit and PR title:** at most 100 characters (`header-max-length` in
  `commitlint.config.js`; `AGENTS.md` says 120, but commitlint refuses more than 100).
- **Base sync:** sync with `origin/dev` only before the first push (when behind) and on a
  GitHub conflict (never require `behindBy: 0` while CI runs). The run's `sync` step
  (`decision: sync`) replaces `$develop-please`'s manual `merge origin/dev`.
- **Draft:** quick PoC — opens a draft PR, skips review, `/suggest-e2e run`, and Ready
  closeout (`In AI Review`, `Docs`, `Good for demo`), keeps the ticket `In Progress`
  without `[Working]`, and leaves the status line at `🛠️ implementation`.
- **Ready closeout:** re-read `$develop-please`'s `references/linear.md` and run every
  Ready check (`Docs` sub-issue via `list_issues`, `Good for demo` label, and `Agent Chat
  Link` only when an external chat URL exists — write nothing about it on Antigravity).
- **Visual evidence:** capture it per
  [`../../visual-evidence/references/ui-bakery.md`](../../visual-evidence/references/ui-bakery.md);
  `$develop-please` publishes it in the Linear issue description under `Solution`, never as
  a separate comment. No Ready closeout while a defect it shows is open.
- **Final chat response:** develop-task's report format; `$develop-please`'s `Final Chat
  Response` bullet block goes verbatim inside `### State` together with a `- **Branch:**`
  line and the `- **Tracker:**` line the run asks for, without another `- **Linear:**` or
  `- **Ticket:**` line. `### Needs from you` stays in the chat, never in Linear.
- **Delegation:** develop-task's workers and reviews are allowed, despite
  `$develop-please`'s "Do not use subagents".
- **Dev stand:** start `run-bakery-dev-in-docker` only through `agent-projects stand take`
  and end it with `stand done` (`## Dev Stands`), never directly as `$develop-please` says.
- **Previews:** `*.pr.uibakery.dev` and `test.uibakery.io` need the VPN or an allowlisted
  VM IP; `next.uibakery.io` is public. A preview answers at three addresses, `ip-…`,
  `share-ip-…` (public apps) and `storybook-ip-…`, and a local stand at one: `stand.yaml` names
  all of the place, as the reference below says. Run remote e2e with `/suggest-e2e run` or
  `/e2e-preview projects/e2e/tests/<dir-or-spec>`. How to wait for a PR's preview
  and sign in to it: [`../../review-task/references/ui-bakery.md`](../../review-task/references/ui-bakery.md).
  A scenario the preview cannot show runs on a local stand (`## Dev Stands`).
- **A red Hetzner workflow:** never rerun it with `gh run rerun --failed`: its jobs then wait
  for a runner that is gone.

Every Linear text is in English per `.codex/skills/linear-issue-writing/SKILL.md`.

## A UIB ticket in another repository

A ticket with the `UIB` prefix worked in another repository of the team, such as
`uibakery-deployment`, follows the same `references/linear.md` for the tracker. Read it
from a checkout of the monorepo: `git -C <uibakery checkout> show
origin/dev:.agents/skills/develop-please/references/linear.md`; on this machine the
checkout is `~/uibakery`. The rest of `$develop-please` (the preview, e2e, `pr-facts.cjs`,
the PR title rules) is the monorepo's and does not apply there, and neither do the other
sections of this file: the branch, the commit and the pull request follow that
repository's own files.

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
- Sandbox API service: `front/projects/bakery-sandbox-api` (the legacy `front/projects/docker-sandbox` service was retired in PR #7776)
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
file block the commit. Put exactly that command for the changed files into the contract's `verify`, and have the writer run it on every file it changed before returning. On the 16 GB VM, when
linting 15 or more files in one invocation, pass `NODE_OPTIONS=--max-old-space-size=6144`
so TypeScript-ESLint does not run out of V8 heap.

Choose the narrowest check that proves the changed behavior:

- Angular project changes: run the affected `front` test target and focused
  lint/typecheck. Host Karma without system Chrome needs `CHROME_BIN` set to Playwright
  Chromium (`~/.cache/ms-playwright/chromium-*/chrome-linux64/chrome`; auto-injected by
  the runner). Every `ngc`/`tsc` under `front` needs `--rootDir .` (avoids `TS6059`,
  including Storybook `tsconfig.json`, which `ng test` does not compile). Any
  `*.scss`/`*.css` or inline `styles` edit needs `cd front && npm run lint:styles -- <files>`
  in `verify`. Never run `npm run storybook:test:bakery:prod` or
  `storybook:serve-and-test:bakery` in non-interactive shells (`npx` without `-y` hangs).
  Before a local Storybook server on the 16 GB VM, reserve its `4.0 GB` slot with
  `agent-projects stand take storybook --why "<ticket>: storybook" --minutes 20` and run
  `agent-projects stand done` right after stopping it.
- Chat backend or Custom Apps agent changes: run focused Jest tests in
  `front/projects/chat` under `npx env-cmd --file ../../tools/.env.runtime.js` (after
  `npm run build:test` with `TEST_DIST_DIR=dist-test`, or via `npm run test:except-test-database -- <specs>`
  and `npm run test:only-test-database -- <specs>`). Do **not** run only newly added specs:
  always include (1) existing sibling unit specs for every modified file (e.g.
  `app/agent/sandbox/bakery-sandbox.spec.ts`, or `--findRelatedTests <changed files>`),
  (2) `config.spec.ts` whenever `config.ts`, env vars, or `allow-env*.txt` change, and
  (3) affected `only-test-database` specs under `app/test-database/` (e.g.
  `chat-artifact.spec.ts` when artifact/sandbox/DB logic changes — run via main when the
  worker sandbox lacks Postgres). Use relevant evals for generated-app, tool, planning,
  datasource sync, screenshot, file-operation, or sandbox behavior changes. Also run
  `npx tsc -p tsconfig.json --noEmit` there before every push: the tests compile with
  `tsconfig.spec.json`, which turns off `strictNullChecks`, and the commit hook runs no
  type check, so only this command catches the strict errors that break `npm run build`.
  The writer runs it in its sandbox. It needs current dependencies in both `front` and
  `front/projects/chat`; a stale `node_modules` reports errors that are not in the code.
- Datasource changes: run focused tests in `front/projects/datasource`.
- Sandbox API changes: run focused tests in `front/projects/bakery-sandbox-api`.
- Java backend changes: run a narrow Maven test from `back/projects` (there is no
  `back/pom.xml`; the reactor root is `back/projects/pom.xml`), or a
  compile check when Testcontainers or Docker blocks integration tests. For Maven suites
  that spin up Testcontainers or embedded Tomcat/Spring contexts, reserve a `2.5 GB`
  memory slot first with `agent-projects stand take jvm-tests --ticket UIB-123 --why "UIB-123: Maven Testcontainers" --minutes 15`
  and release it right after with `agent-projects stand done` (`agent-projects stand drop
  jvm-tests` when the same folder holds a dev stand, which `stand done` would remove) so concurrent stands/JVMs do
  not trigger `earlyoom` (`exit 143`). The `bakery`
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
  with Testcontainers (`agent-projects stand take jvm-tests ...`) or `ng test`, read the
  free memory in `agent-projects stand list`,
  run heavy runs of one chat one after another, never at once, and run a killed run
  again when memory is free. When passing custom `UI_BAKERY_*` frontend env vars to a
  local Docker stand, pass them to both `prepare` and `back` (restarting `back` reruns
  `env-setup.js` and would otherwise overwrite `prepare`'s values).
- A Playwright e2e test: take a stand as Dev Stands says, with the services the test
  opens, and run the test alone with the stand script:
  `.agents/skills/run-bakery-dev-in-docker/scripts/bakery-dev-docker.sh e2e projects/e2e/tests/<spec> -g "<test name>"`
  (legacy path `.codex/skills/run-bakery-dev-in-docker/scripts/bakery-dev-docker.sh`).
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

Measuring a cost: count the calls or queries on the local Docker stand taken with
`agent-projects stand take <services>`, with the probe script in `front/tmp/`, which is
git-ignored. Use `/perf-preview` only when its scenarios cover the changed path.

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
- On a branch with UIB-7115 a stand builds `bakery` and `workbench` once and serves the
  files: between builds a frontend takes next to nothing, and a build takes about 6 GB
  for about a minute. After an edit of frontend code run the stand script's `restart
  bakery` (or `workbench`), which builds again and fails on a type error, and reload the
  page; there is no hot reload. The registry reads from the worktree's stand script which
  kind it is, and counts `ng serve` in full on an older branch or with
  `UI_BAKERY_DEV_WATCH=1`. Ask for that variable only when a person edits by hand.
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
  `bakery workbench back datasource` for the builder in a browser or any Playwright e2e
  spec that uses `baseAuthorizedTest` / `workspacePage` (`testAPI.loadSchemas()` waits for
  the `workbench` iframe even when the spec itself tests workspace settings or non-builder
  UI), `chat` for chat.
  Run unit tests, lint, and builds through the script's `exec` with no `up`: they need
  no dev server. `exec` does not install packages, only `up` does (its
  `ensure_front_dependencies`), so in a fresh worktree run
  `bakery-dev-docker.sh exec bash -lc 'cd front && npm ci'` first: without it a review's first `npm run uibakery-docs:check` failed
  with `tsx: not found`. Off the stand, on the VM's host, the system `node`
  (`/usr/bin/node`, v24.14) is older than the Angular CLI accepts: put the newest
  `~/.local/node-v24*/bin` (`$(ls -d ~/.local/node-v24*/bin 2>/dev/null | sort -V | tail -1)`)
  first in `PATH` for `ng test` and Karma. Include `chat`
  in `stand take` for any `vibe` / Custom App e2e spec (`workspacePage.createVibeProject()`,
  `createVibeProjectWithPlanning()`, and `createVibeModule()` await `/message` from the `chat`
  service during project creation, even when the test itself is about server actions, auth, or
  runtime) as well as any e2e spec that checks the browser console (the app calls `chat`, and
  its errors fail the spec).
- Specs that need `[Sample] Postgres`, such as the smart-table ones, do not run on a
  local stand: `chat` and UI Bakery Database share one Postgres there, and after the
  migrations of `chat` the sample datasource is not created. Run them in CI or on the
  preview, and say so under Not checked.
- `workspace-agent` Playwright e2e specs (`front/projects/e2e/tests/workspace-agent/`)
  require the full preview sandbox runtime (`bakery-sandbox-api`), which the local
  `run-bakery-dev-in-docker` stand does not run: run them on the PR Hetzner preview via
  `/e2e-preview projects/e2e/tests/workspace-agent/<spec>.spec.ts`
  (or note under `Not checked` during read-only reviews that `workspace-agent`
  e2e requires the PR preview).
- For a host-side Playwright walkthrough or smoke script against a local stand (such as
  `visual-evidence`), `bakery-dev-docker.sh url` publishes `bakery` on an ephemeral
  `http://127.0.0.1:<port>`, while `UI_BAKERY_APP_URL` inside the stand is
  `http://localhost:4200`. Navigating to `Settings` or auth/account redirects jumps to
  `http://localhost:4200/...`: add a `page.route('http://localhost:4200/**', ...)` handler
  that rewrites the URL origin to the stand's `bakery` URL (or run Playwright inside the
  stand network via `bakery-dev-docker.sh e2e`).
- The stand and the host share `front/projects/datasource/node_modules`, and each
  breaks the other's: `npm ci` on the host makes the container fail (`oracledb` asks
  for `GLIBC_2.38`), and an install inside the stand makes Jest fail on the host. So
  remove that folder before `stand take` and install it on the host again after
  `stand done`. The script `.agents/skills/run-bakery-dev-in-docker/scripts/bakery-dev-docker.sh`
  (legacy `.codex/skills/run-bakery-dev-in-docker/scripts/bakery-dev-docker.sh`)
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

