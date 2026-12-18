# UI Bakery

Load this reference only after repository evidence identifies the UI Bakery monorepo.
This reference covers **how to capture** Playwright videos, screenshots, Storybook story
URLs, and Preview MCP evidence in UI Bakery. **`$develop-please` owns all Linear and PR
publishing** (Linear description updates, English threaded `$develop-please:` closeout
comments via Linear MCP per `references/linear.md`, and keeping the PR body untouched). When invoked from a
read-only `$review-task`, stay strictly read-only: capture and inspect locally, keep
media in `files/<ticket>/` (project run) or `.agent-reports/` / chat artifact, and
**never** upload to Linear or mutate tickets/PRs.

Capture once the PR Hetzner preview is Ready, or on a local stand before one exists.
Start a local stand only as the Dev Stands section of
[`../../develop-task/references/ui-bakery.md`](../../develop-task/references/ui-bakery.md)
says, and run `agent-projects stand done` as soon as the capture is over.

## Visual Evidence

What to show:

- walk each main scenario from the ticket by hand and record a video, with screenshots
  of its key states; for API, MCP, or agent changes, add the request and response or the
  agent conversation;
- cover **every affected UI surface** in UI Bakery (for example, low-code `Share` popup,
  Custom Apps `Settings -> App settings`, Org Menu, Account Menu, or builder + published
  app) — never capture only one surface when the change affects multiple hosts;
- **env-gated / feature-flagged UI (e.g. `UI_BAKERY_TURNSTILE_SITE_KEY`):** Hetzner PR
  previews leave optional integration keys empty by default. Capturing the preview with the
  feature disabled is **invalid evidence**. Spin up a minimal local stand via
  `agent-projects stand take` passing the test env vars to **both `prepare` and `back`**
  (restarting `back` reruns `env-setup.js`), and capture enabled + interactive + failure/error
  states (e.g., widget rendered in the real dark/light theme AND failed verification banner);
- assert `boundingBox()` width/height stability on in-place button/control state changes
  (for example, Nebular `nbButton` removes `.icon-only` when `<nb-icon>` is replaced with a
  `<span>` waveform/loader unless `.icon-only` / fixed square dimensions are preserved) and
  inspect screenshots side-by-side against neighboring controls before uploading;
- capture a before screenshot from `dev`, `next`, or the closest available baseline
  preview when the change alters something that existed;
- prefer same viewport, data, account, route, and UI state for before/after;
- for trivial copy, icon-only, or tiny layout changes, record why evidence adds little
  value instead of forcing it.

How to capture on the preview:

- Use a disposable copy of the PR head commit, never the task worktree, and remove it
  when done. It is a disposable worktree, or, in a session that cannot make one, an
  export of the commit: `git archive --output=<file> HEAD front
  .github/workflows/preview-hetzner`, unpacked into a temporary folder. Export the whole
  `front`: with `front/projects/e2e` alone the run fails on imports such as
  `projects/e2e/fixtures/base`.
- Install the copy's own dependencies: `cd front && npm ci`, adding
  `--engine-strict=false` when only the local Node patch version differs, then
  `npx playwright install chromium`. Another checkout's `node_modules` can be weeks old.
  A link to `front/node_modules` of the task worktree will do instead when that was
  installed at the same commit.
- Write a scratch spec under `front/projects/e2e/tests/<scratch>/` on
  `baseAuthorizedTest`, which registers a new organization user on the preview, and the
  existing page objects. Set `video: 'on'`, `ignoreHTTPSErrors: true`, and
  `deviceScaleFactor: 1` with `test.use` (avoid `launchOptions.slowMo` — use explicit
  `500–800 ms` holds or `../../ui-mockup/scripts/smooth-video.mjs` for smooth cursor
  walkthroughs + `.mp4` transcode; never call `locator.screenshot()` during video
  recording, which inserts `#808080` grey flash frames), and log the API responses the
  scenario depends on. Never commit the spec.
- Run it from `front` with `E2E_BASE_URL=<preview URL>`,
  `NODE_EXTRA_CA_CERTS=../.github/workflows/preview-hetzner/PREVIEW_CA_CERT.crt`, and
  `npx playwright test --config=projects/e2e/playwright.config.ts --workers=1 --output=<temporary directory> <spec>`.
  Under Claude Code in a worktree of its own, put this command into a script
  file and run the file: the certificate's path holds `.github`, and the command is
  refused as one that names git (see the Claude Code notes of `$develop-task`).

Storybook story URLs:

- The preview serves one Storybook per project under `https://storybook-<preview host>/`
  (hyphen, e.g. `https://storybook-ip-162-55-180-211.pr.uibakery.dev/bakery/` and `/workbench/`).
  Read story IDs from `https://storybook-<preview host>/<project>/index.json` when reachable
  and collect each touched or relevant story URL as
  `https://storybook-<preview host>/<project>/?path=/story/<id>` with a one-line check note.

Handing captured media to `$develop-please` (development runs only — skip in read-only `$review-task`):

- Upload the videos and screenshots to Linear (`prepare_file_upload` + raw-bytes `PUT`) and
  embed them in the Linear **issue description** per
  `.agents/skills/linear-issue-writing/SKILL.md` (fallback `.codex/skills/linear-issue-writing/SKILL.md`
  or `git show origin/dev:.agents/skills/linear-issue-writing/SKILL.md`): before screenshot
  under `Problem`, and video, after screenshots, and collected preview Storybook story
  links under `Solution` (or at the end if those headings are absent). To prevent Linear
  from duplicating video embeds on later `save_issue` patches (per `$develop-please`
  `references/validation.md`), write
  `<linear-embed node-type="video">{"uploadState":"finished","src":"<assetUrl>","title":"<filename>","size":<bytes>,"controls":true,"mimetype":"<contentType>"}</linear-embed>`
  directly, or after saving `[Video](<assetUrl>)`, call `get_issue` and patch out the
  exact signed Markdown link line (`[...](<https://uploads.linear.app/...?signature=...>)`)
  so only the `<linear-embed>` remains. Keep media out of attachments, never post a
  separate Linear or Storybook comment, and never edit the PR body.
- Preserve the existing author text, `🤖 Agent status:` line, `Regression origin`, and any
  chat links untouched (on a later run, replace only the previous media/Storybook block
  instead of appending a duplicate copy).
- Summarize what the media confirms in `$develop-please`'s English Linear closeout
  comment (`+++ Details` collapsible block for API logs); never paste local paths into Linear.
- If no preview/browser/upload path exists, record the blocker for `$develop-please`.

## Preview MCP

To run an agent against a preview's MCP server, pass the server for that run only:
`claude -p --mcp-config <file> --strict-mcp-config` or `codex exec -c mcp_servers.<name>.url=...`.
Never add a preview to `~/.claude.json`, `~/.codex/config.toml`, or `~/.gemini/config/mcp_config.json`: previews are deleted
after inactivity, and a stale entry times out at every session start. If you find an
entry for a preview that no longer answers, tell the user and propose removing it.

Steps on a preview: register with `POST <preview>/api/auth/register`
`{email, password, terms: true, name, forceCreateNewOrganization: true}` and take
`token.access_token`; read `organizationId` from `GET /api/user/mcp-keys/options`; create a
key with `POST /api/user/mcp-keys` `{clientName, organizationId, capabilities, expiresInDays: 1}`,
which returns `token` and `serverUrl`. Trust the preview CA with `--cacert`,
`NODE_EXTRA_CA_CERTS` for Claude, or `SSL_CERT_FILE` with the system bundle plus the CA for
Codex, and give Codex `mcp_servers.<name>.default_tools_approval_mode="approve"`, or every
MCP call fails under `approval_policy="never"`.
