# UI Bakery Repository Notes

Load this reference only after repository evidence identifies the UI Bakery monorepo.

- The tracker is Linear, reached through the Linear connection of this application.
  Create the project with `--tracker linear`.
- What the statuses of the UIB team mean for the developer:
  - `In Review`, assigned to the developer by someone else: a review is wanted, so
    the step is `$review-task`.
  - `In AI Review`: an agent the developer started has finished and waits for their
    review. Show it; start a review only when the developer asks.
  - `In Progress`, assigned to the developer: work is wanted. Decide between
    `$brainstorm-task` and development.
- A ticket that the developer sends for work without naming the step goes through
  the check of the ready trigger `my progress`, whatever its status and whether or
  not that trigger is on in the project:
  `agent-projects watch add <project> <ticket> --trigger "my progress"`. The check
  sorts it as large or unclear work, small work, feedback on work done here, or a
  continuation, and starts what the trigger names for that.
- The ready trigger `my review` covers the first of these statuses: it starts
  `$review-task` when someone else moved the ticket to `In Review` and the ticket is
  assigned to the developer. Using `vendors: [gemini, claude]`, a cheap check picks the
  review by the pull request: one `T3 medium` review on the primary vendor (Gemini 4 Neon
  while above reserve, else Claude Opus) for a small change; a pair on `T3 high` (Gemini 4
  Neon + Claude Opus) with a comparison run for an ordinary one; and a pair on `T4 high`
  (Gemini 4 Neon `xhigh` + Claude Fable) for a hard one.
- Development runs as `$develop-task <ticket>`. In UI Bakery, the host chat of
  `$develop-task` loads the full `$develop-please` skill per `SKILL_DIR` priority
  (`~/.local/share/uibakery-develop-please-override`, else `.agents/skills/develop-please`,
  else `.codex/skills/develop-please`) as
  [`../../develop-task/references/ui-bakery.md`](../../develop-task/references/ui-bakery.md)
  says; `$develop-please` owns the ticket's status, the pull request, and the
  `$develop-please:` thread reports in Linear (with the overrides in `ui-bakery.md`).
  Workers, subagents, and non-development chats (`$review-task`, `$brainstorm-task`,
  `$project-master`) do not load `$develop-please`.
- No other skill moves a ticket's status by itself: during development `$develop-please`
  does (loaded by `$develop-task`'s host chat), and `$project-master` does when the
  developer asks for it in its chat. `$project-scope` never does.
- "Return the ticket to its author" after a review means both steps: assign the
  ticket to the author (or keep the same assignee when returning from `In AI Review`)
  and move it to `In Progress`. When the author moves it back to
  `In Review` for the developer, `my review` starts the next review.
- A change that the developer accepts with `$approve-merge-return` ends with its ticket
  assigned to the author in `Done`.
- Everything an agent writes to Linear here, a comment or a ticket, is in English and
  follows the repository's `.agents/skills/linear-issue-writing/SKILL.md` (fallback
  `.codex/skills/linear-issue-writing/SKILL.md`); read it
  before writing, with `git show origin/dev:<that path>` after `git fetch origin dev`
  when this checkout is older than the file. The chat, the reports, and the journal stay in the developer's
  language. Tickets keep their titles: the `ticket-title` skill does not apply here.
- Agents post in Linear under the developer's own account, with nothing that marks an
  agent. A comment that starts with `$develop-please:` is an agent's report, not the
  developer's words.
