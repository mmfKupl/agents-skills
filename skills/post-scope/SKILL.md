---
name: post-scope
description: "Post the scope that brainstorm-task made to its ticket, so that the team and develop-task read it there, and fit the ticket's description to it. Use only when the user writes `$post-scope` (or `/post-scope` in Claude Code and Antigravity) or asks to post a scope to a ticket."
---

# Post Scope

`brainstorm-task` leaves its scope in a file on the machine. The team and a later
`develop-task` read the ticket. This skill puts the scope there, so that the developer
does not have to say where and how each time.

The command is the developer's permission to write this scope to this ticket: its
scope and its description, nothing else. No status change, no assignee change, no
title change, no comment, no new ticket but those of its delivery slices.

## What to post

Take the scope in this order and say which one you took:

1. the scope or the file the developer names;
2. the last scope `brainstorm-task` returned in this chat: its file under
   `.agent-reports/`;
3. in a project chat, the canonical `.agent-reports/...-scope.md` file linked inside the
   last brainstorm report of the ticket (`agent-projects board <project> <ticket>` prints
   the report path — follow its scope link; never post the 5-section chat summary).

Post the whole canonical scope, with its Technical approach: never a summary of it.
When the scope is the agent's conclusion in autopilot and the developer has not
approved it, its Assumptions stay as they are, marked so. If there is no scope, say
so and post nothing. Run no brainstorm of your own and add no requirement.

## Where

The ticket the developer names wins; otherwise the scope's own ticket. When a place
other than a ticket is named, such as a file in the repository, post there and fit
nothing else. With no ticket known, ask where to post, unless the scope has delivery
slices. Never create a ticket, except for delivery slices as below.

Read the ticket first: its description, its documents, and its comments. A newer
decision of the developer in a comment that the scope does not have is a conflict:
say so and post nothing until the developer decides. Also check this chat's messages
after the filed `.agent-reports/...-scope.md` was written (such as mockup rounds or
design changes): if the developer changed or settled anything not yet in that file,
update the filed `.agent-reports/...-scope.md` (and `run.dir/scope.md` if present) first
when this chat ran the brainstorm, or stop on conflict; never post a stale scope.

## In a tracker by default

The description holds one section of the scope, under the heading `Scope`. Replace
only that section, or add it at the end when there is none, and keep the rest of the
description as it is. Write in the language of the ticket.

## In UI Bakery

All Linear text is in English, as [`../develop-task/references/ui-bakery.md`](../develop-task/references/ui-bakery.md) and the
repository's `.agents/skills/linear-issue-writing/SKILL.md` (fallback
`.codex/skills/linear-issue-writing/SKILL.md`) say. Read the repository's
`linear-issue-writing/SKILL.md` before writing, with `git show origin/dev:<path>` when the
checkout is older than the file.
Translate the scope; keep code, names, values, and quoted output as they are.

**The scope** is a document of the ticket, titled `Scope`: `save_document` with the
ticket as its `issue`. Keep the canonical single-line metadata headers (`Base-SHA:`,
`Owning-modules:`, `Fresh-plan-checked:`) at the **very top** of the document (within the
first lines, above the date/source line and any `Changes from previous version` section)
so `$develop-task` always finds the Scope and its modules by them. Below those headers, include a
line with the date, the source, and whether the developer approved it, then the whole
canonical scope (each section a heading). On a later post, update the same document and
place `Changes from previous version` directly after the date line. Never make a second
one.

**The description** is fitted to the team's issue format, from the scope:

- **Problem**: what happens today and why it matters, from the scope's goal and the
  problem behind it;
- **Solution**: the intended change and how someone can tell it worked, in a few
  sentences; the Technical approach in one or two lines when it shapes the work, such
  as a migration;
- **Scope and decisions**: the developer's decisions and what is out of scope, only
  what affects the work; then a line `Full scope: [Scope](<document link>)`.

Keep from the current description, in place: the line `🤖 Agent status: …`, images,
videos, and preview Storybook links (the before screenshot under Problem, the rest under
Solution), all chat links (`Open Claude chat`, `Open Codex chat`, `Open Antigravity chat`),
any `Regression origin` line, links to other tickets and pull requests, and any block that
automation added. Drop the old scope text that the document now holds, such as old
`Agent notes` with requirements and tests.

Before replacing a description that someone other than the developer wrote, such as a
ticket created by a teammate, show what will change in it and ask. A description that
the developer or an agent wrote is fitted without asking.

## Delivery slices

When the posted scope has delivery slices, make one ticket per slice under its ticket, as
the repository's own rules for tickets say (parent, labels, owner, status). Each holds its
slice, posted as above, as a whole scope that develop-task can start from: its header
lines, with `Owning-modules` naming only what the slice owns, Goal and Requirements (what it
must reach), what it depends on, Validation, and the parts of the whole scope that apply to
it. List the slice tickets in the parent ticket as those
rules say, in its description when they say nothing. Running this command on the scope is
the developer's ok, for slice tickets and slice files alike, unless the developer says they
have not approved it or the scope still has Open questions: then make or change none and
say that they wait for the ok.

With no ticket at all, write such a scope of each slice to a file beside the whole scope,
named as it is with `-slice-<number>` before `-scope.md`, and say where.

First look for the slices that already exist, among the ticket's child tickets or the files
beside the scope, and match them by their outcome: such a slice gets no second ticket or
file. Change its own only where it differs from its part of the posted scope, after reading
it as any ticket above, a file too: a newer decision of the developer there that the scope
lacks is a conflict, and it stays as it is. An existing one that matches no slice, also when the
scope has none left, is named in the answer for the developer to decide, and no new one is
made for a slice that may be its changed form. A new slice file takes a free number.

## Posting

Post once. Then read the ticket back and check: the document is attached to the
ticket and opens, the description holds the link to it, the status line and the media
are still there, and the folds are folds. Fix what is off in place and say so. When
posting fails, say what failed and do not try another place on your own.

## Output

Report in the developer's language, in two lines and nothing else:

1. What was posted and where: the ticket as a link, the document as a link, what
   changed from the previous version of the scope in a few words or that it is the
   first, and whether the description was fitted; with delivery slices, also their
   tickets as links or their files, or that they wait for the ok, and the
   existing ones left to the developer.
2. `Suggestions:` what this run showed could be better in this skill, the
   repository's instructions, or its checks, as
   [`../develop-task/references/suggestions.md`](../develop-task/references/suggestions.md)
   says, or `none`.

For example:

```markdown
**Posted** the scope to [UIB-6767](https://linear.app/uibakery/issue/UIB-6767) as [Scope](https://linear.app/uibakery/document/…): first version, 10 requirements, 6 checks; the description now follows Problem, Solution, Scope and decisions.
Suggestions: none.
```
