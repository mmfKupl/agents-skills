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

Validation, test, and Dev Stand hints live in
[`../../develop-task/references/ui-bakery.md`](../../develop-task/references/ui-bakery.md).

## Visual evidence and PR previews

Wait for or trigger the Hetzner preview in Python before taking a local stand:

```bash
${CODEX_HOME:-$HOME/.codex}/tools/agent-runner/bin/agent-review wait-preview <run folder> \
  --check-cmd "node .github/scripts/resolve-pr-preview.js" \
  --workflow preview-hetzner.yml \
  --trigger-comment /hetzner-preview
```

- **Single allowed GitHub write:** posting `/hetzner-preview` once when no preview is live
  or building (runs `.github/workflows/preview-hetzner.yml`).
- If `wait-preview` exits 0 (`status: ready`), capture evidence against that URL per
  [`../../visual-evidence/references/ui-bakery.md`](../../visual-evidence/references/ui-bakery.md).
- Otherwise (preview failed, non-PR review, or scenario needs local env flags), queue a
  minimal stand: `agent-projects stand take <services> --why "<ticket>: review evidence" --ticket <ticket> --minutes 30 --wait 30 --cwd <run folder>/checkout`.
