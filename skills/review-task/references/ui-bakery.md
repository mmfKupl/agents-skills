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
  --check-cmd "env CORE_PREVIEW_ONLY=true node .github/scripts/resolve-pr-preview.js" \
  --workflow preview-hetzner.yml \
  --trigger-comment /hetzner-preview
```

- `CORE_PREVIEW_ONLY=true` answers `ready` as soon as the core app of the head is up, whatever
  `Python runtime` and `Automations` say. Leave `env CORE_PREVIEW_ONLY=true` out when the
  change touches Automations or the Python runtime.
- **Single allowed GitHub write:** posting `/hetzner-preview` when no preview is live or
  building, once for each run of the command (runs `.github/workflows/preview-hetzner.yml`).
- A preview's address is made of its server's IP, which goes to another pull request once
  the server is deleted, while the first one's text still calls it ready. When the scripts
  at that address do not hold this change, run the same command with `--serves-another`.
- One preview answers at three addresses, and all of them go into `stand.yaml`. `url` is the
  main one, which the command prints, such as `https://ip-1-2-3-4.pr.uibakery.dev`: the
  workspace, the builder under `/workbench`, `/api`, `/datasource`, `/chat`. `also` holds the
  other two, the same host with a prefix:
  - `https://share-ip-1-2-3-4.pr.uibakery.dev`: public apps. The links that `Share` makes lead
    there (`UI_BAKERY_PUBLIC_APP_SERVER_NAME`), and an app behaves differently there than at
    the main address, since its frame is on another origin than the page.
  - `https://storybook-ip-1-2-3-4.pr.uibakery.dev`: Storybook, under `/bakery/` and
    `/workbench/`. It comes up after the rest.

  `.github/workflows/preview-hetzner/README.md`, `Private access`, names them; when it names
  others, those count.
- A local stand has one address, the one `bakery-dev-docker.sh url` prints: the script
  publishes only `bakery`, which passes `/workbench`, `/api`, `/datasource`, `/chat` and
  `/automation` on. Public apps open there too, and `also` stays empty unless you started
  something beside it, such as a Storybook on its own port, or gave the stand a
  `UI_BAKERY_PUBLIC_APP_SERVER_NAME` of its own. The product's own links lead to
  `http://localhost:4200`, where nothing answers outside the stand: say in `notes` that a job
  puts the stand's address in its place.
- Capture evidence against the preview per
  [`../../visual-evidence/references/ui-bakery.md`](../../visual-evidence/references/ui-bakery.md).
- When there is no pull request, its preview did not come up after a second build, or a
  scenario needs what the preview cannot give, such as env flags it leaves empty, on-prem
  mode, or a mocked server dependency, queue a minimal stand: `agent-projects stand take <services> --why "<ticket>: review" --ticket <ticket> --minutes 120 --wait 30 --cwd <run folder>/checkout`.
- Signing in: a job registers an account of its own with `POST <address>/api/auth/register`;
  the body is at the end of
  [`../../visual-evidence/references/ui-bakery.md`](../../visual-evidence/references/ui-bakery.md).

## Which check of the pull request runs which tests

`tests.md` lists the checks of the reviewed head. The Azure pipeline `next-pr`
(`front/build/templates/pr-check-template.yaml`) decides by the changed paths what runs:

- `next-pr (Test FrontJob)` runs when anything under `front/` changed, and runs these
  unit suites: Automations lib, Components lib and schema, Fields, Bakery, Core, Common,
  UI Kit, Oven, Workbench, Datasource, Chat and Streaming. A unit test of one of these
  that the change adds or touches ran there. Any other suite, such as
  `bakery-sandbox-api`, the Automations server, or a test that needs a database or
  Docker, is not proven by this job.
- `next-pr (Test BackJob)` runs when `back/projects/bakery`, `back/projects/bakery-cloud`
  or `back/projects/pom.xml` changed, and runs the backend's tests.
- A job that is missing from the list did not run, because its part did not change.

When the job of a part passed on the reviewed head, do not run that part's unit tests
again for the report. Playwright e2e tests are not in these jobs: a changed spec counts
as run only when `/suggest-e2e` or `/e2e-preview` ran it on this head.
