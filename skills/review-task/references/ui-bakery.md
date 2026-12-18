# UI Bakery

Tickets use the prefix `UIB`, so `6709` means `UIB-6709`.

A ticket's pull requests are in the Linear ticket's attachments and in links in its
description; a link to a Linear review, such as
`<pull-request label="uibakery/uibakery#7789" ...>`, names a pull request too. Review
every one of them, each with `--pr <URL>`. Self-hosted tickets may have their pull
request in `uibakery/self-hosted`, deployment tickets in `uibakery/uibakery-deployment`:
pass a local clone of that repository as `--workspace`.

Measuring a cost: count the calls or queries on the local Docker stand taken with
`agent-projects stand take <services>`, with the probe script in `front/tmp/`, which is
git-ignored. Use `/perf-preview` only when its scenarios cover the changed path.

Validation and test runner hints (host Karma `CHROME_BIN`, `ngc -p ... --rootDir .`,
`lint:styles`, Docker `exec`, Maven, and Dev Stands) live in the `## Validation Hints`
and `## Dev Stands` sections of
[`../../develop-task/references/ui-bakery.md`](../../develop-task/references/ui-bakery.md).

## Visual evidence and PR previews

For a visible change on a UI Bakery PR, wait for or start the Hetzner preview in Python
before falling back to a local stand:

```bash
${CODEX_HOME:-$HOME/.codex}/tools/agent-runner/bin/agent-review wait-preview <run folder> \
  --workflow preview-hetzner.yml \
  --trigger-comment /hetzner-preview \
  --url-pattern 'https://(?!storybook-)[a-zA-Z0-9._-]+\.pr\.uibakery\.dev(?:/[^\s)]*)?'
```

- **Single allowed GitHub write:** posting `/hetzner-preview` once on the PR (which runs
  `.github/workflows/preview-hetzner.yml`) when no preview is live and no build is
  queued or running is the **only** external comment `review-task` may post.
- If `wait-preview` returns `status: ready`, run visual evidence against that preview
  URL per [`../../visual-evidence/references/ui-bakery.md`](../../visual-evidence/references/ui-bakery.md).
- Only if `wait-preview` exits non-zero (preview build failed, timed out, or local
  non-PR review) — or the scenario requires local env flags that Hetzner previews leave
  empty — fall back to a minimal local stand through the shared queue:
  `agent-projects stand take <minimal services> --why "<ticket>: review evidence" --ticket <ticket> --minutes 30 --wait 30 --cwd <run folder>/checkout`.
  Never skip evidence just because memory is busy now: let `stand take` wait in line.
- Skip (`status: skipped`) only if both the preview and the local stand fail or cannot
  reach the change; this blocks `ready`.
