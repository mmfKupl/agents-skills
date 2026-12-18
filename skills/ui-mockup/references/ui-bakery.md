# UI Bakery UI Mockups

Load this reference only after repository evidence identifies the UI Bakery monorepo.
For shared-VM memory coordination and Docker stand rules, follow the `## Dev Stands`
section of [`../../develop-task/references/ui-bakery.md`](../../develop-task/references/ui-bakery.md).

## Choose Runtime

1. **Storybook (default — fast, no DB/auth/Docker):**
   - `bakery:storybook` (`front/projects/bakery/.storybook/main.ts`, covers `bakery`,
     `ui-kit`, `tailwind`, `fields`; default port `6006`).
   - `workbench:storybook` (`front/projects/workbench/.storybook/main.ts`, covers
     `workbench`, `components`; default port `6016`).
   - Use Storybook whenever mocking a component, dialog, popover, drawer, sidebar,
     toolbar, form, card, table state, empty/loading/error state, or light/dark theme.
     If the target component has no `*.stories.ts` yet, create a temporary scratch
     `*.stories.ts` inside the disposable worktree using `projects/bakery/.storybook/preview.ts`
     (which already wires Nebular themes, `theme` story arg, icons, and `.env` bootstrap).
2. **Local Docker stand (fallback only):**
   - Use only when the mockup requires real multi-page routing, full app shell chrome,
     live builder canvas, or backend API interactions that cannot be mocked in a story.

## Fast Storybook Workflow (Disposable Worktree)

1. **Create a detached disposable worktree outside the repo (or `git archive` fallback):**
   ```bash
   git worktree add --detach /tmp/ui-mockup-<slug>-$$ origin/dev
   ```
   (Use `HEAD` instead of `origin/dev` when prototyping on top of an uncommitted/local branch. In sessions where worktree creation is disallowed, export `origin/dev` or `HEAD` via `git archive` into `/tmp/ui-mockup-<slug>-$$`.)
2. **Reuse a verified matching `front/node_modules` via symlink (<1 s):**
   - **Never** blindly symlink the main checkout's `front/node_modules` — it can lag weeks behind `origin/dev` even after `git pull`.
   - Scan `git worktree list --porcelain` and compare each candidate's
     `front/node_modules/.package-lock.json` (what npm actually installed, **not**
     `front/package-lock.json`) against the disposable worktree's `front/package-lock.json`
     for key packages (`@angular/core`, `typescript`, `storybook`, `@storybook/angular`,
     `playwright`).
   - Symlink the first matching `front/node_modules` into the disposable worktree. Only
     run `cd front && npm ci` if no worktree on the machine has a matching install.
3. **Narrow `stories` in the disposable worktree's `.storybook/main.ts`:**
   - Replace the broad `stories: [...]` glob list with only the 1–2 target `*.stories.ts`
     paths you are mocking (never commit this). That keeps Storybook focused and fast.
4. **Reserve the shared-VM `storybook` memory slot before booting:**
   ```bash
   ${CODEX_HOME:-$HOME/.codex}/tools/agent-runner/bin/agent-projects stand take storybook \
     --why "<ticket or topic>: UI mockup" --minutes 20 --cwd /tmp/ui-mockup-<slug>-$$
   ```
   (`storybook` is a `4.0 GB` memory-only slot in `agent-projects stand`, grounded in
   measured peak RSS of `3.75 GB` on this 16 GB VM with `--max-old-space-size=4096`.)
5. **Start Storybook on a free local port (non-interactive, capped heap):**
   ```bash
   STORYBOOK_DISABLE_TELEMETRY=1 \
   node --max-old-space-size=4096 ./node_modules/@angular/cli/bin/ng.js \
     run <bakery|workbench>:storybook --port <free-port> --host 127.0.0.1 --ci --no-open
   ```
   (Ensure the newest `~/.local/node-v24*/bin` is first on `PATH` if `/usr/bin/node` is
   older than `front/package.json`'s engine range. Measured on this VM: cold start ~70 s,
   peak RSS `3.75 GB`, subsequent HMR edits reflect in ~3.5 s.)
6. **Capture crisp screenshots and smooth `.mp4` video with Playwright:**
   - Wait until `http://127.0.0.1:<port>/index.json` returns `200` and read the exact
     story IDs from `entries`.
   - Load `http://127.0.0.1:<port>/iframe.html?id=<story-id>&viewMode=story` (pure
     component canvas without Storybook's sidebar/toolbar), waiting for
     `#storybook-root > *` and `networkidle`.
   - Import `{ chromium }` from the matched `front/node_modules/playwright/index.mjs`
     (Chromium binaries live in `~/.cache/ms-playwright`), and launch **without** `slowMo`
     (`chromium.launch({ headless: true })`).
   - **Pass 1 — Retina PNGs:** open a context with `deviceScaleFactor: 2` and **no**
     `recordVideo` to capture all key state screenshots (`default`, `hover`, open popover,
     narrow width, `args=theme:...`, including element-cropped `locator.screenshot()`).
   - **Pass 2 — Smooth H.264 `.mp4` video:** import `{ recordSmoothVideo }` from this
     skill's `scripts/smooth-video.mjs` (in `~/.gemini/config/skills/ui-mockup/scripts/smooth-video.mjs`,
     `~/.claude/skills/ui-mockup/scripts/smooth-video.mjs`, or `~/.codex/skills/ui-mockup/scripts/smooth-video.mjs`).
     It runs a separate `deviceScaleFactor: 1` context with a visible synthetic cursor +
     click ripple, ease-in-out cursor glides (`cursor.hover`, `cursor.click`, `cursor.type`),
     no `locator.screenshot()` flashes, trims the white page-load intro, and outputs
     constant-30fps H.264 `.mp4`.
   - Apply Variant B / C edits while the same Storybook server is warm (~3.5 s HMR
     rebuild per variant), saving `git diff > <scratch>/mockup-<variant>.patch` for each.
   - Open every PNG with `read_file` and verify each `.mp4` with `ffprobe` before presenting.
7. **Immediate teardown (always in `finally` / `trap`):**
   - Kill the Storybook process group (`SIGTERM`, fallback `SIGKILL`).
   - Run `agent-projects stand done --cwd /tmp/ui-mockup-<slug>-$$` immediately so zero
     RAM remains reserved between user turns.
   - Remove the disposable worktree (`git worktree remove --force /tmp/ui-mockup-<slug>-$$`)
     immediately when called from `$brainstorm-task`, or once the developer finishes
     iterating in a standalone chat.

## Local Docker Stand Fallback

Only when Storybook cannot represent the flow (full shell navigation, live workbench
canvas, or real API state):

- Take the minimal stand via `agent-projects stand take <services> --why "<ticket>: UI mockup" --minutes 30 --cwd <disposable-worktree>`
  (for example `bakery back datasource`, or `bakery workbench back datasource`; avoid
  `automation` unless mocking an automation flow).
- **Never** run Docker `agent-projects stand take bakery` on a disposable mockup worktree
  whose `front/node_modules` is a symlink to another host checkout (bind-mounting an
  outside symlink into the container hangs startup). When serving the Bakery app on the
  host via `ng serve bakery`, reserve the `4.0 GB` memory-only slot with
  `agent-projects stand take bakery-host --why "<ticket>: host ng serve" --minutes 20 --cwd <disposable-worktree>`
  instead of borrowing `storybook` or starting Docker `bakery`, and run `stand done`
  immediately when finished.
- Remember the two host/Docker quirks from `../../develop-task/references/ui-bakery.md`:
  remove host-installed `front/projects/datasource/node_modules` before `stand take`, and
  add a `page.route('http://localhost:4200/**', ...)` rewrite to `bakery-dev-docker.sh url`
  when driving Playwright from the host.
- Run `agent-projects stand done --cwd <disposable-worktree>` right after capturing media,
  then clean up the disposable worktree when done.
