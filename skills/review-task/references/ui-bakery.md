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
