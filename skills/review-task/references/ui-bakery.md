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

## The place where the change runs: PR previews

The Hetzner preview is the default place. This waits for it, and asks for it when it is
not active or its build failed:

```bash
${CODEX_HOME:-$HOME/.codex}/tools/agent-runner/bin/agent-review wait-preview <run folder> \
  --check-cmd "node .github/scripts/resolve-pr-preview.js" \
  --workflow preview-hetzner.yml \
  --trigger-comment /hetzner-preview
```

- **Single allowed GitHub write:** posting `/hetzner-preview` when no preview is live or
  building, once for each run of the command (runs `.github/workflows/preview-hetzner.yml`).
- A preview's address is made of its server's IP, which goes to another pull request once
  the server is deleted, while the first one's text still calls it ready. When the scripts
  at that address do not hold this change, run the same command with `--serves-another`.
- Capture evidence against the preview per
  [`../../visual-evidence/references/ui-bakery.md`](../../visual-evidence/references/ui-bakery.md).
- When there is no pull request, its preview did not come up after a second build, or a
  scenario needs what the preview cannot give, such as env flags it leaves empty, on-prem
  mode, or a mocked server dependency, queue a minimal stand: `agent-projects stand take <services> --why "<ticket>: review" --ticket <ticket> --minutes 120 --wait 30 --cwd <run folder>/checkout`.
- Signing in: a job registers an account of its own with `POST <address>/api/auth/register`;
  the body is at the end of
  [`../../visual-evidence/references/ui-bakery.md`](../../visual-evidence/references/ui-bakery.md).
