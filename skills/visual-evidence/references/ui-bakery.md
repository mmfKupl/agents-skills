# UI Bakery

Load this reference only after repository evidence identifies the UI Bakery monorepo.
It replaces the Screenshot Evidence section of `$develop-please`'s
`references/validation.md`; the rest of `$develop-please` still owns the Linear report and
the PR. Capture once the PR Hetzner preview is Ready, or on a local stand before one exists.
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

Storybook:

- The preview serves one Storybook per project under `https://storybook-<preview host>/`
  (hyphen, e.g. `https://storybook-ip-162-55-180-211.pr.uibakery.dev/bakery/` and `/workbench/`).
  Read story IDs from `https://storybook-<preview host>/<project>/index.json` when reachable
  and link each touched or relevant story as
  `https://storybook-<preview host>/<project>/?path=/story/<id>`.
- Embed those Storybook story links directly in the Linear issue description under
  `Solution` alongside the after screenshots and video (with a short note on what to check
  for each story). Do **not** post a separate Storybook comment on Linear or duplicate the
  story list inside the `$develop-please:` final comment.

Where to post:

- upload the videos and screenshots to Linear and embed them in the issue description,
  beside the text they show, as the repository's
  `.codex/skills/linear-issue-writing/SKILL.md` asks (`git show origin/dev:<that path>`
  when the checkout is older than the file): the before screenshot under
  Problem, and the video, after screenshots, and preview Storybook links under Solution,
  each video on its own `▶ Video` line. When the description has no such section, put them
  at its end. Keep them out of the issue's resource attachments;
- change only that media and Storybook block: keep the author's text, the status line, and
  any chat link as they are. On a later run, replace the earlier media/Storybook block
  instead of adding another copy below it;
- in the final Linear report, say in one line per scenario what the media confirms,
  with API logs and details in its collapsible block (do not edit the GitHub PR body);
- do not paste local filesystem paths as Linear evidence;
- acceptable evidence: a Linear upload, an accessible Playwright report URL, or another
  stable HTTPS artifact;
- if no preview/browser/upload path exists, state that evidence could not be captured or
  embedded and include the blocker.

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
