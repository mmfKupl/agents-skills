# UI Bakery

A ticket's pull requests are in the Linear ticket's attachments and in links in its
description; a link to a Linear review, such as
`<pull-request label="uibakery/uibakery#7789" ...>`, names a pull request too. Review
every one of them, each with `--pr <URL>`. Self-hosted tickets may have their pull
request in `uibakery/self-hosted`, deployment tickets in `uibakery/uibakery-deployment`:
pass a local clone of that repository as `--workspace`.
