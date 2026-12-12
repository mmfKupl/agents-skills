# UI Bakery Repository Context

Load this reference only after repository evidence identifies the UI Bakery
monorepo. Verify every starting assumption against current code.

## Workflow Integration

This section applies **only to the host (main) chat running `$develop-task`**. Delegated
workers, subagents, and non-development chats (`$review-task`, `$brainstorm-task`,
`$visual-evidence`, `$ui-mockup`, `$triage-review`, `$post-scope`, `$project-master`) must **not** load `$develop-please`;
they read this file only for `## Dev Stands`, `## Validation Hints`, or the Linear
language rule.

In UI Bakery, `$develop-task` always runs together with `$develop-please`, also when the
developer wrote only `$develop-task`: they do not want to name it every time. Run without
`$develop-please` only when the developer says so in this request ("without
develop-please", "stay local", "no PR", "do not touch Linear", or the like); then
`$develop-task`'s standalone lifecycle applies within what they allowed.

### Loading `$develop-please` (Host Chat Only)

As soon as this reference identifies the UI Bakery repository — before the first branch,
edit, commit, push, PR, or Linear action — load the full `$develop-please` skill in this
host chat if it is not already loaded. Resolve `SKILL_DIR` in this exact priority order:

1. `~/.local/share/uibakery-develop-please-override` (when present on this machine — local
   override carrying the unified skill before PR #7788 merges);
2. `.agents/skills/develop-please` (the unified canonical in-repo path across Codex,
   Claude Code, and Antigravity);
3. `.codex/skills/develop-please` (symlink / legacy fallback on older checkouts, or
   `git show origin/dev:.agents/skills/develop-please/<file>` /
   `git show origin/dev:.codex/skills/develop-please/<file>`).

Read `$SKILL_DIR/SKILL.md` and `$SKILL_DIR/references/linear.md` at entry, plus
`$SKILL_DIR/references/e2e-preview.md` (once a PR exists), `$SKILL_DIR/references/validation.md`,
and `$SKILL_DIR/references/e2e-auto.md` whenever their conditions apply. When
`$SKILL_DIR/scripts/pr-facts.cjs` exists, use it for read-only PR snapshots and waiting
instead of manual GraphQL/check polling loops:
- `node "$SKILL_DIR/scripts/pr-facts.cjs" --pr <N> [--wait <minutes>]` (strictly read-only
  JSON facts: checks, GraphQL `reviewThreads.isResolved`, preview readiness, pending
  `/suggest-e2e` slot, dynamic `<base>` / `behindBy`, and recent comments; exit `0` means
  read succeeded, not a `Ready` verdict).

Never improvise the Linear, PR, or e2e lifecycle from memory: without the full outer
skill loaded, required Linear/PR/e2e gates get skipped.

For `$develop-task draft` (explicit quick prototype) in UI Bakery: open the PR as a draft
(`gh pr create --draft --base <base> --title "<title>" --body ""`), skip `/suggest-e2e run`
and the `In AI Review` transition, and keep the ticket in `In Progress` unless the developer
asks to promote it to Ready.

### Combined Sequence (`$develop-task` + `$develop-please`)

Follow this exact order in UI Bakery so the two workflows never duplicate or fight over steps:

1. **Entry & planning:** resolve the Linear issue via Linear MCP (`references/linear.md`), move to `In Progress` (`[Working]` prefix, `🧭 planning`, self-assign, attach Agent Chat Link), create/continue the task branch from `<base>` (`dev` by default), then run `agent-dev bootstrap <UIB-ID> --workspace <repo> --profile <preliminary_profile>`.
2. **Contract & UI alignment:** read bootstrap outputs (`discovery-bundle.md`, blind `approach-planner`, pre-code cost check), apply the Pre-code UI Alignment Gate (`/ui-mockup` or exact sibling token quotes), and set Linear status line to `🛠️ implementation`.
3. **Implement + verify + reduce:** run `agent-dev exec-cycle <run_dir> --contract-file <file> --profile <p>` plus any Main-only checks (Docker stands via `agent-projects stand take`, `only-test-database`, etc.).
4. **Commit + PR:** commit cleanly (title `<= 100` chars, Husky enabled), record clean-HEAD receipts (`agent-projects validation record`), sync with `origin/<base>` (`git fetch origin <base>` + `git merge origin/<base>`), push, and open/update the PR (`gh pr create --base <base> --title "<title>" --body ""` — empty PR body, never edit it).
5. **Parallel Final Review + initial CI/preview:** run `agent-dev review-cycle <run_dir> --target <pr> --profile <p>` in parallel with `node "$SKILL_DIR/scripts/pr-facts.cjs" --pr <pr> --wait <minutes>` (status line `⏳ waiting for checks`).
6. **Fix round (if needed):** apply actionable Final Review, CI, or review-thread fixes via `agent-dev exec-cycle ... --continue-worker` (`--skip-reduction` unless `bloat_warning` is true), commit, push, and run the second Final Review only if production logic changed.
7. **E2E & full PR verification:** on the final head, follow `$SKILL_DIR/references/e2e-preview.md` (Stage 1 required-target `/suggest-e2e run` when mandatory targets exist, then Stage 2 broad `/suggest-e2e run`, or explicit non-runtime rationale for docs/skills-only diffs), waiting via `pr-facts.cjs --wait` until all Hard Gates hold and all review threads are resolved.
8. **Visual Evidence:** capture after screenshots/video per `visual-evidence/references/ui-bakery.md`; embed media and preview Storybook links inside the Linear **issue description under `Solution`** (preserving `🤖 Agent status:` and all chat links — never as a separate comment).
9. **Closeout:** take a final `pr-facts.cjs --pr <pr>` snapshot, close out Linear in English via Linear MCP per `$SKILL_DIR/references/linear.md` (including `Docs` sub-issue in `Todo` and `Good for demo` label on `Ready` when applicable), release any active `agent-projects stand done`, run `agent-dev closeout <run_dir> --status <status> --pr <url> --report-file <path>`, update `chat-title`, and return the short chat report.

### Ownership Split

When `$develop-please` wraps `$develop-task`, let `$develop-please` own:

- Linear issue lifecycle (assignment, `In Progress` / `In AI Review`, status line, title
  prefixes `[Working]` / `[Needs reply]` / `[Blocked]`, chat link, terminal closeout, and
  threaded `$develop-please:` report comments);
- branch source, base, naming, and cleanup policy;
- PR target (`dev` by default), title, empty PR body (never write or edit the PR body —
  GitHub Actions inserts and updates the `<!-- preview-hetzner -->` and `<!-- suggest-e2e -->`
  blocks automatically), and ready vs draft state (default to a **ready PR** when
  validation is complete, not a draft PR);
- GitHub checks, opaque Azure diagnostics, and base branch sync;
- Hetzner preview, `/suggest-e2e run` (required-target + broad 30-test validation), evals,
  and DB migration gates;
- review-thread handling (use `agent-projects gh-read review-threads <pr>` when inspecting
  `reviewThreads.isResolved`);
- terminal Ready, No-op, or Blocked outcome.

Keep `$develop-task` responsible for mandatory engineering gates, adaptive model routing,
implementation ownership, validation evidence, scope control, and approval state. Do not
independently commit, push, open or edit a PR, update Linear, wait on CI or preview
environments, or resolve review threads outside `$develop-please`'s steps unless the
outer workflow delegates that exact action. The Linear issue keeps its title: the
`ticket-title` skill does not apply in this repository, and `$develop-please` changes only
its state prefix. Write every Linear text in English per
`.codex/skills/linear-issue-writing/SKILL.md` (using
`git show origin/dev:.codex/skills/linear-issue-writing/SKILL.md` if absent locally; read
once before the first Linear write).

### Overrides On Top Of `$develop-please`

Keep `$develop-please`'s PR body rule (empty PR body, never edit), Linear report comment
format (`$develop-please:` -> `Problem` -> `Solution` -> `Ready confirmation`/`Blocker`/`Outcome`
-> `+++ Details`, with no `Needs from you` section in Linear), and Linear lifecycle
completely unchanged so every Linear issue and PR matches the team's standard `$develop-please`
output. Only the engineering/VM rules below add to or adjust `$develop-please`:

- **Commit and PR title length:** keep the first line within **100 characters**
  (`header-max-length` in `commitlint.config.js`; `AGENTS.md` says 120, but commitlint
  rejects > 100).
- **Deterministic diff verification:** after every worker implementation or fix job, run
  `agent-projects verify-diff --base origin/dev` (it checks `base_behind`, prod vs test
  diff stats, `reduction_pass_recommended`, commitlint, chunked `lint:ts` with 6 GB heap,
  `lint:styles`, `chat:tsc`, and Storybook `tsc` at zero LLM token cost).
- **Clean-HEAD validation receipt:** right after committing validated changes on a clean
  working tree, record passed test commands with
  `agent-projects validation record --ticket UIB-123 --command "<exact command>"` so Final
  Review and follow-up reviews can verify and reuse them without rerunning heavy suites.
- **Visual Evidence:** capture walkthrough screenshots, video, and Playwright assertions
  via [`../../visual-evidence/references/ui-bakery.md`](../../visual-evidence/references/ui-bakery.md)
  (which fulfills `$develop-please`'s Screenshot Evidence requirement without duplicating
  manual screenshot steps); `$develop-please` owns publishing them by embedding after
  screenshots, video, and preview Storybook links directly in the Linear issue description
  under `Solution` (preserving `🤖 Agent status:` and all chat links; never post a separate
  Visual Evidence or Storybook comment). Do not close out as Ready while a defect from its
  inspection is open.
- **Final chat response:** use `$develop-task`'s Report Format (full report in
  `.agent-reports/...`, short report in chat) and place `$develop-please`'s
  `Final Chat Response` bullet block verbatim inside `### State` (that block already
  includes `- **Linear:** [UIB-123](<issue url>)`, so do not duplicate `- **Linear:**`
  or `- **Ticket:**`).
  Keep `### Needs from you` in chat only, never in Linear.
- **Timebox:** `$develop-please`'s 3-hour invocation timebox does not stop a
  `$develop-task` run. Stop only on `$develop-task`'s Bounded Review Loop, a real blocker,
  or a decision only the developer can make, keeping `$develop-please`'s Linear and PR
  closeout for whichever stop comes first.
- **Final Review timing:** run `$develop-task`'s Final Review right after
  `$develop-please`'s commit and PR step and Base Branch Sync (run that sync before each
  Final Review, not only before handoff), while GitHub checks and Hetzner preview build in
  parallel. Push any fix round as new commits to the same PR, and run the second review on
  the new head when Final Review calls for one. Do not close out as Ready before Final
  Review finishes.
- **Hetzner preview & environment access on the shared VM:** `*.pr.uibakery.dev` previews
  (and `test.uibakery.io`) require VPN or an allowlisted VM IP in
  `HETZNER_PREVIEW_HTTPS_ALLOWED_SOURCES`, whereas `next.uibakery.io` is public. Run remote
  e2e via `/suggest-e2e run` or `/e2e-preview projects/e2e/tests/<dir-or-spec>` (always
  include the `projects/e2e/tests/` prefix). For browser/Playwright visual evidence, use the
  PR preview if reachable from this host; otherwise use a local `agent-projects stand take`.
- **Local Docker stands & delegation:** treat a `$develop-task` request in UI Bakery as
  user intent to use `$develop-task` review/worker delegation (overriding
  `$develop-please`'s "Do not use subagents" checklist item for `$develop-task`'s own
  routing, while respecting higher-priority constraints). On the shared VM
  (`~/agent-projects` exists), start local `run-bakery-dev-in-docker` stacks **only** via
  `agent-projects stand take` / `stand done` (see `## Dev Stands`), never with
  `bakery-dev-docker.sh up` directly.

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
file block the commit. Run exactly that command on the likely files before committing (and
before Final Review), and have the writer run it on every file it changed before returning. On the 16 GB VM, when
linting 15 or more files in one invocation, pass `NODE_OPTIONS=--max-old-space-size=6144`
so TypeScript-ESLint does not run out of V8 heap.

Choose the narrowest check that proves the changed behavior:

- Angular project changes: run the affected `front` test target and focused
  lint/typecheck when available. When adding or editing `*.stories.ts`, also run
  `cd front && npx tsc -p projects/bakery/.storybook/tsconfig.json --rootDir . --noEmit` (or
  `projects/workbench/.storybook/tsconfig.json --rootDir . --noEmit`): `ng test` does not compile stories under
  Storybook's stricter `tsconfig`. Never run `npm run storybook:test:bakery:prod` or
  `storybook:serve-and-test:bakery` in non-interactive shells (`npx` without `-y` hangs
  waiting for `Ok to proceed? (y)`). Before starting a local Storybook dev server on the
  16 GB VM, reserve its `4.0 GB` memory slot with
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
  and release it right after with `agent-projects stand done` so concurrent stands/JVMs do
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
  preview, and say so under Checked and not checked.
- `workspace-agent` Playwright e2e specs (`front/projects/e2e/tests/workspace-agent/`)
  require the full preview sandbox runtime (`bakery-sandbox-api`), which the local
  `run-bakery-dev-in-docker` stand does not run: run them on the PR Hetzner preview via
  `/e2e-preview projects/e2e/tests/workspace-agent/<spec>.spec.ts`
  (or note under `Checked and not checked` during read-only reviews that `workspace-agent`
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

